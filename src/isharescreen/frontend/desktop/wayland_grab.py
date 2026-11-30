"""Wayland shortcut inhibition on GLFW's existing display connection.

The surface and seat must belong to the same wl_display. Opening a separate
connection (as a standalone Wayland client would) cannot inhibit GLFW's surface.
All calls run on the viewer/event thread, alongside GLFW's Wayland dispatch.
"""
from __future__ import annotations

import ctypes as C
import logging

log = logging.getLogger(__name__)


class _Interface(C.Structure):
    pass


class _Message(C.Structure):
    _fields_ = [("name", C.c_char_p), ("signature", C.c_char_p),
                ("types", C.POINTER(C.POINTER(_Interface)))]


_Interface._fields_ = [
    ("name", C.c_char_p), ("version", C.c_int),
    ("method_count", C.c_int), ("methods", C.POINTER(_Message)),
    ("event_count", C.c_int), ("events", C.POINTER(_Message)),
]
_Global = C.CFUNCTYPE(None, C.c_void_p, C.c_void_p, C.c_uint32,
                     C.c_char_p, C.c_uint32)
_Remove = C.CFUNCTYPE(None, C.c_void_p, C.c_void_p, C.c_uint32)
_Notify = C.CFUNCTYPE(None, C.c_void_p, C.c_void_p)


class _Connection:
    def __init__(self, display):
        self.display = display
        self.lib = lib = C.CDLL("libwayland-client.so.0")
        lib.wl_proxy_marshal_flags.restype = C.c_void_p
        # Fixed arguments only: the remaining request arguments are varargs.
        lib.wl_proxy_marshal_flags.argtypes = [
            C.c_void_p, C.c_uint32, C.POINTER(_Interface), C.c_uint32, C.c_uint32,
        ]
        lib.wl_proxy_add_listener.argtypes = [C.c_void_p, C.c_void_p, C.c_void_p]
        lib.wl_proxy_add_listener.restype = C.c_int
        lib.wl_proxy_destroy.argtypes = [C.c_void_p]
        lib.wl_display_roundtrip.argtypes = [C.c_void_p]
        lib.wl_display_roundtrip.restype = C.c_int
        lib.wl_display_flush.argtypes = [C.c_void_p]
        lib.wl_display_flush.restype = C.c_int

        self.seat_interface = _Interface.in_dll(lib, "wl_seat_interface")
        surface_interface = _Interface.in_dll(lib, "wl_surface_interface")
        registry_interface = _Interface.in_dll(lib, "wl_registry_interface")
        # Wire definitions from keyboard-shortcuts-inhibit-unstable-v1.xml.
        # Retain every ctypes allocation referenced by a wl_interface.
        self.destroy_methods = (_Message * 1)(_Message(b"destroy", b"", None))
        self.events = (_Message * 2)(
            _Message(b"active", b"", None), _Message(b"inactive", b"", None),
        )
        self.inhibitor_interface = _Interface(
            b"zwp_keyboard_shortcuts_inhibitor_v1", 1,
            1, self.destroy_methods, 2, self.events,
        )
        self.types = (C.POINTER(_Interface) * 3)(
            C.pointer(self.inhibitor_interface), C.pointer(surface_interface),
            C.pointer(self.seat_interface),
        )
        self.manager_methods = (_Message * 2)(
            _Message(b"destroy", b"", None),
            _Message(b"inhibit_shortcuts", b"noo", self.types),
        )
        self.manager_interface = _Interface(
            b"zwp_keyboard_shortcuts_inhibit_manager_v1", 1,
            2, self.manager_methods, 0, None,
        )
        globals_found = {}

        @_Global
        def on_global(_data, _registry, name, interface, version):
            globals_found.setdefault(interface, name)

        @_Remove
        def on_remove(_data, _registry, name):
            pass

        listeners = (C.c_void_p * 2)(
            C.cast(on_global, C.c_void_p), C.cast(on_remove, C.c_void_p),
        )
        registry = lib.wl_proxy_marshal_flags(
            display, 1, C.byref(registry_interface), 1, 0, C.c_void_p(),
        )
        if not registry:
            raise RuntimeError("cannot get Wayland registry")
        self.manager = self.seat = None
        try:
            lib.wl_proxy_add_listener(registry, listeners, None)
            if lib.wl_display_roundtrip(display) < 0:
                raise RuntimeError("Wayland registry roundtrip failed")
            if (self.manager_interface.name not in globals_found
                    or b"wl_seat" not in globals_found):
                raise RuntimeError("compositor does not support shortcut inhibition")
            self.manager = self._bind(registry, globals_found, self.manager_interface)
            self.seat = self._bind(registry, globals_found, self.seat_interface)
            if not self.manager or not self.seat:
                raise RuntimeError("cannot bind Wayland shortcut manager/seat")
        except Exception:
            self.close()
            raise
        finally:
            lib.wl_proxy_destroy(registry)

        @_Notify
        def active(_data, _proxy):
            log.info("keyboard shortcut inhibition active (Wayland)")

        @_Notify
        def inactive(_data, _proxy):
            log.info("keyboard shortcut inhibition suspended by compositor (Wayland)")

        self.callbacks = (active, inactive)
        self.listeners = (C.c_void_p * 2)(
            C.cast(active, C.c_void_p), C.cast(inactive, C.c_void_p),
        )

    def _bind(self, registry, globals_found, interface):
        return self.lib.wl_proxy_marshal_flags(
            registry, 0, C.byref(interface), 1, 0,
            C.c_uint32(globals_found[interface.name]), interface.name,
            C.c_uint32(1), C.c_void_p(),
        )

    def inhibit(self, surface):
        inhibitor = self.lib.wl_proxy_marshal_flags(
            self.manager, 1, C.byref(self.inhibitor_interface), 1, 0,
            C.c_void_p(), C.c_void_p(surface), C.c_void_p(self.seat),
        )
        if not inhibitor:
            raise RuntimeError("cannot create Wayland shortcut inhibitor")
        self.lib.wl_proxy_add_listener(inhibitor, self.listeners, None)
        self.lib.wl_display_flush(self.display)
        return inhibitor

    def release(self, inhibitor):
        # WL_MARSHAL_FLAG_DESTROY also disposes the client-side proxy.
        self.lib.wl_proxy_marshal_flags(inhibitor, 0, None, 1, 1)
        self.lib.wl_display_flush(self.display)

    def close(self):
        if self.manager:
            self.lib.wl_proxy_marshal_flags(self.manager, 0, None, 1, 1)
            self.manager = None
        if self.seat:
            # wl_seat v1 has no release request; dispose its client proxy.
            self.lib.wl_proxy_destroy(self.seat)
            self.seat = None
        self.lib.wl_display_flush(self.display)


class WaylandGrab:
    def __init__(self, glfw_window):
        import glfw

        display = glfw.get_wayland_display()
        self._surface = glfw.get_wayland_window(glfw_window)
        if not display or not self._surface:
            raise RuntimeError("GLFW Wayland native handles unavailable")
        self._connection = _Connection(display)
        self._inhibitor = None

    def enable(self) -> bool:
        if self._inhibitor is None:
            self._inhibitor = self._connection.inhibit(self._surface)
        return True

    def disable(self) -> None:
        if self._inhibitor is not None:
            self._connection.release(self._inhibitor)
            self._inhibitor = None
