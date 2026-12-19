from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryFile
from typing import Literal

import numpy as np

from .scan_settings import is_mono16_pixel_format

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None  # type: ignore


SourceDataType = Literal["video", "images", "raw"]

# Lossless codecs that preserve packed Mono16 through OpenCV VideoCapture.
_OPENCV_PACKED_FOURCCS: tuple[str, ...] = ("FFV1", "HFYU")


@dataclass
class VideoCaptureResult:
    path: Path
    source_data_type: SourceDataType
    frame_count: int
    width: int
    height: int
    fps: float
    bits_per_pixel: int = 16
    codec_fourcc: str = "FFV1"
    pixel_layout: str = "packed_mono16_bgr"
    diagnostics: dict = field(default_factory=dict)


def raw_bytes_to_frame(
    raw: bytes,
    width: int,
    height: int,
    pitch_bytes: int,
) -> np.ndarray:
    row_bytes = width * 2
    if pitch_bytes == row_bytes:
        return np.frombuffer(raw, dtype=np.uint16).reshape((height, width)).copy()

    frame = np.empty((height, width), dtype=np.uint16)
    for row in range(height):
        start = row * pitch_bytes
        frame[row] = np.frombuffer(raw[start : start + row_bytes], dtype=np.uint16)
    return frame


def raw_bytes_to_packed_bgr(
    raw: bytes,
    width: int,
    height: int,
    pitch_bytes: int,
) -> np.ndarray:
    """Pack Mono16 rows into BGR (B=0, G=low, R=high) without an intermediate full frame copy."""
    row_bytes = width * 2
    packed = np.zeros((height, width, 3), dtype=np.uint8)
    if pitch_bytes == row_bytes:
        mono = np.frombuffer(raw, dtype=np.uint16).reshape(height, width)
        packed[:, :, 1] = mono & 0xFF
        packed[:, :, 2] = (mono >> 8) & 0xFF
        return packed

    for row in range(height):
        start = row * pitch_bytes
        row_mono = np.frombuffer(raw[start : start + row_bytes], dtype=np.uint16)
        packed[row, :, 1] = row_mono & 0xFF
        packed[row, :, 2] = (row_mono >> 8) & 0xFF
    return packed


def raw_bytes_to_gray8(
    raw: bytes,
    width: int,
    height: int,
    pitch_bytes: int,
    *,
    source_bits: int = 8,
) -> np.ndarray:
    """Decode camera buffer into an 8-bit grayscale frame.

    Mono16 buffers are reduced to their high byte (same as the preview's /256),
    Mono8 buffers are returned as-is. Row padding (pitch > row) is handled.
    """
    if source_bits > 8:
        mono = raw_bytes_to_frame(raw, width, height, pitch_bytes)
        return (mono >> 8).astype(np.uint8)

    row_bytes = width
    if pitch_bytes <= row_bytes:
        return np.frombuffer(raw, dtype=np.uint8, count=width * height).reshape(height, width).copy()

    gray = np.empty((height, width), dtype=np.uint8)
    for row in range(height):
        start = row * pitch_bytes
        gray[row] = np.frombuffer(raw[start : start + row_bytes], dtype=np.uint8)
    return gray


def frame_to_gray8(frame: np.ndarray) -> np.ndarray:
    """Coerce an arbitrary captured frame into 8-bit grayscale."""
    if frame.ndim == 3:
        frame = video_frame_to_mono(frame)
    if frame.dtype == np.uint16:
        return (frame >> 8).astype(np.uint8)
    if frame.dtype != np.uint8:
        return frame.astype(np.uint8)
    return frame


def pack_mono16_to_bgr(frame: np.ndarray) -> np.ndarray:
    """Pack uint16 gray into BGR: R=high byte, G=low byte, B=0."""
    if frame.dtype != np.uint16:
        frame = frame.astype(np.uint16)
    height, width = frame.shape
    packed = np.zeros((height, width, 3), dtype=np.uint8)
    packed[:, :, 1] = frame & 0xFF
    packed[:, :, 2] = (frame >> 8) & 0xFF
    return packed


def unpack_mono16_from_bgr(frame: np.ndarray) -> np.ndarray:
    """Restore uint16 gray from packed BGR produced by pack_mono16_to_bgr."""
    if frame.ndim == 2:
        return frame.astype(np.uint16)
    if frame.ndim == 3 and frame.shape[2] >= 3:
        return (frame[:, :, 2].astype(np.uint16) << 8) | frame[:, :, 1].astype(np.uint16)
    raise ValueError(f"Unsupported frame shape for packed Mono16: {frame.shape}")


def video_frame_to_mono(frame: np.ndarray) -> np.ndarray:
    """Convert cv2.VideoCapture frame to mono (uint16 packed or legacy 8-bit gray)."""
    if frame.ndim == 3 and frame.shape[2] >= 3:
        if np.all(frame[:, :, 0] == 0):
            return unpack_mono16_from_bgr(frame)
        if cv2 is not None:
            return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        return frame[:, :, 0]
    return frame


def _fourcc_from_chars(chars: str):
    return cv2.VideoWriter_fourcc(*chars)


def _resolve_ffmpeg() -> str | None:
    """Locate the selected encoder, system ffmpeg, or imageio's static binary."""
    # Desktop bundles explicitly select their included static encoder.
    bundled = os.environ.get("IMAGEIO_FFMPEG_EXE")
    if bundled and Path(bundled).is_file():
        return bundled
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        return ffmpeg
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:
        pass
    return None


class RawStreamVideoWriter:
    """Fast recorder: dumps raw 8-bit grayscale frames to a .raw file with no
    per-frame encoding, then converts the .raw to an MJPG AVI on close().

    During capture the only work per frame is stripping row padding (and, for
    Mono16, taking the high byte). When the camera buffer is already contiguous
    Mono8 the frame bytes are written verbatim with zero conversion. The heavy
    encoding happens once, after recording, via ffmpeg (or an OpenCV fallback).
    """

    def __init__(
        self,
        output_path: Path,
        width: int,
        height: int,
        fps: float,
        *,
        source_bits: int = 8,
        fourcc: str = "MJPG",
        keep_raw: bool = False,
    ) -> None:
        if cv2 is None:
            raise RuntimeError(
                "opencv-python is required for video capture. "
                "Install with: pip install opencv-python-headless"
            )

        self.output_path = Path(output_path).expanduser().resolve()
        if self.output_path.suffix.lower() not in {".avi", ".mp4"}:
            self.output_path = self.output_path.with_suffix(".avi")
        self.raw_path = self.output_path.with_suffix(".raw")

        self.width = width
        self.height = height
        self.fps = max(fps, 0.001)
        self.source_bits = source_bits
        self._fourcc = fourcc
        self.keep_raw = keep_raw
        self._frame_count = 0
        self._codec_fourcc = fourcc
        self._opened = False
        self._file = None

    def _open_for_frame(self, width: int, height: int) -> None:
        if self._opened:
            if width != self.width or height != self.height:
                raise ValueError(
                    f"Frame size changed from ({self.width}, {self.height}) "
                    f"to ({width}, {height}) during recording"
                )
            return

        self.width = width
        self.height = height
        self.raw_path.parent.mkdir(parents=True, exist_ok=True)
        # Buffered binary stream; OS page cache absorbs the sequential writes.
        self._file = open(self.raw_path, "wb", buffering=1024 * 1024)
        self._opened = True

    def write_frame_raw(self, raw: bytes, width: int, height: int, pitch_bytes: int) -> None:
        self._open_for_frame(width, height)

        if self.source_bits <= 8 and pitch_bytes == width:
            # Already contiguous Mono8 — write the buffer verbatim (no copy).
            self._file.write(raw[: width * height])
        else:
            gray = raw_bytes_to_gray8(raw, width, height, pitch_bytes, source_bits=self.source_bits)
            self._file.write(memoryview(gray))
        self._frame_count += 1

    def write_frame_array(self, frame: np.ndarray) -> None:
        gray = frame_to_gray8(frame)
        self._open_for_frame(gray.shape[1], gray.shape[0])
        self._file.write(memoryview(np.ascontiguousarray(gray)))
        self._frame_count += 1

    @property
    def frame_count(self) -> int:
        return self._frame_count

    def _convert_with_ffmpeg(self, ffmpeg: str) -> bool:
        cmd = [
            ffmpeg,
            "-y",
            "-f",
            "rawvideo",
            "-pixel_format",
            "gray",
            "-video_size",
            f"{self.width}x{self.height}",
            "-framerate",
            f"{self.fps:g}",
            "-i",
            str(self.raw_path),
            "-c:v",
            "mjpeg",
            "-q:v",
            "2",
            "-pix_fmt",
            "yuvj420p",
            str(self.output_path),
        ]
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=False,
                # The windowed Windows app has no console: without this flag
                # Windows opens a terminal window for ffmpeg.
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            return False
        if proc.returncode != 0 or not self.output_path.is_file():
            return False
        self._codec_fourcc = "MJPG"
        return True

    def _convert_with_opencv(self) -> bool:
        frame_size = self.width * self.height
        writer = cv2.VideoWriter(
            str(self.output_path),
            _fourcc_from_chars(self._fourcc),
            self.fps,
            (self.width, self.height),
            True,
        )
        if not writer.isOpened():
            writer.release()
            return False
        try:
            with open(self.raw_path, "rb") as raw_file:
                while True:
                    chunk = raw_file.read(frame_size)
                    if len(chunk) < frame_size:
                        break
                    gray = np.frombuffer(chunk, dtype=np.uint8).reshape(self.height, self.width)
                    writer.write(cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR))
        finally:
            writer.release()
        self._codec_fourcc = self._fourcc
        return self.output_path.is_file()

    def close(self) -> VideoCaptureResult:
        if self._file is not None:
            self._file.flush()
            self._file.close()
            self._file = None

        converted = False
        if self._opened and self._frame_count > 0:
            ffmpeg = _resolve_ffmpeg()
            if ffmpeg:
                converted = self._convert_with_ffmpeg(ffmpeg)
            if not converted:
                converted = self._convert_with_opencv()

        if converted and not self.keep_raw:
            try:
                self.raw_path.unlink(missing_ok=True)
            except Exception:
                pass

        if converted:
            result_path = self.output_path
            source_type: SourceDataType = "video"
        else:
            # Conversion failed (or no frames): keep the raw file as the result.
            result_path = self.raw_path
            source_type = "video"

        return VideoCaptureResult(
            path=result_path,
            source_data_type=source_type,
            frame_count=self._frame_count,
            width=self.width,
            height=self.height,
            fps=self.fps,
            bits_per_pixel=8,
            codec_fourcc=self._codec_fourcc,
            pixel_layout="gray8_mjpg",
        )


class Mono16VideoWriter:
    """Writes lossless packed Mono16 into AVI for OpenCV VideoCapture."""

    def __init__(self, output_path: Path, width: int, height: int, fps: float) -> None:
        if cv2 is None:
            raise RuntimeError(
                "opencv-python is required for video capture. "
                "Install with: pip install opencv-python-headless"
            )

        self.output_path = Path(output_path).expanduser().resolve()
        if self.output_path.suffix.lower() not in {".avi", ".mp4"}:
            self.output_path = self.output_path.with_suffix(".avi")

        self.width = width
        self.height = height
        self.fps = max(fps, 0.001)
        self._frame_count = 0
        self._ffmpeg_proc: subprocess.Popen | None = None
        self._png_dir: Path | None = None
        self._cv_writer = None
        self._codec_fourcc = "FFV1"
        self._opened = False

    def _open_for_frame(self, width: int, height: int) -> None:
        if self._opened:
            if width != self.width or height != self.height:
                raise ValueError(
                    f"Frame size changed from ({self.width}, {self.height}) "
                    f"to ({width}, {height}) during recording"
                )
            return

        self.width = width
        self.height = height
        self.output_path.parent.mkdir(parents=True, exist_ok=True)

        ffmpeg = _resolve_ffmpeg()
        if ffmpeg:
            self._start_ffmpeg(ffmpeg)
        if self._ffmpeg_proc is None:
            self._start_opencv_writer()
        if (self._cv_writer is None or not self._cv_writer.isOpened()) and self._ffmpeg_proc is None:
            self._png_dir = self.output_path.parent / f"{self.output_path.stem}_frames"
            self._png_dir.mkdir(parents=True, exist_ok=True)

        self._opened = True

    def _start_opencv_writer(self) -> None:
        for fourcc_chars in _OPENCV_PACKED_FOURCCS:
            writer = cv2.VideoWriter(
                str(self.output_path),
                _fourcc_from_chars(fourcc_chars),
                self.fps,
                (self.width, self.height),
                True,
            )
            if writer.isOpened():
                self._cv_writer = writer
                self._codec_fourcc = fourcc_chars
                return
            writer.release()
        self._cv_writer = None

    def _start_ffmpeg(self, ffmpeg: str) -> None:
        cmd = [
            ffmpeg,
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{self.width}x{self.height}",
            "-r",
            f"{self.fps:g}",
            "-i",
            "pipe:0",
            "-c:v",
            "ffv1",
            "-pix_fmt",
            "bgr0",
            str(self.output_path),
        ]
        self._ffmpeg_proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            bufsize=1024 * 1024,
            # Without it Windows shows a terminal for the whole recording.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._codec_fourcc = "FFV1"

    def _write_packed(self, packed: np.ndarray) -> None:
        if self._ffmpeg_proc and self._ffmpeg_proc.stdin:
            self._ffmpeg_proc.stdin.write(memoryview(packed))
        elif self._png_dir is not None:
            cv2.imwrite(
                str(self._png_dir / f"{self._frame_count:06d}.png"),
                unpack_mono16_from_bgr(packed),
            )
        elif self._cv_writer is not None:
            self._cv_writer.write(packed)
        else:
            raise RuntimeError("Video writer is not initialized")

    def write_frame_array(self, frame: np.ndarray) -> None:
        if frame.dtype != np.uint16:
            frame = frame.astype(np.uint16)
        self._open_for_frame(frame.shape[1], frame.shape[0])
        self._write_packed(pack_mono16_to_bgr(frame))
        self._frame_count += 1

    def write_frame_raw(self, raw: bytes, width: int, height: int, pitch_bytes: int) -> None:
        self._open_for_frame(width, height)
        packed = raw_bytes_to_packed_bgr(raw, width, height, pitch_bytes)
        self._write_packed(packed)
        self._frame_count += 1

    @property
    def frame_count(self) -> int:
        return self._frame_count

    def close(self) -> VideoCaptureResult:
        if self._ffmpeg_proc:
            if self._ffmpeg_proc.stdin:
                self._ffmpeg_proc.stdin.close()
            self._ffmpeg_proc.wait(timeout=120)
            result_path = self.output_path
            source_type: SourceDataType = "video"
        elif self._png_dir is not None:
            result_path = self._png_dir
            source_type = "images"
        else:
            if self._cv_writer is not None:
                self._cv_writer.release()
            result_path = self.output_path
            source_type = "video"

        return VideoCaptureResult(
            path=result_path,
            source_data_type=source_type,
            frame_count=self._frame_count,
            width=self.width,
            height=self.height,
            fps=self.fps,
            bits_per_pixel=16,
            codec_fourcc=self._codec_fourcc,
            pixel_layout="packed_mono16_bgr" if source_type == "video" else "mono16_png",
        )


def create_scan_video_writer(
    output_path: Path,
    width: int,
    height: int,
    fps: float,
    *,
    pixel_format: str,
) -> Gray8VideoWriter | Mono16VideoWriter:
    if is_mono16_pixel_format(pixel_format):
        return Mono16VideoWriter(output_path, width, height, fps)
    return Gray8VideoWriter(output_path, width, height, fps, source_bits=8)


def extract_mono16_video_to_png_frames(
    video_path: Path,
    output_dir: Path | None = None,
) -> Path:
    if cv2 is None:
        raise RuntimeError("opencv-python is required for frame extraction")

    video_path = Path(video_path).expanduser().resolve()
    if output_dir is None:
        output_dir = video_path.parent / f"{video_path.stem}_frames"
    output_dir = Path(output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open video for frame extraction: {video_path}")

    frame_index = 0
    try:
        while True:
            ret, frame = cap.read()
            if not ret:
                break
            mono = video_frame_to_mono(frame)
            if mono.dtype != np.uint16:
                mono = mono.astype(np.uint16)
            cv2.imwrite(str(output_dir / f"{frame_index + 1:06d}.png"), mono)
            frame_index += 1
    finally:
        cap.release()

    if frame_index == 0:
        raise RuntimeError(f"No frames extracted from {video_path}")
    return output_dir


def finalize_mono16_capture_result(
    video_result: VideoCaptureResult,
    *,
    avi_path: Path,
) -> VideoCaptureResult:
    """Extract uint16 PNG frames from a Mono16 AVI for HSBuilder image builds."""
    if video_result.source_data_type == "images":
        return video_result

    frames_dir = Path(avi_path).parent / f"{Path(avi_path).stem}_frames"
    frames_dir = extract_mono16_video_to_png_frames(video_result.path, frames_dir)
    return VideoCaptureResult(
        path=frames_dir,
        source_data_type="images",
        frame_count=video_result.frame_count,
        width=video_result.width,
        height=video_result.height,
        fps=video_result.fps,
        bits_per_pixel=16,
        codec_fourcc=video_result.codec_fourcc,
        pixel_layout="mono16_png",
    )


class Gray8VideoWriter:
    """Write Mono8 as H.264 AVI using the bundled FFmpeg encoder."""

    def __init__(
        self,
        output_path: Path,
        width: int,
        height: int,
        fps: float,
        *,
        source_bits: int = 8,
        fourcc: str = "H264",
    ) -> None:
        if cv2 is None:
            raise RuntimeError(
                "opencv-python is required for video capture. "
                "Install with: pip install opencv-python-headless"
            )

        self.output_path = Path(output_path).expanduser().resolve()
        if self.output_path.suffix.lower() not in {".avi", ".mp4"}:
            self.output_path = self.output_path.with_suffix(".avi")

        self.width = width
        self.height = height
        self.fps = max(fps, 0.001)
        self.source_bits = source_bits
        self._fourcc = fourcc
        self._frame_count = 0
        self._cv_writer = None
        self._ffmpeg_proc: subprocess.Popen | None = None
        self._ffmpeg_errors = None
        self._closed = False
        self._png_dir: Path | None = None
        self._codec_fourcc = fourcc
        self._opened = False

    def _open_for_frame(self, width: int, height: int) -> None:
        if self._opened:
            if width != self.width or height != self.height:
                raise ValueError(
                    f"Frame size changed from ({self.width}, {self.height}) "
                    f"to ({width}, {height}) during recording"
                )
            return

        self.width = width
        self.height = height
        self.output_path.parent.mkdir(parents=True, exist_ok=True)

        if self._fourcc == "H264":
            ffmpeg = _resolve_ffmpeg()
            if not ffmpeg:
                raise RuntimeError("Для записи AVI H.264 требуется FFmpeg.")
            self._ffmpeg_errors = TemporaryFile()
            try:
                self._ffmpeg_proc = subprocess.Popen(
                    [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror", "-y",
                     "-f", "rawvideo", "-pixel_format", "gray", "-video_size", f"{width}x{height}",
                     "-framerate", f"{self.fps:g}", "-i", "pipe:0", "-an",
                     "-c:v", "libx264rgb", "-preset", "veryfast", "-crf", "18",
                     "-tune", "zerolatency", "-bf", "0",
                     # RGB avoids OpenCV YUV conversion artifacts at odd ROI dimensions.
                     "-pix_fmt", "bgr24", "-vtag", "H264", "-f", "avi", str(self.output_path)],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self._ffmpeg_errors,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except BaseException:
                self._ffmpeg_errors.close()
                self._ffmpeg_errors = None
                raise
            self._opened = True
            return

        writer = cv2.VideoWriter(
            str(self.output_path),
            _fourcc_from_chars(self._fourcc),
            self.fps,
            (self.width, self.height),
            True,
        )
        if writer.isOpened():
            self._cv_writer = writer
            self._codec_fourcc = self._fourcc
        else:
            writer.release()
            self._png_dir = self.output_path.parent / f"{self.output_path.stem}_frames"
            self._png_dir.mkdir(parents=True, exist_ok=True)

        self._opened = True

    def _write_gray(self, gray: np.ndarray) -> None:
        if self._ffmpeg_proc is not None:
            try:
                self._ffmpeg_proc.stdin.write(memoryview(np.ascontiguousarray(gray)))
            except (BrokenPipeError, OSError) as exc:
                raise RuntimeError("Ошибка записи AVI H.264; проверьте место на диске и доступность кодека.") from exc
        elif self._cv_writer is not None:
            self._cv_writer.write(cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR))
        elif self._png_dir is not None:
            cv2.imwrite(str(self._png_dir / f"{self._frame_count:06d}.png"), gray)
        else:
            raise RuntimeError("Video writer is not initialized")

    def write_frame_array(self, frame: np.ndarray) -> None:
        gray = frame_to_gray8(frame)
        self._open_for_frame(gray.shape[1], gray.shape[0])
        self._write_gray(gray)
        self._frame_count += 1

    def write_frame_raw(self, raw: bytes, width: int, height: int, pitch_bytes: int) -> None:
        self._open_for_frame(width, height)
        gray = raw_bytes_to_gray8(raw, width, height, pitch_bytes, source_bits=self.source_bits)
        self._write_gray(gray)
        self._frame_count += 1

    @property
    def frame_count(self) -> int:
        return self._frame_count

    def close(self) -> VideoCaptureResult:
        if self._closed:
            raise RuntimeError("Запись AVI уже закрыта.")
        self._closed = True
        if self._ffmpeg_proc is not None:
            process = self._ffmpeg_proc
            try:
                try:
                    process.stdin.close()
                except BrokenPipeError:
                    pass  # Report the encoder's own error after it exits.
                try:
                    returncode = process.wait(timeout=120)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    raise RuntimeError("Превышено время завершения записи AVI H.264.")
                if returncode or not self.output_path.is_file() or not self.output_path.stat().st_size:
                    self._ffmpeg_errors.seek(0)
                    error = self._ffmpeg_errors.read().decode("utf-8", errors="replace").strip()
                    raise RuntimeError(f"Не удалось сохранить AVI H.264. {error}".strip())
            except BaseException:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                self.output_path.unlink(missing_ok=True)
                raise
            finally:
                self._ffmpeg_errors.close()
                self._ffmpeg_errors = None
                self._ffmpeg_proc = None
        if self._png_dir is not None:
            result_path = self._png_dir
            source_type: SourceDataType = "images"
        else:
            if self._cv_writer is not None:
                self._cv_writer.release()
            result_path = self.output_path
            source_type = "video"

        return VideoCaptureResult(
            path=result_path,
            source_data_type=source_type,
            frame_count=self._frame_count,
            width=self.width,
            height=self.height,
            fps=self.fps,
            bits_per_pixel=8,
            codec_fourcc=self._codec_fourcc,
            pixel_layout="gray8_h264" if self._fourcc == "H264" else "gray8_mjpg",
        )
