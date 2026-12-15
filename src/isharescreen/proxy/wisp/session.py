"""One verified Wisp window per connection. Only the worker owns sockets."""
import ipaddress
import logging
import queue
import select
import socket
import threading
import time
from contextlib import ExitStack, closing

from .menus import MenuBar, menu_press, menu_request
from .protocol import (DISPLAY_UNAVAILABLE, PINNED_MESSAGES, Parser, Reader, hello,
                       message, pack, string, validate_app, windows)

log = logging.getLogger(__name__)
TCP_PORT, UDP_PORT = 7878, 7879
RETRIES = (1, 2, 4, 8, 16)
MESSAGES = "com.apple.MobileSMS"


def messages_screen(width, height, scale):
    # Match Wisp's VirtualDisplay.normalized limits and menu bar allowance.
    # The Mac positions popovers relative to this display, then crops the
    # stream to the app. Spare space at the right/bottom clips the picker.
    return min(4096, max(640, width)), min(4096, max(400, height + 25)), scale


class Stop(Exception):
    """A decision from the host or user. Do not automatically retry."""


class Busy(Stop):
    """A probe found an occupied host. Never send hello while busy."""


class WindowLost(ConnectionError):
    """The Mac can replace a captured window during a display transition."""


class Selection:
    def __init__(self, app, launch):
        validate_app(app)
        self.app = app
        self.launch = launch
        self.choices = ()
        self.requested = 0
        self.stream = 0

    def listed(self, data):
        if self.requested or self.choices:
            return
        self.choices = tuple(w for w in windows(data) if w.id and w.app == self.app)
        if len(self.choices) == 1:
            return self.choose(self.choices[0].id)
        if not self.choices and self.launch:
            self.launch = False
            return message(24, string(self.app))

    def choose(self, wid):
        if not any(w.id == wid for w in self.choices):
            raise Stop("Window selection cancelled")
        self.requested = wid
        self.choices = ()
        return message(21, pack("I", wid))

    def opened(self, data):
        r = Reader(data)
        stream, wid = r.read("HI")
        if not stream or not wid or wid != self.requested or r.text() != self.app:
            raise Stop("Host returned a different window or app")
        self.name = r.text()  # app name, never use a conversation title
        if self.stream and self.stream != stream:
            raise Stop("Unexpected second stream")
        self.stream = stream
        return stream

    def closed(self, data):
        stream, reason, wid = Reader(data).read("HBI")
        if (stream and stream == self.stream) or (not stream and wid == self.requested):
            if reason == DISPLAY_UNAVAILABLE:
                raise Stop("Messages needs a virtual display. Check Wisp Sharing and Accessibility.")
            if reason == 3:
                raise Stop("No free Wisp streams")
            if self.stream:
                raise WindowLost(f"Wisp stream ended (reason {reason})")
            raise Stop("Window unavailable")


def connect(host):
    # Resolve once per connection. Never send Wisp input to a public DNS fallback.
    for family, kind, proto, _, address in socket.getaddrinfo(host, TCP_PORT, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(address[0])
        if not (ip.is_loopback or ip in ipaddress.ip_network("100.64.0.0/10")
                or ip in ipaddress.ip_network("fd7a:115c:a1e0::/48")):
            continue
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(4)
            sock.connect(address)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            return sock
        except OSError:
            sock.close()
            raise
    raise Stop("Use a Tailscale address or MagicDNS name")


def receive(sock, parser):
    data = sock.recv(65536)
    if not data:
        raise ConnectionError("Mac disconnected")
    return parser.feed(data)


def handshake(sock, probe=False, *, features=0):
    parser = Parser()
    sock.sendall(message(23, pack("H", 2)) if probe else hello(features=features))
    end = time.monotonic() + 5
    while time.monotonic() < end:
        batch = receive(sock, parser)
        if not batch:
            continue
        kind, payload = batch[0]
        r = Reader(payload)
        if kind == 114:
            raise Stop("Refused: " + r.text())
        if kind != (113 if probe else 110) or r.read("H")[0] != 2:
            raise Stop("Wisp protocol v2 required")
        if probe:
            flags, _, _ = r.read("BBB")
            r.text()
            if flags & 2:
                raise Busy("Another viewer is connected")
            return
        supported, token = r.read("II")
        r.text()
        if not token:
            raise Stop("Invalid Wisp session")
        return token, parser, batch[1:], supported & features
    raise TimeoutError("Wisp handshake timed out")


def available_peer(host):
    # A hello replaces any existing viewer. Probe first and pin the address.
    with connect(host) as probe:
        handshake(probe, True)
        return probe.getpeername()[0]


def list_apps(host):
    """Return unique stable app keys without opening a stream or sharing titles."""
    with connect(available_peer(host)) as tcp:
        _, parser, batch, _ = handshake(tcp)
        tcp.sendall(message(11))
        deadline = time.monotonic() + 5
        while True:
            apps = None
            for kind, data in batch:
                if kind == 114:
                    raise Stop("Refused: " + Reader(data).text())
                if kind == 104 and Reader(data).text():
                    raise Stop("Unlock the Mac to list apps.")
                if kind == 102:
                    apps = {}
                    for window in windows(data):
                        try:
                            validate_app(window.app)
                        except ValueError:
                            continue
                        apps[window.app] = window.name or window.app
            if apps is not None:
                return sorted(apps.items(), key=lambda pair: (pair[1].casefold(), pair[0]))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out listing Wisp apps")
            tcp.settimeout(remaining)
            batch = receive(tcp, parser)


class Session:
    """UI reads the latest immutable view and submits commands tagged with its epoch."""

    def __init__(self, host, app, screen, *, notifications=False):
        validate_app(app)
        self.notifications = notifications
        self.notification_error = None
        self.alert = None
        self.host, self.app, self.screen = host, app, screen
        self.monitor_screen = screen
        self.pinned_messages = False
        self.stop = threading.Event()
        self.retry = threading.Event()
        self.commands = queue.Queue(512)
        self.epoch = 0
        self.name = app
        self.icon = None
        self.geometry = self.chrome = None
        self.clear("Connecting")
        self.thread = threading.Thread(target=self.run, daemon=True, name="wisp")

    def clear(self, status, choices=()):
        self.epoch += 1
        self.pending_screen = self.screen_deadline = None
        self.menus = MenuBar()
        self.key_target = None
        self.key_check_at = None
        self.view = (self.epoch, status, None, choices)

    def submit(self, epoch, kind, data):
        try:
            self.commands.put_nowait((epoch, kind, data))
        except queue.Full:
            # Losing a release can leave a key held. Tear down this session.
            self.overflow = True

    def run(self):
        self.attempt = 0
        launch = True
        while not self.stop.is_set():
            self.clear("Connecting")
            self.overflow = False
            self.selection = Selection(self.app, launch)
            try:
                try:
                    peer = available_peer(self.host)
                except Busy as exc:
                    if launch:
                        raise
                    # The previous TCP connection may still be clearing.
                    # Repeat only the probe until the host reports it is free.
                    raise ConnectionError(str(exc)) from exc
                if self.stop.is_set():
                    return
                with connect(peer) as tcp:
                    try:
                        self.serve(tcp)
                    finally:
                        if self.selection.stream:
                            try:
                                tcp.sendall(message(22, pack("H", self.selection.stream)))
                            except OSError:
                                pass
                return
            except (Stop, ValueError) as exc:
                reason = str(exc)
            except OSError as exc:
                reason = str(exc)
                if self.attempt < len(RETRIES):
                    delay = RETRIES[self.attempt]
                    self.attempt += 1
                    log.info("Wisp interrupted (%s), retrying in %ss", reason, delay)
                    self.clear(f"Disconnected · retrying in {delay}s")
                    self.stop.wait(delay)
                    launch = False
                    continue
            except Exception:
                log.exception("Wisp session failed")
                reason = "Viewer error"
            log.info("Wisp waiting for manual retry: %s", reason)
            self.clear(reason + " · F5 to retry")
            while not self.stop.is_set() and not self.retry.wait(.1):
                pass
            self.retry.clear()
            self.attempt = 0
            launch = True

    def serve(self, tcp):
        features = PINNED_MESSAGES if self.app == MESSAGES else 0
        token, parser, batch, negotiated = handshake(tcp, features=features)
        self.pinned_messages = bool(negotiated & PINNED_MESSAGES)
        address = tcp.getpeername()
        with ExitStack() as stack:
            udp = stack.enter_context(closing(socket.socket(tcp.family, socket.SOCK_DGRAM)))
            alerts = None
            self.notification_error = None
            if self.notifications:
                from .notifications import Listener
                local = tcp.getsockname()[0]
                try:
                    alerts = stack.enter_context(Listener(local, address[0]))
                    log.info("Messages alerts listening on %s UDP %d", local, alerts.sock.getsockname()[1])
                except (ValueError, OSError) as exc:
                    self.notification_error = str(exc)
                    log.warning("Messages alerts unavailable: %s", exc)
            udp.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
            udp.connect((address[0], UDP_PORT))
            screen = self.monitor_screen if self.pinned_messages else self.screen
            tcp.sendall(message(13, pack("HHB", *screen)))
            self.clear("Finding window")
            self.locked = False
            self.receiver = self.decoder = None
            self.geometry = self.chrome = None
            self.resize_id = 0
            self.inputs_sent = 0
            self.releases = {}
            self.deadline = time.monotonic() + 10
            self.next_list = self.next_key = next_hello = 0
            echo = None
            pong = time.monotonic()
            s = self.selection
            while not self.stop.is_set():
                now = time.monotonic()
                if self.overflow:
                    raise ConnectionError("Input queue full")
                if alerts and alerts.poll(now) and not self.locked and self.view[2] is not None:
                    self.alert = (self.epoch, now)
                if now >= next_hello:
                    udp.send(pack("BI", 1, token))
                    tcp.sendall(message(9, pack("I", int(now) & 0xffffffff)))
                    next_hello = now + 1
                if now - pong > 10 or (echo is not None and now - echo > 8):
                    raise TimeoutError("Lost Wisp heartbeat")
                ready, _, _ = select.select([tcp, udp], [], [], .008)
                if tcp in ready:
                    batch.extend(receive(tcp, parser))
                for kind, data in batch:
                    if kind == 101:
                        pong = now
                    else:
                        self.control(tcp, kind, data, now)
                batch.clear()
                if udp in ready:
                    packet = udp.recv(65535)
                    if packet == pack("BI", 5, token):
                        echo = now
                    elif self.receiver and not self.locked:
                        frames = self.receiver.feed(packet, now)
                        if self.receiver.lost:
                            self.decoder.reset()
                            self.receiver.lost = False
                        for frame in frames:
                            tile = self.decoder.decode(frame)
                            if tile:
                                if self.key_check_at is not None:
                                    # FrameTag has stream, timestamp, then the cumulative
                                    # input count. This confirms handling, not text insertion.
                                    applied = int.from_bytes(frame[10:14], "big")
                                    if applied >= self.key_target:
                                        log.debug("Host input counter reached the first keyboard event")
                                        self.key_check_at = None
                                self.attempt = 0
                                self.view = (self.epoch, "", tile, ())
                if self.locked:
                    continue
                if self.decoder and self.decoder.waiting and self.view[2] is not None:
                    self.release_inputs(tcp)
                    self.clear("Recovering video")
                    self.deadline = now + 10
                self.send_commands(tcp, now)
                if self.key_check_at is not None and now >= self.key_check_at:
                    log.debug("Waiting for host input counter, requesting a fresh frame")
                    tcp.sendall(message(7, pack("H", s.stream)))
                    self.key_check_at = float("inf")
                if not s.stream and not s.choices:
                    if now >= self.deadline:
                        if self.attempt:
                            raise TimeoutError("Window unavailable")
                        raise Stop("Window unavailable")
                    if not s.requested and now >= self.next_list:
                        tcp.sendall(message(11))
                        self.next_list = now + .5
                if self.receiver:
                    for request in self.receiver.poll(now):
                        tcp.sendall(request)
                    if self.receiver.lost:
                        self.decoder.reset()
                        self.receiver.lost = False
                    if self.decoder.waiting and now >= self.next_key:
                        tcp.sendall(message(7, pack("H", s.stream)))
                        self.next_key = now + 1
                    if self.view[2] is None and now > self.deadline:
                        raise TimeoutError("No decodable video")

            if not self.locked:
                self.release_inputs(tcp)

    def release_inputs(self, tcp):
        for data in reversed(self.releases.values()):
            tcp.sendall(data)
            self.inputs_sent += 1
        self.releases.clear()

    def control(self, tcp, kind, data, now):
        from .video import Decoder, Receiver
        r = Reader(data)
        if kind == 103:
            if r.text() == self.app:
                self.icon = data[r.pos:]
            return
        s = self.selection
        if kind == 114:
            raise Stop("Refused: " + r.text())
        if kind == 104:
            status = r.text()
            if bool(status) != self.locked:
                self.locked = bool(status)
                self.releases.clear()
                self.clear(status or "Resuming", () if status else s.choices)
                self.deadline = now + 10
                if s.stream:
                    self.receiver, self.decoder = Receiver(s.stream), Decoder(s.stream)
        elif kind == 102 and not self.locked:
            reply = s.listed(data)
            if reply:
                tcp.sendall(reply)
                self.deadline = now + 10
            elif s.choices and not self.view[3]:
                self.clear("Choose a window", s.choices)
        elif kind == 111:
            stream = s.opened(data)
            self.name = s.name or self.app
            if not self.receiver:
                self.receiver, self.decoder = Receiver(stream), Decoder(stream)
                self.deadline = now + 10
        elif kind == 108 and s.stream and not self.locked and self.view[2] is not None:
            try:
                self.menus = self.menus.update(self.app, data)
            except ValueError:
                log.warning("Ignoring malformed Wisp menu")
        elif kind == 112:
            s.closed(data)
        elif kind in (100, 105, 106) and s.stream and r.read("H")[0] == s.stream:
            if kind == 106:
                raise WindowLost("Mac window disappeared")
            if kind == 105:
                self.chrome = r.read("13H")
            else:
                geometry = r.read("4H")
                if len(data) >= 15 and data[-5] == 255:
                    if int.from_bytes(data[-4:], "big") != self.resize_id:
                        return
                self.geometry = geometry
                if self.screen_deadline is not None:
                    # The host publishes windowInfo after moving the app.
                    self.screen_deadline = now

    def resize_messages(self, tcp, now):
        if self.screen_deadline is not None and now < self.screen_deadline:
            return
        if self.pending_screen != self.screen:
            self.screen = self.pending_screen
            tcp.sendall(message(13, pack("HHB", *self.screen)))
            # Only one display transition at a time. Hosts using a physical
            # display don't send a new windowInfo for viewerScreen.
            self.screen_deadline = now + 3
            return
        self.pending_screen = self.screen_deadline = None
        # Wisp clamps to the actual usable area below the macOS menu bar.
        self.resize_window(tcp, pack("HH", *self.screen[:2]))

    def resize_window(self, tcp, size):
        self.resize_id = (self.resize_id + 1) & 0xffffffff
        tcp.sendall(message(14, pack("H", self.selection.stream) + size + pack("I", self.resize_id)))

    def send_commands(self, tcp, now):
        s = self.selection
        while not self.stop.is_set() and not self.commands.empty():
            epoch, kind, data = self.commands.get_nowait()
            if epoch != self.epoch:
                continue
            if kind == "choose":
                tcp.sendall(s.choose(data))
                self.clear("Opening window")
                self.deadline = now + 10
            elif self.view[2] is not None and s.stream:
                if kind == 18:
                    tcp.sendall(menu_request(self.app, data))
                    continue
                if kind == 19:
                    if self.menus.allows(data):
                        tcp.sendall(menu_press(self.app, s.stream, data))
                    continue
                if kind == 14:
                    if self.app == MESSAGES and not self.pinned_messages:
                        self.pending_screen = messages_screen(*Reader(data).read("HH"), self.screen[2])
                    else:
                        self.resize_window(tcp, data)
                    continue
                prefix = pack("H", s.stream)
                tcp.sendall(message(kind, prefix + data))
                if 1 <= kind <= 6:
                    self.inputs_sent += 1
                if kind == 6 and data[2] and self.key_target is None and log.isEnabledFor(logging.DEBUG):
                    self.key_target = self.inputs_sent
                    self.key_check_at = now + 1
                    log.debug("Keyboard input sent to Wisp stream %d", s.stream)
                # Record releases for events that actually crossed the wire.
                if kind == 6:
                    key = ("key", data[:2])
                    if data[2]:
                        self.releases[key] = message(6, prefix + data[:2] + bytes(5))
                    else:
                        self.releases.pop(key, None)
                elif kind == 3:
                    self.releases[data[0]] = message(4, prefix + data)
                elif kind == 2 and data[0] in self.releases:
                    self.releases[data[0]] = message(4, prefix + data[:1] + b"\x01" + data[1:])
                elif kind == 4:
                    self.releases.pop(data[0], None)
        if self.pending_screen is not None:
            self.resize_messages(tcp, now)
