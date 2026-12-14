import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Checkbox,
  Chip,
  FormControl,
  FormControlLabel,
  InputLabel,
  LinearProgress,
  MenuItem,
  Select,
  Stack,
  TextField,
  Typography,
} from '@mui/material'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from '../api/client'
import { AutoSetupPanel } from '../components/AutoSetupPanel'
import {
  BINNING_OPTIONS,
  DEFAULT_CAPTURE_MODE,
  DEFAULT_PIXEL_FORMAT,
  DEFAULT_ROI,
  PIXEL_FORMAT_OPTIONS,
  RECORDING_FPS_MODES,
} from '../constants/capture'
import { useDebouncedValue } from '../hooks/useDebouncedValue'
import { usePreviewStream } from '../hooks/usePreviewStream'
import type { AutoSetupPlan, Binning, RecordingConfig, RecordingStatus, Roi, ScanState, ScanStatus } from '../types/api'

const TERMINAL_SCAN_STATES = new Set<ScanState>(['completed', 'failed', 'cancelled'])
const CAMERA_ACTIVE_STATES = new Set<ScanState>([
  'arming_camera',
  'pre_roll',
  'acquiring',
  'post_roll',
  'processing',
])

const STATE_LABELS: Record<ScanState, string> = {
  pending: 'Подготовка',
  stage_unavailable: 'Требуется решение по слайдеру',
  moving_to_start: 'Перемещение в точку A',
  arming_camera: 'Подготовка камеры',
  pre_roll: 'Предзапись',
  acquiring: 'Сканирование A → B',
  post_roll: 'Завершение прохода',
  processing: 'Обработка записи',
  completed: 'Готово',
  failed: 'Ошибка',
  cancelled: 'Отменено',
}

export function CapturePage() {
  const queryClient = useQueryClient()
  const [mode, setMode] = useState<string>(DEFAULT_CAPTURE_MODE)
  const [appliedPlan, setAppliedPlan] = useState<AutoSetupPlan | null>(null)
  const [autoSetupRunning, setAutoSetupRunning] = useState(false)
  // Dark frame: a short static recording with the lens cap on, at the scan's settings.
  const [darkStatus, setDarkStatus] = useState<RecordingStatus | null>(null)
  const [exposure, setExposure] = useState(15000)
  const [gain, setGain] = useState(20)
  const [pixelFormat, setPixelFormat] = useState<(typeof PIXEL_FORMAT_OPTIONS)[number]['id']>(DEFAULT_PIXEL_FORMAT)
  const [outputName, setOutputName] = useState('scan_001')
  const [unlimited, setUnlimited] = useState(false)
  const [maxDuration, setMaxDuration] = useState(20)
  const [binningId, setBinningId] = useState<(typeof BINNING_OPTIONS)[number]['id']>('2x2')
  const [useRoi, setUseRoi] = useState(false)
  const [roiX, setRoiX] = useState(DEFAULT_ROI.x)
  const [roiY, setRoiY] = useState(DEFAULT_ROI.y)
  const [roiWidth, setRoiWidth] = useState(DEFAULT_ROI.width)
  const [roiHeight, setRoiHeight] = useState(DEFAULT_ROI.height)
  const [roiTouched, setRoiTouched] = useState(false)
  const [active, setActive] = useState<ScanStatus | null>(null)
  const [error, setError] = useState<string | null>(null)

  const { data: cameraStatus } = useQuery({
    queryKey: ['camera-status'],
    queryFn: api.getCameraStatus,
    refetchInterval: 2000,
  })

  const { data: sliderStatus } = useQuery({
    queryKey: ['slider-status'],
    queryFn: api.getSliderStatus,
    refetchInterval: 1500,
  })

  const {
    data: session,
    error: sessionError,
    isFetching: sessionLoading,
    refetch: createNewSession,
  } = useQuery({
    queryKey: ['acquisition-session', cameraStatus?.serial ?? 'default'],
    queryFn: api.createAcquisitionSession,
    enabled: !!cameraStatus?.connected,
    staleTime: Number.POSITIVE_INFINITY,
    retry: false,
  })

  const { data: calibration } = useQuery({
    queryKey: ['calibration'],
    queryFn: api.getCalibration,
    staleTime: 60_000,
  })
  const spectral = calibration?.profiles.find((profile) => profile.name === 'default')?.spectral

  const applyCalibratedRoi = useCallback(() => {
    const roi = spectral?.derived.recommended_capture_roi
    if (!roi) return
    setUseRoi(true)
    setRoiX(roi.x)
    setRoiY(roi.y)
    setRoiWidth(roi.width)
    setRoiHeight(roi.height)
  }, [spectral])

  // With a spectral calibration the default ROI is the calibrated 400-1000 nm
  // strip, until the user edits the ROI by hand.
  useEffect(() => {
    if (spectral && !roiTouched) applyCalibratedRoi()
  }, [spectral, roiTouched, applyCalibratedRoi])

  const binning: Binning = useMemo(() => {
    const option = BINNING_OPTIONS.find((item) => item.id === binningId) ?? BINNING_OPTIONS[0]
    return { horizontal: option.horizontal, vertical: option.vertical }
  }, [binningId])

  const roiDraft: Roi | null = useMemo(
    () => (useRoi ? { x: roiX, y: roiY, width: roiWidth, height: roiHeight } : null),
    [useRoi, roiX, roiY, roiWidth, roiHeight],
  )

  const { data: remoteScan } = useQuery({
    queryKey: ['scan', active?.scan_id],
    queryFn: () => api.getScan(active!.scan_id),
    enabled: !!active && !TERMINAL_SCAN_STATES.has(active.state),
    refetchInterval: 250,
  })

  useEffect(() => {
    if (!remoteScan) return
    setActive(remoteScan)
    if (TERMINAL_SCAN_STATES.has(remoteScan.state)) {
      queryClient.invalidateQueries({ queryKey: ['recordings'] })
    }
  }, [remoteScan, queryClient])

  const liveScan = remoteScan ?? active
  const liveRecording = liveScan?.recording
  const frameCount = liveRecording?.frame_count ?? 0
  const elapsedS = liveRecording?.elapsed_s ?? 0
  const measuredFps = liveRecording?.measured_fps ?? (elapsedS > 0 ? frameCount / elapsedS : 0)
  const scanOpen = !!liveScan && !TERMINAL_SCAN_STATES.has(liveScan.state)
  const cameraBusy = !!liveScan && CAMERA_ACTIVE_STATES.has(liveScan.state)
  const darkRunning = !!darkStatus && !['completed', 'failed', 'stopped'].includes(darkStatus.status)
  const previewEnabled = !!cameraStatus?.connected && !cameraBusy && !autoSetupRunning && !darkRunning

  const debouncedExposure = useDebouncedValue(exposure, 350)
  const debouncedGain = useDebouncedValue(gain, 350)
  const debouncedRoi = useDebouncedValue(roiDraft, 350)
  const previewRef = usePreviewStream(previewEnabled, {
    mode,
    pixelFormat: 'mono8',
    exposureUs: debouncedExposure,
    gainDb: debouncedGain,
    binning,
    roi: useRoi ? debouncedRoi : null,
  })

  const cameraSettings: RecordingConfig = useMemo(
    () => ({
      exposure_us: exposure,
      gain_db: gain,
      pixel_format: pixelFormat,
      mode,
      binning,
      roi: roiDraft,
      max_duration_s: unlimited ? null : maxDuration,
      output_name: outputName,
      calibration_profile: 'default',
      frame_orientation: 'h',
    }),
    [exposure, gain, pixelFormat, mode, binning, roiDraft, unlimited, maxDuration, outputName],
  )

  const applyPlan = useCallback((plan: AutoSetupPlan) => {
    setExposure(Math.round(plan.exposure_us))
    setGain(plan.gain_db)
    setMode(plan.mode)
    if (plan.pixel_format === 'mono8' || plan.pixel_format === 'mono16') {
      setPixelFormat(plan.pixel_format)
    }
    if (plan.expected_duration_s != null) {
      setUnlimited(false)
      setMaxDuration(Number(plan.expected_duration_s.toFixed(2)))
    }
    setAppliedPlan(plan)
  }, [])

  const showScan = useCallback(async (scanId: string) => {
    try {
      setActive(await api.getScan(scanId))
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }, [])

  const start = useMutation({
    mutationFn: () => api.startScan(session!.session_id, {
      camera_settings: cameraSettings,
      capture_type: 'experimental',
      // Speed and line count come from the applied auto-setup plan; without
      // one the backend falls back to its conservative default speed.
      stage_speed: appliedPlan?.stage_speed ?? null,
      expected_duration_s: appliedPlan?.expected_duration_s ?? (unlimited ? null : maxDuration),
      expected_frames: appliedPlan?.expected_lines ?? null,
      pre_roll_s: 0.25,
      post_roll_s: 0.25,
    }),
    onSuccess: (scan) => {
      setError(null)
      setActive(scan)
    },
    onError: (err: Error) => setError(err.message),
  })

  const recordDark = useMutation({
    mutationFn: async () => {
      const fps = Number(mode.split('@')[1]) || 10
      const frameS = Math.max(exposure / 1e6, 1 / fps)
      const stamp = new Date().toTimeString().slice(0, 5).replace(':', '')
      const name = `dark_${Math.round(exposure / 1000)}ms_${gain}dB_${binning.horizontal}x${binning.vertical}_${stamp}`
      let status = await api.startRecording({
        ...cameraSettings,
        max_duration_s: Math.max(3, Math.ceil(35 * frameS)),
        output_name: name,
      })
      setDarkStatus(status)
      while (!['completed', 'failed', 'stopped'].includes(status.status)) {
        await new Promise((resolve) => setTimeout(resolve, 500))
        status = await api.getRecording(status.recording_id)
        setDarkStatus(status)
      }
      if (status.status === 'failed') throw new Error(status.error ?? 'Запись тёмного кадра не удалась')
      return status
    },
    onSuccess: () => {
      setError(null)
      queryClient.invalidateQueries({ queryKey: ['recording-files'] })
    },
    onError: (err: Error) => setError(err.message),
  })

  const stop = useMutation({
    mutationFn: () => api.stopScan(liveScan!.scan_id),
    onSuccess: (scan) => setActive(scan),
    onError: (err: Error) => setError(err.message),
  })

  const stageDecision = useMutation({
    mutationFn: (action: 'retry' | 'manual' | 'cancel') =>
      api.decideStageUnavailable(liveScan!.scan_id, action),
    onSuccess: (scan) => {
      setError(null)
      setActive(scan)
    },
    onError: (err: Error) => setError(err.message),
  })

  if (!cameraStatus?.connected) {
    return <Alert severity="info">Сначала подключите камеру на вкладке «Подключение».</Alert>
  }

  const automated = session?.stage_mode === 'automated'
  const automatedPointsReady = !automated || !!sliderStatus?.points_ready
  const settingsDisabled = scanOpen || start.isPending

  return (
    <Stack spacing={3}>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1.5} sx={{ alignItems: { sm: 'center' } }}>
        <Typography variant="h5" sx={{ flexGrow: 1 }}>Сканирующая съёмка</Typography>
        {session && (
          <Chip
            color={automated ? 'success' : 'warning'}
            label={automated ? 'Автоматический слайдер' : 'Ручной режим слайдера'}
          />
        )}
        <Button size="small" variant="outlined" onClick={() => void createNewSession()} disabled={sessionLoading || scanOpen}>
          Обновить режим
        </Button>
      </Stack>

      {error && <Alert severity="error">{error}</Alert>}
      {sessionError && <Alert severity="error">Не удалось создать сессию: {(sessionError as Error).message}</Alert>}
      {sessionLoading && !session && <LinearProgress />}

      {session && automated && !automatedPointsReady && (
        <Alert severity="warning">
          Для автоматического прохода сначала задайте точки A и B на вкладке «Подключение».
        </Alert>
      )}

      {session && !automated && !cameraBusy && (
        <Alert severity="warning">
          <Typography sx={{ fontWeight: 600 }}>Ручной режим слайдера</Typography>
          Установите слайдер в точку A. После этого запустите движение в сторону точки B
          и нажмите «Старт сканирования». Точная синхронизация stage и камеры в этом режиме недоступна.
        </Alert>
      )}

      {session && (
        <AutoSetupPanel
          sessionId={session.session_id}
          automated={automated}
          pointsReady={!!sliderStatus?.points_ready}
          distanceUnits={
            sliderStatus?.point_a != null && sliderStatus?.point_b != null
              ? Math.abs(sliderStatus.point_b - sliderStatus.point_a)
              : null
          }
          disabled={scanOpen}
          baseSettings={cameraSettings}
          onApply={applyPlan}
          onScanStarted={(scanId) => void showScan(scanId)}
          onRunningChange={setAutoSetupRunning}
        />
      )}

      {appliedPlan && (
        <Alert severity="success" onClose={() => setAppliedPlan(null)}>
          Применена автонастройка: {appliedPlan.fps} fps
          {appliedPlan.stage_speed != null ? `, скорость ${appliedPlan.stage_speed} ед./с` : ''}
          {appliedPlan.expected_lines != null ? `, ${appliedPlan.expected_lines} строк` : ''}.
        </Alert>
      )}

      {liveScan?.state === 'stage_unavailable' && (
        <Alert severity="warning">
          <Stack spacing={1.5}>
            <Typography>{liveScan.error}</Typography>
            <Typography>Съёмка ещё не началась. Выберите дальнейшее действие.</Typography>
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
              <Button variant="contained" onClick={() => stageDecision.mutate('retry')} disabled={stageDecision.isPending}>
                Повторить подключение
              </Button>
              <Button variant="outlined" onClick={() => stageDecision.mutate('manual')} disabled={stageDecision.isPending}>
                Продолжить вручную
              </Button>
              <Button color="inherit" onClick={() => stageDecision.mutate('cancel')} disabled={stageDecision.isPending}>
                Отмена
              </Button>
            </Stack>
          </Stack>
        </Alert>
      )}

      <Box sx={{ display: 'flex', gap: 2, flexDirection: { xs: 'column', md: 'row' } }}>
        <Box sx={{ flex: 7, minWidth: 0 }}>
          <Card>
            <CardContent>
              <Stack spacing={2}>
                <TextField label="Exposure (µs)" type="number" value={exposure} onChange={(event) => setExposure(Number(event.target.value))} disabled={settingsDisabled} />
                <TextField label="Gain (dB)" type="number" value={gain} onChange={(event) => setGain(Number(event.target.value))} disabled={settingsDisabled} />

                <FormControl fullWidth>
                  <InputLabel>Глубина цвета</InputLabel>
                  <Select value={pixelFormat} label="Глубина цвета" onChange={(event) => setPixelFormat(event.target.value as (typeof PIXEL_FORMAT_OPTIONS)[number]['id'])} disabled={settingsDisabled}>
                    {PIXEL_FORMAT_OPTIONS.map((option) => <MenuItem key={option.id} value={option.id}>{option.label}</MenuItem>)}
                  </Select>
                </FormControl>

                <FormControl fullWidth>
                  <InputLabel>Частота кадров</InputLabel>
                  <Select
                    value={mode}
                    label="Частота кадров"
                    onChange={(event) => {
                      setMode(event.target.value)
                      // A different fps invalidates the planned speed/line count.
                      setAppliedPlan(null)
                    }}
                    disabled={settingsDisabled}
                  >
                    {RECORDING_FPS_MODES.map((option) => <MenuItem key={option.id} value={option.id}>2048×1536 @ {option.label}</MenuItem>)}
                    {!RECORDING_FPS_MODES.some((option) => option.id === mode) && (
                      <MenuItem value={mode}>2048×1536 @ {mode.split('@')[1]} fps (авто)</MenuItem>
                    )}
                  </Select>
                </FormControl>

                <TextField label="Имя файла" value={outputName} onChange={(event) => setOutputName(event.target.value)} disabled={settingsDisabled} />

                <Typography variant="subtitle2">Биннинг</Typography>
                <FormControl fullWidth>
                  <InputLabel>Биннинг сенсора</InputLabel>
                  <Select value={binningId} label="Биннинг сенсора" onChange={(event) => setBinningId(event.target.value as (typeof BINNING_OPTIONS)[number]['id'])} disabled={settingsDisabled}>
                    {BINNING_OPTIONS.map((option) => <MenuItem key={option.id} value={option.id}>{option.label}</MenuItem>)}
                  </Select>
                </FormControl>

                <Typography variant="subtitle2">ROI (область сенсора)</Typography>
                <FormControlLabel control={<Checkbox checked={useRoi} onChange={(event) => { setRoiTouched(true); setUseRoi(event.target.checked) }} disabled={settingsDisabled} />} label="Использовать ROI" />
                {useRoi && (
                  <Box sx={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 1 }}>
                    <TextField label="X" type="number" value={roiX} onChange={(event) => { setRoiTouched(true); setRoiX(Number(event.target.value)) }} disabled={settingsDisabled} />
                    <TextField label="Y" type="number" value={roiY} onChange={(event) => { setRoiTouched(true); setRoiY(Number(event.target.value)) }} disabled={settingsDisabled} />
                    <TextField label="Ширина" type="number" value={roiWidth} onChange={(event) => { setRoiTouched(true); setRoiWidth(Number(event.target.value)) }} disabled={settingsDisabled} />
                    <TextField label="Высота" type="number" value={roiHeight} onChange={(event) => { setRoiTouched(true); setRoiHeight(Number(event.target.value)) }} disabled={settingsDisabled} />
                  </Box>
                )}
                {spectral ? (
                  <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} sx={{ alignItems: { sm: 'center' } }}>
                    <Typography variant="caption" color="text.secondary" sx={{ flex: 1 }}>
                      Калибровка: {spectral.range_nm[0]}–{spectral.range_nm[1]} нм = строки сенсора{' '}
                      {Math.round(spectral.derived.rows_for_range[0])}–{Math.round(spectral.derived.rows_for_range[1])},{' '}
                      {spectral.derived.nm_per_row_at_center.toFixed(2)} нм/строку (без биннинга)
                    </Typography>
                    <Button size="small" onClick={applyCalibratedRoi} disabled={settingsDisabled}>
                      ROI из калибровки
                    </Button>
                  </Stack>
                ) : (
                  <Alert severity="warning">
                    Нет спектральной калибровки: ROI по умолчанию может не совпадать со спектром. Откалибруйте по лазеру на странице «Сборка HSI».
                  </Alert>
                )}

                <FormControlLabel control={<Checkbox checked={unlimited} onChange={(event) => setUnlimited(event.target.checked)} disabled={settingsDisabled} />} label="Без лимита по времени (в ручном режиме используется Stop)" />
                {!unlimited && <TextField label="Ожидаемая длительность (с)" type="number" value={maxDuration} onChange={(event) => setMaxDuration(Number(event.target.value))} disabled={settingsDisabled} />}

                <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} sx={{ alignItems: { sm: 'center' } }}>
                  <Button
                    variant="contained"
                    size="large"
                    onClick={() => start.mutate()}
                    disabled={!session || scanOpen || start.isPending || !automatedPointsReady}
                  >
                    Старт сканирования
                  </Button>
                  <Button variant="contained" color="warning" onClick={() => stop.mutate()} disabled={!cameraBusy || stop.isPending}>
                    Stop
                  </Button>
                  <Button
                    variant="outlined"
                    onClick={() => recordDark.mutate()}
                    disabled={!cameraStatus?.connected || scanOpen || autoSetupRunning || recordDark.isPending}
                  >
                    {recordDark.isPending ? 'Тёмный кадр…' : 'Тёмный кадр (крышка)'}
                  </Button>
                  {cameraBusy && (
                    <Typography variant="body2" color="text.secondary">
                      {elapsedS.toFixed(1)} с · {frameCount} кадров{measuredFps > 0 ? ` · ${measuredFps.toFixed(1)} fps` : ''}
                    </Typography>
                  )}
                </Stack>
                <Typography variant="caption" color="text.secondary">
                  {darkStatus?.status === 'completed'
                    ? `Тёмный кадр записан: ${darkStatus.file_path?.split('/').pop() ?? ''}, ${darkStatus.frame_count} кадров. Снимите крышку; на странице «Сборка HSI» выберите его как тёмный ток.`
                    : 'Тёмный кадр: наденьте крышку на объектив и нажмите кнопку — короткая запись с текущими экспозицией, усилением, ROI и биннингом (после автонастройки). При их смене запишите заново.'}
                </Typography>
              </Stack>
            </CardContent>
          </Card>
        </Box>

        <Box sx={{ flex: 5, minWidth: 0 }}>
          <Card sx={{ height: '100%' }}>
            <CardContent>
              <Typography variant="subtitle1" gutterBottom>Превью</Typography>
              <Box sx={{ bgcolor: '#000', borderRadius: 2, width: '100%', overflow: 'hidden', lineHeight: 0 }}>
                {cameraBusy ? (
                  <Box sx={{ minHeight: 200, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                    <Typography color="grey.500">{liveScan?.state === 'processing' ? 'Обработка записи…' : 'Камера выполняет скан'}</Typography>
                  </Box>
                ) : (
                  <img ref={previewRef} alt="preview" style={{ width: '100%', height: 'auto', display: 'block', verticalAlign: 'top' }} />
                )}
              </Box>
            </CardContent>
          </Card>
        </Box>
      </Box>

      {liveScan && (
        <Card>
          <CardContent>
            <Stack spacing={2}>
              <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap' }}>
                <Typography variant="subtitle1">Статус: {STATE_LABELS[liveScan.state]}</Typography>
                <Chip size="small" label={liveScan.plan.stage_mode === 'automated' ? 'automated' : 'manual'} />
                {liveScan.telemetry && <Chip size="small" variant="outlined" label={`sync: ${liveScan.telemetry.sync_confidence}`} />}
              </Stack>
              {cameraBusy && <LinearProgress />}
              {liveScan.error && <Alert severity="error">{liveScan.error}</Alert>}
              <Box sx={{ display: 'grid', gridTemplateColumns: '180px 1fr', gap: 1 }}>
                <Typography color="text.secondary">Кадров</Typography><Typography>{frameCount}</Typography>
                <Typography color="text.secondary">Синхронизация</Typography><Typography>{liveScan.plan.sync_strategy}</Typography>
                {liveRecording?.file_path && <><Typography color="text.secondary">Файл</Typography><Typography sx={{ wordBreak: 'break-all' }}>{liveRecording.file_path}</Typography></>}
                {liveRecording?.metadata_path && <><Typography color="text.secondary">Метаданные</Typography><Typography sx={{ wordBreak: 'break-all' }}>{liveRecording.metadata_path}</Typography></>}
                {liveScan.telemetry?.measured_duration_s != null && <><Typography color="text.secondary">Движение stage</Typography><Typography>{liveScan.telemetry.measured_duration_s.toFixed(3)} с</Typography></>}
                {liveScan.telemetry?.measured_velocity != null && <><Typography color="text.secondary">Скорость (изм.)</Typography><Typography>{liveScan.telemetry.measured_velocity.toFixed(0)} ед./с{liveScan.telemetry.velocity_cv != null ? ` · разброс ${(liveScan.telemetry.velocity_cv * 100).toFixed(1)}%` : ''}</Typography></>}
                {liveScan.telemetry?.motion_frame_start != null && <><Typography color="text.secondary">Кадры движения A→B</Typography><Typography>{liveScan.telemetry.motion_frame_start}–{liveScan.telemetry.motion_frame_end} ({liveScan.telemetry.motion_lines} строк{liveScan.telemetry.units_per_line != null ? `, шаг ${liveScan.telemetry.units_per_line.toFixed(2)} ед.` : ''})</Typography></>}
                {liveScan.telemetry?.frame_number_gaps != null && <><Typography color="text.secondary">Пропущено кадров</Typography><Typography>{liveScan.telemetry.frame_number_gaps}</Typography></>}
              </Box>
              {!!liveScan.telemetry?.qc_flags.length && <Alert severity="warning">QC: {liveScan.telemetry.qc_flags.join(', ')}</Alert>}
            </Stack>
          </CardContent>
        </Card>
      )}
    </Stack>
  )
}
