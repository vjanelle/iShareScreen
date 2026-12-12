"""Shared recovery and statistics interface for desktop video decoders."""
from __future__ import annotations

import logging
import queue
import threading

from .quality_gate import FrameQualityGate, TileVisState


class DecoderStatus:
    """Read the decoder's live counters without keeping a second copy."""

    _gate: FrameQualityGate
    _hw_name: str | None
    _decode_latency_ms: float
    _queue_full_drops: int

    def _reject_corrupt_frame(self, tile_idx: int, frame) -> bool:
        """Preserve any pending clean frame, even if rendering is behind decode."""
        from .decode_common import frame_is_corrupt

        if not frame_is_corrupt(frame):
            return False
        self._gate.mark_decode_error(tile_idx)
        self._record_corrupt_frame(tile_idx)
        return True

    def _record_corrupt_frame(self, tile_idx: int) -> None:
        self._corrupt_frames += 1
        if self._corrupt_frames in (1, 10, 100) or self._corrupt_frames % 1000 == 0:
            logging.getLogger(type(self).__module__).warning(
                "Holding previous picture for tile %d (corrupt frames=%d)",
                tile_idx, self._corrupt_frames,
            )

    _corrupt_frames = 0

    def consume_fir_request(self) -> set[int]:
        return self._gate.consume_fir_request()

    def tile_state(self, tile_idx: int) -> TileVisState:
        return self._gate.tile_state(tile_idx)

    @property
    def bad_tiles(self) -> set[int]:
        return self._gate.bad_tiles

    @property
    def hw_accel(self) -> str | None:
        return self._hw_name

    @property
    def decode_latency_ms(self) -> float:
        return self._decode_latency_ms

    @property
    def good_counts(self) -> list[int]:
        """Frames published to the viewer slots."""
        return [tile.good_count for tile in self._tiles]

    @property
    def clean_counts(self) -> list[int]:
        """Frames without reported decode errors, used to detect gray tiles."""
        return [tile.clean_count for tile in self._tiles]

    @property
    def decode_queue_drops(self) -> int:
        return self._queue_full_drops


class QueuedDecoder(DecoderStatus):
    """Submit HEVC slices or assembled access units to one decode thread."""

    decode_queue_cap = 512

    def __init__(self, worker_name: str, dequeue_timeout: float) -> None:
        self._worker_name = worker_name
        self._dequeue_timeout = dequeue_timeout
        self._queue: queue.Queue | None = None
        self._worker: threading.Thread | None = None
        self._stop = threading.Event()
        self._sync_decode_mode = False
        self._queue_full_drops = 0
        self._log = logging.getLogger(type(self).__module__)

    @property
    def decode_queue_depth(self) -> int:
        q = self._queue
        return q.qsize() if q is not None else 0

    def _decode_one(self, data: bytes, tile_idx: int) -> None:
        raise NotImplementedError

    def _submit_decode(self, data: bytes, tile_idx: int) -> None:
        if self._sync_decode_mode:
            self._decode_one(data, tile_idx)
            return
        if self._worker is None or not self._worker.is_alive():
            self._start_worker()
        # A watchdog restart may detach the queue while we submit.
        q = self._queue
        if q is None:
            return
        try:
            q.put_nowait((data, tile_idx))
        except queue.Full:
            self._queue_full_drops += 1
            n = self._queue_full_drops
            if n in (1, 10, 100) or n % 1000 == 0:
                self._log.warning("%s queue FULL — dropped input for tile %d (n=%d)",
                                  self._worker_name, tile_idx, n)

    def _start_worker(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._stop.clear()
        self._queue = queue.Queue(maxsize=self.decode_queue_cap)
        self._worker = threading.Thread(
            target=self._worker_loop, name=self._worker_name, daemon=True,
        )
        self._worker.start()

    def _stop_worker(self) -> None:
        if self._worker is None:
            return
        self._stop.set()
        if self._queue is not None:
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
        if threading.current_thread() is not self._worker:
            self._worker.join(timeout=2.0)
        self._worker = None
        self._queue = None

    def _worker_loop(self) -> None:
        # Teardown can unlink this queue during a restart.
        q = self._queue
        if q is None:
            return
        while not self._stop.is_set():
            try:
                item = q.get(timeout=self._dequeue_timeout)
            except queue.Empty:
                continue
            if item is None:
                break
            data, tile_idx = item
            try:
                self._decode_one(data, tile_idx)
            except Exception as e:
                self._log.warning("%s worker swallowed error: %s", self._worker_name, e)
