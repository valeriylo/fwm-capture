"""Bounded recording counters shared by camera backends and API snapshots."""
from __future__ import annotations

import math
import threading
import time
from collections import deque


class RecordDiagnostics:
    def __init__(self, *, backend: str, acquisition: str, requested_fps: float | None,
                 actual_fps: float | None, recording_format: str, queue_capacity: int,
                 native_pool_size: int, frame_bytes: int) -> None:
        self._lock = threading.Lock()
        self._fields = dict(backend=backend, acquisition=acquisition, requested_fps=requested_fps,
                            actual_fps=actual_fps, recording_format=recording_format,
                            queue_capacity=queue_capacity, native_pool_size=native_pool_size,
                            frame_bytes=frame_bytes, stream_statistics={}, warnings=[])
        self._start: float | None = None
        self._capture_end: float | None = None
        self._finish: float | None = None
        self._first_delivery: int | None = None
        self._last_delivery: int | None = None
        self._first_timestamp: int | None = None
        self._last_timestamp: int | None = None
        self._timestamp_count = 0
        self._last_number: int | None = None
        self._gaps: int | None = None
        self._delivered = self._written = self._dropped = self._depth = self._peak = 0
        self._last_write: float | None = None
        self._write_total = self._write_max = 0.0
        self._write_samples: deque[float] = deque(maxlen=512)

    def start_capture(self) -> None:
        with self._lock:
            if self._start is None:
                self._start = time.monotonic()

    def end_capture(self) -> None:
        with self._lock:
            if self._capture_end is None:
                self._capture_end = time.monotonic()

    def finished(self) -> None:
        with self._lock:
            if self._finish is None:
                self._finish = time.monotonic()
                if self._capture_end is None:
                    self._capture_end = self._finish

    def delivered(self, frame_number=None, timestamp_ns=None, captured_at_ns=None) -> None:
        received = time.monotonic_ns() if captured_at_ns is None else int(captured_at_ns)
        with self._lock:
            self._delivered += 1
            if self._first_delivery is None:
                self._first_delivery = received
            self._last_delivery = received
            if isinstance(frame_number, int) and not isinstance(frame_number, bool) and frame_number >= 0:
                if self._gaps is None:
                    self._gaps = 0
                if self._last_number is not None:
                    if frame_number > self._last_number:
                        self._gaps += max(0, frame_number - self._last_number - 1)
                    else:
                        warning = "Счётчик кадров камеры сбросился или повторился; проверьте временную шкалу."
                        if warning not in self._fields["warnings"]:
                            self._fields["warnings"].append(warning)
                self._last_number = frame_number
            if isinstance(timestamp_ns, int) and not isinstance(timestamp_ns, bool) and timestamp_ns >= 0:
                if self._last_timestamp is None or timestamp_ns > self._last_timestamp:
                    if self._first_timestamp is None:
                        self._first_timestamp = timestamp_ns
                    self._timestamp_count += 1
                    self._last_timestamp = timestamp_ns
                else:
                    # A reset/repeated hardware clock cannot establish a rate.
                    self._first_timestamp = self._last_timestamp = timestamp_ns
                    self._timestamp_count = 1

    def queued(self, depth: int) -> None:
        with self._lock:
            self._depth = max(0, int(depth))
            self._peak = max(self._peak, self._depth)

    def written(self, duration_s: float) -> None:
        duration = max(0.0, float(duration_s))
        with self._lock:
            self._written += 1
            self._last_write = time.monotonic()
            self._write_total += duration
            self._write_max = max(self._write_max, duration)
            self._write_samples.append(duration)

    def dropped(self, count: int = 1, reason: str = "io_queue_full") -> None:
        with self._lock:
            self._dropped += max(0, int(count))
            self._fields["io_drop_reason"] = reason

    def update(self, **fields) -> None:
        with self._lock:
            self._fields.update(fields)

    def snapshot(self) -> dict:
        now = time.monotonic()
        with self._lock:
            end = self._capture_end if self._capture_end is not None else self._finish or now
            capture_elapsed = max(0.0, end - self._start) if self._start is not None else 0.0
            camera_fps = None
            if self._delivered > 1 and self._last_delivery > self._first_delivery:
                camera_fps = (self._delivered - 1) * 1e9 / (self._last_delivery - self._first_delivery)
            device_fps = None
            if self._timestamp_count > 1 and self._last_timestamp > self._first_timestamp:
                device_fps = (self._timestamp_count - 1) * 1e9 / (self._last_timestamp - self._first_timestamp)
            writer_fps = None
            if self._written and self._start is not None and self._last_write > self._start:
                writer_fps = self._written / (self._last_write - self._start)
            samples = sorted(self._write_samples)
            fields = {**self._fields, "warnings": list(self._fields["warnings"])}
            fields.update(delivered_frames=self._delivered, written_frames=self._written,
                          camera_fps=camera_fps, device_fps=device_fps, writer_fps=writer_fps,
                          last_frame_number=self._last_number, last_device_timestamp_ns=self._last_timestamp,
                          frame_number_gaps=self._gaps, io_dropped_frames=self._dropped,
                          dropped_frames=(self._gaps or 0) + self._dropped
                          if self._gaps is not None or self._dropped else None,
                          io_queue_depth=self._depth, io_queue_peak=self._peak,
                          capture_elapsed_s=capture_elapsed,
                          write_ms_avg=1000 * self._write_total / self._written if self._written else None,
                          write_ms_p95=1000 * samples[math.ceil(len(samples) * .95) - 1] if samples else None,
                          write_ms_max=1000 * self._write_max if self._written else None,
                          write_sample_count=len(samples))
            return fields
