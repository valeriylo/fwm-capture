from __future__ import annotations

from pydantic import BaseModel, Field

from shared.schemas.hsi import Binning, Roi


class RecordingConfig(BaseModel):
    exposure_us: float = Field(..., gt=0)
    pixel_format: str = "mono8"
    gain_db: float | None = Field(None, description="Manual gain in dB")
    mode: str | None = Field(
        None,
        description="WIDTHxHEIGHT@FPS; null = maximum sensor resolution",
    )
    binning: Binning = Field(default_factory=Binning)
    roi: Roi | None = None
    max_duration_s: float | None = Field(None, description="None = manual stop only")
    output_name: str | None = None
    calibration_profile: str = "default"
    frame_orientation: str = Field("h", pattern="^[hv]$")


class RecordingStatus(BaseModel):
    recording_id: str
    status: str
    elapsed_s: float = 0.0
    frame_count: int = 0
    duration_s: float | None = None
    file_path: str | None = None
    metadata_path: str | None = None
    source_data_type: str | None = None
    error: str | None = None
    started_at: str | None = None
    camera_start_timestamp: str | None = None
    camera_first_frame_timestamp: str | None = None
    camera_last_frame_timestamp: str | None = None
    requested_fps: float | None = None
    applied_fps: float | None = None
    measured_fps: float | None = None
    frame_number_gaps: int | None = None
