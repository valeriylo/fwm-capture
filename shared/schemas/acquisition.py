from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from shared.schemas.hsi import Binning, Roi, WhiteRoi
from shared.schemas.recording import RecordingConfig, RecordingStatus


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class StageMode(str, Enum):
    AUTOMATED = "automated"
    MANUAL = "manual"


class CaptureType(str, Enum):
    QUICK_SCAN = "quick_scan"
    DARK_REFERENCE = "dark_reference"
    WHITE_REFERENCE = "white_reference"
    CANDIDATE_VALIDATION = "candidate_validation"
    EXPERIMENTAL = "experimental"


class ScanState(str, Enum):
    PENDING = "pending"
    STAGE_UNAVAILABLE = "stage_unavailable"
    MOVING_TO_START = "moving_to_start"
    ARMING_CAMERA = "arming_camera"
    PRE_ROLL = "pre_roll"
    ACQUIRING = "acquiring"
    POST_ROLL = "post_roll"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


RecoveryAction = Literal["retry", "manual", "cancel"]


class ScanPlanRequest(BaseModel):
    # Explicit intent from the screen prevents a reconnect/disconnect race
    # from turning a manual recording into motion, or vice versa.
    stage_mode: StageMode | None = None
    # In this mode stage_speed is a cross-check, never a manual override.
    sync_from_setup: bool = False
    camera_settings: RecordingConfig
    capture_type: CaptureType = CaptureType.EXPERIMENTAL
    stage_start: float | None = None
    stage_end: float | None = None
    stage_speed: float | None = Field(
        None,
        gt=0,
        description="Raw controller speed command, not a calibrated physical velocity",
    )
    expected_duration_s: float | None = Field(None, gt=0)
    expected_frames: int | None = Field(None, gt=0)
    pre_roll_s: float = Field(0.25, ge=0, le=1)
    post_roll_s: float = Field(0.25, ge=0, le=1)


class ScanPlan(BaseModel):
    camera_settings: RecordingConfig
    capture_type: CaptureType
    stage_mode: StageMode
    stage_start: float | None = None
    stage_end: float | None = None
    stage_speed: float | None = None
    speed_selection: str = "not_applicable"
    expected_duration_s: float | None = None
    expected_frames: int | None = None
    pre_roll_s: float = 0.25
    post_roll_s: float = 0.25
    sync_strategy: str

    @model_validator(mode="after")
    def validate_automated_stage(self) -> "ScanPlan":
        if self.stage_mode == StageMode.AUTOMATED:
            missing = [
                name
                for name, value in (
                    ("stage_start", self.stage_start),
                    ("stage_end", self.stage_end),
                    ("stage_speed", self.stage_speed),
                )
                if value is None
            ]
            if missing:
                raise ValueError(
                    "Automated stage plan requires " + ", ".join(missing)
                )
            if self.stage_start == self.stage_end:
                raise ValueError("stage_start and stage_end must be different")
        return self


class CaptureFingerprint(BaseModel):
    """Camera settings a dark frame must share with a scan to be subtracted from it.

    The frame rate is not part of it: the dark level depends on exposure,
    gain and readout geometry, not on how often frames are taken.
    """

    exposure_us: float
    gain_db: float
    pixel_format: str
    binning: Binning = Field(default_factory=Binning)
    roi: Roi | None = None

    @classmethod
    def from_config(cls, config: RecordingConfig) -> "CaptureFingerprint":
        return cls(
            exposure_us=float(config.exposure_us),
            gain_db=float(config.gain_db or 0.0),
            pixel_format=config.pixel_format,
            binning=config.binning or Binning(),
            roi=config.roi,
        )

    def matches(self, other: "CaptureFingerprint") -> bool:
        # 1 % exposure and 0.05 dB gain absorb the camera's own rounding of the
        # requested values; anything larger changes the dark level measurably.
        return (
            abs(self.exposure_us - other.exposure_us) <= 0.01 * max(self.exposure_us, other.exposure_us)
            and abs(self.gain_db - other.gain_db) <= 0.05
            and self.pixel_format == other.pixel_format
            and self.binning == other.binning
            and self.roi == other.roi
        )


SessionDarkState = Literal["recording", "completed", "failed"]


class SessionDark(BaseModel):
    """Dark frame recorded once per session with the lens cap on.

    Every scan of the session with the same fingerprint gets it subtracted
    automatically; a scan with other settings needs a new dark.
    """

    state: SessionDarkState
    settings: CaptureFingerprint
    recording_id: str | None = None
    file_path: str | None = None
    frame_count: int = 0
    created_at: str = Field(default_factory=utc_now_iso)
    error: str | None = None
    previous: SessionDark | None = Field(
        None,
        description="The last completed dark, kept while a retake records and after it fails; "
        "dropped once the retake succeeds",
    )


class SessionDarkRequest(BaseModel):
    """Record the session dark. Settings default to the last auto-setup plan."""

    camera_settings: RecordingConfig | None = None
    frames: int = Field(35, ge=5, le=500, description="Frames to average")


class SessionBuildRequest(BaseModel):
    """Stage 2 of the two-stage build for a session scan.

    The session dark is subtracted automatically. Use ``white_roi`` in
    quicklook coordinates, or legacy ``white_lines`` [start, end).
    Omitting both retains automatic detection for legacy clients.
    """

    reflectance: bool = Field(True, description="False: raw minus dark only, no white reference needed")
    white_lines: tuple[int, int] | None = None
    white_roi: WhiteRoi | None = None
    white_reflectance: float = Field(0.99, gt=0, le=1.2)
    output_format: Literal["envi", "tiff"] = "envi"
    output_name: str | None = Field(None, description="Default: the scan's recording name")

    @model_validator(mode="after")
    def ordered_lines(self) -> "SessionBuildRequest":
        if self.white_roi is not None and (self.white_lines is not None or not self.reflectance):
            raise ValueError("Выберите область белого эталона только для КСЯ и без диапазона строк")
        if self.white_lines is not None and not 0 <= self.white_lines[0] < self.white_lines[1]:
            raise ValueError("white_lines: нужен диапазон [начало, конец) с началом < конца")
        return self


class SessionScan(BaseModel):
    """A scan of the session and the build steps run on it."""

    scan_id: str
    state: ScanState
    settings: CaptureFingerprint
    file_path: str | None = None
    dark_matches: bool = False
    dark_path: str | None = Field(
        None, description="The dark this scan was matched with; a later retake does not change it"
    )
    quicklook_job_id: str | None = None
    build_job_id: str | None = None


class AcquisitionSession(BaseModel):
    session_id: str
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    camera_connected: bool
    slider_connected: bool
    slider_control_available: bool
    stage_mode: StageMode
    # Last completed auto-setup: its settings feed the dark and the scan.
    plan: AutoSetupPlan | None = None
    dark: SessionDark | None = None
    scans: list[SessionScan] = Field(default_factory=list)


class StageMotionTelemetry(BaseModel):
    command_timestamp: str | None = None
    motion_start_timestamp: str | None = None
    motion_end_timestamp: str | None = None
    start_position: float | None = None
    end_position: float | None = None
    speed_command: float | None = None
    measured_duration_s: float | None = None
    final_position: float | None = None
    # Estimated physical motion start/end (UNIX epoch seconds), extrapolated
    # from the position trace; used to map stage motion onto camera frames.
    motion_start_epoch_s: float | None = None
    motion_end_epoch_s: float | None = None
    # Linear fit of coordinate over time while moving (coordinate units / s).
    measured_velocity: float | None = None
    # Relative spread of segment velocities; small = constant speed.
    velocity_cv: float | None = None
    # [epoch_s, coordinate, velocity] samples polled during the move.
    trace: list[list[float]] = Field(default_factory=list)


class ScanTelemetry(BaseModel):
    camera_start_timestamp: str | None = None
    camera_first_frame_timestamp: str | None = None
    camera_last_frame_timestamp: str | None = None
    stage_command_timestamp: str | None = None
    stage_motion_start_timestamp: str | None = None
    stage_motion_end_timestamp: str | None = None
    requested_fps: float | None = None
    applied_fps: float | None = None
    measured_fps: float | None = None
    stage_start: float | None = None
    stage_end: float | None = None
    stage_speed_command: float | None = None
    measured_duration_s: float | None = None
    frame_count: int = 0
    frame_number_gaps: int | None = None
    # Frame indices (0-based, inclusive) recorded while the stage was moving
    # between A and B; frames outside are pre/post-roll and can be cropped.
    motion_frame_start: int | None = None
    motion_frame_end: int | None = None
    motion_lines: int | None = None
    units_per_line: float | None = None
    measured_velocity: float | None = None
    velocity_cv: float | None = None
    stage_trace: list[list[float]] = Field(default_factory=list)
    stage_telemetry_available: bool = False
    stage_mode: StageMode
    sync_mode: str
    sync_confidence: Literal["high", "medium", "low"]
    qc_flags: list[str] = Field(default_factory=list)


class ScanStatus(BaseModel):
    scan_id: str
    session_id: str
    plan: ScanPlan
    scene_preview_id: str | None = None
    state: ScanState = ScanState.PENDING
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    recording_id: str | None = None
    recording: RecordingStatus | None = None
    progress: ScanProgress | None = None
    telemetry: ScanTelemetry | None = None
    recovery_actions: list[RecoveryAction] = Field(default_factory=list)
    error: str | None = None


class ScanProgress(BaseModel):
    """Live progress while the camera records (refreshed about once a second)."""

    frames: int
    expected_frames: int | None = None
    elapsed_s: float
    remaining_s: float | None = None
    fraction: float | None = Field(None, ge=0, le=1)
    from_position: bool = False


class StageDecisionRequest(BaseModel):
    action: RecoveryAction


# --------------------------------------------------------------- auto setup


class SamplingMode(str, Enum):
    """How the along-track sampling of an automated pass is specified."""

    DURATION = "duration"  # user fixes the pass duration; fps follows the light
    LINES = "lines"  # user fixes the number of lines (frames) across A..B
    STEP = "step"  # user fixes coordinate units per line (square-pixel calibration)


ProbeMode = Literal["auto", "sweep", "static"]
ScanPreset = Literal["base", "detail", "balanced", "fast"]


class AutoSetupRequest(BaseModel):
    """Inputs for automatic exposure / gain / fps / speed selection.

    ``camera_settings`` supplies ROI, binning, pixel format and naming; its
    exposure, gain and mode are replaced by the computed values.
    """

    camera_settings: RecordingConfig
    capture_type: CaptureType = CaptureType.EXPERIMENTAL
    preset: ScanPreset | None = None
    sampling_mode: SamplingMode = SamplingMode.LINES
    duration_s: float | None = Field(None, gt=0, le=3600)
    lines: int | None = Field(None, gt=0, le=200_000)
    units_per_line: float | None = Field(None, gt=0)
    target_level: float = Field(
        0.75,
        gt=0.05,
        le=0.95,
        description="Desired p99.9 signal as a fraction of the range above black",
    )
    max_gain_db: float = Field(20.0, ge=0, le=48)
    max_fps: float | None = Field(None, gt=0)
    min_fps: float = Field(5.0, gt=0)
    min_lines: int = Field(100, ge=1)
    max_lines: int = Field(20_000, ge=1)
    max_duration_s: float = Field(600.0, gt=0)
    min_speed: float = Field(10.0, gt=0, description="Coordinate units per second")
    max_speed: float = Field(40_000.0, gt=0, description="Coordinate units per second")
    probe_mode: ProbeMode = "auto"
    probe_pass_s: float = Field(2.5, ge=0.5, le=30)
    pre_roll_s: float = Field(0.25, ge=0, le=2)
    post_roll_s: float = Field(0.25, ge=0, le=2)
    start_scan: bool = False
    pixel_format: Literal["mono8", "mono16"] | None = Field(
        "mono16",
        description=(
            "Pixel format of the planned scan. mono16 keeps all 12 bits losslessly; "
            "mono8 is MJPEG (lossy, 16x coarser steps). None keeps camera_settings."
        ),
    )
    meter_spectrum_only: bool = Field(
        True,
        description=(
            "Measure light only on the frame rows inside the calibrated wavelength "
            "range (the zero order is far brighter than any band)"
        ),
    )


class LightMeasurement(BaseModel):
    """One probe pass (static or sweeping A<->B) with fixed exposure/gain."""

    pass_index: int
    probe: Literal["sweep", "static"]
    exposure_us: float
    gain_db: float
    requested_fps: float
    applied_fps: float | None = None
    fps_max: float | None = None
    exposure_min_us: float | None = None
    exposure_max_us: float | None = None
    gain_min_db: float | None = None
    gain_max_db: float | None = None
    black_level: float = 0.0
    full_scale: int = 4095
    frames_received: int = 0
    frames_analyzed: int = 0
    p50: float = 0.0
    p99: float = 0.0
    p999: float = 0.0
    maximum: float = 0.0
    saturated_fraction: float = 0.0
    band_peak: list[float] = Field(default_factory=list)
    frame_width: int | None = None
    frame_height: int | None = None
    stage_from: float | None = None
    stage_to: float | None = None
    stage_speed: float | None = None
    measured_velocity: float | None = None
    verdict: Literal["ok", "saturated", "too_dark"] = "ok"


class AutoSetupPlan(BaseModel):
    setup_id: str | None = None
    preset: ScanPreset | None = None
    target_level: float = 0.75
    max_gain_db: float = 20.0
    stage_device_id: str | None = None
    exposure_us: float
    gain_db: float
    fps: float
    mode: str
    pixel_format: str
    stage_speed: float | None = None
    velocity_ratio: float = 1.0
    distance_units: float | None = None
    expected_duration_s: float | None = None
    expected_lines: int | None = None
    units_per_line: float | None = None
    predicted_level: float = Field(
        0.0, description="Predicted p99.9 as a fraction of the range above black"
    )
    signal_rate: float = Field(
        0.0, description="p99.9 signal in 12-bit DN per microsecond at 0 dB"
    )
    limiting_factor: str = ""
    warnings: list[str] = Field(default_factory=list)
    metering_rows: list[int] | None = Field(
        None, description="Frame rows [start, end) the light was measured on"
    )
    metering_range_nm: list[float] | None = None
    scene_preview_id: str | None = Field(None, description="RGB thumbnail of the selected probe sweep")
    scan_request: ScanPlanRequest


class AutoSetupState(str, Enum):
    PENDING = "pending"
    MOVING_TO_START = "moving_to_start"
    PROBING = "probing"
    PLANNING = "planning"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AutoSetupStatus(BaseModel):
    setup_id: str
    session_id: str
    request: AutoSetupRequest
    alternatives: dict[ScanPreset, AutoSetupPlan] = Field(default_factory=dict)
    state: AutoSetupState = AutoSetupState.PENDING
    message: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    measurements: list[LightMeasurement] = Field(default_factory=list)
    plan: AutoSetupPlan | None = None
    scan_id: str | None = None
    error: str | None = None


class PixelAspectRequest(BaseModel):
    """Square-pixel calibration from a scan of a flat object of known size."""

    source_path: str
    object: Literal["id1_card", "rectangle", "round"] = "id1_card"
    size_mm: tuple[float, float] | None = Field(
        None, description="Long and short side (rectangle) or diameter twice (round); ID-1 card is 85.60 × 53.98"
    )
    long_side: Literal["along", "across", "auto"] = Field(
        "auto", description="Direction of the object's long side: along the slider travel or across the slit"
    )
    save: bool = True


class StageProfile(BaseModel):
    """Per-slider characterization learned from traced moves."""

    device_id: str
    velocity_ratio: float = Field(
        1.0, description="Measured coordinate velocity / speed command"
    )
    velocity_samples: int = 0
    units_per_line: float | None = Field(
        None,
        description=(
            "Along-track step (coordinate units per line) that gives square pixels at "
            "horizontal binning 1; scaled by the binning when planning"
        ),
    )
    mm_per_pixel: float | None = Field(None, description="Across-track pixel size on the object, binning 1")
    mm_per_unit: float | None = Field(None, description="Slider coordinate unit in millimetres")
    pixel_aspect_source: str | None = None
    pixel_aspect_at: str | None = None
    travel_speed: float = 20_000.0
    updated_at: str = Field(default_factory=utc_now_iso)


# Forward references (AutoSetupPlan, ScanProgress) are defined after their users.
AcquisitionSession.model_rebuild()
ScanStatus.model_rebuild()
