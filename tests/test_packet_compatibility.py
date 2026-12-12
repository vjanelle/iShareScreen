"""Wire output captured before consolidating packet builders, with synthetic keys."""
from unittest.mock import Mock

import pytest

from isharescreen.proxy.protocol import negotiation as neg
from isharescreen.proxy.protocol.srtp import (
    SRTCPDecryptor, SRTCPEncryptor, SRTPDecryptor, SRTPEncryptor,
)


def test_packet_cipher_vectors():
    blob = bytes(range(46))
    plain = bytes.fromhex("80c90003112233440001020304050607")
    sender = SRTCPEncryptor.from_blob(blob)
    receiver = SRTCPDecryptor.from_blob(blob)
    for expected in (
        "80c90003112233446ba942a8134f3ae8800000007695a271a68b6ea53d68",
        "80c90003112233447b096883f4ca17f080000001c43de7511850349d81b8",
    ):
        packet = sender.protect(plain)
        assert packet.hex() == expected
        assert receiver.unprotect(packet) == plain

    packet = SRTPEncryptor.from_blob(blob, 123).encrypt(b"example")
    assert packet.hex() == "80650000000000000000007ba61c908170ee98f09da3369312d9dec4f2"
    assert SRTPDecryptor.from_blob(blob).decrypt(packet) == (packet[:12], b"example")


@pytest.mark.parametrize("curtain, alternate, count", [
    (False, False, 2), (True, False, 3), (False, True, 3), (True, True, 3),
])
def test_plaintext_display_selection(monkeypatch, curtain, alternate, count):
    monkeypatch.setattr(neg, "_POST_VIEWERINFO_SETTLE_S", 0)
    sock = Mock()
    dims = neg.AdvertiseDims()
    neg._phase_handshake_plaintext(sock, dims, True, curtain, alt_session=alternate)
    messages = [call.args[0] for call in sock.sendall.call_args_list]
    assert len(messages) == count
    assert messages[0].endswith(neg.APPLE_0X12_FOLLOWUP)
    if count == 3:
        assert messages[1] == neg.build_virtual_display(
            width=dims.width, height=dims.height, hidpi_scale=dims.hidpi_scale,
            hdr=True, alt_user_login=alternate,
        )
    assert messages[-1] == neg.build_set_encodings(neg.HP_ENCODINGS_FULL)
