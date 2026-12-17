import type {
  AutoSetupRequest,
  PixelAspectRequest,
  PixelAspectResult,
  StageProfile,
  AutoSetupStatus,
  NetworkStatus,
  ZifonStatus,
  ZifonPort,
  OutputSettings,
  CalibrationDirectionChoice,
  CalibrationModelChoice,
  CalibrationMeasurement,
  CalibrationProfile,
  CalibrationReferenceCatalog,
  CalibrationReferenceImportResult,
  CalibrationRegion,
  CalibrationResult,
  RestoredCalibrationMeasurements,
  BuildJobStatus,
  BuildParams,
  Binning,
  AcquisitionSession,
  QuicklookInfo,
  RgbPresetInfo,
  RgbSynthesisRequest,
  SessionBuildRequest,
  SessionDarkRequest,
  CameraProperty,
  CameraStatus,
  CaptureMode,
  FileEntry,
  DarkCurrentRequest,
  DarkCurrentPlan,
  DarkCurrentJob,
  DarkCurrentProfile,
  HsiInfo,
  HsiReview,
  HsiSpectrum,
  ExportPlan,
  ExportPartId,
  CubeExportFormat,
  RecordingConfig,
  RecordingStatus,
  Roi,
  ScanPlanRequest,
  ScanStatus,
  SliderDevice,
  SliderStatus,
  SpectralLaserCalibrationRequest,
  SpectralLaserCalibrationResult,
  ExposureScanRequest,
  ExposureScanJob,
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

// Static assets can be rebuilt while an older Python server is still running.
// That server silently ignores presets/ROI and falls back to a fixed motor
// speed. Verify the live process before submitting an incompatible command.
async function requireAcquisitionFeature(feature: 'synchronized_scan' | 'white_roi') {
  const response = await fetch(API + '/acquisition/capabilities', { cache: 'no-store' })
  if (response.ok && (await response.json().catch(() => null))?.[feature] === true) return
  if (response.ok || response.status === 404) {
    throw new Error('Сервер съёмки запущен со старым кодом. Дождитесь остановки каретки, перезапустите сервер и обновите страницу.')
  }
  throw new Error('Не удалось проверить совместимость сервера съёмки. Проверьте подключение.')
}

async function zifonRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), 8000)
  try { return await request<T>(path, { ...init, signal: controller.signal }) }
  catch (error) {
    if (controller.signal.aborted) throw new Error('CSBS не ответил вовремя. Проверьте подключение к программе.')
    throw error
  } finally { clearTimeout(timer) }
}

async function networkRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), 15000)
  try { return await request<T>(path, { ...init, signal: controller.signal }) }
  catch (error) {
    if (controller.signal.aborted) throw new Error('Raspberry не ответила. При переключении Wi-Fi подключитесь к новой сети и откройте CSBS по новому адресу.')
    throw error
  } finally { clearTimeout(timer) }
}

export const api = {
  getNetworkSettings: () => networkRequest<NetworkStatus>('/settings/network'),
  configureHotspot: (ssid: string, password: string) => networkRequest<NetworkStatus>('/settings/network/hotspot', { method: 'PUT', body: JSON.stringify({ ssid, password }) }),
  switchNetwork: (mode: 'hotspot' | 'client', profile_uuid?: string) => networkRequest<NetworkStatus>('/settings/network/switch', { method: 'POST', body: JSON.stringify({ mode, profile_uuid }) }),
  confirmNetwork: (transaction_id: string) => networkRequest<NetworkStatus>('/settings/network/confirm', { method: 'POST', body: JSON.stringify({ transaction_id }) }),
  cancelNetwork: (transaction_id: string) => networkRequest<NetworkStatus>('/settings/network/cancel', { method: 'POST', body: JSON.stringify({ transaction_id }) }),
  saveZifonCenter: () => zifonRequest<ZifonStatus>('/zifon/center', { method: 'POST' }),
  checkZifonPosition: (side: 'left' | 'right' | 'center', angle_deg: number, speed: number) => zifonRequest<ZifonStatus>('/zifon/position', { method: 'POST', body: JSON.stringify({ side, angle_deg, speed }) }),
  getZifonPorts: () => zifonRequest<{ ports: ZifonPort[] }>('/zifon/ports'),
  getZifonStatus: () => zifonRequest<ZifonStatus>('/zifon/status'),
  connectZifon: (port: string) => zifonRequest<ZifonStatus>('/zifon/connect', { method: 'POST', body: JSON.stringify({ port }) }),
  disconnectZifon: () => zifonRequest<ZifonStatus>('/zifon/disconnect', { method: 'POST' }),
  moveZifon: (direction: 'left' | 'right' | 'up' | 'down', seconds: number) => zifonRequest<ZifonStatus>('/zifon/move', { method: 'POST', body: JSON.stringify({ direction, seconds }) }),
  setZifonSpeed: (axis: 'H' | 'V', value: number) => zifonRequest<ZifonStatus>('/zifon/speed', { method: 'POST', body: JSON.stringify({ axis, value }) }),
  setZifonPoint: (point: 'A' | 'B') => zifonRequest<ZifonStatus>(`/zifon/points/${point}`, { method: 'POST', body: JSON.stringify({ action: 'set' }) }),
  gotoZifonPoint: (point: 'A' | 'B') => zifonRequest<ZifonStatus>(`/zifon/points/${point}`, { method: 'POST', body: JSON.stringify({ action: 'goto' }) }),
  stopZifon: () => zifonRequest<ZifonStatus>('/zifon/stop', { method: 'POST' }),
  confirmZifonHeadOff: () => zifonRequest<ZifonStatus>('/zifon/head-off-confirmed', { method: 'POST' }),

  getOutputSettings: () => request<OutputSettings>('/settings/output'),
  setOutputDirectory: (directory: string) => request<OutputSettings>('/settings/output', {
    method: 'PUT', body: JSON.stringify({ directory }),
  }),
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
  confirmSliderPoints: () => request<SliderStatus>('/slider/confirm-points', { method: 'POST' }),
  setSliderPoint: (point: 'a' | 'b') =>
    request<SliderStatus>(`/slider/points/${point}`, { method: 'POST' }),
  gotoSliderPoint: (point: 'a' | 'b') =>
    request<SliderStatus>(`/slider/goto/${point}`, { method: 'POST' }),

  createAcquisitionSession: () =>
    request<AcquisitionSession>('/acquisition/sessions', { method: 'POST' }),
  getAcquisitionSession: (sessionId: string) =>
    request<AcquisitionSession>(`/acquisition/sessions/${sessionId}`),
  /** Latest session (under 12 h old) with fresh camera/slider state, else a new one. */
  resumeAcquisitionSession: () =>
    request<AcquisitionSession>('/acquisition/sessions/resume', { method: 'POST' }),
  /** Most recently changed session, to resume after a reload; null when there is none. */
  getLatestAcquisitionSession: () =>
    request<AcquisitionSession | null>('/acquisition/sessions/latest'),
  /** Record the session dark (lens cap on); settings default to the auto-setup plan. */
  startSessionDark: (sessionId: string, body: SessionDarkRequest = {}) =>
    request<AcquisitionSession>(`/acquisition/sessions/${sessionId}/dark`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  /** Build stage 1: raw minus the session dark; the job id lands in the session's scan. */
  startQuicklook: (sessionId: string, scanId: string) =>
    request<AcquisitionSession>(`/acquisition/sessions/${sessionId}/scans/${scanId}/quicklook`, {
      method: 'POST',
    }),
  /** Build stage 2: the saved cube, optionally calibrated on the selected white reference. */
  startSessionBuild: async (sessionId: string, scanId: string, body: SessionBuildRequest) => {
    if (body.white_roi) await requireAcquisitionFeature('white_roi')
    return request<AcquisitionSession>(`/acquisition/sessions/${sessionId}/scans/${scanId}/build`, {
      method: 'POST',
      body: JSON.stringify(body),
    })
  },
  getQuicklook: (jobId: string) => request<QuicklookInfo>(`/hsi/quicklook/${jobId}`),
  quicklookImageUrl: (jobId: string) => `${API}/hsi/quicklook/${jobId}/image`,
  scenePreviewUrl: (sessionId: string, previewId: string) =>
    `${API}/acquisition/sessions/${encodeURIComponent(sessionId)}/scene/${encodeURIComponent(previewId)}`,
  startScan: async (sessionId: string, plan: ScanPlanRequest) => {
    await requireAcquisitionFeature('synchronized_scan')
    return request<ScanStatus>(`/acquisition/sessions/${sessionId}/scans`, {
      method: 'POST',
      body: JSON.stringify(plan),
    })
  },
  getScan: (scanId: string) => request<ScanStatus>(`/acquisition/scans/${scanId}`),
  getStageProfile: () => request<StageProfile>('/acquisition/stage-profile'),
  calibratePixelAspect: (body: PixelAspectRequest) =>
    request<PixelAspectResult>('/acquisition/stage-profile/pixel-aspect', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  startAutoSetup: async (sessionId: string, body: AutoSetupRequest) => {
    await requireAcquisitionFeature('synchronized_scan')
    return request<AutoSetupStatus>(`/acquisition/sessions/${sessionId}/auto-setup`, {
      method: 'POST',
      body: JSON.stringify(body),
    })
  },
  selectPreset: (setupId: string, preset: string) =>
    request<AutoSetupStatus>(`/acquisition/auto-setups/${setupId}/preset/${preset}`, { method: 'POST' }),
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
    statistics_y_start?: number
    statistics_y_end?: number
    dark_current_profile?: string | null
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

  suggestRecordingName: () => request<{ output_name: string }>('/recording/next-name'),
  getExposureScan: () => request<ExposureScanJob | null>('/exposure-scan/status'),
  startExposureScan: (config: ExposureScanRequest) => request<ExposureScanJob>('/exposure-scan/start', { method: 'POST', body: JSON.stringify(config) }),
  cancelExposureScan: () => request<ExposureScanJob>('/exposure-scan/cancel', { method: 'POST' }),
  restoreExposureScan: (id: string) => request<ExposureScanJob>(`/exposure-scan/${id}/restore`, { method: 'POST' }),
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
  getCalibrationReferences: () => request<CalibrationReferenceCatalog>('/calibration/references'),
  renameCalibrationReference: (id: string, name: string) => request<CalibrationReferenceCatalog>(`/calibration/references?object_id=${encodeURIComponent(id)}`, {
    method: 'PATCH', body: JSON.stringify({ name }),
  }),
  deleteCalibrationReference: (id: string) => request<CalibrationReferenceCatalog>(`/calibration/references?object_id=${encodeURIComponent(id)}`, { method: 'DELETE' }),
  renameCalibrationProfile: (id: string, name: string) => request<CalibrationProfile>(`/calibration/profiles/${encodeURIComponent(id)}`, {
    method: 'PATCH', body: JSON.stringify({ name }),
  }),
  deleteCalibrationProfile: (id: string) => request<void>(`/calibration/profiles/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  importCalibrationProfile: (file: File, binning: 1 | 2) => request<CalibrationProfile>(`/calibration/profiles/import?filename=${encodeURIComponent(file.name)}&binning=${binning}`, {
    method: 'POST', body: file, headers: { 'Content-Type': 'application/json' },
  }),
  importCalibrationReferences: (file: File) => request<CalibrationReferenceImportResult>(`/calibration/references/import?filename=${encodeURIComponent(file.name)}`, {
    method: 'POST', body: file,
  }),
  measureCalibration: (objectId: string, region: CalibrationRegion, expectedSettings: {
    mode: string; pixel_format: string; exposure_us: number; gain_db: number;
    binning: Binning; roi: Roi | null; frame_width: number; frame_height: number;
  }) =>
    request<CalibrationMeasurement>('/calibration/measurements', {
      method: 'POST', body: JSON.stringify({ object_id: objectId, region, frame_count: 8, expected_settings: expectedSettings }),
    }),
  removeCalibrationMeasurement: (id: string) => request<void>(`/calibration/measurements/${id}`, { method: 'DELETE' }),
  solveCalibration: (ids: string[], minimum: number, maximum: number, channels: number, direction: CalibrationDirectionChoice = 'auto', model: CalibrationModelChoice = 'auto', useDerivative = true, searchRegion?: Pick<CalibrationRegion, 'y_start' | 'y_end'>, usePeaks = true) =>
    request<CalibrationResult>('/calibration/solve', {
      method: 'POST', body: JSON.stringify({ measurement_ids: ids, minimum_nm: minimum, maximum_nm: maximum, channels, direction, model, use_derivative: useDerivative, search_region: searchRegion, use_peaks: usePeaks }),
    }),
  saveCalibration: (name: string, resultId: string) => request<CalibrationProfile>('/calibration/profiles', {
    method: 'POST', body: JSON.stringify({ name, result_id: resultId }),
  }),
  restoreCalibrationMeasurements: (profileId: string) => request<RestoredCalibrationMeasurements>(`/calibration/profiles/${encodeURIComponent(profileId)}/measurements`, { method: 'POST' }),
  planDarkCurrent: (body: DarkCurrentRequest) => request<DarkCurrentPlan>('/dark-current/plan', {
    method: 'POST', body: JSON.stringify(body),
  }),
  startDarkCurrent: (body: DarkCurrentRequest) => request<DarkCurrentJob>('/dark-current/jobs', {
    method: 'POST', body: JSON.stringify(body),
  }),
  getActiveDarkCurrent: () => request<{ job: DarkCurrentJob | null }>('/dark-current/jobs/active'),
  getDarkCurrentJob: (id: string) => request<DarkCurrentJob>(`/dark-current/jobs/${encodeURIComponent(id)}`),
  cancelDarkCurrent: (id: string) => request<DarkCurrentJob>(`/dark-current/jobs/${encodeURIComponent(id)}/cancel`, { method: 'POST' }),
  listDarkCurrentProfiles: () => request<{ profiles: DarkCurrentProfile[] }>('/dark-current/profiles'),
  renameDarkCurrentProfile: (id: string, name: string) => request<DarkCurrentProfile>(`/dark-current/profiles/${encodeURIComponent(id)}`, {
    method: 'PATCH', body: JSON.stringify({ name }),
  }),
  deleteDarkCurrentProfile: (id: string) => request<void>(`/dark-current/profiles/${encodeURIComponent(id)}`, { method: 'DELETE' }),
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
  getRgbPresets: () => request<RgbPresetInfo[]>('/hsi/rgb-presets'),
  fetchHsiRgb: async (hsiId: string, body: RgbSynthesisRequest, signal?: AbortSignal) => {
    const response = await fetch(`${API}/hsi/${encodeURIComponent(hsiId)}/rgb`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal,
    })
    if (!response.ok) {
      let detail = 'Ошибка цветосинтеза'
      try {
        const payload = await response.json()
        if (typeof payload.detail === 'string') detail = payload.detail
      } catch {
        /* not JSON */
      }
      throw new Error(detail)
    }
    return response.blob()
  },
  downloadUrl: (path: string) => `/api/v1/files/download?path=${encodeURIComponent(path)}`,
  // Review and export (milestone 5, services/hsi/review.py and export.py).
  getHsiReview: (hsiId: string) => request<HsiReview>(`/hsi/${encodeURIComponent(hsiId)}/review`),
  getHsiSpectrum: (hsiId: string, x: number, y: number, radius = 1) =>
    request<HsiSpectrum>(`/hsi/${encodeURIComponent(hsiId)}/spectrum?x=${x}&y=${y}&radius=${radius}`),
  getExportPlan: (hsiId: string) => request<ExportPlan>(`/hsi/${encodeURIComponent(hsiId)}/export`),
  /** Streamed ZIP; open as a plain link so the browser shows its own download progress. */
  exportZipUrl: (hsiId: string, parts: ExportPartId[], cubeFormat: CubeExportFormat) => {
    const query = new URLSearchParams(parts.map((part) => ['parts', part]))
    query.set('cube_format', cubeFormat)
    return `${API}/hsi/${encodeURIComponent(hsiId)}/export.zip?${query}`
  },
}

export function wsStreamUrl(): string {
  const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
  const host = window.location.host
  return `${proto}://${host}/ws/stream`
}

/** Live scan, auto-setup, session and build events (services/web_api/routers/ws.py). */
export function wsEventsUrl(): string {
  return wsStreamUrl().replace(/\/ws\/stream$/, '/ws/events')
}
