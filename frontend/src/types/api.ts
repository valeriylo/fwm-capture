
export interface ZifonPort {
  device: string
  description: string
  serial_number: string | null
}

export interface ZifonPoint {
  h: number
  v: number
  h_raw: number
  v_raw: number
}

export interface ZifonStatus {
  center: { h: number; v: number } | null
  firmware_version: string | null
  capabilities: { vertical: boolean; points: boolean; scan: boolean; vertical_poll?: boolean; link_diag?: boolean; experimental: boolean }
  reserved_by: string | null
  control_ready: boolean
  scan: { direction: 'left' | 'right'; requested_deg: number; progress_deg: number; origin_h: number; phase: string } | null
  points: { A: ZifonPoint | null; B: ZifonPoint | null }
  control_mode: 'live' | 'legacy'
  command_queue_ms: number | null
  last_operation: { kind: string; value: number; result: Record<string, string> } | null
  connected: boolean
  port: string | null
  phase: string
  operation: string | null
  h: number | null
  v: number | null
  h_raw: number | null
  v_raw: number | null
  h_speed: number | null
  v_speed: number | null
  age_ms: number | null
  fresh: boolean
  head_connected: boolean
  stable_probe: boolean
  max_gap_ms: number | null
  feedback_count?: number | null
  radio_gap_count?: number | null
  can_control: boolean
  may_be_moving: boolean
  fault: boolean
  error: string | null
  last_result: string | null
}

export interface CameraStatus {
  connected: boolean
  model: string | null
  serial: string | null
  vendor: string | null
  usb_speed: string | null
  remembered_serial?: string | null
  preview_active: boolean
  recording_active: boolean
  dark_current_active?: boolean
  exposure_scan_active?: boolean
  /** Long job that owns the camera (slider scan, auto-setup, session dark). */
  busy_with?: string | null
  error: string | null
}

export interface SliderDevice {
  identifier: string
  name: string
  local_name: string | null
  rssi: number | null
  device_id: string
}

export interface SliderStatus {
  connected: boolean
  identifier: string | null
  name: string | null
  model: string | null
  firmware: string | null
  manufacturer: string | null
  device_id: string | null
  battery_percent: number | null
  low_battery: boolean
  external_power: boolean
  status_ready: boolean
  control_available: boolean
  coordinate: number | null
  velocity: number | null
  point_a: number | null
  point_b: number | null
  points_ready: boolean
  points_restored_at?: string | null
  last_identifier?: string | null
  last_name?: string | null
  last_device_id?: string | null
  jogging: boolean
  motion_active: boolean
  motion_target: number | null
  error: string | null
}

export interface CaptureMode {
  id: string
  width: number
  height: number
  fps: number
  pixel_formats: string[]
}

export interface CameraProperty {
  id: string
  type: string
  value: number | string | boolean
  min?: number | null
  max?: number | null
  unit?: string | null
  writable: boolean
}

export interface ZifonScanStatus {
  phase: string
  result: 'completed' | 'cancelled' | 'failed' | null
  direction: 'left' | 'right'
  speed: number
  requested_deg: number
  progress_deg: number
  origin_h: number | null
  current_h: number | null
  stop_confirmed: boolean
  telemetry_path: string
  error: string | null
}

export interface RecordingConfig {
  zifon_scan?: { direction: 'right'; speed: number; angle_deg: number; center_h?: number }
  exposure_us: number
  pixel_format: string
  recording_format?: 'raw' | 'avi' | 'mkv'
  gain_db?: number | null
  mode?: string | null
  binning?: Binning
  roi?: Roi | null
  max_duration_s?: number | null
  output_name?: string | null
  calibration_profile?: string
  frame_orientation?: string
}

export interface ExposureScanRequest {
  scan: NonNullable<RecordingConfig['zifon_scan']>
  mode: string
  pixel_format: 'mono8' | 'mono16'
  binning: Binning
  roi?: Roi | null
  exposure_us: number
  gain_db: number
  gain_min_db?: number
  gain_max_db?: number
  y_start: number
  y_end: number
  max_exposure_us?: number
  dark_current_profile?: string | null
}

export interface ExposureScanJob {
  job_id: string
  status: 'running' | 'cancelling' | 'completed' | 'cancelled' | 'failed'
  phase: string
  pass_index: number
  direction: 'left' | 'right'
  progress_deg: number
  request: ExposureScanRequest
  original: { exposure_us: number; gain_db: number } | null
  recommended: { exposure_us: number; gain_db: number } | null
  recommended_pass_index?: number | null
  brightness_method?: string
  fallback_used?: boolean
  verified: boolean
  restored: boolean
  camera_serial: string | null
  left_h: number
  right_h: number
  exposure_cap_us?: number
  report_path: string | null
  error: string | null
  warnings: string[]
  passes: Array<{ pass_index: number; direction: 'left' | 'right'; frames: number;
    minimum: number; maximum: number; bright_fraction: number; near_clipped_fraction: number;
    full_scale?: number; peak_fraction?: number; near_clipped_pixels?: number; clipped?: boolean;
    settings: { exposure_us: number; gain_db: number } }>
}

export interface Roi {
  x: number
  y: number
  width: number
  height: number
}

export interface Binning {
  horizontal: number
  vertical: number
}

export interface RecordingDiagnostics {
  backend?: string | null
  acquisition?: string | null
  requested_fps?: number | null
  actual_fps?: number | null
  camera_fps?: number | null
  device_fps?: number | null
  writer_fps?: number | null
  delivered_frames?: number | null
  written_frames?: number | null
  frame_number_gaps?: number | null
  io_dropped_frames?: number | null
  dropped_frames?: number | null
  io_queue_depth?: number | null
  io_queue_peak?: number | null
  queue_capacity?: number | null
  native_pool_size?: number | null
  frame_bytes?: number | null
  write_ms_avg?: number | null
  write_ms_p95?: number | null
  write_ms_max?: number | null
  capture_elapsed_s?: number | null
  drain_elapsed_s?: number | null
  close_elapsed_s?: number | null
  processing_elapsed_s?: number | null
  actual_format?: 'raw' | 'avi' | 'mkv' | 'png' | null
  actual_codec?: string | null
  pixel_layout?: string | null
  stream_statistics?: {
    delivered?: number | null
    transmission_errors?: number | null
    underruns?: number | null
    ignored?: number | null
  } | null
  warnings?: string[]
}

export interface RecordingStatus {
  zifon_scan?: ZifonScanStatus | null
  recording_id: string
  status: string
  elapsed_s: number
  capture_elapsed_s?: number | null
  processing_elapsed_s?: number | null
  diagnostics?: RecordingDiagnostics | null
  frame_count: number
  duration_s?: number | null
  file_path?: string | null
  metadata_path?: string | null
  source_data_type?: string | null
  error?: string | null
  camera_start_timestamp?: string | null
  camera_first_frame_timestamp?: string | null
  camera_last_frame_timestamp?: string | null
  requested_fps?: number | null
  applied_fps?: number | null
  measured_fps?: number | null
  frame_number_gaps?: number | null
}

export type StageMode = 'automated' | 'manual'
export type CaptureType =
  | 'quick_scan'
  | 'dark_reference'
  | 'white_reference'
  | 'candidate_validation'
  | 'experimental'

export type ScanState =
  | 'pending'
  | 'stage_unavailable'
  | 'moving_to_start'
  | 'arming_camera'
  | 'pre_roll'
  | 'acquiring'
  | 'post_roll'
  | 'processing'
  | 'completed'
  | 'failed'
  | 'cancelled'

/** Camera settings a dark frame must share with a scan (fps excluded). */
export interface CaptureFingerprint {
  exposure_us: number
  gain_db: number
  pixel_format: string
  binning: Binning
  roi?: Roi | null
}

/** Dark frame recorded once per session with the lens cap on. */
export interface SessionDark {
  state: 'recording' | 'completed' | 'failed'
  settings: CaptureFingerprint
  recording_id?: string | null
  file_path?: string | null
  frame_count: number
  created_at: string
  error?: string | null
  /** The last completed dark, kept while a retake records and after it fails. */
  previous?: SessionDark | null
}

export interface SessionScan {
  scan_id: string
  state: ScanState
  settings: CaptureFingerprint
  file_path?: string | null
  /** The session dark has this scan's settings and is subtracted automatically. */
  dark_matches: boolean
  /** The dark this scan was matched with; a later retake does not change it. */
  dark_path?: string | null
  quicklook_job_id?: string | null
  build_job_id?: string | null
}

export interface AcquisitionSession {
  session_id: string
  created_at: string
  updated_at: string
  camera_connected: boolean
  slider_connected: boolean
  slider_control_available: boolean
  stage_mode: StageMode
  plan?: AutoSetupPlan | null
  dark?: SessionDark | null
  scans: SessionScan[]
}

export interface SessionDarkRequest {
  camera_settings?: RecordingConfig | null
  frames?: number
}

/** In unrotated quicklook coordinates. The optional mask is row-major, MSB first, Base64. */
export interface WhiteRoi extends Roi {
  mask?: string | null
  threshold?: number
}

export interface SessionBuildRequest {
  reflectance?: boolean
  white_lines?: [number, number] | null
  white_roi?: WhiteRoi | null
  white_reflectance?: number
  output_format?: 'envi' | 'tiff'
  output_name?: string | null
}

export interface ScanProgress {
  from_position?: boolean
  frames: number
  expected_frames?: number | null
  elapsed_s: number
  remaining_s?: number | null
  fraction?: number | null
}

/** Stage 1 of the two-stage build: raw minus dark, for marking the white reference. */
export interface QuicklookInfo {
  source_path: string
  image_path: string
  lines: number
  samples: number
  bands: number
  wavelength_range_nm?: [number, number] | null
  dark_subtracted: boolean
  motion_frames?: [number, number] | null
  white_fraction: number[]
  white_fraction_threshold: number
  min_white_lines: number
  suggested_white_lines?: [number, number] | null
  raw_clipping?: RawClipping | null
}

/** Message on /ws/events; data is the object the REST endpoint for this id returns. */
export type LiveEvent =
  | { type: 'scan'; id: string; data: ScanStatus; ts: string }
  | { type: 'auto_setup'; id: string; data: AutoSetupStatus; ts: string }
  | { type: 'session'; id: string; data: AcquisitionSession; ts: string }
  | { type: 'build'; id: string; data: BuildJobStatus; ts: string }

export interface ScanPlanRequest {
  stage_mode?: StageMode
  sync_from_setup?: boolean
  camera_settings: RecordingConfig
  capture_type?: CaptureType
  stage_start?: number | null
  stage_end?: number | null
  stage_speed?: number | null
  expected_duration_s?: number | null
  expected_frames?: number | null
  pre_roll_s?: number
  post_roll_s?: number
}

export interface ScanPlan extends ScanPlanRequest {
  capture_type: CaptureType
  stage_mode: StageMode
  speed_selection: string
  sync_strategy: string
}

export interface ScanTelemetry {
  camera_start_timestamp?: string | null
  camera_first_frame_timestamp?: string | null
  camera_last_frame_timestamp?: string | null
  stage_command_timestamp?: string | null
  stage_motion_start_timestamp?: string | null
  stage_motion_end_timestamp?: string | null
  requested_fps?: number | null
  applied_fps?: number | null
  measured_fps?: number | null
  stage_start?: number | null
  stage_end?: number | null
  stage_speed_command?: number | null
  measured_duration_s?: number | null
  frame_count: number
  frame_number_gaps?: number | null
  motion_frame_start?: number | null
  motion_frame_end?: number | null
  motion_lines?: number | null
  units_per_line?: number | null
  measured_velocity?: number | null
  velocity_cv?: number | null
  stage_trace?: number[][]
  stage_telemetry_available: boolean
  stage_mode: StageMode
  sync_mode: string
  sync_confidence: 'high' | 'medium' | 'low'
  qc_flags: string[]
}

export interface ScanStatus {
  scene_preview_id?: string | null
  scan_id: string
  session_id: string
  plan: ScanPlan
  state: ScanState
  created_at: string
  updated_at: string
  recording_id?: string | null
  recording?: RecordingStatus | null
  progress?: ScanProgress | null
  telemetry?: ScanTelemetry | null
  recovery_actions: Array<'retry' | 'manual' | 'cancel'>
  error?: string | null
}

export interface BuildParams {
  source_path: string
  metadata_path?: string | null
  data_source?: string | null
  calibration_profile?: string
  output_name?: string | null
  output_format?: 'tiff' | 'envi'
  dark_current_path?: string | null
  white_from_scene?: boolean
  white_lines?: [number, number] | null
  white_roi?: WhiteRoi | null
  white_reference_path?: string | null
  white_reflectance?: number
  trim_to_motion?: boolean
  dark_current_profile?: string | null
  roi_y_start?: number | null
  roi_y_end?: number | null
}

export interface BuildJobStatus {
  job_id: string
  status: string
  progress: number
  stage?: string | null
  message?: string | null
  error?: string | null
  kind?: 'cube' | 'quicklook'
}

/** POST /hsi/{id}/rgb (shared/schemas/hsi.py: RgbSynthesisRequest). */
export interface RgbSynthesisRequest {
  mode: 'simplified' | 'bands' | 'natural' | 'wavelengths'
  r_band?: number
  g_band?: number
  b_band?: number
  /** wavelengths mode: R, G, B centres in nm */
  wavelengths_nm?: [number, number, number]
  window_nm?: number
  brightness?: number
}

export interface RgbPresetInfo {
  id: string
  label: string
  mode: 'natural' | 'wavelengths'
  wavelengths_nm?: [number, number, number] | null
  description: string
}

export interface HsiInfo {
  hsi_id: string
  hsi_path: string
  hdr_path?: string | null
  /** Changes when the cube or its header is rewritten under the same name. */
  revision?: string | null
  output_format?: string
  bands: number
  width: number
  height: number
  wavelengths_nm: number[]
  reflectance_scale_factor?: number | null
  white_reference_lines?: number | null
  white_roi?: WhiteRoi | null
  white_reflectance?: number | null
  motion_frames?: number[] | null
  raw_clipping?: RawClipping | null
}

/** Detector samples at full scale in the raw scan (services/hsi/quality.py). */
export interface RawClipping {
  peak: number
  full_scale: number
  threshold: number
  clipped_pixels: number
  pixels: number
  clipped_range_nm?: [number, number] | null
}

export type ReviewState = 'ok' | 'warn' | 'bad' | 'unknown'
export type ReviewSectionId = 'cube' | 'scan' | 'sensor' | 'dark' | 'white' | 'spectral'

/** One part of a cube's history with its check (services/hsi/review.py). */
export interface ReviewSection {
  id: ReviewSectionId
  title: string
  state?: ReviewState | null
  value?: string | null
  detail?: string | null
  facts: Array<{ label: string; value: string }>
}

export interface HsiReview {
  hsi: HsiInfo
  white_roi?: WhiteRoi | null
  sections: ReviewSection[]
  /** White-reference lines as [start, end) runs, cube line numbers. */
  ptfe_lines?: Array<[number, number]> | null
  ptfe_spectrum?: number[] | null
  ptfe_window_nm?: [number, number] | null
  session_id?: string | null
  scan_id?: string | null
  build_job_id?: string | null
}

export interface HsiSpectrum {
  x: number
  y: number
  radius: number
  pixels: number
  wavelengths_nm: number[]
  mean: number[]
  std: number[]
  unit: 'reflectance' | 'counts'
  /** Cube revision the values were read from (HsiInfo.revision). */
  revision?: string | null
}

export type ExportPartId = 'cube' | 'raw' | 'dark' | 'images' | 'report'
export type CubeExportFormat = 'tiff' | 'envi' | 'both'

export interface ExportPart {
  id: ExportPartId
  available: boolean
  size_bytes?: number | null
  files: number
  reason?: string | null
}

/** GET /hsi/{id}/export: what the archive can hold (services/hsi/export.py). */
export interface ExportPlan {
  hsi_id: string
  native_format: 'tiff' | 'envi'
  cube_sizes: Record<string, number>
  parts: ExportPart[]
}

export interface FileEntry {
  name: string
  path: string
  size_bytes?: number | null
  hsi_id?: string
  format?: string
  hdr_path?: string | null
  modified_at?: string | null
  session_id?: string
  camera_start_timestamp?: string
}

export type SamplingMode = 'lines' | 'duration' | 'step'

export type ScanPreset = 'base' | 'detail' | 'balanced' | 'fast'

export interface AutoSetupRequest {
  preset?: ScanPreset | null
  camera_settings: RecordingConfig
  capture_type?: CaptureType
  sampling_mode: SamplingMode
  duration_s?: number | null
  lines?: number | null
  units_per_line?: number | null
  target_level?: number
  max_gain_db?: number
  max_fps?: number | null
  probe_mode?: 'auto' | 'sweep' | 'static'
  pre_roll_s?: number
  post_roll_s?: number
  start_scan?: boolean
  pixel_format?: 'mono8' | 'mono16' | null
  meter_spectrum_only?: boolean
}

export interface LightMeasurement {
  pass_index: number
  probe: 'sweep' | 'static'
  exposure_us: number
  gain_db: number
  applied_fps?: number | null
  fps_max?: number | null
  black_level: number
  full_scale: number
  frames_received: number
  p50: number
  p999: number
  maximum: number
  saturated_fraction: number
  verdict: 'ok' | 'saturated' | 'too_dark'
  stage_from?: number | null
  stage_to?: number | null
  measured_velocity?: number | null
}

export interface AutoSetupPlan {
  setup_id?: string | null
  preset?: ScanPreset | null
  target_level?: number
  max_gain_db?: number
  stage_device_id?: string | null
  scene_preview_id?: string | null
  exposure_us: number
  gain_db: number
  fps: number
  mode: string
  pixel_format: string
  stage_speed?: number | null
  velocity_ratio: number
  distance_units?: number | null
  expected_duration_s?: number | null
  expected_lines?: number | null
  units_per_line?: number | null
  predicted_level: number
  signal_rate: number
  limiting_factor: string
  warnings: string[]
  metering_rows?: number[] | null
  metering_range_nm?: number[] | null
  scan_request: ScanPlanRequest
}

export type AutoSetupState =
  | 'pending'
  | 'moving_to_start'
  | 'probing'
  | 'planning'
  | 'completed'
  | 'failed'
  | 'cancelled'

export interface AutoSetupStatus {
  alternatives?: Partial<Record<ScanPreset, AutoSetupPlan>>
  setup_id: string
  session_id: string
  state: AutoSetupState
  message?: string | null
  measurements: LightMeasurement[]
  plan?: AutoSetupPlan | null
  scan_id?: string | null
  error?: string | null
}

export interface SpectralLine {
  sensor_row: number
  label: string
  wavelength_nm?: number | null
  order: number
  used_in_fit: boolean
  predicted_nm?: number | null
  peak_dn?: number | null
  fwhm_rows?: number | null
}

export interface SpectralCalibration {
  zero_order_row: number
  side: number
  coefficients: number[]
  range_nm: number[]
  lines: SpectralLine[]
  tilt_rows_per_column: number
  method: string
  source?: string | null
  created_at?: string | null
  notes: string[]
  derived: {
    rows_for_range: number[]
    nm_per_row_at_center: number
    recommended_capture_roi: Roi
  }
}

export interface SpectralLaserCalibrationRequest {
  source_path: string
  laser_nm?: number
  sensor_offset_y?: number | null
  binning_vertical?: number | null
  save?: boolean
}

export interface SpectralLaserCalibrationResult {
  calibration: SpectralCalibration
  laser_frames: number
  frames_total: number
  lamp_zero_order_row?: number | null
  symmetry_error_rows?: number | null
  warnings: string[]
  saved_path?: string | null
}

export interface StageProfile {
  device_id: string
  velocity_ratio: number
  velocity_samples: number
  units_per_line?: number | null
  mm_per_pixel?: number | null
  mm_per_unit?: number | null
  pixel_aspect_source?: string | null
  pixel_aspect_at?: string | null
  travel_speed: number
  updated_at: string
}

export interface PixelAspectRequest {
  source_path: string
  object?: 'id1_card' | 'rectangle' | 'round'
  size_mm?: [number, number] | null
  long_side?: 'along' | 'across' | 'auto'
  save?: boolean
}

export interface PixelAspectResult {
  measurement: {
    method: string
    aspect: number
    aspect_moments: number
    width_px?: number | null
    height_lines?: number | null
    px_per_mm: number
  }
  scan_units_per_line: number
  square_units_per_line_1x: number
  mm_per_pixel_1x: number
  mm_per_unit: number
  warnings: string[]
  profile?: StageProfile
}

export interface PreviewStatistics {
  min: number | null
  max: number | null
  roi_y_start?: number
  roi_y_end?: number
  frame_height?: number
  bit_depth: 8 | 16
  raw_max?: number | null
  raw_near_clipped_pixels?: number
  dark_current?: { profile_id: string | null; applied: boolean; error: string | null }
}

export interface CalibrationReference {
  id: string
  label: string
  revision?: string
  wavelengths_nm: number[]
  intensity: number[]
}

export interface CalibrationReferenceCatalog {
  revision: string
  objects: CalibrationReference[]
}

export interface CalibrationReferenceImportResult extends CalibrationReferenceCatalog {
  imported_ids: string[]
}

export interface CalibrationRegion {
  x_start: number
  y_start: number
  x_end: number
  y_end: number
}

export interface CalibrationGeometry {
  mode: string | null
  pixel_format: string
  binning: Binning
  roi: { offset_x: number; offset_y: number; width: number; height: number } | null
  exposure_us: number | null
  gain_db: number | null
}

export interface CalibrationMeasurement {
  measurement_id: string
  object_id: string
  label: string
  intensity: number[]
  region: CalibrationRegion
  frame_width: number
  frame_height: number
  bit_depth: number
  frame_count: number
  saturated_fraction: number
  settings: CalibrationGeometry
  sampled_at: string
  reference_revision: string
  object_reference_revision?: string
}

export interface RestoredCalibrationMeasurements {
  measurements: CalibrationMeasurement[]
  search_region: Pick<CalibrationRegion, 'y_start' | 'y_end'>
  minimum_nm: number
  maximum_nm: number
  channels: number
  direction: CalibrationDirectionChoice
  model: CalibrationModelChoice
  use_derivative: boolean
  use_peaks: boolean
}

export interface CalibrationFit {
  object_id: string
  measurement_id: string
  rmse: number
  correlation: number
  wavelengths_nm: number[]
  reference_normalized: number[]
  measured_normalized: number[]
  derivative_rmse?: number | null
  reference_derivative?: number[]
  measured_derivative?: number[]
  peak_matches?: { wavelength_nm: number; expected_row: number; measured_row: number | null; residual_rows: number | null }[]
}

export type CalibrationDirection = 'increasing' | 'decreasing'
export type CalibrationDirectionChoice = 'auto' | CalibrationDirection
export type CalibrationModelChoice = 'auto' | 'linear'

export interface CalibrationResult {
  result_id: string
  roi_y_start: number
  roi_y_end: number
  wavelengths_nm: number[]
  spectral_sampling_rows: number[]
  frame_width: number
  frame_height: number
  geometry: CalibrationGeometry
  method: string
  model?: 'linear' | 'nonlinear'
  requested_model?: CalibrationModelChoice
  use_derivative?: boolean
  derivative_rmse?: number | null
  use_peaks?: boolean
  peak_weight?: number
  peak_rmse?: number | null
  matched_peak_count?: number
  search_region?: Pick<CalibrationRegion, 'y_start' | 'y_end'> | null
  normalized_rmse: number
  estimated: boolean
  direction?: CalibrationDirection
  direction_source?: 'diffraction_orders' | 'spectrum_fit' | 'manual'
  direction_check?: {
    direction: CalibrationDirection
    zero_order_row: number
    selected_line_row: number
    mirror_line_row: number
  }
  warnings: string[]
  object_fits: CalibrationFit[]
}

export interface OutputSettings {
  directory: string
  recordings_dir: string
  hsi_dir: string
}

export interface CalibrationProfile {
  provenance?: { measurements?: CalibrationMeasurement[] }
  builtin?: boolean
  name: string
  display_name?: string
  description?: string
  version?: number
  // Laser spectral calibration of this rig (spectral_calibration.json), if any.
  spectral?: SpectralCalibration
  result?: Pick<CalibrationResult, 'roi_y_start' | 'roi_y_end' | 'wavelengths_nm' | 'spectral_sampling_rows'
    | 'frame_width' | 'frame_height' | 'geometry' | 'method' | 'warnings'>
}

export interface DarkCurrentRequest {
  name: string
  mode: string | null
  exposure_min_us: number
  exposure_max_us: number
  exposure_points: number
  gain_min_db: number
  gain_max_db: number
  gain_points: number
  frame_count: number
  pixel_formats: Array<'mono8' | 'mono16'>
  binnings: Binning[]
  roi: Roi | null
}

export interface DarkCurrentPlan {
  configurations: number
  frames: number
  estimated_seconds: number
  estimated_bytes: number
  exposures_us: number[]
  gains_db: number[]
  warnings?: string[]
  mode?: string
  settle_frames?: number
}

export interface DarkCurrentJob {
  job_id: string
  request?: DarkCurrentRequest
  status: 'running' | 'cancelling' | 'completed' | 'cancelled' | 'failed'
  progress: number
  completed_configurations: number
  total_configurations: number
  elapsed_seconds: number
  remaining_seconds: number | null
  stage: string
  error: string | null
  profile_id: string | null
  warnings: string[]
  current_configuration: {
    mode?: string | null
    frame_rate?: number
    pixel_format?: string
    binning?: Binning
    roi?: Roi | null
    exposure_us?: number
    gain_db?: number
  } | null
}

export interface DarkCurrentProfile {
  id: string
  name: string
  created_at: string
  camera_serial: string | null
  camera_model: string | null
  configuration_count: number
  ranges: { exposure_us: [number, number]; gain_db: [number, number] }
  pixel_formats: string[]
  binnings: Binning[]
  frame_count: number
  mode: string | null
  bytes: number
  warnings: string[]
}

export interface NetworkStatus {
  available: boolean
  reason?: string | null
  managed: boolean
  mode: 'client' | 'hotspot' | 'unknown'
  active_uuid: string | null
  ssid: string | null
  addresses: string[]
  client_profiles: Array<{ uuid: string; name: string; ssid: string }>
  hotspot: { configured: boolean; ssid: string; url: string }
  client_urls: string[]
  hostname_url: string
  pending: { transaction_id: string; target_uuid: string; mode: 'client' | 'hotspot'; deadline: number; phase: string; remaining_seconds: number } | null
  message: string | null
}
