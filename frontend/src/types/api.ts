export interface CameraStatus {
  connected: boolean
  model: string | null
  serial: string | null
  vendor: string | null
  usb_speed: string | null
  remembered_serial?: string | null
  preview_active: boolean
  recording_active: boolean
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

export interface RecordingConfig {
  exposure_us: number
  pixel_format: string
  gain_db?: number | null
  mode?: string | null
  binning?: Binning
  roi?: Roi | null
  max_duration_s?: number | null
  output_name?: string | null
  calibration_profile?: string
  frame_orientation?: string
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

export interface RecordingStatus {
  recording_id: string
  status: string
  elapsed_s: number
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

export interface AcquisitionSession {
  session_id: string
  created_at: string
  camera_connected: boolean
  slider_connected: boolean
  slider_control_available: boolean
  stage_mode: StageMode
}

export interface ScanPlanRequest {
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
  scan_id: string
  session_id: string
  plan: ScanPlan
  state: ScanState
  created_at: string
  updated_at: string
  recording_id?: string | null
  recording?: RecordingStatus | null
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
  white_reference_path?: string | null
  white_reflectance?: number
  trim_to_motion?: boolean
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
}

export interface HsiInfo {
  hsi_id: string
  hsi_path: string
  hdr_path?: string | null
  output_format?: string
  bands: number
  width: number
  height: number
  wavelengths_nm: number[]
  reflectance_scale_factor?: number | null
  white_reference_lines?: number | null
  motion_frames?: number[] | null
}

export interface FileEntry {
  name: string
  path: string
  size_bytes?: number | null
  hsi_id?: string
  format?: string
  hdr_path?: string | null
}

export type SamplingMode = 'lines' | 'duration' | 'step'

export interface AutoSetupRequest {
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

export interface CalibrationProfile {
  name: string
  description?: string
  spectral?: SpectralCalibration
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
