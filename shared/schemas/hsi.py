from __future__ import annotations

import base64
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class Roi(BaseModel):
    x: int = 0
    y: int = 0
    width: int
    height: int


class WhiteRoi(BaseModel):
    """Rectangle on the unrotated, motion-trimmed quicklook, in pixels.

    X is across the slit and Y along the pass. A partial-width rectangle
    limits the output cube to the supported samples along the entire pass.
    """

    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    threshold: int = Field(0, ge=0, le=255, description="Minimum preview brightness used to draw the selection")
    mask: str | None = Field(None, description="Selected pixels, row-major packed bits (MSB first), Base64")

    @model_validator(mode="after")
    def check_mask(self):
        if self.mask is not None:
            if len(base64.b64decode(self.mask, validate=True)) != (self.width * self.height + 7) // 8:
                raise ValueError("Размер маски белого эталона не совпадает с областью")
        elif self.threshold:
            raise ValueError("Для порога яркости передайте маску выбранных пикселей")
        return self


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
    white_roi: WhiteRoi | None = None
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
        0.99, gt=0, le=1.2, description="Reference panel factor assumed constant over wavelengths"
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
    def _exclusive_references(self):
        if self.dark_current_path is not None and self.dark_current_profile is not None:
            raise ValueError("Выберите либо запись тёмного тока, либо сохранённый профиль")
        if self.white_roi is not None and (self.white_lines is not None or self.white_reference_path or self.white_from_scene):
            raise ValueError("Область белого эталона нельзя совмещать с другим источником белого")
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


class RawClipping(BaseModel):
    """Detector samples at full scale in the raw scan (before dark and white).

    A clipped sample has lost its true value; no correction brings it back,
    and in a reflectance cube it reads too low. Counted over every recorded
    line and the cube's spectral bands (services/hsi/quality.py: raw_clipping).
    """

    peak: int = Field(description="Highest raw value in the scan")
    full_scale: int = Field(description="Largest value of the sample type (65535 for 16 bit)")
    threshold: int = Field(description="A sample counts as clipped at or above this value (99 % of full scale)")
    clipped_pixels: int = Field(description="Line x sample positions with at least one clipped band")
    pixels: int = Field(description="All line x sample positions")
    clipped_range_nm: list[float] | None = Field(None, description="Shortest and longest clipped wavelength")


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
    raw_clipping: RawClipping | None = None
    suggested_white_lines: list[int] | None = Field(
        None, description="Automatic PTFE range [start, end), or None when no clean strip was found"
    )


class HsiInfo(BaseModel):
    hsi_id: str
    hsi_path: str
    hdr_path: str | None = None
    revision: str | None = Field(
        None, description="Changes when the cube or its header is rewritten (same name, new build)"
    )
    output_format: str = "tiff"
    bands: int
    width: int
    height: int
    wavelengths_nm: list[float] = Field(default_factory=list)
    reflectance_scale_factor: float | None = Field(
        None, description="Set for reflectance cubes: value / factor = reflectance"
    )
    white_reference_lines: int | None = None
    white_roi: WhiteRoi | None = None
    white_reflectance: float | None = None
    motion_frames: list[int] | None = None
    illumination_range: list[float] | None = None
    stray_light_floor: float | None = Field(None, description="Median subtracted stray light, raw units")
    illumination_fit_rms: float | None = None
    raw_clipping: RawClipping | None = None


ReviewState = Literal["ok", "warn", "bad", "unknown"]


class ReviewFact(BaseModel):
    label: str
    value: str


class ReviewSection(BaseModel):
    """One part of where a cube came from, with its check (services/hsi/review.py).

    ``state`` is None for plain facts (the cube itself); otherwise the check
    result, and ``value`` says it in a few words. The review screen shows each
    section once, so a value appears in one place only.
    """

    id: Literal["cube", "scan", "sensor", "dark", "white", "spectral"]
    title: str
    state: ReviewState | None = None
    value: str | None = None
    detail: str | None = None
    facts: list[ReviewFact] = Field(default_factory=list)


class HsiReview(BaseModel):
    hsi: HsiInfo
    sections: list[ReviewSection]
    white_roi: WhiteRoi | None = None
    ptfe_lines: list[list[int]] | None = Field(
        None, description="White-reference lines as [start, end) runs, cube line numbers"
    )
    ptfe_spectrum: list[float] | None = Field(
        None, description="Mean PTFE reflectance per band (same order as hsi.wavelengths_nm)"
    )
    ptfe_window_nm: list[float] | None = Field(
        None, description="Wavelengths over which the panel evenness is judged; outside, the lamp is weak"
    )
    session_id: str | None = None
    scan_id: str | None = None
    build_job_id: str | None = None


class HsiSpectrum(BaseModel):
    x: int = Field(description="Sample (across the slit)")
    y: int = Field(description="Line (along the pass)")
    radius: int = Field(description="Mean over a (2r+1) x (2r+1) window, clipped at the edges")
    pixels: int
    wavelengths_nm: list[float]
    mean: list[float]
    std: list[float]
    unit: Literal["reflectance", "counts"]
    revision: str | None = Field(None, description="Cube revision the values were read from (HsiInfo.revision)")


ExportPartId = Literal["cube", "raw", "dark", "images", "report"]
CubeExportFormat = Literal["tiff", "envi", "both"]


class ExportPart(BaseModel):
    id: ExportPartId
    available: bool
    size_bytes: int | None = Field(None, description="None when only known after writing (small generated files)")
    files: int = 0
    reason: str | None = Field(None, description="Why the part is unavailable")


class ExportPlan(BaseModel):
    """What GET /hsi/{id}/export.zip can include (services/hsi/export.py)."""

    hsi_id: str
    native_format: Literal["tiff", "envi"]
    cube_sizes: dict[str, int] = Field(description="Cube size per format; the other one is converted on export")
    parts: list[ExportPart]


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
