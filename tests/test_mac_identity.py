import hashlib
import io
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from isharescreen.proxy.protocol import auth, negotiation
from isharescreen.proxy.protocol.host_trust import HostTrust, fingerprint


@pytest.mark.parametrize("answer,choice", [
    ("yes", "remember"), ("Yes", "remember"), ("", "cancel"), ("no", "cancel"),
])
def test_terminal_trust_prompt(monkeypatch, answer, choice):
    from isharescreen import cli
    monkeypatch.delenv("ISS_TRUST_TOKEN", raising=False)
    monkeypatch.setattr(cli.sys, "stdin", Mock(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda prompt: answer)
    assert cli._ask_host_trust("mac:5900", "SHA256:example") == choice


@pytest.fixture(scope="module")
def keys():
    return [rsa.generate_private_key(65537, 2048).public_key() for _ in range(2)]


def proof_response():
    proof = auth._SrpProof(2, (2).to_bytes(512, "big"), b"a" * 64, b"k" * 64)
    digest = hashlib.sha512(proof.Ab + proof.M1 + proof.K).digest()
    inner = b"\x40" + digest + b"\x10" + bytes(16 + 6)
    # Observed macOS header only. All cryptographic material is synthetic.
    header = bytes.fromhex("00000062 00000002 005c 00000058")
    return proof, bytearray(header + inner + bytes(4))


def test_server_proof():
    proof, data = proof_response()
    auth._read_srp_result(Mock(recv=io.BytesIO(data).read), proof)


@pytest.mark.parametrize("offset", [3, 7, 9, 13, 14, 15, 78, 79, 101, 105])
def test_bad_server_proof_or_rejection(offset):
    proof, data = proof_response()
    data[offset] ^= 1
    with pytest.raises(auth.AuthError):
        auth._read_srp_result(Mock(recv=io.BytesIO(data).read), proof)


@pytest.mark.parametrize("decision", ["remember", "once"])
def test_trust_scope_and_key_changes(tmp_path, keys, decision):
    prompt = Mock(return_value=decision)
    trust = HostTrust(tmp_path, "Mac", 5900, prompt)
    trust.check(keys[0])
    assert not trust.path.exists()
    trust.commit()
    trust.check(keys[0])
    with pytest.raises(auth.AuthError):
        trust.check(keys[1])
    prompt.assert_called_once_with("mac:5900", fingerprint(keys[0]))
    next_session = HostTrust(tmp_path, "mac", 5900, Mock(return_value="cancel"))
    if decision == "remember":
        next_session.check(keys[0])
        with pytest.raises(auth.AuthError, match="changed"):
            next_session.check(keys[1])
        next_session.prompt.assert_not_called()
    else:
        with pytest.raises(auth.AuthError, match="not approved"):
            next_session.check(keys[0])


def test_explicit_fingerprint_cannot_override_saved_key(tmp_path, keys):
    trust = HostTrust(tmp_path, "mac", 5900, Mock(return_value="remember"))
    trust.check(keys[0])
    trust.commit()
    other = HostTrust(tmp_path, "mac", 5900, Mock(), fingerprint(keys[1]))
    for key in keys:
        with pytest.raises(auth.AuthError):
            other.check(key)
    other.prompt.assert_not_called()


@pytest.mark.parametrize("mode", ["srp", "nonsrp"])
@pytest.mark.parametrize("choice", ["cancel", "remember"])
def test_auth_failure_never_retries_or_saves(tmp_path, keys, monkeypatch, mode, choice):
    connect = Mock()
    monkeypatch.setattr(negotiation, "_open_socket_and_handshake", connect)
    monkeypatch.setattr(negotiation, "_rsa1_init", Mock(return_value=keys[0]))
    methods = {}
    for name in ("srp", "nonsrp"):
        methods[name] = Mock(side_effect=auth.AuthError("failed"))
        monkeypatch.setattr(negotiation, f"do_{name}_auth", methods[name])
    trust = HostTrust(tmp_path, "mac", 5900, Mock(return_value=choice))
    with pytest.raises(auth.AuthError):
        negotiation._phase_auth("mac", 5900, "user", "pw", mode, host_trust=trust)
    connect.assert_called_once()
    connect.return_value.close.assert_called_once()
    assert not trust.path.exists()
    for name, method in methods.items():
        assert method.call_count == int(name == mode and choice == "remember")
