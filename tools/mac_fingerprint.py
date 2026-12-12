"""Print this Mac's Screen Sharing fingerprint without sending credentials."""
import socket

from isharescreen.proxy.protocol.auth import _rsa1_init
from isharescreen.proxy.protocol.host_trust import fingerprint
from isharescreen.proxy.protocol.rfb import do_protocol_handshake


def main() -> None:
    with socket.create_connection(("127.0.0.1", 5900), timeout=10) as sock:
        do_protocol_handshake(sock)
        print(fingerprint(_rsa1_init(sock)))


if __name__ == "__main__":
    main()
