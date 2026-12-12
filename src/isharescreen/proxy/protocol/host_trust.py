"""Per-desktop-session trust for the Mac's persistent Screen Sharing key."""
from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .auth import AuthError


def fingerprint(key: RSAPublicKey) -> str:
    der = key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    digest = hashlib.sha256(der).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


class HostTrust:
    """Bind both connections of an alternate desktop to the same identity."""

    def __init__(self, directory: Path, host: str, port: int,
                 prompt: Callable[[str, str], str], expected: str | None = None):
        self.endpoint = f"{host.strip().lower()}:{port}"
        self.path = directory / (hashlib.sha256(self.endpoint.encode()).hexdigest() + ".pub")
        self.prompt = prompt
        self.expected = expected
        self._pending = False

    def check(self, key: RSAPublicKey) -> None:
        actual = fingerprint(key)
        try:
            saved = self.path.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            saved = None
        except (OSError, UnicodeError) as exc:
            raise AuthError(f"Cannot read trusted Mac key at {self.path}") from exc
        if saved is not None and saved != actual:
            raise AuthError(
                f"Mac key changed for {self.endpoint}. Connection blocked. "
                f"Saved {saved}, received {actual}. Verify before removing {self.path}"
            )
        if self.expected is not None and self.expected != actual:
            raise AuthError(f"Unexpected Mac key for {self.endpoint}. Connection blocked.")
        if saved is None and self.expected is None:
            choice = self.prompt(self.endpoint, actual)
            if choice not in ("once", "remember"):
                raise AuthError(f"Mac key was not approved for {self.endpoint}")
            self._pending = choice == "remember"
        self.expected = actual

    def commit(self) -> None:
        """Only persist an approved key after authentication succeeds."""
        if not self._pending:
            return
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Never overwrite a pin created by another worker.
            with self.path.open("x", encoding="ascii") as file:
                file.write(self.expected + "\n")
        except OSError as exc:
            raise AuthError(f"Unable to save trusted Mac key at {self.path}") from exc
        self._pending = False
