from __future__ import annotations

from pathlib import Path
import time

from .build_metadata import build_metadata_path_for_source, resolve_hsi_build_metadata
from .modes import CaptureMode
from .roi import SensorRoi
from .scan_settings import ScanCaptureSettings, is_mono16_pixel_format
from .spectral_calibration import CaptureGeometry
from .video_writer import VideoCaptureResult, finalize_mono16_capture_result


def finalize_scan_capture_output(
    video_result: VideoCaptureResult,
    *,
    avi_path: Path,
    settings: ScanCaptureSettings,
    active_mode: CaptureMode,
    calibration_dir: Path | None,
    applied_roi: SensorRoi | None = None,
    camera_serial: str | None = None,
    observed_settings: dict | None = None,
) -> tuple[VideoCaptureResult, Path]:
    """Write the build-params sidecar.

    ``applied_roi`` is the ROI the camera reported back (offsets in sensor
    pixels, size in output pixels); it pins the captured rows to sensor rows
    for the spectral calibration.
    """
    processing_started = time.monotonic()
    diagnostics = dict(video_result.diagnostics)
    avi_path = Path(avi_path)
    source_video_path: str | None = None

    if is_mono16_pixel_format(settings.pixel_format) and settings.recording_format != "mkv" and not settings.keep_frame_timestamps:
        if video_result.source_data_type == "video":
            source_video_path = str(video_result.path)
            video_result = finalize_mono16_capture_result(video_result, avi_path=avi_path)
        elif video_result.source_data_type != "raw" and avi_path.is_file():
            source_video_path = str(avi_path)
    elif video_result.source_data_type == "video":
        source_video_path = str(video_result.path)

    diagnostics.update(
        actual_format={"raw": "raw", "video": settings.recording_format, "images": "png"}[video_result.source_data_type],
        actual_codec=video_result.codec_fourcc,
        pixel_layout=video_result.pixel_layout,
        processing_elapsed_s=time.monotonic() - processing_started,
    )
    video_result.diagnostics = diagnostics
    meta_path = build_metadata_path_for_source(avi_path)
    binning_vertical = int(settings.binning.vertical)
    if applied_roi is not None:
        geometry = CaptureGeometry.from_applied_roi(applied_roi, binning_vertical)
    else:
        geometry = CaptureGeometry.from_requested(settings.roi, binning_vertical, video_result.height)
    build_meta = resolve_hsi_build_metadata(
        calibration_dir,
        frame_orientation=settings.frame_orientation,  # type: ignore[arg-type]
        capture_geometry=geometry,
        frame_width=video_result.width,
    )
    observed = observed_settings or {}
    build_meta.write_json(
        meta_path,
        capture_settings={
            "exposure_us": observed.get("exposure_us", settings.exposure_us),
            "pixel_format": settings.pixel_format,
            "gain_db": observed.get("gain_db", settings.gain_db),
            "camera_serial": camera_serial,
            "parameter_readback": {
                "exposure_us": "exposure_us" in observed,
                "gain_db": "gain_db" in observed,
            },
            "binning": {
                "horizontal": settings.binning.horizontal,
                "vertical": settings.binning.vertical,
            },
            "mode": active_mode.as_string(),
            "sensor_roi": {
                "offset_x": applied_roi.offset_x, "offset_y": applied_roi.offset_y,
                "width": applied_roi.width, "height": applied_roi.height,
            } if applied_roi else None,
            "calibration_profile": calibration_dir.name if calibration_dir else None,
            "video_width": video_result.width,
            "video_height": video_result.height,
            "frame_count": video_result.frame_count,
            "fps": video_result.fps,
            "codec_fourcc": video_result.codec_fourcc,
            "bits_per_pixel": video_result.bits_per_pixel,
            "pixel_layout": video_result.pixel_layout,
            "source_video_path": source_video_path,
            "hsi_source_path": str(video_result.path),
            "hsi_source_data_type": video_result.source_data_type,
            "sensor_offset_y": geometry.offset_y,
            "recording_format": settings.recording_format,
            "diagnostics": diagnostics,
            # The recording controller replaces this marker with the scan result.
            # Until motion bounds are available, assembly must reject the pass.
            **({"zifon_scan": {}} if settings.keep_frame_timestamps else {}),
        },
    )
    return video_result, meta_path
