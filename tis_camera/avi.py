"""Per-frame host timestamps for angle-controlled AVI recordings."""
from __future__ import annotations

import os
from pathlib import Path

from .raw_stream import FRAME_DESCRIPTION, _MISSING, _integer, _write_all


def avi_frame_metadata_path(path: Path) -> Path:
    return path.with_suffix(".avi.frames")


class TimestampedAviWriter:
    def __init__(self, writer, path: Path) -> None:
        self.writer = writer
        self.frame_metadata_path = avi_frame_metadata_path(path)
        self._frames = self.frame_metadata_path.open("xb", buffering=64 * 1024)
        self._count = 0

    @property
    def _codec_fourcc(self):
        return self.writer._codec_fourcc

    @property
    def _png_dir(self):
        return getattr(self.writer, "_png_dir", None)

    def write_frame_raw(self, data, width, height, pitch, *, frame_number=None,
                        timestamp_ns=None, captured_at_ns=None) -> None:
        if captured_at_ns is None:
            raise ValueError("Для AVI Zyfon нужны временные метки кадров.")
        values = tuple(_MISSING if value is None else _integer(value, name, 0, _MISSING - 1)
                       for name, value in (("frame_number", frame_number), ("timestamp_ns", timestamp_ns),
                                           ("captured_at_ns", captured_at_ns)))
        self.writer.write_frame_raw(data, width, height, pitch)
        _write_all(self._frames, FRAME_DESCRIPTION.pack(*values))
        self._count += 1

    def close(self):
        try:
            result = self.writer.close()
            if result.source_data_type != "video" or result.frame_count != self._count:
                raise RuntimeError("Не удалось сохранить AVI Zyfon вместе с метками кадров.")
            self._frames.flush()
            os.fsync(self._frames.fileno())
            return result
        except BaseException:
            self._frames.close()
            self.frame_metadata_path.unlink(missing_ok=True)
            raise
        finally:
            self._frames.close()
