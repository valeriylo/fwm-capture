from __future__ import annotations

import tempfile
from pathlib import Path

import cv2
import numpy as np
import pytest

from tis_camera.video_writer import (
    Gray8VideoWriter,
    Mono16VideoWriter,
    create_scan_video_writer,
    pack_mono16_to_bgr,
    unpack_mono16_from_bgr,
    video_frame_to_mono,
)


def _fourcc_to_string(fourcc: int) -> str:
    return "".join(chr((fourcc >> (8 * index)) & 0xFF) for index in range(4))


def test_packed_mono16_roundtrip_ffv1():
    width, height = 512, 128
    original = (np.arange(width, dtype=np.uint16) * 257 + 42).reshape(1, -1).repeat(height, axis=0)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "capture.avi"
        writer = Mono16VideoWriter(path, width, height, 25.0)
        writer.write_frame_array(original)
        result = writer.close()

        assert result.bits_per_pixel == 16
        assert result.codec_fourcc in {"FFV1", "HFYU"}

        cap = cv2.VideoCapture(str(result.path))
        assert cap.isOpened()
        try:
            fourcc = _fourcc_to_string(int(cap.get(cv2.CAP_PROP_FOURCC))).upper()
            assert fourcc in {"FFV1", "HFYU"}
            ret, frame = cap.read()
            assert ret
            restored = video_frame_to_mono(frame)
            assert restored.dtype == np.uint16
            assert np.array_equal(restored, original)
        finally:
            cap.release()


def test_pack_unpack_helpers():
    frame = np.array([[0, 255, 256, 65535]], dtype=np.uint16)
    packed = pack_mono16_to_bgr(frame)
    assert packed[0, 0, 0] == 0
    assert np.array_equal(unpack_mono16_from_bgr(packed), frame)


def test_legacy_mjpeg_stays_8bit_gray():
    legacy = np.full((4, 4, 3), 26, dtype=np.uint8)
    mono = video_frame_to_mono(legacy)
    assert mono.shape == (4, 4)
    assert mono.dtype == np.uint8
    assert int(mono[0, 0]) == 26


def test_extract_mono16_video_to_png_frames():
    width, height = 64, 32
    original = (np.arange(width, dtype=np.uint16) * 257 + 42).reshape(1, -1).repeat(height, axis=0)
    with tempfile.TemporaryDirectory() as tmp:
        avi_path = Path(tmp) / "capture.avi"
        writer = Mono16VideoWriter(avi_path, width, height, 25.0)
        writer.write_frame_array(original)
        video_result = writer.close()
        if video_result.source_data_type != "video":
            pytest.skip("Mono16 AVI writer unavailable in this environment")

        from tis_camera.video_writer import extract_mono16_video_to_png_frames, finalize_mono16_capture_result

        frames_dir = extract_mono16_video_to_png_frames(video_result.path)
        pngs = sorted(frames_dir.glob("*.png"))
        assert len(pngs) == 1
        restored = cv2.imread(str(pngs[0]), cv2.IMREAD_UNCHANGED)
        assert restored.dtype == np.uint16
        assert np.array_equal(restored, original)

        finalized = finalize_mono16_capture_result(video_result, avi_path=avi_path)
        assert finalized.source_data_type == "images"
        assert finalized.path == frames_dir
        assert finalized.pixel_layout == "mono16_png"


@pytest.mark.parametrize("width,height", [(64, 32), (63, 31), (2048, 164)])
def test_h264_mono8_avi_round_trip_with_padded_rows(tmp_path, monkeypatch, width, height):
    import imageio_ffmpeg

    monkeypatch.setenv("IMAGEIO_FFMPEG_EXE", imageio_ffmpeg.get_ffmpeg_exe())
    expected = [np.zeros((height, width), dtype=np.uint8),
                np.tile(np.linspace(0, 255, width).astype(np.uint8), (height, 1)),
                np.full((height, width), 255, dtype=np.uint8)]
    writer = create_scan_video_writer(tmp_path / "capture.avi", width, height, 12.5, pixel_format="mono8")
    for frame in expected:
        padded = b"".join(row.tobytes() + b"\xa5\xa5" for row in frame)
        writer.write_frame_raw(padded, width, height, width + 2)
    result = writer.close()
    assert result.codec_fourcc == "H264"
    assert result.pixel_layout == "gray8_h264"
    assert result.bits_per_pixel == 8
    assert result.frame_count == 3
    assert set(tmp_path.iterdir()) == {result.path}
    capture = cv2.VideoCapture(str(result.path))
    try:
        assert capture.isOpened()
        assert _fourcc_to_string(int(capture.get(cv2.CAP_PROP_FOURCC))).upper() == "H264"
        assert capture.get(cv2.CAP_PROP_FPS) == pytest.approx(12.5)
        for frame in expected:
            ok, decoded = capture.read()
            assert ok
            gray = cv2.cvtColor(decoded, cv2.COLOR_BGR2GRAY)
            assert gray.shape == (height, width)
            assert gray.dtype == np.uint8
            assert np.abs(gray.astype(int) - frame.astype(int)).max() <= 8
        assert not capture.read()[0]
    finally:
        capture.release()


def test_h264_encoder_failure_is_reported_and_partial_output_removed(tmp_path, monkeypatch):
    import sys

    monkeypatch.setattr("tis_camera.video_writer._resolve_ffmpeg", lambda: sys.executable)
    writer = Gray8VideoWriter(tmp_path / "failed.avi", 64, 32, 25)
    try:
        writer.write_frame_array(np.zeros((32, 64), dtype=np.uint8))
    except RuntimeError:
        pass  # The encoder can exit before or after the first pipe write.
    with pytest.raises(RuntimeError, match="H.264"):
        writer.close()
    assert not list(tmp_path.iterdir())
    assert writer._ffmpeg_proc is None
    assert writer._ffmpeg_errors is None


def test_h264_requires_ffmpeg_without_silent_codec_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr("tis_camera.video_writer._resolve_ffmpeg", lambda: None)
    writer = Gray8VideoWriter(tmp_path / "capture.avi", 64, 32, 25)
    with pytest.raises(RuntimeError, match="FFmpeg"):
        writer.write_frame_array(np.zeros((32, 64), dtype=np.uint8))
    assert not list(tmp_path.iterdir())


def test_ffmpeg_runs_without_a_console_window_on_windows(tmp_path, monkeypatch):
    """The windowed Windows app has no console: each ffmpeg started without
    CREATE_NO_WINDOW opens a terminal window (16-bit AVI scans: for the whole pass)."""
    import io
    import subprocess

    from tis_camera import video_writer

    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(video_writer, "_resolve_ffmpeg", lambda: "ffmpeg")
    flags = []

    class Process:
        stdin = io.BytesIO()

    def popen(command, **kwargs):
        flags.append(kwargs.get("creationflags"))
        return Process()

    def run(command, **kwargs):
        flags.append(kwargs.get("creationflags"))
        return subprocess.CompletedProcess(command, 1, b"", b"")

    monkeypatch.setattr(video_writer.subprocess, "Popen", popen)
    monkeypatch.setattr(video_writer.subprocess, "run", run)

    Mono16VideoWriter(tmp_path / "scan.avi", 4, 2, 10).write_frame_array(np.zeros((2, 4), np.uint16))
    video_writer.RawStreamVideoWriter(tmp_path / "raw.avi", 4, 2, 10)._convert_with_ffmpeg("ffmpeg")
    assert flags == [0x08000000, 0x08000000]
