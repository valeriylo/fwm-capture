"""Lossless monochrome Matroska capture using the bundled FFmpeg."""
from __future__ import annotations

import os
import subprocess
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Iterator

import numpy as np

from .raw_stream import FRAME_DESCRIPTION, RAW_HEADER, RawStreamWriter, _MISSING
from .video_writer import VideoCaptureResult, _resolve_ffmpeg, cv2


def mkv_frame_metadata_path(path: Path) -> Path:
    return path.with_suffix(".mkv.frames")


class MkvWriter:
    """Spool original pixels at camera speed, then encode FFV1 on close."""

    def __init__(self, path: Path, width: int, height: int, bits: int, fps: float, exposure_us: float,
                 *, keep_frame_metadata: bool = False) -> None:
        self._ffmpeg = _resolve_ffmpeg()
        if not self._ffmpeg:
            raise RuntimeError("Для записи MKV требуется FFmpeg.")
        self.path = path.with_suffix(".mkv").absolute()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=False)
        self._frame_metadata = mkv_frame_metadata_path(self.path) if keep_frame_metadata else None
        self._owns_frame_metadata = False
        self._staging = None
        self._raw = None
        self._closed = False
        try:
            if self._frame_metadata is not None:
                self._frame_metadata.touch(exist_ok=False)
                self._owns_frame_metadata = True
            self._staging = TemporaryDirectory(prefix=".csbs-mkv-", dir=self.path.parent)
            self._raw = RawStreamWriter(Path(self._staging.name) / "capture.raw",
                                        width, height, bits, fps, exposure_us)
        except BaseException:
            self.abort()
            raise

    def write_frame_raw(self, *args, **kwargs) -> None:
        self._raw.write_frame_raw(*args, **kwargs)

    def close(self) -> VideoCaptureResult:
        if self._closed:
            raise RuntimeError("Запись MKV уже закрыта.")
        try:
            raw = self._raw.close()
            encoded = raw.path.with_suffix(".mkv")
            pixel_format = "gray16le" if raw.bits_per_pixel == 16 else "gray"
            result = subprocess.run(
                [self._ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror",
                 "-f", "rawvideo", "-pixel_format", pixel_format, "-video_size",
                 f"{raw.width}x{raw.height}", "-framerate", f"{raw.fps:g}",
                 "-skip_initial_bytes", str(RAW_HEADER.size), "-i", str(raw.path),
                 "-c:v", "ffv1", "-level", "3", "-coder", "range_tab", "-slices", "4", "-slicecrc", "1",
                 "-pix_fmt", pixel_format, "-f", "matroska", str(encoded)],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.returncode or not encoded.is_file() or not encoded.stat().st_size:
                error = result.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"Не удалось сохранить MKV (FFV1). {error}".strip())
            if self._frame_metadata is not None:
                os.replace(self._raw.frame_metadata_path, self._frame_metadata)
            os.replace(encoded, self.path)
            self._closed = True
            return VideoCaptureResult(
                path=self.path, source_data_type="video", frame_count=raw.frame_count,
                width=raw.width, height=raw.height, fps=raw.fps,
                bits_per_pixel=raw.bits_per_pixel, codec_fourcc="FFV1",
                pixel_layout=raw.pixel_layout,
            )
        except BaseException:
            self.abort()
            raise
        finally:
            if self._staging is not None:
                self._staging.cleanup()
                self._staging = None

    def abort(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._raw is not None:
                self._raw.abort()
            self.path.unlink(missing_ok=True)
            if self._owns_frame_metadata:
                self._frame_metadata.unlink(missing_ok=True)
        finally:
            if self._staging is not None:
                self._staging.cleanup()
                self._staging = None


def iter_mkv_frames(path: Path, *, with_timestamps: bool = False) -> Iterator[tuple[np.ndarray, int | None]]:
    capture = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG)
    try:
        if not capture.isOpened():
            raise ValueError(f"Не удалось открыть MKV: {path}")
        codec = int(capture.get(cv2.CAP_PROP_FOURCC)) & 0xFFFFFFFF
        layout = int(capture.get(cv2.CAP_PROP_CODEC_PIXEL_FORMAT)) & 0xFFFFFFFF
        dtype = {b"Y800": np.uint8, b"Y1\x00\x10": np.uint16}.get(layout.to_bytes(4, "little"))
        if codec.to_bytes(4, "little").upper() != b"FFV1" or dtype is None:
            raise ValueError(f"Для сборки из MKV требуется FFV1 с серым сигналом 8 или 16 бит: {path}")
        # OpenCV's default BGR conversion would reduce native gray16 to 8 bits.
        if not capture.set(cv2.CAP_PROP_CONVERT_RGB, 0):
            raise ValueError(f"Декодер MKV не поддерживает чтение исходной глубины сигнала: {path}")
        with ExitStack() as stack:
            timestamps = None
            if with_timestamps:
                try:
                    timestamps = stack.enter_context(mkv_frame_metadata_path(path).open("rb"))
                except FileNotFoundError as exc:
                    raise ValueError("Рядом с MKV Zyfon нужен файл .mkv.frames с метками кадров.") from exc
            while True:
                ok, frame = capture.read()
                if not ok:
                    break
                if frame is None or frame.ndim != 2 or frame.dtype != dtype:
                    raise ValueError(f"Декодер MKV вернул неверный формат кадра: {path}")
                captured_at = None
                if timestamps is not None:
                    record = timestamps.read(FRAME_DESCRIPTION.size)
                    if len(record) != FRAME_DESCRIPTION.size:
                        raise ValueError("Для MKV Zyfon отсутствуют временные метки кадров.")
                    _, _, captured_at = FRAME_DESCRIPTION.unpack(record)
                    if captured_at == _MISSING:
                        raise ValueError("Для MKV Zyfon отсутствуют временные метки кадров.")
                yield frame, captured_at
            if timestamps is not None and timestamps.read(1):
                raise ValueError("Число декодированных кадров MKV Zyfon не совпадает с числом меток.")
    finally:
        capture.release()
