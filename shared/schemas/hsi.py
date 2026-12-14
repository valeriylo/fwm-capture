from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Roi(BaseModel):
    x: int = 0
    y: int = 0
    width: int
    height: int


class Binning(BaseModel):
    horizontal: int = Field(1, ge=1, le=2, description="BinningHorizontal GenICam factor")
    vertical: int = Field(1, ge=1, le=2, description="BinningVertical GenICam factor")


class BuildParams(BaseModel):
    source_path: str
    metadata_path: str | None = Field(
        None,
        description="Path to build_params JSON (hs.load_build_metadata); auto-detected from source stem if omitted",
    )
    data_source: str | None = Field(
        None,
        description="video | images; auto-detected from source path if omitted",
    )
    calibration_profile: str = "default"
    output_name: str | None = None
    output_format: Literal["tiff", "envi"] = Field(
        "tiff",
        description="Output cube format: GeoTIFF-like TIFF or ENVI (dat + hdr)",
    )
    wavelengths_nm: list[float] | None = None
    dark_current_path: str | None = Field(
        None,
        description=(
            "Optional AVI recorded with the shutter closed. Its frames are "
            "averaged and subtracted from every line of the built cube."
        ),
    )
    roi_y_start: int | None = Field(
        None,
        ge=0,
        description=(
            "Build-time ROI: first row (Y) of the captured frame to keep as "
            "spectral bands. None = use calibration ROI."
        ),
    )
    roi_y_end: int | None = Field(
        None,
        ge=1,
        description="Build-time ROI: last row (Y, exclusive) of the captured frame.",
    )


class SpectralLaserCalibrationRequest(BaseModel):
    """Fit the wavelength scale from a recording of a laser line.

    The recording may hold the laser still on the slit line (static) or sweep
    the slit over the laser spot during a slider pass.
    """

    source_path: str
    laser_nm: float = Field(532.0, gt=200, le=1200)
    range_nm: tuple[float, float] = (400.0, 1000.0)
    sensor_offset_y: int | None = Field(
        None,
        ge=0,
        description="First sensor row of the recorded frames; read from the recording metadata if omitted",
    )
    binning_vertical: int | None = Field(None, ge=1, le=2)
    save: bool = True


class BuildPreset(BaseModel):
    id: str
    name: str
    description: str | None = None


class CalibrationProfileInfo(BaseModel):
    name: str
    description: str | None = None
    roi: Roi | None = None
    wavelength_count: int | None = None


class BuildJobStatus(BaseModel):
    job_id: str
    status: str
    progress: float = 0.0
    stage: str | None = None
    message: str | None = None
    error: str | None = None


class HsiInfo(BaseModel):
    hsi_id: str
    hsi_path: str
    hdr_path: str | None = None
    output_format: str = "tiff"
    bands: int
    width: int
    height: int
    wavelengths_nm: list[float] = Field(default_factory=list)


class ExportRequest(BaseModel):
    format: str
    include_sidecars: bool = True
    bands: str = "all"


class ExportResult(BaseModel):
    export_path: str
    sidecar_paths: list[str] = Field(default_factory=list)


class RgbSynthesisRequest(BaseModel):
    mode: Literal["simplified", "bands"] = "simplified"
    r_band: int | None = None
    g_band: int | None = None
    b_band: int | None = None
