from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from shared.schemas.hsi import Binning, Roi


class ZifonScanConfig(BaseModel):
    direction: Literal["right"] = "right"
    speed: int = Field(ge=1, le=8, strict=True)
    angle_deg: float = Field(ge=0.5, le=180, multiple_of=0.1, allow_inf_nan=False, strict=True)
    center_h: float | None = Field(None, ge=1, le=358.9, allow_inf_nan=False)

    @model_validator(mode="after")
    def centered_range(self):
        if self.center_h is not None and (self.angle_deg < 2 or abs(self.angle_deg*5-round(self.angle_deg*5)) > 1e-6):
            raise ValueError("Для центра кадра задайте угол 2–180° с шагом 0,2°.")
        return self


class RecordingConfig(BaseModel):
    exposure_us: float = Field(..., gt=0)
    pixel_format: str = "mono8"
    recording_format: Literal["raw", "avi", "mkv"] = "avi"
    gain_db: float | None = Field(None, description="Manual gain in dB")
    mode: str | None = Field(
        None,
        description="WIDTHxHEIGHT@FPS; null = maximum sensor resolution",
    )
    binning: Binning = Field(default_factory=Binning)
    roi: Roi | None = None
    max_duration_s: float | None = Field(None, description="None = manual stop only")
    output_name: str | None = None
    calibration_profile: str = "auto"
    frame_orientation: str = Field("h", pattern="^[hv]$")
    zifon_scan: ZifonScanConfig | None = None

    @model_validator(mode="after")
    def validate_zifon_scan(self):
        if self.zifon_scan and self.max_duration_s is not None:
            raise ValueError("Для съёмки с Zyfon выберите завершение по углу, без ограничения времени.")
        return self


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
    capture_elapsed_s: float | None = None
    processing_elapsed_s: float = 0.0
    diagnostics: dict[str, Any] | None = None
    zifon_scan: dict[str, Any] | None = None
