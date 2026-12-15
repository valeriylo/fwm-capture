from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator


class Roi(BaseModel):
    x: int = 0
    y: int = 0
    width: int
    height: int


class Binning(BaseModel):
    horizontal: int = Field(1, ge=1, le=2, description="BinningHorizontal GenICam factor")
    vertical: int = Field(1, ge=1, le=2, description="BinningVertical GenICam factor")


class BuildParams(BaseModel):
    source_path: str = Field(description="RAW recording, MKV/AVI/MP4 video, or image directory")
    metadata_path: str | None = Field(
        None,
        description=(
            "Path to build_params JSON (local push-broom builder); auto-detected from source stem if omitted. "
            "RAW recordings also require .raw.json and .raw.frames. Zyfon MKV/AVI requires .mkv.frames/.avi.frames."
        ),
    )
    data_source: str | None = Field(
        None,
        description="raw | video | images; auto-detected from source path if omitted",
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
            "Optional RAW or MKV/AVI/MP4 recording made with the shutter closed. Its frames use the scan's "
            "ROI and spectral grid, are averaged and subtracted from every line of the built cube. "
            "Keep the dark recording's own capture/build sidecars; signal depth and geometry must match."
        ),
    )
    dark_current_profile: str | None = Field(
        None, description="Saved native dark-current profile ID; exclusive with dark_current_path",
    )
    white_from_scene: bool = Field(
        False,
        description=(
            "White reference from the scan itself: lines that show only the PTFE "
            "panel across the whole slit line. Output becomes reflectance."
        ),
    )
    white_lines: tuple[int, int] | None = Field(
        None,
        description="White reference = these cube lines [start, end) of the scan (after motion trim)",
    )
    white_reference_path: str | None = Field(
        None,
        description="White reference = mean of a separate PTFE recording made with the scan's settings",
    )
    illumination_field: bool = Field(
        True,
        description=(
            "With white_from_scene/white_lines: fit a smooth light map to every PTFE pixel of "
            "the scan and divide it out (fixed lamp, moving camera: light changes along the pass)"
        ),
    )
    stray_light_correction: bool = Field(
        True,
        description=(
            "With a dark recording: subtract the scattered-light floor measured on frame rows "
            "just past the short-wavelength end (no first-order light reaches them)"
        ),
    )
    white_reflectance: float = Field(
        0.99, gt=0, le=1.2, description="Reflectance of the white panel (PTFE ≈ 0.99)"
    )
    trim_to_motion: bool = Field(
        True,
        description="Keep only lines recorded while the stage moved (drop pre/post-roll)",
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

    @model_validator(mode="after")
    def _exclusive_dark_current(self):
        if self.dark_current_path is not None and self.dark_current_profile is not None:
            raise ValueError("Выберите либо запись тёмного тока, либо сохранённый профиль")
        return self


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
    # "cube": a saved HSI (result at /build/{id}/result);
    # "quicklook": stage 1 of the two-stage build (result at /quicklook/{id}).
    kind: Literal["cube", "quicklook"] = "cube"


class QuicklookInfo(BaseModel):
    """Stage 1 of the two-stage build: raw minus dark, for checking and marking PTFE.

    Line numbers are cube lines after the motion trim, the same numbering
    ``BuildParams.white_lines`` uses in stage 2.
    """

    source_path: str
    image_path: str = Field(description="8-bit PNG, lines down x samples across")
    lines: int
    samples: int
    bands: int
    wavelength_range_nm: list[float] | None = None
    dark_subtracted: bool
    motion_frames: list[int] | None = None
    white_fraction: list[float] = Field(
        description="Per line: share of samples at the white-panel level (1.0 = only PTFE)"
    )
    white_fraction_threshold: float = Field(description="A line counts as PTFE at or above this share")
    min_white_lines: int = Field(description="The reflectance build needs at least this many PTFE lines")
    suggested_white_lines: list[int] | None = Field(
        None, description="Automatic PTFE range [start, end), or None when no clean strip was found"
    )


class HsiInfo(BaseModel):
    hsi_id: str
    hsi_path: str
    hdr_path: str | None = None
    output_format: str = "tiff"
    bands: int
    width: int
    height: int
    wavelengths_nm: list[float] = Field(default_factory=list)
    reflectance_scale_factor: float | None = Field(
        None, description="Set for reflectance cubes: value / factor = reflectance"
    )
    white_reference_lines: int | None = None
    motion_frames: list[int] | None = None
    illumination_range: list[float] | None = None
    stray_light_floor: float | None = Field(None, description="Median subtracted stray light, raw units")
    illumination_fit_rms: float | None = None


class ExportRequest(BaseModel):
    format: str
    include_sidecars: bool = True
    bands: str = "all"


class ExportResult(BaseModel):
    export_path: str
    sidecar_paths: list[str] = Field(default_factory=list)


class RgbSynthesisRequest(BaseModel):
    """Colour image of a cube (services/hsi/rgb.py; "simplified" is services/hsi/color.py).

    - ``natural``: true colour through the CIE 1931 colour-matching functions.
    - ``wavelengths``: R, G, B = mean of the bands within ±window/2 of ``wavelengths_nm``.
    - ``bands``: R, G, B = the bands with these indices.
    - ``simplified``: the legacy CSBS preview, unchanged (500/550/650 nm in
      R/G/B order, one global min/max). Kept for compatibility only.

    Except ``simplified``, reflectance cubes use a fixed scale (reflectance 1
    = white) and raw cubes a per-channel 99.5th percentile; ``brightness``
    multiplies before the sRGB curve.
    """

    mode: Literal["simplified", "bands", "natural", "wavelengths"] = "simplified"
    r_band: int | None = None
    g_band: int | None = None
    b_band: int | None = None
    wavelengths_nm: list[float] | None = Field(
        None, min_length=3, max_length=3, description="wavelengths mode: R, G, B centres in nm"
    )
    window_nm: float = Field(10.0, ge=0, le=100, description="wavelengths mode: band window per channel")
    brightness: float = Field(1.0, gt=0, le=16, description="Multiplier before the sRGB curve")


class RgbPresetInfo(BaseModel):
    id: str
    label: str
    mode: Literal["natural", "wavelengths"]
    wavelengths_nm: list[float] | None = None
    description: str = ""
