import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Checkbox,
  FormControl,
  FormControlLabel,
  FormHelperText,
  InputLabel,
  LinearProgress,
  MenuItem,
  Select,
  Stack,
  TextField,
  Typography,
} from '@mui/material'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useState } from 'react'
import { BINNING_OPTIONS, DEFAULT_CAPTURE_MODE, DEFAULT_PIXEL_FORMAT, DEFAULT_ROI, PIXEL_FORMAT_OPTIONS, RECORDING_FPS_MODES } from '../constants/capture'
import { useDebouncedValue } from '../hooks/useDebouncedValue'
import { PreviewRange } from '../components/PreviewRange'
import { RecordingDiagnostics } from '../components/RecordingDiagnostics'
import { ZifonScanOverview } from '../components/ZifonScanOverview'
import { useCalibrationProfile } from '../hooks/useCalibrationProfile'
import { useSpectralRows, validSpectralRows } from '../hooks/useSpectralRows'
import { usePreviewStream } from '../hooks/usePreviewStream'
import { useSessionState } from '../hooks/useSessionState'
import { api } from '../api/client'
import type { Binning, RecordingConfig, RecordingStatus, Roi } from '../types/api'

const MAX_AUTO_EXPOSURE_US = 500_000

export function CapturePage() {
  const queryClient = useQueryClient()
  const { profile: storedProfile, setProfile } = useCalibrationProfile()
  const [binningId, setBinningId] = useSessionState<(typeof BINNING_OPTIONS)[number]['id']>('capture', 'binningId', '2x2')
  const automatic = storedProfile === 'auto' || storedProfile === 'recorded'
  const profile = automatic ? `default_${binningId}` : storedProfile
  const [darkProfile, setDarkProfile] = useSessionState('capture', 'darkProfile', '')
  const darkProfiles = useQuery({ queryKey: ['dark-current-profiles'], queryFn: api.listDarkCurrentProfiles })
  const selectedDarkProfile = darkProfiles.data?.profiles.find(item => item.id === darkProfile)
  const { data: calibration, error: calibrationError } = useQuery({ queryKey: ['calibration'], queryFn: api.getCalibration })
  const selectedProfile = calibration?.profiles.find((item) => item.name === profile)
  const calibrated = selectedProfile?.result
  const { rows: manualRows, setRows: setSpectralRows, valid: manualRowsValid } = useSpectralRows()
  const spectralRows = calibrated ? { start: calibrated.roi_y_start, end: calibrated.roi_y_end } : manualRows
  const spectralRowsValid = !!calibrated || manualRowsValid
  const debouncedSpectralRows = useDebouncedValue(spectralRows, 350)
  const measurementRows = validSpectralRows(debouncedSpectralRows) ? debouncedSpectralRows : undefined
  const [mode, setMode] = useSessionState<(typeof RECORDING_FPS_MODES)[number]['id']>('capture', 'mode', DEFAULT_CAPTURE_MODE)
  const [exposure, setExposure] = useSessionState('capture', 'exposure', 15000)
  const [gain, setGain] = useSessionState('capture', 'gain', 20)
  const [pixelFormat, setPixelFormat] = useSessionState<(typeof PIXEL_FORMAT_OPTIONS)[number]['id']>('capture', 'pixelFormat', DEFAULT_PIXEL_FORMAT)
  const [recordingFormat, setRecordingFormat] = useSessionState<'raw' | 'avi' | 'mkv'>('capture', 'recordingFormat', 'raw')
  const [zifonRecordingFormat, setZifonRecordingFormat] = useSessionState<'raw' | 'avi' | 'mkv'>('capture', 'zifonRecordingFormat', 'raw')
  const [manualOutputName, setManualOutputName] = useSessionState<string | null>('capture', 'manualOutputName', null)
  const [submittedName, setSubmittedName] = useSessionState('capture', 'submittedName', '')
  const [unlimited, setUnlimited] = useSessionState('capture', 'unlimited', false)
  const [maxDuration, setMaxDuration] = useSessionState('capture', 'maxDuration', 20)
  const [useRoi, setUseRoi] = useSessionState('capture', 'useRoi', false)
  const [roiX, setRoiX] = useSessionState('capture', 'roiX', DEFAULT_ROI.x)
  const [roiY, setRoiY] = useSessionState('capture', 'roiY', DEFAULT_ROI.y)
  const [roiWidth, setRoiWidth] = useSessionState('capture', 'roiWidth', DEFAULT_ROI.width)
  const [roiHeight, setRoiHeight] = useSessionState('capture', 'roiHeight', DEFAULT_ROI.height)
  const [active, setActive] = useSessionState<RecordingStatus | null>('capture', 'active', null)
  const [error, setError] = useState<string | null>(null)
  const [scanSpeed, setScanSpeed] = useSessionState('capture', 'scanSpeed', 3)
  const [scanAngle, setScanAngle] = useSessionState('capture', 'scanAngle', 60)
  const [meterStarting, setMeterStarting] = useState(false)
  const [appliedMeter, setAppliedMeter] = useSessionState<string | null>('capture', 'appliedMeter', null)
  const [preferredGainMin, setPreferredGainMin] = useSessionState('capture', 'preferredGainMin', 0)
  const [preferredGainMax, setPreferredGainMax] = useSessionState('capture', 'preferredGainMax', 20)
  const gainRangeError = !Number.isFinite(preferredGainMin) || !Number.isFinite(preferredGainMax)
    || preferredGainMin < 0 || preferredGainMax > 120 || preferredGainMin > preferredGainMax
    ? 'Укажите диапазон Gain: 0 ≤ минимум ≤ максимум ≤ 120 дБ. Он также ограничивается возможностями камеры.' : null
  const headQuery = useQuery({ queryKey: ['zifon-status'], queryFn: api.getZifonStatus,
    refetchInterval: 250 })
  const head = headQuery.data
  // Keep the running recording's mode even if the head disconnects mid-pass.
  const withZifon = active && ['recording', 'processing'].includes(active.status)
    ? !!active.zifon_scan : !!head?.connected
  const effectiveRecordingFormat = withZifon ? zifonRecordingFormat : recordingFormat
  const centerH = head?.center?.h ?? null
  const leftH = centerH == null ? null : centerH - scanAngle / 2
  const rightH = centerH == null ? null : centerH + scanAngle / 2
  const scanInputError = !Number.isFinite(scanAngle) || scanAngle < 2 || scanAngle > 180 || Math.abs(scanAngle * 5 - Math.round(scanAngle * 5)) > 1e-6
    ? 'Укажите угол 2–180° с шагом 0,2°.'
    : centerH == null ? 'Задайте центр кадра в панели Zyfon.'
    : head?.v != null && head?.center && Math.abs(head.v - head.center.v) > 0.2 ? 'Наклон изменился. Заново задайте центр кадра.'
    : leftH! < 1 || rightH! > 358.9 ? 'Края прохода пересекают 0/360°. Измените центр или угол.'
    : head?.h != null && (head.h < 1 || head.h > 358.9)
      ? 'Проход через 0/360° пока недоступен. Подведите головку ближе вручную.' : null
  const headReady = !!head?.can_control && !!head?.capabilities?.scan && !headQuery.isError


  useEffect(() => {
    if (calibration && profile !== 'default' && !selectedProfile) {
      if (!automatic) setProfile('auto')
      setError('Выбранный профиль недоступен. Проверьте список калибровок.')
    }
  }, [calibration, profile, selectedProfile, setProfile, automatic])

  useEffect(() => {
    if (!calibrated) return
    const geometry = calibrated.geometry
    if (!automatic) setBinningId(`${geometry.binning.horizontal}x${geometry.binning.vertical}` as (typeof BINNING_OPTIONS)[number]['id'])
    const savedRoi = geometry.roi
    const bh = geometry.binning.horizontal, bv = geometry.binning.vertical
    const modeSize = (geometry.mode ?? DEFAULT_CAPTURE_MODE).split('@')[0].split('x').map(Number)
    const fullFrame = !savedRoi || (savedRoi.offset_x === 0 && savedRoi.offset_y === 0
      && savedRoi.width * bh === modeSize[0] && savedRoi.height * bv === modeSize[1])
    setUseRoi(!fullFrame)
    if (savedRoi) {
      setRoiX(savedRoi.offset_x * bh); setRoiY(savedRoi.offset_y * bv)
      setRoiWidth(savedRoi.width * bh); setRoiHeight(savedRoi.height * bv)
    }
  }, [calibrated, automatic, setBinningId, setUseRoi, setRoiX, setRoiY, setRoiWidth, setRoiHeight])

  const { data: status } = useQuery({
    queryKey: ['camera-status'],
    queryFn: api.getCameraStatus,
    refetchInterval: 2000,
  })
  const meterQuery = useQuery({ queryKey: ['exposure-scan'], queryFn: api.getExposureScan, refetchInterval: 500 })
  const meterJob = meterQuery.data
  const metering = meterStarting || !!status?.exposure_scan_active || meterJob?.status === 'running' || meterJob?.status === 'cancelling'
  const meterApplying = !!meterJob && !metering && meterJob.job_id !== appliedMeter
    && meterJob.camera_serial === status?.serial && (meterJob.restored || meterJob.status === 'completed')

  useEffect(() => {
    if (!meterApplying || !meterJob) return
    const values = meterJob.restored ? meterJob.original : meterJob.recommended
    if (values) { setExposure(values.exposure_us); setGain(values.gain_db) }
    setAppliedMeter(meterJob.job_id)
  }, [meterApplying, meterJob, setExposure, setGain, setAppliedMeter])

  const binning: Binning = useMemo(() => {
    const option = BINNING_OPTIONS.find((item) => item.id === binningId) ?? BINNING_OPTIONS[0]
    return { horizontal: option.horizontal, vertical: option.vertical }
  }, [binningId])

  // Sensor cropping now comes only from calibration, never from a hidden manual ROI.
  const roiDraft: Roi | null = useMemo(
    () => (calibrated && useRoi ? { x: roiX, y: roiY, width: roiWidth, height: roiHeight } : null),
    [calibrated, useRoi, roiX, roiY, roiWidth, roiHeight],
  )
  const debouncedExposure = useDebouncedValue(exposure, 350)
  const debouncedRoi = useDebouncedValue(roiDraft, 350)
  const previewRoi = roiDraft ? debouncedRoi : null

  const { data: recordingStatus } = useQuery({
    queryKey: ['recording', active?.recording_id],
    queryFn: () => api.getRecording(active!.recording_id),
    enabled: !!active && ['recording', 'processing'].includes(active.status),
    refetchInterval: 250,
  })

  useEffect(() => {
    if (!recordingStatus || recordingStatus.recording_id !== active?.recording_id) return
    setActive((current) => {
      if (!current || current.recording_id !== recordingStatus.recording_id) return current
      // A late poll must not replace the frozen completion snapshot or move
      // processing back into capture after Stop.
      if (!['recording', 'processing'].includes(current.status)
        || (current.status === 'processing' && recordingStatus.status === 'recording')) return current
      return recordingStatus
    })
    if (!['recording', 'processing'].includes(recordingStatus.status)) {
      queryClient.invalidateQueries({ queryKey: ['recordings'] })
      queryClient.invalidateQueries({ queryKey: ['recording-files'] })
    }
  }, [recordingStatus, active?.recording_id, queryClient, setActive])

  const liveStatus = active
  const scan = liveStatus?.zifon_scan
  const scanPhases: Record<string, string> = { retrying_start: 'Повтор старта после подтверждённой остановки…', preparing: 'Подготовка камеры…', positioning: 'Возврат к началу прохода · скорость H6…', setting_speed: 'Подтверждение скорости H…', moving: 'Идёт съёмка с поворотом', stopping: 'Остановка головки…', saving: 'Сохранение записи…', completed: 'Проход завершён', cancelled: 'Проход прерван · запись неполная', failed: 'Проход не завершён · запись неполная' }
  const frameCount = liveStatus?.diagnostics?.written_frames ?? liveStatus?.frame_count ?? 0
  const captureElapsed = liveStatus?.capture_elapsed_s ?? liveStatus?.diagnostics?.capture_elapsed_s
  const isRecording = liveStatus?.status === 'recording'
  const isProcessing = liveStatus?.status === 'processing'
  const isBusy = isRecording || isProcessing || !!status?.recording_active || !!status?.dark_current_active || metering || meterApplying
  const previewEnabled = !!status?.connected && !isBusy && !meterApplying
  const suggestedName = useQuery({
    queryKey: ['recording-name', active?.recording_id ?? null, active?.status ?? 'idle'],
    queryFn: api.suggestRecordingName,
    enabled: !isBusy && manualOutputName === null,
  })
  const outputName = manualOutputName ?? (suggestedName.isFetching ? '' : suggestedName.data?.output_name ?? '')

  const debouncedGain = useDebouncedValue(gain, 350)
  const { imgRef: previewRef, error: previewError, statistics: previewStatistics, darkCurrent } = usePreviewStream(previewEnabled, {
    mode,
    pixelFormat,
    exposureUs: debouncedExposure,
    gainDb: debouncedGain,
    binning,
    roi: previewRoi,
    statisticsYStart: measurementRows?.start,
    statisticsYEnd: measurementRows?.end,
    darkCurrentProfile: selectedDarkProfile?.id ?? null,
  })

  const start = useMutation({
    mutationFn: (config: RecordingConfig) => api.startRecording(config),
    onMutate: (config: RecordingConfig) => setSubmittedName(config.output_name ?? ''),
    onSuccess: (data) => {
      setError(null)
      setActive(data)
      setManualOutputName(null)
    },
    onError: (err: Error) => {
      setError(err.message)
      queryClient.invalidateQueries({ queryKey: ['recording-name'] })
    },
  })

  const stop = useMutation({
    mutationFn: () => api.stopRecording(active!.recording_id),
    onSuccess: async (data) => {
      await queryClient.cancelQueries({ queryKey: ['recording', data.recording_id] })
      setActive((current) => current?.recording_id === data.recording_id ? data : current)
      queryClient.invalidateQueries({ queryKey: ['recordings'] })
      queryClient.invalidateQueries({ queryKey: ['recording-files'] })
    },
    onError: (err: Error) => setError(err.message),
  })

  const headAction = useMutation({
    mutationFn: (action: () => ReturnType<typeof api.getZifonStatus>) => action(),
    onSuccess: () => { setError(null); queryClient.invalidateQueries({ queryKey: ['zifon-status'] }) },
    onError: (err: Error) => setError(err.message),
  })
  const quickScan = useMutation({
    mutationFn: () => api.startExposureScan({
      scan: { direction: 'right', speed: scanSpeed, angle_deg: scanAngle, ...(centerH != null ? { center_h: centerH } : {}) },
      mode, pixel_format: pixelFormat, exposure_us: exposure, gain_db: gain, binning, roi: roiDraft,
      y_start: spectralRows.start, y_end: spectralRows.end,
      gain_min_db: preferredGainMin, gain_max_db: preferredGainMax,
      max_exposure_us: MAX_AUTO_EXPOSURE_US,
      dark_current_profile: darkProfile || null,
    }),
    onMutate: () => setMeterStarting(true),
    onSuccess: data => { queryClient.setQueryData(['exposure-scan'], data); setError(null) },
    onError: (err: Error) => setError(err.message),
    onSettled: () => setMeterStarting(false),
  })
  const cancelMeter = useMutation({
    mutationFn: api.cancelExposureScan,
    onSuccess: data => queryClient.setQueryData(['exposure-scan'], data),
    onError: (err: Error) => setError(err.message),
  })
  const manualReady = !!head?.can_control && !headQuery.isError && !isBusy && !status?.recording_active && !headAction.isPending && !start.isPending

  const scanSummary = scan ? (
<Stack spacing={1.5} sx={{ mb: 2 }}>
              <Typography variant="h6" role="status" aria-live="polite">{scanPhases[scan.phase] ?? scan.phase}</Typography>
              <Typography variant="body2">Пройдено {scan.progress_deg.toFixed(1)}° из {scan.requested_deg.toFixed(1)}° · H: {scan.current_h == null ? '—' : `${scan.current_h.toFixed(1)}°`} · скорость H{scan.phase === 'positioning' ? 6 : scan.speed}</Typography>
              <LinearProgress variant="determinate" value={Math.max(0, Math.min(100, 100 * scan.progress_deg / scan.requested_deg))} aria-label="Пройденный угол" />
              {scan.stop_confirmed && <Typography variant="body2">Остановка подтверждена.</Typography>}
              {scan.error && <Alert severity="error">{scan.error}</Alert>}
              {scan.result === 'cancelled' && <Alert severity="warning">Сохранён неполный проход. Автоматического возобновления нет.</Alert>}
            </Stack>
  ) : null

  const recordingActions = (
                <Stack direction={{ xs: 'row', lg: 'column' }} spacing={1.5} useFlexGap
                  aria-label="Действия съёмки"
                  sx={{ position: { xs: 'fixed', lg: 'static' }, bottom: 0, left: 0, right: 0,
                    zIndex: { xs: 1100, lg: 'auto' }, bgcolor: 'background.paper',
                    borderTop: { xs: '1px solid', lg: 0 }, borderTopColor: { xs: 'divider' },
                    p: { xs: 1.5, lg: 0 }, pb: { xs: 'max(12px, env(safe-area-inset-bottom))', lg: 0 },
                    flexWrap: 'wrap', '& > .MuiButton-root': { flex: { xs: '1 1 0', lg: 'initial' }, minHeight: 48 },
                    '& > .MuiTypography-root': { width: '100%' } }}>
                  <Button variant="contained" onClick={() => start.mutate({
                    exposure_us: exposure, gain_db: gain, pixel_format: pixelFormat,
                    recording_format: effectiveRecordingFormat, mode, binning, roi: roiDraft ?? undefined,
                    max_duration_s: withZifon || unlimited ? null : maxDuration, output_name: outputName,
                    zifon_scan: withZifon ? { direction: 'right', speed: scanSpeed, angle_deg: scanAngle, ...(centerH != null ? { center_h: centerH } : {}) } : undefined,
                    calibration_profile: automatic ? 'auto' : profile, frame_orientation: 'h',
                  })} disabled={!status?.connected || !headQuery.data || headQuery.isError || !outputName.trim() || (profile !== 'default' && !selectedProfile) || isBusy || start.isPending || (withZifon && (!headReady || headAction.isPending || !!scanInputError))}>
                    Начать съёмку
                  </Button>
                  <Button variant="contained" color="warning" onClick={() => metering ? cancelMeter.mutate() : stop.mutate()} disabled={metering ? meterStarting || cancelMeter.isPending || meterJob?.status === 'cancelling' : !isRecording || stop.isPending}>
                    Остановить съёмку
                  </Button>
                  {isRecording && liveStatus && (
                    <Typography variant="body2" color="text.secondary" sx={{ ml: 1 }}>
                      {captureElapsed != null ? `${captureElapsed.toFixed(1)} с · ` : ''}{frameCount} кадров
                    </Typography>
                  )}
                  {isProcessing && (
                    <Typography variant="body2" color="text.secondary" sx={{ ml: 1 }}>
                      Обработка записи… ({frameCount} кадров)
                    </Typography>
                  )}
                </Stack>
  )

  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'minmax(0, 1fr)', lg: 'minmax(0, 1fr) 280px' }, gap: 3, alignItems: 'start' }}>
      <Box component="aside" aria-label="Управление съёмкой" sx={{ order: { xs: 1, lg: 1 }, position: { lg: 'sticky' }, top: { lg: 152 }, minWidth: 0, display: 'grid', gridAutoRows: 'max-content', gap: 2, maxHeight: { lg: 'calc(100dvh - 168px)' }, overflowY: { lg: 'auto' } }}>
        <ZifonScanOverview angleDeg={scanAngle} speed={scanSpeed}
          head={head} updatedAt={headQuery.dataUpdatedAt} apiError={headQuery.isError} scan={isRecording || isProcessing ? scan : null}
          disabled={isBusy || start.isPending || headAction.isPending || !!head?.operation || !!head?.may_be_moving || !!head?.reserved_by} ready={manualReady}
          positionReady={manualReady && !scanInputError && !!head?.capabilities?.scan}
          onAngleChange={setScanAngle} onSpeedChange={value => {
            setScanSpeed(value)
            if (manualReady && head?.h_speed !== value) headAction.mutate(() => api.setZifonSpeed('H', value))
          }}
          onMove={direction => headAction.mutate(() => api.moveZifon(direction, 1))}
          onPosition={side => headAction.mutate(() => api.checkZifonPosition(side, scanAngle, 6))}
          onSaveCenter={() => headAction.mutate(api.saveZifonCenter)} />
        <Card component="section" aria-label="Управление камерой"><CardContent><Stack spacing={2}>
          <TextField
            label="Exposure (µs)"
            type="number"
            value={exposure}
            onChange={(e) => setExposure(Number(e.target.value))}
            disabled={!status?.connected || isBusy || start.isPending}
          />
          <TextField
            label="Gain (dB)"
            type="number"
            value={gain}
            onChange={(e) => setGain(Number(e.target.value))}
            disabled={!status?.connected || isBusy || start.isPending}
          />

          <FormControl fullWidth>
            <InputLabel>Глубина цвета</InputLabel>
            <Select
              value={pixelFormat}
              label="Глубина цвета"
              onChange={(e) => setPixelFormat(e.target.value as (typeof PIXEL_FORMAT_OPTIONS)[number]['id'])}
              disabled={!status?.connected || isBusy || start.isPending}
            >
              {PIXEL_FORMAT_OPTIONS.map((option) => (
                <MenuItem key={option.id} value={option.id}>
                  {option.id === 'mono16' ? '16 бит' : '8 бит'}
                </MenuItem>
              ))}
            </Select>
          </FormControl>

          {recordingActions}
        </Stack></CardContent></Card>
      </Box>
      <Stack spacing={3} sx={{ minWidth: 0, order: { xs: 0, lg: 0 } }}>
      {error && <Alert severity="error">{error}</Alert>}
      {!status?.connected ? <Alert severity="info">Сначала подключите камеру на вкладке «Подключение».</Alert> : <>
      {status.dark_current_active && <Alert severity="info">Камера снимает тёмный ток. Дождитесь завершения или отмените съёмку на вкладке «Темновые токи».</Alert>}
      {withZifon && !isBusy && (scanInputError || !headReady) && <Stack spacing={1.5}>
        {!isBusy && scanInputError && <Alert severity="warning">{scanInputError}</Alert>}
        {!isBusy && !headReady && <Typography variant="body2" color="text.secondary">
          {headQuery.isError ? 'Нет связи с CSBS; управление заблокировано.' : !head?.connected ? 'Подключите ESP32 во вкладке «Подключение».' : !head?.capabilities?.scan ? 'Для прохода по углу нужна прошивка ESP32 с поддержкой SCAN.' : 'Дождитесь завершения движения и свежих показаний головки.'}
        </Typography>}
      </Stack>}
      <Box sx={{ display: 'flex', gap: 2, flexDirection: { xs: 'column', md: 'row' } }}>
        <Box sx={{ flex: 5.6, minWidth: 0, order: { xs: 1, md: 0 } }}>
          <Card component="section" aria-label="Настройки съёмки">
            <CardContent>
              <Stack spacing={2}>
                {withZifon && <Stack spacing={1.5} component="section" aria-label="Автоподбор экспозиции и усиления">
                  <Typography variant="body2">Предпочитаемый диапазон Gain для автоподбора</Typography>
                  <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' }, gap: 1.5 }}>
                    <TextField label="Gain от (дБ)" type="number" value={preferredGainMin} disabled={isBusy || start.isPending}
                      onChange={event => setPreferredGainMin(Number(event.target.value))} error={!!gainRangeError}
                      slotProps={{ htmlInput: { min: 0, max: preferredGainMax, step: .1 } }} />
                    <TextField label="Gain до (дБ)" type="number" value={preferredGainMax} disabled={isBusy || start.isPending}
                      onChange={event => setPreferredGainMax(Number(event.target.value))} error={!!gainRangeError}
                      slotProps={{ htmlInput: { min: preferredGainMin, max: 120, step: .1 } }} />
                  </Box>
                  {gainRangeError && <Alert severity="warning">{gainRangeError}</Alert>}
                  <Button variant="outlined" onClick={() => quickScan.mutate()}
                    disabled={isBusy || start.isPending || quickScan.isPending || headAction.isPending || !headReady || centerH == null || !!scanInputError || !!gainRangeError || !spectralRowsValid || meterQuery.isError}>
                    Быстрое сканирование
                  </Button>
                </Stack>}

                <FormControl fullWidth>
                  <InputLabel id="recording-format-label">Формат записи</InputLabel>
                  <Select value={effectiveRecordingFormat} label="Формат записи" labelId="recording-format-label" id="recording-format"
                    disabled={isBusy || start.isPending}
                    onChange={(event) => {
                      const format = event.target.value as typeof recordingFormat
                      if (!withZifon) setRecordingFormat(format)
                      else setZifonRecordingFormat(format)
                    }}>
                    <MenuItem value="raw">RAW без сжатия</MenuItem>
                    <MenuItem value="mkv">MKV (FFV1 без потерь)</MenuItem>
                    <MenuItem value="avi">AVI (совместимость)</MenuItem>
                  </Select>
                  {effectiveRecordingFormat === 'mkv' && (
                    <FormHelperText>Сжатие после съёмки. Для временных кадров требуется свободное место на диске.</FormHelperText>
                  )}
                </FormControl>

                <FormControl fullWidth>
                  <InputLabel>Частота кадров</InputLabel>
                  <Select
                    value={mode}
                    label="Частота кадров"
                    onChange={(e) => setMode(e.target.value as (typeof RECORDING_FPS_MODES)[number]['id'])}
                    disabled={isBusy || start.isPending}
                  >
                    {RECORDING_FPS_MODES.map((option) => (
                      <MenuItem key={option.id} value={option.id}>
                        2048×1536 @ {option.label}
                      </MenuItem>
                    ))}
                  </Select>
                </FormControl>

                <TextField
                  label="Имя файла"
                  value={isRecording || isProcessing || start.isPending ? submittedName : outputName}
                  onChange={(e) => setManualOutputName(e.target.value)}
                  placeholder={manualOutputName === null && suggestedName.isFetching ? 'Подбираем имя…' : undefined}
                  error={manualOutputName === null && !!suggestedName.error}
                  helperText={manualOutputName === null && suggestedName.error ? 'Не удалось подобрать имя. Укажите имя вручную.' : undefined}
                  disabled={isBusy || start.isPending}
                />

                <FormControl fullWidth>
                  <InputLabel>Биннинг сенсора</InputLabel>
                  <Select
                    value={binningId}
                    label="Биннинг сенсора"
                    onChange={(e) => setBinningId(e.target.value as (typeof BINNING_OPTIONS)[number]['id'])}
                    disabled={isBusy || start.isPending || (!!calibrated && !automatic)}
                  >
                    {BINNING_OPTIONS.map((option) => (
                      <MenuItem key={option.id} value={option.id}>
                        {option.label}
                      </MenuItem>
                    ))}
                  </Select>
                </FormControl>

                {!withZifon && <FormControlLabel
                  control={<Checkbox checked={unlimited} onChange={(e) => setUnlimited(e.target.checked)} disabled={isBusy || start.isPending} />}
                  label="Без лимита по времени (только Stop)"
                />}
                {!withZifon && !unlimited && (
                  <TextField label="Макс. длительность (с)" type="number" value={maxDuration} onChange={(e) => setMaxDuration(Number(e.target.value))} disabled={isBusy || start.isPending} />
                )}

              </Stack>
            </CardContent>
          </Card>
        </Box>

        <Box sx={{ flex: 6.4, minWidth: 0, order: { xs: 0, md: 1 } }}>
          <Card component="section" aria-label="Предпросмотр и калибровка" sx={{ height: '100%' }}>
            <CardContent>
              <Box sx={{ mb: 2, display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' }, gap: 1 }}>
                <FormControl fullWidth sx={{ minWidth: 0 }}><InputLabel>Калибровка для съёмки</InputLabel>
                  <Select value={automatic ? 'auto' : profile === 'default' || selectedProfile ? profile : ''} label="Калибровка для съёмки" disabled={isBusy || start.isPending} onChange={(event) => setProfile(event.target.value)}>
                    <MenuItem value="auto">Автоматически по биннингу</MenuItem>
                    {(calibration?.profiles ?? [{ name: 'default' }]).map((item) => <MenuItem key={item.name} value={item.name}>
                      {item.name === 'default' ? item.display_name ? `${item.display_name} · ручная область` : 'Ручная спектральная область' : item.display_name ?? item.name}
                    </MenuItem>)}
                  </Select></FormControl>
                <FormControl fullWidth sx={{ minWidth: 0 }}><InputLabel shrink>Темновой профиль</InputLabel>
                  <Select displayEmpty label="Темновой профиль" value={darkProfile} disabled={isBusy || start.isPending || darkProfiles.isPending}
                    onChange={event => setDarkProfile(event.target.value)}>
                    <MenuItem value="">Не применять</MenuItem>
                    {(darkProfiles.data?.profiles ?? []).map(item => <MenuItem key={item.id} value={item.id} disabled={!!status?.serial && item.camera_serial !== status.serial}>
                      {item.name}{item.mode ? ` · ${item.mode.split('@')[1]} FPS` : ''}{status?.serial && item.camera_serial !== status.serial ? ' · другая камера' : ''}
                    </MenuItem>)}
                    {darkProfile && !selectedDarkProfile && <MenuItem value={darkProfile} disabled>Профиль недоступен</MenuItem>}
                  </Select></FormControl>
              </Box>
              {darkProfiles.error && <Alert severity="warning" sx={{ mb: 1 }}>Не удалось загрузить темновые профили.</Alert>}
              {darkProfile && !selectedDarkProfile && !darkProfiles.isPending && <Alert severity="warning" sx={{ mb: 1 }}>Темновой профиль недоступен. Preview показан без коррекции.</Alert>}
              {selectedDarkProfile && !isBusy && <Box sx={{ mb: 1 }}>
                {darkCurrent?.error ? <Alert severity="warning">Коррекция не применяется: {darkCurrent.error}. Профиль: {selectedDarkProfile.mode ?? 'несколько режимов'}, съёмка: {mode}.</Alert>
                  : <Typography variant="caption" color="text.secondary">{darkCurrent?.applied ? 'Темновой профиль применён к Preview и измерениям' : 'Ожидание коррекции Preview…'}</Typography>}
              </Box>}
              {previewError && <Alert severity="warning" sx={{ mb: 1 }}>{previewError}</Alert>}
              <Box
                sx={{
                  bgcolor: '#000',
                  borderRadius: 2,
                  width: '100%',
                  overflow: 'hidden',
                  lineHeight: 0,
                  position: 'relative',
                }}
              >
                {isBusy ? (
                  <Box sx={{ minHeight: 200, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                    <Typography color="grey.500">
                      {status.dark_current_active ? 'Съёмка тёмного тока…' : isProcessing ? 'Завершение записи…' : 'Превью остановлено во время записи'}
                    </Typography>
                  </Box>
                ) : (
                  <img
                    ref={previewRef}
                    alt="preview"
                    style={{ width: '100%', height: 'auto', display: 'block', verticalAlign: 'top' }}
                  />
                )}
                {!isBusy && previewStatistics?.frame_height && measurementRows && spectralRowsValid
                  && measurementRows.end <= previewStatistics.frame_height && (
                  <Box aria-label="Область спектральных измерений" sx={{
                    position: 'absolute', left: 0, right: 0,
                    top: `${measurementRows.start / previewStatistics.frame_height * 100}%`,
                    height: `${(measurementRows.end - measurementRows.start) / previewStatistics.frame_height * 100}%`,
                    borderTop: '1px solid', borderBottom: '1px solid', borderColor: 'info.main',
                    bgcolor: 'rgba(41, 182, 246, 0.12)', pointerEvents: 'none',
                  }} />
                )}
              </Box>
              <Typography variant="subtitle2" sx={{ mt: 2, mb: 1 }}>Спектральная область</Typography>
              <Box sx={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 1 }}>
                <TextField label="Y начало" type="number" value={spectralRows.start} disabled={isBusy || start.isPending || !!calibrated}
                  onChange={(e) => setSpectralRows({ ...spectralRows, start: Number(e.target.value) })} />
                <TextField label="Y конец" type="number" value={spectralRows.end} disabled={isBusy || start.isPending || !!calibrated}
                  onChange={(e) => setSpectralRows({ ...spectralRows, end: Number(e.target.value) })} />
              </Box>
              {!spectralRowsValid && <Alert severity="warning">Требуется 0 ≤ Y начало &lt; Y конец.</Alert>}
              <PreviewRange statistics={spectralRowsValid ? previewStatistics : null} bitDepth={pixelFormat === 'mono16' ? 16 : 8} showHeading={false} />
              <Stack spacing={1} sx={{ mt: 2 }}>
                {calibrated && <Alert severity="info">Профиль задаёт Y {calibrated.roi_y_start}–{calibrated.roi_y_end}, {calibrated.wavelengths_nm.length} каналов, {calibrated.wavelengths_nm[0].toFixed(1)}–{calibrated.wavelengths_nm.at(-1)!.toFixed(1)} нм. {automatic ? 'Стандартная калибровка выбрана по биннингу.' : 'Биннинг и ROI установлены по профилю.'}</Alert>}
                {calibrationError && <Alert severity="error">{(calibrationError as Error).message}</Alert>}
              </Stack>
            </CardContent>
          </Card>
        </Box>
      </Box>

      {liveStatus && (
        <Card>
          <CardContent>
            {!withZifon && scanSummary}
            <Typography variant="subtitle1" gutterBottom>
              Статус: {liveStatus.status}
            </Typography>
            {isRecording && <LinearProgress sx={{ mb: 2 }} />}
            <RecordingDiagnostics status={liveStatus} />
            <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '160px minmax(0, 1fr)' }, gap: 1, mt: 2 }}>
              {liveStatus.file_path && (
                <>
                  <Typography color="text.secondary">Файл</Typography>
                  <Typography sx={{ wordBreak: 'break-all' }}>{liveStatus.file_path}</Typography>
                </>
              )}
              {liveStatus.metadata_path && (
                <>
                  <Typography color="text.secondary">Метаданные</Typography>
                  <Typography sx={{ wordBreak: 'break-all' }}>{liveStatus.metadata_path}</Typography>
                </>
              )}
              {liveStatus.error && (
                <>
                  <Typography color="error">Ошибка</Typography>
                  <Typography color="error">{liveStatus.error}</Typography>
                </>
              )}
            </Box>
          </CardContent>
        </Card>
      )}
      </>}
      </Stack>
    </Box>
  )
}
