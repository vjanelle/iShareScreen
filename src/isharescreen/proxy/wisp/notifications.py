"""Optional, content-free Mac Shortcuts signals on the connected tailnet."""
from collections import deque
from contextlib import AbstractContextManager
import ipaddress
import re
import socket

PORT = 7880
_EVENT = re.compile(rb"ISS1 ([0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12})\n?")


def accept(data):
    match = _EVENT.fullmatch(data)
    return match[1].lower() if match else None


class Listener(AbstractContextManager):
    def __init__(self, local, peer, port=PORT):
        address = ipaddress.ip_address(local)
        remote = ipaddress.ip_address(peer)
        network = ipaddress.ip_network("100.64.0.0/10" if address.version == 4
                                      else "fd7a:115c:a1e0::/48")
        if not ((address in network and remote in network) or
                (address.is_loopback and remote.is_loopback)):
            raise ValueError("Message alerts require Tailscale")
        self.peer = peer
        self.seen = deque(maxlen=128)
        self.next_alert = 0
        self.sock = socket.socket(socket.AF_INET if address.version == 4 else socket.AF_INET6,
                                  socket.SOCK_DGRAM)
        try:
            self.sock.bind((local, port))
            self.sock.setblocking(False)
        except OSError:
            self.sock.close()
            raise

    def __exit__(self, *exc):
        self.sock.close()

    def poll(self, now):
        for _ in range(16):
            try:
                data, address = self.sock.recvfrom(128)
            except BlockingIOError:
                break
            except OSError:
                # Windows reports oversized datagrams as WSAEMSGSIZE.
                continue
            if address[0] != self.peer:
                continue
            event = accept(data)
            if event and event not in self.seen:
                self.seen.append(event)
                if now >= self.next_alert:
                    self.next_alert = now + 2
                    return True
        return False
