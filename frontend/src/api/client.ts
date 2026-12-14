import type {
  AutoSetupRequest,
  PixelAspectRequest,
  PixelAspectResult,
  StageProfile,
  AutoSetupStatus,
  BuildJobStatus,
  BuildParams,
  Binning,
  CalibrationProfile,
  AcquisitionSession,
  CameraProperty,
  CameraStatus,
  CaptureMode,
  FileEntry,
  HsiInfo,
  RecordingConfig,
  RecordingStatus,
  Roi,
  ScanPlanRequest,
  ScanStatus,
  SliderDevice,
  SliderStatus,
  SpectralLaserCalibrationRequest,
  SpectralLaserCalibrationResult,
} from '../types/api'

const API = '/api/v1'

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API}${path}`, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    ...init,
  })
  if (!response.ok) {
    let detail = response.statusText
    try {
      const body = await response.json()
      detail = body.detail ?? detail
    } catch {
      /* ignore */
    }
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export const api = {
  getCameraStatus: () => request<CameraStatus>('/camera/status'),
  connectCamera: (serial?: string) =>
    request<CameraStatus>('/camera/connect', {
      method: 'POST',
      body: JSON.stringify(serial ? { serial } : {}),
    }),
  disconnectCamera: () =>
    request<{ connected: boolean }>('/camera/disconnect', { method: 'POST' }),

  scanSliders: () => request<SliderDevice[]>('/slider/devices'),
  getSliderStatus: () => request<SliderStatus>('/slider/status'),
  connectSlider: (identifier: string) =>
    request<SliderStatus>('/slider/connect', {
      method: 'POST',
      body: JSON.stringify({ identifier }),
    }),
  disconnectSlider: () =>
    request<SliderStatus>('/slider/disconnect', { method: 'POST' }),
  jogSlider: (direction: 'left' | 'right', speed = 964) =>
    request<SliderStatus>('/slider/jog', {
      method: 'POST',
      body: JSON.stringify({ direction, speed }),
    }),
  stopSlider: () => request<SliderStatus>('/slider/stop', { method: 'POST' }),
  emergencyStopSlider: () =>
    request<SliderStatus>('/slider/emergency-stop', { method: 'POST' }),
  setSliderPoint: (point: 'a' | 'b') =>
    request<SliderStatus>(`/slider/points/${point}`, { method: 'POST' }),
  gotoSliderPoint: (point: 'a' | 'b') =>
    request<SliderStatus>(`/slider/goto/${point}`, { method: 'POST' }),

  createAcquisitionSession: () =>
    request<AcquisitionSession>('/acquisition/sessions', { method: 'POST' }),
  getAcquisitionSession: (sessionId: string) =>
    request<AcquisitionSession>(`/acquisition/sessions/${sessionId}`),
  startScan: (sessionId: string, plan: ScanPlanRequest) =>
    request<ScanStatus>(`/acquisition/sessions/${sessionId}/scans`, {
      method: 'POST',
      body: JSON.stringify(plan),
    }),
  getScan: (scanId: string) => request<ScanStatus>(`/acquisition/scans/${scanId}`),
  getStageProfile: () => request<StageProfile>('/acquisition/stage-profile'),
  calibratePixelAspect: (body: PixelAspectRequest) =>
    request<PixelAspectResult>('/acquisition/stage-profile/pixel-aspect', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  startAutoSetup: (sessionId: string, body: AutoSetupRequest) =>
    request<AutoSetupStatus>(`/acquisition/sessions/${sessionId}/auto-setup`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  getAutoSetup: (setupId: string) =>
    request<AutoSetupStatus>(`/acquisition/auto-setups/${setupId}`),
  cancelAutoSetup: (setupId: string) =>
    request<AutoSetupStatus>(`/acquisition/auto-setups/${setupId}/cancel`, { method: 'POST' }),
  stopScan: (scanId: string) =>
    request<ScanStatus>(`/acquisition/scans/${scanId}/stop`, { method: 'POST' }),
  decideStageUnavailable: (scanId: string, action: 'retry' | 'manual' | 'cancel') =>
    request<ScanStatus>(`/acquisition/scans/${scanId}/stage-decision`, {
      method: 'POST',
      body: JSON.stringify({ action }),
    }),

  getModes: () => request<{ modes: CaptureMode[] }>('/camera/modes'),
  getProperties: () => request<{ properties: CameraProperty[] }>('/camera/properties'),
  patchProperties: (properties: Record<string, number | string>) =>
    request<{ properties: CameraProperty[] }>('/camera/properties', {
      method: 'PATCH',
      body: JSON.stringify({ properties }),
    }),
  startPreview: (body?: {
    mode?: string
    pixel_format?: string
    max_fps?: number
    exposure_us?: number
    gain_db?: number | null
    binning?: Binning
    roi?: Roi
  }) =>
    request<{ preview_active: boolean }>('/camera/preview/start', {
      method: 'POST',
      body: JSON.stringify(body ?? {}),
    }),
  stopPreview: () =>
    request<{ preview_active: boolean }>('/camera/preview/stop', { method: 'POST' }),

  startRecording: (config: RecordingConfig) =>
    request<RecordingStatus>('/recording/start', {
      method: 'POST',
      body: JSON.stringify(config),
    }),
  stopRecording: (id: string) =>
    request<RecordingStatus>(`/recording/${id}/stop`, { method: 'POST' }),
  getRecording: (id: string) => request<RecordingStatus>(`/recording/${id}`),
  listRecordings: () =>
    request<{ recordings: Array<Record<string, string | null>> }>('/recording/'),

  getCalibration: () => request<{ profiles: CalibrationProfile[] }>('/hsi/calibration'),
  calibrateSpectralLaser: (profile: string, body: SpectralLaserCalibrationRequest) =>
    request<SpectralLaserCalibrationResult>(
      `/hsi/calibration/${encodeURIComponent(profile)}/spectral/laser`,
      { method: 'POST', body: JSON.stringify(body) },
    ),
  startBuild: (params: BuildParams) =>
    request<{ job_id: string; status: string }>('/hsi/build', {
      method: 'POST',
      body: JSON.stringify(params),
    }),
  getBuildStatus: (jobId: string) => request<BuildJobStatus>(`/hsi/build/${jobId}`),
  getBuildResult: (jobId: string) => request<HsiInfo>(`/hsi/build/${jobId}/result`),

  listRecordingFiles: () => request<{ files: FileEntry[] }>('/files/recordings'),
  listHsiFiles: () => request<{ files: FileEntry[] }>('/files/hsi'),
  getHsiInfo: (hsiId: string) => request<HsiInfo>(`/hsi/${encodeURIComponent(hsiId)}/info`),
  hsiBandUrl: (hsiId: string, bandIndex: number) =>
    `${API}/hsi/${encodeURIComponent(hsiId)}/band/${bandIndex}`,
  fetchHsiRgb: async (
    hsiId: string,
    body: { mode: 'simplified' | 'bands'; r_band?: number; g_band?: number; b_band?: number },
  ) => {
    const response = await fetch(`${API}/hsi/${encodeURIComponent(hsiId)}/rgb`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    if (!response.ok) {
      throw new Error('RGB synthesis failed')
    }
    return response.blob()
  },
  downloadUrl: (path: string) => `/api/v1/files/download?path=${encodeURIComponent(path)}`,
}

export function wsStreamUrl(): string {
  const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
  const host = window.location.host
  return `${proto}://${host}/ws/stream`
}
