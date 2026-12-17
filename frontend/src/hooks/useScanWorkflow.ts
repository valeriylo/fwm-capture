import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from '../api/client'
import { RIG_CALIBRATION_PROFILE, rigLaserCalibration } from '../constants/calibration'
import { DEFAULT_CAPTURE_MODE, SCAN_BINNING_OPTIONS, SCAN_DEFAULT_PIXEL_FORMAT } from '../constants/capture'
import type { AcquisitionSession, AutoSetupPlan, BuildJobStatus, RecordingConfig, Roi, ScanState, ScanStatus } from '../types/api'
import { deriveSteps, scanForDisplay } from '../utils/scanSteps'
import type { StepInfo } from '../utils/scanSteps'
import { darkMatchesSettings, usableDark } from '../utils/sessionDark'
import { useLiveEvents } from './useLiveEvents'
import { useSessionState } from './useSessionState'
import type { RigHardware } from './useRigHardware'

export const TERMINAL_SCAN_STATES = new Set<ScanState>(['completed', 'failed', 'cancelled'])
export const CAMERA_ACTIVE_STATES = new Set<ScanState>(['arming_camera', 'pre_roll', 'acquiring', 'post_roll', 'processing'])
const BUILD_DONE = new Set(['completed', 'failed'])

export type BinningId = (typeof SCAN_BINNING_OPTIONS)[number]['id']

/** What the scan records with. Hidden behind the inspector's «Изменить». */
export interface CaptureSettings {
  exposureUs: number
  gainDb: number
  pixelFormat: 'mono8' | 'mono16'
  /** Camera mode "2048x1536@<fps>"; auto-setup picks the fps. */
  mode: string
  binningId: BinningId
  /** Sensor rows/columns kept; null = full frame. Defaults to the laser-calibrated 400–1000 nm strip. */
  roi: Roi | null
  /** Expected pass length without an auto-setup plan; null = until Stop. */
  maxDurationS: number | null
}

/** Where the current settings came from: shown in the inspector. */
export type SettingsSource = 'default' | 'auto' | 'dark' | 'manual'

const DEFAULT_SETTINGS: CaptureSettings = {
  exposureUs: 15000,
  gainDb: 0,
  pixelFormat: SCAN_DEFAULT_PIXEL_FORMAT,
  mode: DEFAULT_CAPTURE_MODE,
  binningId: '2x2',
  roi: null,
  maxDurationS: 20,
}

/** A plan is applied once; the key tells a new auto-setup result from one already applied. */
function planKey(sessionId: string, plan: AutoSetupPlan): string {
  return JSON.stringify([sessionId, plan])
}

function settingsFromPlan(previous: CaptureSettings, plan: AutoSetupPlan): CaptureSettings {
  const planned = plan.scan_request.camera_settings
  const binning = SCAN_BINNING_OPTIONS.find(
    (item) => item.horizontal === planned.binning?.horizontal && item.vertical === planned.binning?.vertical,
  )
  return {
    ...previous,
    exposureUs: Math.round(plan.exposure_us),
    gainDb: plan.gain_db,
    mode: plan.mode,
    pixelFormat: plan.pixel_format === 'mono8' || plan.pixel_format === 'mono16' ? plan.pixel_format : previous.pixelFormat,
    // Binning and ROI are the ones auto-setup measured with, so the scan matches the session dark.
    binningId: binning?.id ?? previous.binningId,
    roi: planned.roi ?? null,
    maxDurationS: plan.expected_duration_s != null ? Number(plan.expected_duration_s.toFixed(2)) : previous.maxDurationS,
  }
}

/**
 * State of the slider-scan workflow (pages/ScanPage.tsx), moved out of the
 * page in milestone 4 so every step reads the same facts:
 *
 * - session: resumed when the camera is connected (POST sessions/resume);
 *   without a camera the latest session is shown read-only, so its scans can
 *   still be built and viewed away from the rig;
 * - capture settings: kept across page changes (useSessionState); a new
 *   auto-setup plan in the session is applied once, automatically; edits in
 *   the inspector mark them «вручную»;
 * - scan, dark, build: the latest state from REST, kept fresh by /ws/events.
 */
export function useScanWorkflow(hw: RigHardware) {
  const queryClient = useQueryClient()
  const cameraStatus = hw.cameraStatus
  const sliderStatus = hw.sliderStatus
  const cameraConnected = !!cameraStatus?.connected
  const { connected: live } = useLiveEvents(true)

  // --- session ---------------------------------------------------------
  // Settings, the open scan and the file name below are keyed by session id.
  const sessionKey = cameraConnected ? ['acquisition-session', 'resume', cameraStatus?.serial ?? ''] : ['acquisition-session', 'latest']
  const sessionQuery = useQuery({
    queryKey: sessionKey,
    queryFn: cameraConnected ? api.resumeAcquisitionSession : api.getLatestAcquisitionSession,
    staleTime: Number.POSITIVE_INFINITY,
    retry: false,
  })
  const session = sessionQuery.data ?? null
  const { data: sessionRecord } = useQuery({
    queryKey: ['acquisition-session-record', session?.session_id],
    queryFn: () => api.getAcquisitionSession(session!.session_id),
    enabled: !!session,
    initialData: session ?? undefined,
    refetchInterval: live ? false : 2000,
  })
  const record: AcquisitionSession | null = sessionRecord ?? session
  const storeSession = useCallback(
    (updated: AcquisitionSession) => queryClient.setQueryData(['acquisition-session-record', updated.session_id], updated),
    [queryClient],
  )
  const [error, setError] = useState<string | null>(null)
  const newSession = useMutation({
    mutationFn: api.createAcquisitionSession,
    onSuccess: (created) => {
      setSetupDirty(false)
      setError(null)
      queryClient.setQueryData(sessionKey, created)
      storeSession(created)
    },
    onError: (err: Error) => setError(err.message),
  })

  // --- rig facts -------------------------------------------------------
  const { data: calibration } = useQuery({ queryKey: ['calibration'], queryFn: api.getCalibration, staleTime: 60_000 })
  const laser = rigLaserCalibration(calibration?.profiles)
  const { data: stageProfile } = useQuery({ queryKey: ['stage-profile', sliderStatus?.device_id], queryFn: api.getStageProfile, retry: false })
  const rangeUnits = sliderStatus?.point_a != null && sliderStatus?.point_b != null
    ? Math.abs(sliderStatus.point_b - sliderStatus.point_a)
    : null
  const rangeMm = rangeUnits != null && stageProfile?.mm_per_unit ? rangeUnits * stageProfile.mm_per_unit : null

  // --- capture settings --------------------------------------------------
  // Kept per session: a new session starts from the defaults, never from the
  // previous session's auto-setup, dark or hand edits.
  const sid = record?.session_id ?? 'none'
  const [settings, setSettings] = useSessionState<CaptureSettings>('scan', `settings:${sid}`, DEFAULT_SETTINGS)
  const [source, setSource] = useSessionState<SettingsSource>('scan', `settingsSource:${sid}`, 'default')
  const [appliedPlan, setAppliedPlan] = useSessionState<string | null>('scan', `appliedPlan:${sid}`, null)

  // The file name is not a camera setting: changing it keeps the plan. Null =
  // the next free name (GET recording/next-name), refreshed after every scan.
  const [chosenName, setChosenName] = useSessionState<string | null>('scan', `outputName:${sid}`, null)
  const suggestedName = useQuery({
    queryKey: ['recording-next-name'],
    queryFn: api.suggestRecordingName,
    enabled: cameraConnected,
    retry: false,
  })
  const outputName = chosenName?.trim() || suggestedName.data?.output_name || null
  /** What the name field shows while it is edited (may be empty). */
  const outputNameDraft = chosenName ?? suggestedName.data?.output_name ?? ''

  // With a laser calibration the default ROI is its 400–1000 nm strip.
  useEffect(() => {
    const roi = laser?.derived.recommended_capture_roi
    if (roi && source === 'default' && !settings.roi) setSettings((previous) => ({ ...previous, roi }))
  }, [laser, source, settings.roi, setSettings])

  const plan = record?.plan ?? null
  useEffect(() => {
    if (!record || !plan) return
    const key = planKey(record.session_id, plan)
    if (key === appliedPlan) return
    setSettings((previous) => settingsFromPlan(previous, plan))
    setSource('auto')
    setAppliedPlan(key)
  }, [record, plan, appliedPlan, setSettings, setSource, setAppliedPlan])

  // A session with a dark but no auto-setup (dark recorded with settings set
  // by hand): after a reload, take the dark's settings, so the next scan still
  // matches it. Never over settings the user has chosen.
  const sessionDark = usableDark(record?.dark)
  useEffect(() => {
    if (!record || plan || source !== 'default' || !sessionDark) return
    const fingerprint = sessionDark.settings
    const binningOption = SCAN_BINNING_OPTIONS.find(
      (item) => item.horizontal === fingerprint.binning.horizontal && item.vertical === fingerprint.binning.vertical,
    )
    setSettings((previous) => ({
      ...previous,
      exposureUs: Math.round(fingerprint.exposure_us),
      gainDb: fingerprint.gain_db,
      pixelFormat: fingerprint.pixel_format === 'mono8' ? 'mono8' : 'mono16',
      binningId: binningOption?.id ?? previous.binningId,
      roi: fingerprint.roi ?? null,
    }))
    setSource('dark')
  }, [record, plan, source, sessionDark, setSettings, setSource])

  /** Inspector edits: the plan's values stop being the source. */
  const editSettings = useCallback((patch: Partial<CaptureSettings>) => {
    setSettings((previous) => ({ ...previous, ...patch }))
    setSource('manual')
  }, [setSettings, setSource])
  const restorePlan = useCallback(() => {
    if (!plan) return
    setSettings((previous) => settingsFromPlan(previous, plan))
    setSource('auto')
  }, [plan, setSettings, setSource])

  const binning = useMemo(() => {
    const option = SCAN_BINNING_OPTIONS.find((item) => item.id === settings.binningId) ?? SCAN_BINNING_OPTIONS[0]
    return { horizontal: option.horizontal, vertical: option.vertical }
  }, [settings.binningId])
  const cameraSettings: RecordingConfig = useMemo(() => ({
    exposure_us: settings.exposureUs,
    gain_db: settings.gainDb,
    pixel_format: settings.pixelFormat,
    mode: settings.mode,
    binning,
    roi: settings.roi,
    max_duration_s: settings.maxDurationS,
    output_name: outputName,
    calibration_profile: RIG_CALIBRATION_PROFILE,
    frame_orientation: 'h',
  }), [settings, binning, outputName])

  // --- scan ------------------------------------------------------------
  const [active, setActive] = useSessionState<ScanStatus | null>('scan', `activeScan:${sid}`, null)
  const { data: remoteScan } = useQuery({
    queryKey: ['scan', active?.scan_id],
    queryFn: () => api.getScan(active!.scan_id),
    enabled: !!active && !TERMINAL_SCAN_STATES.has(active.state),
    refetchInterval: live ? 2000 : 250,
  })
  useEffect(() => {
    if (!remoteScan) return
    setActive(remoteScan)
    if (TERMINAL_SCAN_STATES.has(remoteScan.state)) {
      queryClient.invalidateQueries({ queryKey: ['recordings'] })
      queryClient.invalidateQueries({ queryKey: ['recording-next-name'] })
      queryClient.invalidateQueries({ queryKey: ['camera-status'] })
      queryClient.invalidateQueries({ queryKey: ['slider-status'] })
    }
  }, [remoteScan, queryClient, setActive])
  const scan = scanForDisplay(remoteScan ?? active)
  const scanOpen = !!scan && !TERMINAL_SCAN_STATES.has(scan.state)
  const cameraBusy = !!scan && CAMERA_ACTIVE_STATES.has(scan.state)
  const showScan = useCallback(async (scanId: string) => {
    try {
      setActive(await api.getScan(scanId))
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }, [setActive])

  const automated = !!sliderStatus?.connected
  const pointsReady = !!sliderStatus && (!automated || !!sliderStatus.control_available && !!sliderStatus.points_ready
    && !sliderStatus.points_restored_at && !sliderStatus.jogging && !sliderStatus.motion_active)
  const staleRange = !!plan?.stage_speed && (!automated || sliderStatus?.point_a !== plan.scan_request.stage_start
    || sliderStatus?.point_b !== plan.scan_request.stage_end || !!plan.stage_device_id && sliderStatus?.device_id !== plan.stage_device_id)
  const [setupDirty, setSetupDirty] = useState(false)
  const [setupId, setSetupId] = useSessionState<string | null>('scan', `setupId:${sid}`, null)
  const cancelSetup = useMutation({
    mutationFn: () => api.cancelAutoSetup(setupId!),
    onSuccess: (updated) => queryClient.setQueryData(['auto-setup', updated.setup_id], updated),
    onError: (err: Error) => setError(err.message),
  })
  const startScan = useMutation({
    mutationFn: () => api.startScan(record!.session_id, {
      camera_settings: cameraSettings,
      capture_type: 'experimental',
      // Pin intent and endpoints. The server matches the current session
      // plan and rescales the command if fps or horizontal binning changed.
      stage_mode: automated ? 'automated' : 'manual',
      // Include the actual command for an unchanged plan. The server still
      // validates the device, endpoints and rate before any motion.
      sync_from_setup: automated && !!plan?.stage_speed,
      stage_speed: automated && source === 'auto' ? plan?.stage_speed : undefined,
      stage_start: automated ? sliderStatus?.point_a : null,
      stage_end: automated ? sliderStatus?.point_b : null,
      expected_duration_s: settings.maxDurationS,
      pre_roll_s: 0.25,
      post_roll_s: 0.25,
    }),
    onSuccess: (started) => {
      setError(null)
      setActive(started)
      // The name is used: the next scan of the session gets the next free one.
      setChosenName(null)
      queryClient.invalidateQueries({ queryKey: ['recording-next-name'] })
    },
    onError: (err: Error) => setError(err.message),
  })
  const stopScan = useMutation({
    mutationFn: () => api.stopScan(scan!.scan_id),
    onSuccess: (stopped) => {
      queryClient.setQueryData(['scan', stopped.scan_id], stopped)
      setActive(stopped)
    },
    onError: (err: Error) => setError(err.message),
  })
  const stageDecision = useMutation({
    mutationFn: (action: 'retry' | 'manual' | 'cancel') => api.decideStageUnavailable(scan!.scan_id, action),
    onSuccess: (updated) => {
      setError(null)
      setActive(updated)
    },
    onError: (err: Error) => setError(err.message),
  })

  // --- dark ------------------------------------------------------------
  const dark = record?.dark ?? null
  const darkRunning = dark?.state === 'recording'
  // A failed retake keeps the previous dark: scans can still use it.
  const validDark = usableDark(dark)
  const darkFits = !!validDark && darkMatchesSettings(validDark.settings, cameraSettings)
  const recordDark = useMutation({
    mutationFn: () => api.startSessionDark(record!.session_id, { camera_settings: cameraSettings, frames: 35 }),
    onSuccess: (updated) => {
      setError(null)
      storeSession(updated)
    },
    onError: (err: Error) => setError(err.message),
  })
  useEffect(() => {
    if (dark?.state === 'completed') queryClient.invalidateQueries({ queryKey: ['recording-files'] })
  }, [dark?.state, queryClient])

  // --- build of the latest completed scan ----------------------------------
  const completedScans = record?.scans.filter((item) => item.state === 'completed' && !!item.file_path) ?? []
  const buildScan = completedScans[completedScans.length - 1] ?? null
  const { data: buildJob } = useQuery({
    queryKey: ['build-job', buildScan?.build_job_id],
    queryFn: () => api.getBuildStatus(buildScan!.build_job_id!),
    enabled: !!buildScan?.build_job_id,
    refetchInterval: (query) =>
      BUILD_DONE.has((query.state.data as BuildJobStatus | undefined)?.status ?? '') ? false : live ? 3000 : 700,
  })
  const { data: buildResult } = useQuery({
    queryKey: ['build-result', buildScan?.build_job_id],
    queryFn: () => api.getBuildResult(buildScan!.build_job_id!),
    enabled: buildJob?.status === 'completed',
    staleTime: Number.POSITIVE_INFINITY,
  })

  // --- camera ownership --------------------------------------------------
  const [autoSetupRunning, setAutoSetupRunning] = useState(false)
  /** Another tab or client holds the camera (scan, auto-setup, dark). */
  const busyElsewhere = !!cameraStatus?.busy_with && !scanOpen && !autoSetupRunning && !darkRunning
  const cameraFree = cameraConnected && !cameraBusy && !autoSetupRunning && !darkRunning && !busyElsewhere

  // --- manual checks (scene, focus), per session ---------------------------
  const [checks, setChecks] = useSessionState<Record<string, { scene?: boolean; focus?: boolean }>>('scan', 'checks', {})
  const sessionChecks = (record && checks[record.session_id]) || {}
  const confirm = useCallback((check: 'scene' | 'focus', value = true) => {
    if (!record) return
    setChecks((previous) => ({ ...previous, [record.session_id]: { ...previous[record.session_id], [check]: value } }))
  }, [record, setChecks])

  const steps: StepInfo[] = deriveSteps({
    cameraConnected,
    sliderConnected: !!sliderStatus?.connected,
    pointsReady: !!sliderStatus?.points_ready,
    pointsRestored: !!sliderStatus?.points_restored_at,
    rangeMm,
    rangeUnits,
    sceneConfirmed: !!sessionChecks.scene,
    focusConfirmed: !!sessionChecks.focus,
    autoSetupRunning,
    plan,
    settingsOverridden: !!plan && (source === 'manual' || setupDirty || staleRange),
    dark: dark
      ? darkRunning || !validDark
        ? { state: dark.state, frames: dark.frame_count ?? 0, fits: darkFits }
        : { state: 'completed', frames: validDark.frame_count ?? 0, fits: darkFits }
      : null,
    scan: { running: scanOpen, fraction: scan?.progress?.fraction ?? null, completed: completedScans.length },
    build: {
      state: !buildJob ? 'none' : buildJob.status === 'completed' ? 'done' : buildJob.status === 'failed' ? 'failed' : 'running',
      fraction: buildJob?.progress ?? null,
    },
  })

  return {
    live, error, setError, cameraConnected,
    session: record, sessionLoading: sessionQuery.isFetching, sessionError: sessionQuery.error as Error | null,
    refreshSession: sessionQuery.refetch, newSession, storeSession,
    laser, stageProfile, rangeUnits, rangeMm, sliderStatus,
    settings, source, editSettings, restorePlan, cameraSettings, plan, outputName, outputNameDraft, setOutputName: setChosenName,
    scan, scanOpen, cameraBusy, startScan, stopScan, stageDecision, showScan, automated, pointsReady,
    dark, validDark, darkRunning, darkFits, recordDark,
    completedScans, buildScan, buildJob, buildResult,
    autoSetupRunning, setAutoSetupRunning, busyElsewhere, cameraFree, staleRange, setupDirty, setSetupDirty, setupId, setSetupId, cancelSetup,
    checks: sessionChecks, confirm,
    steps,
  }
}

export type ScanWorkflow = ReturnType<typeof useScanWorkflow>
