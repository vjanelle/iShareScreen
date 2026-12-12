from types import SimpleNamespace

import pytest

from isharescreen import cli
from isharescreen.gui import credential_store
from isharescreen.tui import storage


@pytest.fixture
def saved_credentials(monkeypatch):
    monkeypatch.setattr(storage, "load_last", lambda: SimpleNamespace(host="mac", user="alice"))
    calls = []

    def read(host, user):
        calls.append((host, user))
        return "saved-secret"

    monkeypatch.setattr(credential_store, "read_password", read)
    return calls


def test_saved_identity_and_password_build_foreground_config(saved_credentials):
    args = cli._make_parser().parse_args(["--saved-credentials", "--frontend", "desktop"])
    config = cli._build_session_config(args)
    assert (config.host, config.username, config.password) == ("mac", "alice", "saved-secret")
    assert config.host_trust.endpoint == "mac:5900"
    assert config.auth_mode == "srp"
    assert saved_credentials == [("mac", "alice")]


def test_different_host_requires_explicit_user(saved_credentials):
    args = cli._make_parser().parse_args(["--saved-credentials", "--host", "other"])
    with pytest.raises(SystemExit, match="user"):
        cli._build_session_config(args)
    assert saved_credentials == []


def test_explicit_identity_selects_its_own_credential(saved_credentials):
    args = cli._make_parser().parse_args(["--saved-credentials", "--host", "other", "-u", "bob"])
    config = cli._build_session_config(args)
    assert (config.host, config.username) == ("other", "bob")
    assert saved_credentials == [("other", "bob")]


def test_missing_saved_password_has_actionable_error(saved_credentials, monkeypatch):
    monkeypatch.setattr(credential_store, "read_password", lambda *args: None)
    args = cli._make_parser().parse_args(["--saved-credentials"])
    with pytest.raises(SystemExit, match="No saved password"):
        cli._build_session_config(args)


def test_without_opt_in_does_not_read_credentials(saved_credentials):
    args = cli._make_parser().parse_args(["--host", "mac", "-u", "alice"])
    with pytest.raises(SystemExit, match="password-stdin"):
        cli._build_session_config(args)
    assert saved_credentials == []


def test_credential_error_does_not_expose_backend_details(saved_credentials, monkeypatch):
    def fail(*args):
        raise OSError("sensitive backend details")

    monkeypatch.setattr(credential_store, "read_password", fail)
    args = cli._make_parser().parse_args(["--saved-credentials"])
    with pytest.raises(SystemExit, match="credential store") as error:
        cli._build_session_config(args)
    assert "sensitive" not in str(error.value)


def test_saved_credentials_routes_to_cli_without_host(monkeypatch):
    from isharescreen.tui import entry
    from isharescreen import runtime

    monkeypatch.setattr(runtime, "configure_environment", lambda: None)
    monkeypatch.setattr(entry.sys, "argv", ["iss", "--saved-credentials", "--verbose"])
    monkeypatch.setattr(cli, "main", lambda: 17)
    assert entry.main() == 17


def test_password_sources_are_mutually_exclusive():
    with pytest.raises(SystemExit):
        cli._make_parser().parse_args(["--saved-credentials", "--password-stdin"])
