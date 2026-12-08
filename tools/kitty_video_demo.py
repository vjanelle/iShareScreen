"""Play a video-only stream in Kitty using PyAV and the graphics protocol.

Run inside Kitty:
    uv run --no-sync python tools/kitty_video_demo.py ./clip.mp4
    uv run --no-sync python tools/kitty_video_demo.py https://host/live.m3u8
    cat clip.ts | uv run --no-sync python tools/kitty_video_demo.py -

Press Ctrl-C to stop.
"""

import argparse
import base64
import math
import os
import secrets
import struct
import sys
import time
import zlib

import av


CHUNK_SIZE = 4096
APC = b"\x1b_G"
ST = b"\x1b\\"


def write_frame(output, image_id, width, height, rgb):
    payload = base64.b64encode(zlib.compress(rgb, level=1))
    control = f"a=T,f=24,t=d,o=z,s={width},v={height},i={image_id},C=1,q=2,"
    # Reusing the image ID replaces the previous frame and its placement.
    packet = [b"\x1b[H"]
    for offset in range(0, len(payload), CHUNK_SIZE):
        chunk = payload[offset:offset + CHUNK_SIZE]
        more = int(offset + CHUNK_SIZE < len(payload))
        packet.extend((APC, f"{control}m={more};".encode("ascii"), chunk, ST))
        control = ""
    output.write(b"".join(packet))
    output.flush()


def terminal_bounds(fd, max_width, max_height):
    if os.name == "posix":
        import fcntl
        import termios

        try:
            size = fcntl.ioctl(fd, termios.TIOCGWINSZ, bytes(8))
            _, _, width, height = struct.unpack("HHHH", size)
            if width and height:
                return min(width, max_width), min(height, max_height)
        except OSError:
            pass
    return max_width, max_height


def play(container, output, image_id, max_fps, bounds):
    if not container.streams.video:
        raise ValueError("the input has no video stream")
    stream = container.streams.video[0]
    frame_period = 1 / float(stream.average_rate or 30)
    min_interval = 1 / max_fps
    media_time = 0.0
    previous_time = None
    last_shown = -math.inf
    started = None

    for frame in container.decode(stream):
        timestamp = frame.time
        if started is None:
            started = time.monotonic()
        elif timestamp is None or previous_time is None:
            media_time += frame_period
        else:
            media_time += max(0.0, timestamp - previous_time)
        previous_time = timestamp

        delay = started + media_time - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        if media_time - last_shown + 1e-9 < min_interval:
            continue

        max_width, max_height = bounds()
        scale = min(1.0, max_width / frame.width, max_height / frame.height)
        width = max(1, round(frame.width * scale))
        height = max(1, round(frame.height * scale))
        rgb = frame.reformat(width=width, height=height, format="rgb24")
        write_frame(output, image_id, width, height, rgb.to_ndarray().tobytes())
        last_shown = media_time

    if started is None:
        raise ValueError("the video stream returned no frames")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", help="video file, stream URL, or - for stdin")
    parser.add_argument("--fps", type=float, default=12, help="maximum display FPS (default: 12)")
    parser.add_argument("--width", type=int, default=640, help="maximum pixel width (default: 640)")
    parser.add_argument("--height", type=int, default=360, help="maximum pixel height (default: 360)")
    args = parser.parse_args(argv)
    if not math.isfinite(args.fps) or args.fps <= 0 or min(args.width, args.height) < 1:
        parser.error("fps, width, and height must be positive and finite")
    if not sys.stdout.isatty():
        parser.error("run with stdout connected to a Kitty terminal")

    source = sys.stdin.buffer if args.source == "-" else args.source
    output = sys.stdout.buffer
    image_id = secrets.randbelow(2**32 - 1) + 1

    def bounds():
        return terminal_bounds(output.fileno(), args.width, args.height)

    try:
        with av.open(source) as container:
            try:
                output.write(b"\x1b[?1049h\x1b[?25l")
                output.flush()
                play(container, output, image_id, args.fps, bounds)
            finally:
                delete = f"a=d,d=I,i={image_id},q=2;".encode("ascii")
                output.write(ST + APC + delete + ST + b"\x1b[?25h\x1b[?1049l")
                output.flush()
    except KeyboardInterrupt:
        return 130
    except av.FFmpegError as exc:
        print(f"kitty video: {exc.strerror}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"kitty video: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
