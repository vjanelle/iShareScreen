"""Native, single-surface Wisp viewer. The UI never owns a network socket."""
import logging
import sys
import time
from contextlib import nullcontext

import glfw

from ...proxy.wisp.input import Controls, point, rectangle
from ...proxy.wisp.protocol import pack
from ...proxy.wisp.session import MESSAGES, Session, messages_screen
from .app import _configure_surface, _create_viewer_window, _viewer_adapter
from .gpu import Renderer
from .window_state import WindowState
from .wisp_chrome import Decoration, toolbar_color, window_icon


def logical_size(width, height, scale):
    return tuple(max(1, min(65535, round(n / scale))) for n in (width, height))


def viewer_screen():
    # Reserve room for resizing on any attached monitor. Wisp replaces its
    # virtual display if we change viewerScreen during the session.
    areas = []
    for monitor in glfw.get_monitors() or [glfw.get_primary_monitor()]:
        _, _, width, height = glfw.get_monitor_workarea(monitor)
        scale = glfw.get_monitor_content_scale(monitor)[0] or 1
        areas.append((*logical_size(width, height, scale), max(1, round(scale))))
    return tuple(map(max, zip(*areas)))


def run(host, app, *, notifications=False):
    if sys.platform == "win32":
        from .windows_taskbar import register
        try:
            register(host, app, notifications)
        except (OSError, ValueError) as exc:
            logging.getLogger(__name__).warning("Could not add taskbar Settings: %s", exc)
    window = _create_viewer_window(title="Wisp", size=(960, 700))
    try:
        session = Session(host, app, viewer_screen(), notifications=notifications)
        device = _viewer_adapter().request_device_sync()
        context = window.get_context("wgpu")
        fmt = _configure_surface(context, device, hdr=False)
        menu = nullcontext()
        if sys.platform == "win32":
            from .windows_menu import NativeMenu
            menu = NativeMenu(glfw.get_win32_window(window._window), session)
        with menu as bar:
            if app == MESSAGES:
                # Attach the Windows menu first so opening it doesn't trigger
                # an immediate second virtual display on the Mac.
                if bar:
                    bar.sync(session.epoch, False)
                scale = glfw.get_window_content_scale(window._window)[0] or 1
                initial = logical_size(*glfw.get_framebuffer_size(window._window), scale)
                session.screen = messages_screen(*initial, max(1, round(scale)))
            session.thread.start()
            try:
                show(window, session, device, context, fmt, bar)
            finally:
                session.stop.set()
                session.thread.join(timeout=1)
    finally:
        window.close()
    return 0


def show(window, session, device, context, fmt, bar=None):
    win = window._window
    placement = None
    epoch = tile = renderer = layout = size = None
    dialog = qt = None
    resize_at = None
    status = ""
    last_title = None
    icon = color = None
    sample_at = 0
    chrome = Decoration(None, None)
    pressed = overlay = None
    refresh_at = None

    def send(kind, data):
        if tile is not None:
            session.submit(epoch, kind, data)

    controls = Controls(send)

    def position():
        if tile is None:
            return
        return point(*glfw.get_cursor_pos(win), *glfw.get_window_size(win), tile.width, tile.height)

    def key(_, code, scan, action, mods):
        nonlocal refresh_at
        if tile is not None:
            controls.key(code, action, mods)
            if action == glfw.RELEASE and mods & (glfw.MOD_CONTROL | glfw.MOD_SUPER):
                refresh_at = time.monotonic() + .25
        elif code == glfw.KEY_F5 and action == glfw.PRESS and status.endswith("F5 to retry"):
            session.retry.set()

    def focus(_, focused):
        nonlocal pressed, refresh_at
        if not focused:
            pressed = None
            controls.release()
        elif tile is not None:
            refresh_at = time.monotonic() + .2

    def mouse(_, button, action, mods):
        nonlocal pressed, refresh_at
        pos = position()
        hit = chrome.button(pos)
        if action == glfw.PRESS and hit:
            if button == glfw.MOUSE_BUTTON_LEFT:
                pressed = hit
            return
        if button == glfw.MOUSE_BUTTON_LEFT and action == glfw.RELEASE and pressed:
            target, pressed = pressed, None
            if target == hit and session.view[0] == epoch:
                if hit == "close":
                    glfw.set_window_should_close(win, True)
                elif hit == "minimize":
                    glfw.iconify_window(win)
                elif glfw.get_window_attrib(win, glfw.MAXIMIZED):
                    glfw.restore_window(win)
                else:
                    glfw.maximize_window(win)
            return
        controls.button(button, action == glfw.PRESS, pos, time.monotonic())
        if action == glfw.RELEASE and tile is not None:
            refresh_at = time.monotonic() + .25

    def move(*_):
        pos = position()
        if not pressed and (controls.buttons or not chrome.button(pos)):
            controls.move(pos)

    glfw.set_key_callback(win, key)
    # Physical keys already carry input. Some pyGLFW versions wrap None
    # as a callable integer, which crashes on the first WM_CHAR.
    glfw.set_char_callback(win, lambda _window, _codepoint: None)
    glfw.set_cursor_pos_callback(win, move)
    glfw.set_mouse_button_callback(win, mouse)
    glfw.set_scroll_callback(win, lambda _, x, y: controls.scroll(x, y, position()))
    glfw.set_window_focus_callback(win, focus)

    def draw():
        target = context.get_current_texture()
        view = target.create_view()
        if renderer and session.view[0] == epoch and tile is not None:
            viewport = rectangle(target.width, target.height, tile.width, tile.height)
            renderer.draw(view, target.width, target.height, viewport=viewport)
        else:
            # Actively overwrite the swapchain on lock or loss of the session.
            encoder = device.create_command_encoder()
            encoder.begin_render_pass(color_attachments=[{
                "view": view, "load_op": "clear", "store_op": "store",
                "clear_value": (0, 0, 0, 1),
            }]).end()
            device.queue.submit([encoder.finish()])

    window.request_draw(draw)
    while not window.get_closed() and not glfw.window_should_close(win):
        glfw.wait_events_timeout(.008)
        if window.get_closed() or glfw.window_should_close(win):
            break
        current, notice, frame, choices = session.view
        changed = epoch != current
        if changed:
            controls = Controls(send)
            epoch = current
            tile = renderer = layout = size = None
            chrome = Decoration(None, None)
            pressed = overlay = refresh_at = None
            sample_at = 0
            if dialog:
                dialog.close()
                dialog = None
            if choices:
                from PySide6.QtWidgets import QApplication, QInputDialog
                qt = QApplication.instance() or QApplication([])
                dialog = QInputDialog()
                dialog.setWindowTitle("Wisp")
                dialog.setLabelText("Choose a window")
                labels = [f"{i+1}. {w.title or w.name} ({w.width} × {w.height})"
                          for i, w in enumerate(choices)]
                dialog.setComboBoxItems(labels)
                dialog.open()
        if dialog:
            qt.processEvents()
            if not dialog.isVisible():
                selected = choices[labels.index(dialog.textValue())].id if dialog.result() else 0
                session.submit(epoch, "choose", selected)
                dialog = None
        status = notice
        title = "Wisp · " + notice if notice else session.name
        if not notice and session.notification_error:
            title += " · Alerts unavailable"
        if title != last_title:
            glfw.set_window_title(win, title)
            last_title = title
        if frame is not None and session.icon and icon != session.icon:
            icon = session.icon
            image = window_icon(icon)
            if image:
                glfw.set_window_icon(win, 1, image)
        if bar:
            if frame is not None and tile is None:
                session.submit(epoch, 18, 0xffff)
            elif refresh_at and time.monotonic() >= refresh_at:
                send(18, 0xffff)
                refresh_at = None
        fresh = frame is not None and frame is not tile
        if fresh:
            shape = (frame.width, frame.height, frame.chroma_width, frame.chroma_height, frame.bit_depth)
            if shape != layout:
                renderer = Renderer(device, fmt, frame.width, frame.height)
                layout = shape
            renderer.upload_tile(0, frame, frame.height)
            tile = frame
        if tile is not None:
            updated = Decoration(session.geometry, session.chrome)
            if updated != chrome or (fresh and time.monotonic() >= sample_at):
                chrome = updated
                sample = toolbar_color(tile, chrome)
                if sample and (not color or max(abs(a-b) for a, b in zip(sample, color)) > 5):
                    color = sample
                sample_at = time.monotonic() + .75
            hover = chrome.button(position()) is not None
            if overlay != (renderer, chrome, hover, color):
                chrome.draw(renderer, tile.width, tile.height, hover, color)
                overlay = renderer, chrome, hover, color
                fresh = True
        if bar:
            bar.sync(epoch, frame is not None, color)
            previous = placement
            placement = WindowState.capture(win, previous)
            if placement and not placement.maximized and (
                not previous or previous.area != placement.area
            ):
                bar.fit_to_monitor(placement.area)
        fb = glfw.get_framebuffer_size(win)
        if min(fb) <= 0:
            size = None
            continue
        scale = glfw.get_window_content_scale(win)[0] or 1
        resized = size != (fb, scale)
        if resized:
            size = fb, scale
            resize_at = time.monotonic() + (.6 if session.app == MESSAGES else .2)
        if tile and resize_at and time.monotonic() >= resize_at:
            send(14, pack("HH", *logical_size(*fb, scale)))
            resize_at = None
        if changed or fresh or resized:
            window.force_draw()
