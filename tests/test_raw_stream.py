from __future__ import annotations

import json
import struct
import tracemalloc
from pathlib import Path

import numpy as np
import pytest

from tis_camera import raw_stream
from tis_camera.raw_stream import FRAME_DESCRIPTION, RAW_HEADER, RawStreamWriter, iter_raw_frames, read_raw_metadata


def _record(path: Path, frames: list[np.ndarray]) -> None:
    height, width = frames[0].shape
    writer = RawStreamWriter(path, width, height, frames[0].dtype.itemsize * 8, 9.0, 15000)
    for index, frame in enumerate(frames):
        writer.write_frame_raw(frame, width, height, frame.strides[0], frame_number=index + 100,
                               timestamp_ns=1_000_000 + index, captured_at_ns=2_000_000 + index)
    writer.close()


@pytest.mark.parametrize("bits", [8, 16])
def test_lossless_padded_pixels_and_frame_identity(tmp_path, bits):
    dtype = np.uint8 if bits == 8 else np.uint16
    first = np.array([[0, 1, 255], [15, 101, 233]], dtype=dtype)
    if bits == 16:
        first[1] = [256, 32769, 65535]
    second = np.flip(first).copy()
    path = tmp_path / "capture.raw"
    writer = RawStreamWriter(path, 3, 2, bits, 9.0, 15000)
    pitch = 3 * (bits // 8) + 4
    for index, frame in enumerate((first, second)):
        padded = b"".join(row.tobytes() + b"\xa5" * 4 for row in frame)
        writer.write_frame_raw(padded, 3, 2, pitch, frame_number=45 + index,
                               timestamp_ns=500 + index, captured_at_ns=900 + index)
    result = writer.close()
    assert writer.close() is result
    assert result.path == path
    assert result.source_data_type == "raw"
    assert result.codec_fourcc == "RAW"
    assert result.pixel_layout == ("mono8" if bits == 8 else "mono16_le")
    assert result.bits_per_pixel == bits
    assert result.frame_count == writer.frame_count == 2
    assert path.stat().st_size == 64 + 2 * first.nbytes
    assert path.read_bytes()[64:] == first.astype("u1" if bits == 8 else "<u2").tobytes() + second.astype("u1" if bits == 8 else "<u2").tobytes()
    records = list(iter_raw_frames(path))
    assert len(records) == 2
    for index, (restored, description) in enumerate(records):
        np.testing.assert_array_equal(restored, (first, second)[index])
        assert restored.dtype == np.dtype(dtype)
        assert restored.flags.writeable
        assert description == {"index": index, "frame_number": 45 + index,
                               "timestamp_ns": 500 + index, "captured_at_ns": 900 + index}
    records[0][0][:] = 0
    np.testing.assert_array_equal(next(iter_raw_frames(path))[0], first)
    metadata = read_raw_metadata(path)
    assert metadata["pitch_bytes"] == 3 * (bits // 8)
    assert metadata["exposure_us"] == 15000
    assert "frame_numbers" not in metadata


def test_big_endian_typed_mono16_is_stored_little_endian(tmp_path):
    frame = np.array([[1, 256, 4097, 65535]], dtype=">u2")
    path = tmp_path / "endian.raw"
    with RawStreamWriter(path, 4, 1, 16, 25, 1000) as writer:
        writer.write_frame_raw(frame, 4, 1, 8)
    assert path.read_bytes()[64:] == b"\x01\x00\x00\x01\x01\x10\xff\xff"
    restored, description = next(iter_raw_frames(path))
    np.testing.assert_array_equal(restored, frame)
    assert description == {"index": 0, "frame_number": None, "timestamp_ns": None, "captured_at_ns": None}


def test_input_can_omit_last_row_padding(tmp_path):
    path = tmp_path / "last-row.raw"
    with RawStreamWriter(path, 2, 2, 8, 9, 15000) as writer:
        writer.write_frame_raw(b"\x01\x02padding\x03\x04", 2, 2, 9)
    np.testing.assert_array_equal(next(iter_raw_frames(path))[0], [[1, 2], [3, 4]])


@pytest.mark.parametrize("existing", ["capture.raw", "capture.raw.json", "capture.raw.frames"])
def test_existing_outputs_are_never_overwritten(tmp_path, existing):
    occupied = tmp_path / existing
    occupied.write_bytes(b"existing recording")
    with pytest.raises(FileExistsError):
        RawStreamWriter(tmp_path / "capture.raw", 1, 1, 8, 9, 15000)
    assert occupied.read_bytes() == b"existing recording"
    assert {p.name for p in tmp_path.iterdir()} == {existing}


def test_abort_and_empty_capture_remain_unbuildable(tmp_path):
    path = tmp_path / "aborted.raw"
    writer = RawStreamWriter(path, 1, 1, 8, 9, 15000)
    writer.write_frame_raw(b"\xff", 1, 1, 1)
    writer.abort()
    writer.abort()
    assert path.exists()
    assert json.loads(path.with_suffix(".raw.json").read_text())["complete"] is False
    with pytest.raises(ValueError, match="incomplete"):
        list(iter_raw_frames(path))
    with pytest.raises(RuntimeError, match="aborted"):
        writer.close()
    with pytest.raises(RuntimeError, match="closed"):
        writer.write_frame_raw(b"\xff", 1, 1, 1)
    empty = RawStreamWriter(tmp_path / "empty.raw", 1, 1, 8, 9, 15000)
    with pytest.raises(RuntimeError, match="without frames"):
        empty.close()
    with pytest.raises(ValueError, match="incomplete"):
        read_raw_metadata(tmp_path / "empty.raw")


def test_context_manager_aborts_camera_failure(tmp_path):
    path = tmp_path / "failed.raw"
    with pytest.raises(RuntimeError, match="camera disconnected"):
        with RawStreamWriter(path, 1, 1, 8, 9, 15000) as writer:
            writer.write_frame_raw(b"\x01", 1, 1, 1)
            raise RuntimeError("camera disconnected")
    with pytest.raises(ValueError, match="incomplete"):
        read_raw_metadata(path)


@pytest.mark.parametrize("changed", ["dimensions", "pitch", "short", "frame_number", "timestamp", "typed", "strided"])
def test_bad_frames_are_rejected_before_any_pixels_are_written(tmp_path, changed):
    path = tmp_path / "invalid.raw"
    writer = RawStreamWriter(path, 2, 2, 8, 9, 15000)
    buffer, width, height, pitch, kwargs = b"\x01\x02\x03\x04", 2, 2, 2, {}
    if changed == "dimensions":
        width = 3
    elif changed == "pitch":
        pitch = 1
    elif changed == "short":
        buffer = b"\x01\x02\x03"
    elif changed == "frame_number":
        kwargs["frame_number"] = True
    elif changed == "timestamp":
        kwargs["timestamp_ns"] = -1
    elif changed == "typed":
        buffer = np.zeros((2, 2), dtype=np.float32)
    else:
        buffer = np.zeros((2, 4), dtype=np.uint8)[:, ::2]
    try:
        with pytest.raises(ValueError):
            writer.write_frame_raw(buffer, width, height, pitch, **kwargs)
        assert writer.frame_count == 0
    finally:
        writer.abort()
    assert path.stat().st_size == RAW_HEADER.size


@pytest.mark.parametrize("kwargs", [
    {"width": True}, {"height": 0}, {"width": 65537}, {"width": 65536, "height": 65536},
    {"bits_per_pixel": 12}, {"fps": 0}, {"fps": float("nan")},
    {"exposure_us": -1}, {"exposure_us": float("inf")}, {"fps": 10 ** 1000},
])
def test_invalid_header_settings_do_not_create_outputs(tmp_path, kwargs):
    settings = dict(width=2, height=2, bits_per_pixel=8, fps=9, exposure_us=15000)
    settings.update(kwargs)
    with pytest.raises(ValueError):
        RawStreamWriter(tmp_path / "invalid.raw", **settings)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("target,operation", [
    ("payload", "truncate"), ("payload", "append"),
    ("frames", "truncate"), ("frames", "append"),
    ("metadata", "missing"), ("frames", "missing"),
])
def test_incomplete_sidecars_and_payload_are_rejected_before_first_frame(tmp_path, target, operation):
    path = tmp_path / "corrupt.raw"
    _record(path, [np.arange(4, dtype=np.uint8).reshape(2, 2)])
    selected = path if target == "payload" else path.with_suffix(".raw.frames" if target == "frames" else ".raw.json")
    if operation == "missing":
        selected.unlink()
    elif operation == "truncate":
        selected.write_bytes(selected.read_bytes()[:-1])
    else:
        selected.write_bytes(selected.read_bytes() + b"\x00")
    with pytest.raises(ValueError):
        next(iter_raw_frames(path))


@pytest.mark.parametrize("field,value", [
    ("width", 3), ("bits_per_pixel", 16), ("frame_count", 2),
    ("pitch_bytes", 123), ("fps", True), ("complete", 1), ("version", True),
    ("frame_metadata_file", "../../outside.frames"), ("pixel_layout", "rgb"),
])
def test_metadata_cannot_override_header_or_point_outside_recording(tmp_path, field, value):
    path = tmp_path / "metadata.raw"
    _record(path, [np.arange(4, dtype=np.uint8).reshape(2, 2)])
    metadata_path = path.with_suffix(".raw.json")
    metadata = json.loads(metadata_path.read_text())
    metadata[field] = value
    metadata_path.write_text(json.dumps(metadata))
    with pytest.raises(ValueError, match="metadata does not match"):
        read_raw_metadata(path)


@pytest.mark.parametrize("payload", [b"[]", b"\xff", b'{"width":2,"width":2}', b"[" * 2000, b" " * 65537])
def test_invalid_json_and_oversized_metadata(tmp_path, payload):
    path = tmp_path / "metadata.raw"
    _record(path, [np.arange(4, dtype=np.uint8).reshape(2, 2)])
    path.with_suffix(".raw.json").write_bytes(payload)
    with pytest.raises(ValueError):
        read_raw_metadata(path)


@pytest.mark.parametrize("field,value", [(1, 0), (2, 65536), (3, 65536), (4, 12), (5, 2), (6, 0), (7, float("inf")), (9, 1)])
def test_invalid_or_untrusted_header(tmp_path, field, value):
    path = tmp_path / "header.raw"
    _record(path, [np.arange(4, dtype=np.uint8).reshape(2, 2)])
    data = path.read_bytes()
    header = list(RAW_HEADER.unpack(data[:64]))
    header[field] = value
    path.write_bytes(RAW_HEADER.pack(*header) + data[64:])
    with pytest.raises(ValueError):
        next(iter_raw_frames(path))


@pytest.mark.parametrize("frame_count", [1, 10])
def test_old_format_is_explicitly_unsupported(tmp_path, frame_count):
    path = tmp_path / "legacy.raw"
    path.write_bytes(struct.pack("<8sIIIIIddI", b"TISRAW\x01", 2, 2, 8, frame_count, 4, 9, 15000, 5) + b"Mono8" + b"\x00" * (frame_count * 4))
    with pytest.raises(ValueError, match="v1 is unsupported"):
        read_raw_metadata(path)


def test_writer_memory_and_json_metadata_do_not_grow_with_capture(tmp_path):
    path = tmp_path / "stream.raw"
    frame = b"\x7f" * 4096
    tracemalloc.start()
    try:
        writer = RawStreamWriter(path, 128, 32, 8, 9, 15000)
        for index in range(2000):
            writer.write_frame_raw(frame, 128, 32, 128, frame_number=index)
        writer.close()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 2_500_000
    assert path.stat().st_size == RAW_HEADER.size + 2000 * len(frame)
    assert path.with_suffix(".raw.frames").stat().st_size == 2000 * FRAME_DESCRIPTION.size
    assert path.with_suffix(".raw.json").stat().st_size < 2048


def test_write_failure_aborts_without_publishing_complete_header(tmp_path, monkeypatch):
    path = tmp_path / "io-error.raw"
    writer = RawStreamWriter(path, 2, 1, 8, 9, 15000)
    real_write = raw_stream._write_all

    def fail_frame_description(stream, data):
        if stream is writer._frames_file:
            raise OSError("disk full")
        return real_write(stream, data)

    monkeypatch.setattr(raw_stream, "_write_all", fail_frame_description)
    with pytest.raises(OSError, match="disk full"):
        writer.write_frame_raw(b"\x01\x02", 2, 1, 2)
    assert writer.frame_count == 0
    assert writer._file.closed and writer._frames_file.closed
    with pytest.raises(ValueError, match="incomplete"):
        read_raw_metadata(path)


def test_metadata_publish_failure_aborts_and_closes_handles(tmp_path, monkeypatch):
    path = tmp_path / "publish-error.raw"
    writer = RawStreamWriter(path, 1, 1, 8, 9, 15000)
    writer.write_frame_raw(b"\x01", 1, 1, 1)

    def fail_publish(*args):
        raise OSError("metadata disk failure")

    monkeypatch.setattr(raw_stream, "_atomic_json", fail_publish)
    with pytest.raises(OSError, match="metadata disk failure"):
        writer.close()
    assert writer._file.closed and writer._frames_file.closed
    with pytest.raises(ValueError, match="incomplete"):
        read_raw_metadata(path)
