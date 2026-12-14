"""Lossless, bounded-memory mono capture with an explicit completion commit.

TISRAW v2 has a fixed 64-byte little-endian header, followed by tightly packed
mono frames. Per-frame identities live in a separate fixed-size binary stream;
the small JSON sidecar never grows with the number of frames. A complete header
is published only after both streams and the JSON metadata have been flushed.
"""
from __future__ import annotations

import json
import math
import os
import struct
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import numpy as np

from .video_writer import VideoCaptureResult


RAW_MAGIC = b"TISRAW\x02\x00"
RAW_HEADER = struct.Struct("<8sIIIIQQddQ")
FRAME_DESCRIPTION = struct.Struct("<QQQ")
_COMPLETE = 1
_MISSING = (1 << 64) - 1
MAX_FRAME_BYTES = 256 * 1024 * 1024
MAX_METADATA_BYTES = 64 * 1024
MAX_FRAME_COUNT = 1_000_000_000


def _integer(value: Any, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise ValueError(f"{name} must be an integer")
    result = int(value)
    if not minimum <= result <= maximum:
        raise ValueError(f"{name} is outside the supported range")
    return result


def _number(value: Any, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.number)):
        raise ValueError(f"{name} must be a finite number")
    try:
        result = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not math.isfinite(result) or (result <= 0 if positive else result < 0):
        raise ValueError(f"{name} is outside the supported range")
    return result


def _geometry(width: Any, height: Any, bits: Any) -> tuple[int, int, int, int]:
    width = _integer(width, "width", 1, 65536)
    height = _integer(height, "height", 1, 65536)
    bits = _integer(bits, "bits_per_pixel", 8, 16)
    if bits not in (8, 16):
        raise ValueError("RAW supports only Mono8 and Mono16")
    frame_bytes = width * height * (bits // 8)
    if frame_bytes > MAX_FRAME_BYTES:
        raise ValueError("RAW frame exceeds the supported size")
    return width, height, bits, frame_bytes


def _paths(path: str | Path) -> tuple[Path, Path, Path]:
    path = Path(path).expanduser().absolute()
    if path.suffix.lower() != ".raw":
        raise ValueError("RAW capture path must have a .raw extension")
    return path, path.with_suffix(".raw.json"), path.with_suffix(".raw.frames")


def _write_all(stream: Any, data: bytes | memoryview) -> None:
    view = memoryview(data).cast("B")
    while view:
        written = stream.write(view)
        if written is None or written <= 0:
            raise OSError("RAW stream write made no progress")
        view = view[written:]


def _atomic_json(path: Path, metadata: dict[str, Any]) -> None:
    encoded = (json.dumps(metadata, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
    if len(encoded) > MAX_METADATA_BYTES:
        raise ValueError("RAW metadata exceeds the supported size")
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            _write_all(stream, encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


class RawStreamWriter:
    def __init__(
        self,
        path: str | Path,
        width: int,
        height: int,
        bits_per_pixel: int,
        fps: float,
        exposure_us: float,
    ) -> None:
        self.width, self.height, self.bits_per_pixel, self.frame_size_bytes = _geometry(width, height, bits_per_pixel)
        self.fps = _number(fps, "fps", positive=True)
        self.exposure_us = _number(exposure_us, "exposure_us")
        self.path, self.metadata_path, self.frame_metadata_path = _paths(path)
        self.output_path = self.path
        self._frame_count = 0
        self._closed = False
        self._result: VideoCaptureResult | None = None
        self._file = None
        self._frames_file = None
        self._created_at = datetime.now(timezone.utc).isoformat()
        # Reserve every output exclusively, including sidecars left by a failed
        # previous recording. Never overwrite an existing recording or link.
        created: list[Path] = []
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._file = self.path.open("xb", buffering=1024 * 1024)
            created.append(self.path)
            self._frames_file = self.frame_metadata_path.open("xb", buffering=64 * 1024)
            created.append(self.frame_metadata_path)
            with self.metadata_path.open("xb") as stream:
                created.append(self.metadata_path)
                _write_all(stream, json.dumps(self._metadata(False), allow_nan=False).encode("utf-8"))
            _write_all(self._file, self._header(False))
            self._file.flush()
        except BaseException:
            for stream in (self._file, self._frames_file):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            for owned in created:
                owned.unlink(missing_ok=True)
            raise

    @property
    def frame_count(self) -> int:
        return self._frame_count

    def _header(self, complete: bool) -> bytes:
        return RAW_HEADER.pack(
            RAW_MAGIC, _COMPLETE if complete else 0, self.width, self.height,
            self.bits_per_pixel, self._frame_count, self.frame_size_bytes,
            self.fps, self.exposure_us, 0,
        )

    def _metadata(self, complete: bool) -> dict[str, Any]:
        return {
            "format": "TISRAW", "version": 2, "complete": complete,
            "width": self.width, "height": self.height, "bits_per_pixel": self.bits_per_pixel,
            "frame_count": self._frame_count, "frame_size_bytes": self.frame_size_bytes,
            "pitch_bytes": self.width * (self.bits_per_pixel // 8),
            "fps": self.fps, "exposure_us": self.exposure_us,
            "pixel_format": "Mono8" if self.bits_per_pixel == 8 else "Mono16",
            "pixel_layout": "mono8" if self.bits_per_pixel == 8 else "mono16_le",
            "source_data_type": "raw", "codec_fourcc": "RAW",
            "frame_metadata_file": self.frame_metadata_path.name,
            "created_at_utc": self._created_at,
        }

    def write_frame_raw(
        self,
        buffer: Any,
        width: int,
        height: int,
        pitch_bytes: int,
        *,
        frame_number: int | None = None,
        timestamp_ns: int | None = None,
        captured_at_ns: int | None = None,
    ) -> None:
        if self._closed:
            raise RuntimeError("RAW recording is already closed or aborted")
        width = _integer(width, "width", 1, 65536)
        height = _integer(height, "height", 1, 65536)
        if (width, height) != (self.width, self.height):
            raise ValueError("RAW frame dimensions changed during recording")
        row_bytes = self.width * (self.bits_per_pixel // 8)
        pitch = _integer(pitch_bytes, "pitch_bytes", row_bytes, MAX_FRAME_BYTES)
        values = tuple(
            _MISSING if value is None else _integer(value, name, 0, _MISSING - 1)
            for name, value in (("frame_number", frame_number), ("timestamp_ns", timestamp_ns), ("captured_at_ns", captured_at_ns))
        )
        if self._frame_count >= MAX_FRAME_COUNT:
            raise ValueError("RAW frame count exceeds the supported limit")
        try:
            source = memoryview(buffer)
            if not source.c_contiguous:
                raise ValueError("RAW input buffer must be contiguous")
            if source.itemsize > 1 and source.format.lstrip("@=<>!") != "H":
                raise ValueError("RAW typed buffer must contain unsigned mono pixels")
            if source.itemsize != 1 and source.itemsize != self.bits_per_pixel // 8:
                raise ValueError("RAW input buffer bit depth does not match the recording")
            data = source.cast("B")
        except TypeError as exc:
            raise ValueError("RAW frame must support the contiguous buffer protocol") from exc
        required = (self.height - 1) * pitch + row_bytes
        if len(data) < required:
            raise ValueError("RAW frame buffer is shorter than its dimensions and pitch")
        byteorder = "big" if source.format.startswith((">", "!")) else "little" if source.format.startswith("<") else sys.byteorder
        try:
            if self.bits_per_pixel == 8 or byteorder == "little":
                if pitch == row_bytes:
                    _write_all(self._file, data[:self.frame_size_bytes])
                else:
                    for row in range(self.height):
                        _write_all(self._file, data[row * pitch:row * pitch + row_bytes])
            else:
                for row in range(self.height):
                    values_le = np.frombuffer(data[row * pitch:row * pitch + row_bytes], dtype=">u2").astype("<u2")
                    _write_all(self._file, memoryview(values_le))
            _write_all(self._frames_file, FRAME_DESCRIPTION.pack(*values))
            self._frame_count += 1
        except BaseException:
            self.abort()
            raise

    def close(self) -> VideoCaptureResult:
        if self._result is not None:
            return self._result
        if self._closed:
            raise RuntimeError("Cannot finalize an aborted RAW recording")
        if not self._frame_count:
            self.abort()
            raise RuntimeError("Cannot finalize a RAW recording without frames")
        try:
            for stream in (self._file, self._frames_file):
                stream.flush()
                os.fsync(stream.fileno())
            self._frames_file.close()
            _atomic_json(self.metadata_path, self._metadata(True))
            # The header is the commit marker: all required sidecars are durable
            # first, so interruptions leave an explicitly incomplete recording.
            self._file.seek(0)
            _write_all(self._file, self._header(True))
            self._file.flush()
            os.fsync(self._file.fileno())
            self._file.close()
        except BaseException:
            self.abort()
            raise
        self._closed = True
        self._result = VideoCaptureResult(
            path=self.path, source_data_type="raw", frame_count=self._frame_count,
            width=self.width, height=self.height, fps=self.fps,
            bits_per_pixel=self.bits_per_pixel, codec_fourcc="RAW",
            pixel_layout="mono8" if self.bits_per_pixel == 8 else "mono16_le",
        )
        return self._result

    def abort(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._file is not None and not self._file.closed:
                self._file.seek(0)
                _write_all(self._file, self._header(False))
                self._file.flush()
            _atomic_json(self.metadata_path, self._metadata(False))
        except (OSError, ValueError):
            # Initial header and JSON are already incomplete. Cleanup must not
            # hide the original disk/camera failure if invalidation also fails.
            pass
        finally:
            for stream in (self._file, self._frames_file):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass

    def __enter__(self) -> RawStreamWriter:
        return self

    def __exit__(self, exception_type: Any, exception: Any, traceback: Any) -> None:
        if exception_type is None:
            self.close()
        else:
            self.abort()


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("RAW metadata contains duplicate JSON keys")
        result[key] = value
    return result


def _validated_metadata(path: Path, stream: Any) -> dict[str, Any]:
    header = stream.read(RAW_HEADER.size)
    if header[:8] == b"TISRAW\x01\x00":
        raise ValueError("Legacy TISRAW v1 is unsupported; use a completed TISRAW v2 recording")
    if len(header) < RAW_HEADER.size:
        raise ValueError("RAW header is truncated")
    magic, flags, width, height, bits, count, frame_bytes, fps, exposure, reserved = RAW_HEADER.unpack(header)
    if magic != RAW_MAGIC:
        raise ValueError("Unsupported RAW format or version")
    if flags != _COMPLETE:
        raise ValueError("RAW recording is incomplete or has unsupported flags")
    width, height, bits, expected_bytes = _geometry(width, height, bits)
    _integer(count, "frame_count", 1, MAX_FRAME_COUNT)
    _number(fps, "fps", positive=True)
    _number(exposure, "exposure_us")
    if reserved != 0 or frame_bytes != expected_bytes:
        raise ValueError("RAW header has invalid frame size or reserved fields")
    if os.fstat(stream.fileno()).st_size != RAW_HEADER.size + count * frame_bytes:
        raise ValueError("RAW payload is truncated or has trailing bytes")
    _, metadata_path, frame_path = _paths(path)
    try:
        with metadata_path.open("rb") as metadata_file:
            encoded = metadata_file.read(MAX_METADATA_BYTES + 1)
        if len(encoded) > MAX_METADATA_BYTES:
            raise ValueError("RAW metadata exceeds the supported size")
        metadata = json.loads(encoded.decode("utf-8"), object_pairs_hook=_unique_keys)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Invalid RAW JSON metadata") from exc
    except FileNotFoundError as exc:
        raise ValueError("RAW metadata sidecar is missing") from exc
    if not isinstance(metadata, dict):
        raise ValueError("RAW metadata must be a JSON object")
    expected = {
        "format": "TISRAW", "version": 2, "complete": True,
        "width": width, "height": height, "bits_per_pixel": bits,
        "frame_count": count, "frame_size_bytes": frame_bytes,
        "pitch_bytes": width * (bits // 8), "fps": fps, "exposure_us": exposure,
        "pixel_format": "Mono8" if bits == 8 else "Mono16",
        "pixel_layout": "mono8" if bits == 8 else "mono16_le",
        "source_data_type": "raw", "codec_fourcc": "RAW",
        "frame_metadata_file": frame_path.name,
    }
    for key, value in expected.items():
        observed = metadata.get(key)
        if isinstance(value, bool):
            valid = type(observed) is bool and observed == value
        elif isinstance(value, int):
            valid = type(observed) is int and observed == value
        elif isinstance(value, float):
            valid = type(observed) in (int, float) and observed == value
        else:
            valid = isinstance(observed, str) and observed == value
        if not valid:
            raise ValueError(f"RAW metadata does not match the header: {key}")
    if not isinstance(metadata.get("created_at_utc"), str) or len(metadata["created_at_utc"]) > 128:
        raise ValueError("RAW metadata has an invalid creation timestamp")
    try:
        if frame_path.stat().st_size != count * FRAME_DESCRIPTION.size:
            raise ValueError("RAW frame metadata is truncated or has trailing bytes")
    except FileNotFoundError as exc:
        raise ValueError("RAW frame metadata sidecar is missing") from exc
    return metadata


def read_raw_metadata(path: str | Path) -> dict[str, Any]:
    """Validate completion, geometry and stream sizes without reading pixels."""
    path, _, _ = _paths(path)
    with path.open("rb") as stream:
        return _validated_metadata(path, stream)


def iter_raw_frames(path: str | Path) -> Iterator[tuple[np.ndarray, dict[str, Any]]]:
    """Yield independent mono arrays and their recorded identities, one at a time."""
    path, _, frame_path = _paths(path)
    with path.open("rb") as stream:
        metadata = _validated_metadata(path, stream)
        with frame_path.open("rb") as descriptions:
            count = metadata["frame_count"]
            if os.fstat(descriptions.fileno()).st_size != count * FRAME_DESCRIPTION.size:
                raise ValueError("RAW frame metadata changed during reading")
            dtype = np.dtype("u1" if metadata["bits_per_pixel"] == 8 else "<u2")
            native_dtype = np.uint8 if metadata["bits_per_pixel"] == 8 else np.uint16
            shape = (metadata["height"], metadata["width"])
            for index in range(count):
                raw = stream.read(metadata["frame_size_bytes"])
                description = descriptions.read(FRAME_DESCRIPTION.size)
                if len(raw) != metadata["frame_size_bytes"] or len(description) != FRAME_DESCRIPTION.size:
                    raise ValueError("RAW recording was truncated during reading")
                frame = np.frombuffer(raw, dtype=dtype).reshape(shape).astype(native_dtype, copy=True)
                values = FRAME_DESCRIPTION.unpack(description)
                yield frame, {
                    "index": index,
                    **{key: None if value == _MISSING else value for key, value in zip(
                        ("frame_number", "timestamp_ns", "captured_at_ns"), values
                    )},
                }
            if stream.read(1) or descriptions.read(1):
                raise ValueError("RAW recording gained trailing bytes during reading")
