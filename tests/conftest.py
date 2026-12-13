"""Keep one Qt application alive while native widget tests exchange signals."""
import os

import pytest


@pytest.fixture(scope="session")
def qt_application():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


@pytest.fixture(autouse=True)
def keep_native_test_application_alive(request):
    if request.module.__name__.split(".")[-1].startswith("test_native_"):
        request.getfixturevalue("qt_application")


@pytest.fixture
def wisp_frame():
    """Build v2 access units from synthetic pixels without capturing a Mac."""
    import re
    from fractions import Fraction
    import av

    def encode(codec="h264", width=64):
        hevc = codec == "hevc"
        encoder = "libx265" if hevc else "libx264"
        if encoder not in av.codecs_available:
            pytest.skip(f"PyAV lacks {encoder}")
        ctx = av.CodecContext.create(encoder, "w")
        ctx.width, ctx.height = width, 64
        ctx.time_base = Fraction(1, 30)
        ctx.pix_fmt = "yuv420p"
        ctx.options = {"preset": "ultrafast", "tune": "zerolatency"}
        if hevc:
            ctx.options["x265-params"] = "log-level=error:pools=none"
        image = av.VideoFrame(width, 64, "yuv420p")
        for plane in image.planes:
            plane.update(b"\x80" * plane.buffer_size)
        sample = b"".join(bytes(p) for p in ctx.encode(image) + ctx.encode(None))
        units = re.split(b"\x00\x00\x00?\x01", sample)[1:]
        n = 3 if hevc else 2
        return (b"\0\7" + bytes(25) + bytes([3 if hevc else 1, n])
                + b"".join(len(u).to_bytes(2 if i < n else 4, "big") + u
                           for i, u in enumerate(units)))
    return encode
