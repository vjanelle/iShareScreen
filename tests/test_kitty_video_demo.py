import base64
from io import BytesIO
from pathlib import Path
import random
import re
import runpy
import zlib

import av
import pytest


@pytest.fixture
def demo():
    script = Path(__file__).resolve().parents[1] / "tools" / "kitty_video_demo.py"
    return runpy.run_path(str(script))


def test_kitty_frame_survives_chunking(demo):
    rgb = random.Random(0).randbytes(64 * 64 * 3)
    output = BytesIO()
    demo["write_frame"](output, 42, 64, 64, rgb)

    commands = re.findall(rb"\x1b_G([^;]+);([^\x1b]*)\x1b\\", output.getvalue())
    assert len(commands) > 1
    assert commands[0][0] == b"a=T,f=24,t=d,o=z,s=64,v=64,i=42,C=1,q=2,m=1"
    assert all(control == b"m=1" for control, _ in commands[1:-1])
    assert commands[-1][0] == b"m=0"
    assert all(len(chunk) <= 4096 for _, chunk in commands)
    assert zlib.decompress(base64.b64decode(b"".join(chunk for _, chunk in commands))) == rgb


def test_decode_and_render_video(demo, tmp_path, monkeypatch):
    clip = tmp_path / "clip.mp4"
    with av.open(str(clip), "w") as container:
        stream = container.add_stream("mpeg4", rate=4)
        stream.width, stream.height = 64, 48
        stream.pix_fmt = "yuv420p"
        for color in (25, 75, 125, 200):
            frame = av.VideoFrame(64, 48, "rgb24")
            plane = frame.planes[0]
            plane.update(bytes([color]) * plane.buffer_size)
            container.mux(stream.encode(frame))
        container.mux(stream.encode())

    # Advance media time without making the test wait for playback.
    class Clock:
        now = 0.0

        @classmethod
        def monotonic(cls):
            return cls.now

        @classmethod
        def sleep(cls, duration):
            cls.now += duration

    monkeypatch.setitem(demo["play"].__globals__, "time", Clock)
    output = BytesIO()
    with av.open(str(clip)) as container:
        demo["play"](container, output, 42, 2, lambda: (32, 32))

    frames = re.findall(rb"\x1b_Ga=T,[^;]+;([^\x1b]*)\x1b\\", output.getvalue())
    assert len(frames) == 2
    first, second = [zlib.decompress(base64.b64decode(frame)) for frame in frames]
    assert len(first) == len(second) == 32 * 24 * 3
    assert first[0] < second[0]
    assert Clock.now == pytest.approx(0.75)
