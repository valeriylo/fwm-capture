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
import { useEffect, useState } from 'react'
import { api } from '../api/client'
import type {
  PixelAspectResult,
  AutoSetupPlan,
  AutoSetupState,
  AutoSetupStatus,
  RecordingConfig,
  SamplingMode,
} from '../types/api'

const TERMINAL: ReadonlySet<AutoSetupState> = new Set(['completed', 'failed', 'cancelled'])

const STATE_LABELS: Record<AutoSetupState, string> = {
  pending: 'Подготовка',
  moving_to_start: 'Перемещение в A',
  probing: 'Замер освещённости',
  planning: 'Расчёт параметров',
  completed: 'Готово',
  failed: 'Ошибка',
  cancelled: 'Отменено',
}

const LIMIT_LABELS: Record<string, string> = {
  light: 'освещённость',
  fps_cap: 'предел fps записи',
  sampling: 'число строк / скорость слайдера',
  sampling_needs_gain: 'мин. fps для прохода — добавлено усиление',
}

const VERDICT_LABELS = { ok: 'норма', saturated: 'пересвет', too_dark: 'темно' } as const

interface AutoSetupPanelProps {
  sessionId: string | null
  automated: boolean
  pointsReady: boolean
  distanceUnits: number | null
  disabled: boolean
  baseSettings: RecordingConfig
  onApply: (plan: AutoSetupPlan) => void
  onScanStarted: (scanId: string) => void
  onRunningChange?: (running: boolean) => void
}

export function AutoSetupPanel({
  sessionId,
  automated,
  pointsReady,
  distanceUnits,
  disabled,
  baseSettings,
  onApply,
  onScanStarted,
  onRunningChange,
}: AutoSetupPanelProps) {
  // 'square' = step mode with the slider profile's calibrated square-pixel step.
  const [samplingMode, setSamplingMode] = useState<SamplingMode | 'square'>('lines')
  const [modeTouched, setModeTouched] = useState(false)
  const [cardSource, setCardSource] = useState('')
  const [cardResult, setCardResult] = useState<PixelAspectResult | null>(null)
  const queryClient = useQueryClient()
  const [lines, setLines] = useState(1024)
  const [duration, setDuration] = useState(10)
  const [unitsPerLine, setUnitsPerLine] = useState(10)
  const [targetPercent, setTargetPercent] = useState(75)
  const [maxGain, setMaxGain] = useState(12)
  const [startScan, setStartScan] = useState(false)
  const [setup, setSetup] = useState<AutoSetupStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [reportedScan, setReportedScan] = useState<string | null>(null)

  const { data: remote } = useQuery({
    queryKey: ['auto-setup', setup?.setup_id],
    queryFn: () => api.getAutoSetup(setup!.setup_id),
    enabled: !!setup && !TERMINAL.has(setup.state),
    refetchInterval: 300,
  })

  useEffect(() => {
    if (remote) setSetup(remote)
  }, [remote])

  const { data: stageProfile } = useQuery({
    queryKey: ['stage-profile'],
    queryFn: api.getStageProfile,
  })
  const { data: recordingFiles } = useQuery({
    queryKey: ['recording-files'],
    queryFn: api.listRecordingFiles,
  })
  const squareStep1x = stageProfile?.units_per_line ?? null
  const binH = baseSettings?.binning?.horizontal ?? 1
  const squareStep = squareStep1x != null ? squareStep1x * binH : null

  useEffect(() => {
    if (!modeTouched && squareStep1x != null) setSamplingMode('square')
  }, [modeTouched, squareStep1x])

  const calibrateCard = useMutation({
    mutationFn: () => api.calibratePixelAspect({ source_path: cardSource, object: 'id1_card', long_side: 'along' }),
    onSuccess: (result) => {
      setError(null)
      setCardResult(result)
      queryClient.invalidateQueries({ queryKey: ['stage-profile'] })
    },
    onError: (err: Error) => setError(err.message),
  })

  const live = remote ?? setup
  const running = !!live && !TERMINAL.has(live.state)

  // The light probe owns the camera; the page pauses its preview meanwhile.
  useEffect(() => {
    onRunningChange?.(running)
  }, [running, onRunningChange])

  useEffect(() => {
    if (live?.scan_id && live.scan_id !== reportedScan) {
      setReportedScan(live.scan_id)
      onScanStarted(live.scan_id)
    }
  }, [live?.scan_id, reportedScan, onScanStarted])

  const start = useMutation({
    mutationFn: () =>
      api.startAutoSetup(sessionId!, {
        camera_settings: baseSettings,
        sampling_mode: samplingMode === 'square' ? 'step' : samplingMode,
        lines: samplingMode === 'lines' ? lines : null,
        duration_s: samplingMode === 'duration' ? duration : null,
        // null in 'square' mode: the server takes the profile step × horizontal binning.
        units_per_line: samplingMode === 'step' ? unitsPerLine : null,
        target_level: targetPercent / 100,
        max_gain_db: maxGain,
        start_scan: startScan,
      }),
    onSuccess: (status) => {
      setError(null)
      setSetup(status)
    },
    onError: (err: Error) => setError(err.message),
  })

  const cancel = useMutation({
    mutationFn: () => api.cancelAutoSetup(live!.setup_id),
    onSuccess: (status) => setSetup(status),
    onError: (err: Error) => setError(err.message),
  })

  const needsPoints = automated && !pointsReady
  const plan = live?.plan ?? null

  return (
    <Card>
      <CardContent>
        <Stack spacing={2}>
          <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap' }}>
            <Typography variant="subtitle1" sx={{ fontWeight: 600, flexGrow: 1 }}>
              Автонастройка по освещённости и длине прохода
            </Typography>
            {distanceUnits != null && <Chip size="small" label={`A↔B: ${distanceUnits} ед.`} />}
          </Stack>
          <Typography variant="body2" color="text.secondary">
            {automated
              ? 'Слайдер проходит A↔B с потоковой камерой, экспозиция уточняется между проходами. Затем по замеру рассчитываются экспозиция, усиление, fps и скорость.'
              : 'Без слайдера освещённость меряется в текущем положении — поставьте под камеру самую светлую часть объекта.'}
          </Typography>

          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: 'repeat(4, minmax(0, 1fr))' }, gap: 1.5 }}>
            <FormControl fullWidth size="small">
              <InputLabel>Задать</InputLabel>
              <Select
                value={samplingMode}
                label="Задать"
                onChange={(event) => {
                  setModeTouched(true)
                  setSamplingMode(event.target.value as SamplingMode | 'square')
                }}
                disabled={running || disabled}
              >
                <MenuItem value="square" disabled={squareStep1x == null}>
                  Квадратный пиксель
                </MenuItem>
                <MenuItem value="lines">Число строк</MenuItem>
                <MenuItem value="duration">Длительность прохода</MenuItem>
                <MenuItem value="step">Шаг, ед./строку</MenuItem>
              </Select>
            </FormControl>
            {samplingMode === 'lines' && (
              <TextField size="small" label="Строк в проходе" type="number" value={lines} onChange={(event) => setLines(Number(event.target.value))} disabled={running || disabled} />
            )}
            {samplingMode === 'duration' && (
              <TextField size="small" label="Длительность, с" type="number" value={duration} onChange={(event) => setDuration(Number(event.target.value))} disabled={running || disabled} />
            )}
            {samplingMode === 'square' && squareStep != null && (
              <TextField
                size="small"
                label="Шаг (калибровка), ед./строку"
                value={`${squareStep.toFixed(1)}${distanceUnits ? ` → ${Math.round(distanceUnits / squareStep)} строк` : ''}`}
                disabled
              />
            )}
            {samplingMode === 'step' && (
              <TextField size="small" label="Ед. координаты на строку" type="number" value={unitsPerLine} onChange={(event) => setUnitsPerLine(Number(event.target.value))} disabled={running || disabled} />
            )}
            <TextField size="small" label="Целевой уровень, %" type="number" value={targetPercent} onChange={(event) => setTargetPercent(Number(event.target.value))} disabled={running || disabled} />
            <TextField size="small" label="Макс. усиление, дБ" type="number" value={maxGain} onChange={(event) => setMaxGain(Number(event.target.value))} disabled={running || disabled} />
          </Box>

          <Typography variant="caption" color="text.secondary">
            {squareStep1x != null
              ? `Квадратный пиксель: ${squareStep1x.toFixed(1)} ед./строку при биннинге 1` +
                (stageProfile?.mm_per_pixel ? `, пиксель ${stageProfile.mm_per_pixel.toFixed(4)} мм` : '') +
                (stageProfile?.mm_per_unit && distanceUnits ? `, A↔B ${(distanceUnits * stageProfile.mm_per_unit).toFixed(0)} мм` : '')
              : 'Квадратный пиксель не откалиброван: отсканируйте банковскую карту (85.60×53.98 мм) длинной стороной вдоль хода слайдера целиком внутри A↔B и откалибруйте по этой записи.'}
          </Typography>
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} sx={{ alignItems: { sm: 'center' } }}>
            <FormControl size="small" sx={{ minWidth: 260 }}>
              <InputLabel>Скан с картой</InputLabel>
              <Select value={cardSource} label="Скан с картой" onChange={(event) => setCardSource(event.target.value)} disabled={running}>
                {(recordingFiles?.files ?? []).map((file) => (
                  <MenuItem key={file.path} value={file.path}>
                    {file.name}
                  </MenuItem>
                ))}
              </Select>
            </FormControl>
            <Button variant="outlined" size="small" onClick={() => calibrateCard.mutate()} disabled={!cardSource || running || calibrateCard.isPending}>
              {calibrateCard.isPending ? 'Считаю…' : 'Калибровать по карте'}
            </Button>
            {cardResult && (
              <Typography variant="caption">
                1 строка = {cardResult.measurement.aspect.toFixed(3)} пикс. → шаг {cardResult.square_units_per_line_1x.toFixed(1)} ед./строку
                {cardResult.warnings.length ? ` (${cardResult.warnings.join('; ')})` : ''}
              </Typography>
            )}
          </Stack>

          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} sx={{ alignItems: { sm: 'center' } }}>
            <Button
              variant="contained"
              onClick={() => start.mutate()}
              disabled={!sessionId || running || disabled || needsPoints || start.isPending}
            >
              Автонастройка
            </Button>
            {running && (
              <Button color="inherit" onClick={() => cancel.mutate()} disabled={cancel.isPending}>
                Отменить
              </Button>
            )}
            <FormControlLabel
              control={<Checkbox checked={startScan} onChange={(event) => setStartScan(event.target.checked)} disabled={running || disabled} />}
              label="Сразу запустить скан"
            />
          </Stack>

          {needsPoints && <Alert severity="info">Сначала задайте точки A и B на вкладке «Подключение».</Alert>}
          {error && <Alert severity="error">{error}</Alert>}
          {live?.error && <Alert severity="error">{live.error}</Alert>}

          {live && running && (
            <Box>
              <Typography variant="body2">{live.message ?? STATE_LABELS[live.state]}</Typography>
              <LinearProgress sx={{ mt: 1 }} />
            </Box>
          )}

          {!!live?.measurements.length && (
            <Box sx={{ display: 'grid', gridTemplateColumns: 'auto repeat(4, minmax(0, 1fr))', columnGap: 2, rowGap: 0.5 }}>
              <Typography variant="caption" color="text.secondary">Замер</Typography>
              <Typography variant="caption" color="text.secondary">Экспозиция</Typography>
              <Typography variant="caption" color="text.secondary">p99.9</Typography>
              <Typography variant="caption" color="text.secondary">Пересвет</Typography>
              <Typography variant="caption" color="text.secondary">Итог</Typography>
              {live.measurements.map((item) => {
                const level = (item.p999 - item.black_level) / Math.max(item.full_scale - item.black_level, 1)
                return (
                  <Box key={item.pass_index} sx={{ display: 'contents' }}>
                    <Typography variant="body2">
                      {item.pass_index + 1}
                      {item.probe === 'sweep' && item.stage_to != null ? ` → ${item.stage_to}` : ''}
                    </Typography>
                    <Typography variant="body2">{(item.exposure_us / 1000).toFixed(2)} мс</Typography>
                    <Typography variant="body2">{(level * 100).toFixed(1)}%</Typography>
                    <Typography variant="body2">{(item.saturated_fraction * 100).toFixed(3)}%</Typography>
                    <Typography variant="body2">{VERDICT_LABELS[item.verdict]}</Typography>
                  </Box>
                )
              })}
            </Box>
          )}

          {plan && (
            <Stack spacing={1.5}>
              <Box sx={{ display: 'grid', gridTemplateColumns: '200px 1fr', gap: 0.5 }}>
                <Typography color="text.secondary">Экспозиция</Typography>
                <Typography>{(plan.exposure_us / 1000).toFixed(3)} мс</Typography>
                <Typography color="text.secondary">Усиление</Typography>
                <Typography>{plan.gain_db.toFixed(1)} дБ</Typography>
                <Typography color="text.secondary">Частота кадров</Typography>
                <Typography>{plan.fps} fps (ограничение: {LIMIT_LABELS[plan.limiting_factor] ?? plan.limiting_factor})</Typography>
                {plan.stage_speed != null && (
                  <>
                    <Typography color="text.secondary">Скорость слайдера</Typography>
                    <Typography>{plan.stage_speed} ед./с</Typography>
                  </>
                )}
                {plan.expected_duration_s != null && (
                  <>
                    <Typography color="text.secondary">Длительность прохода</Typography>
                    <Typography>{plan.expected_duration_s.toFixed(2)} с</Typography>
                  </>
                )}
                {plan.expected_lines != null && (
                  <>
                    <Typography color="text.secondary">Строк</Typography>
                    <Typography>
                      {plan.expected_lines}
                      {plan.units_per_line != null ? ` (шаг ${plan.units_per_line.toFixed(2)} ед.)` : ''}
                    </Typography>
                  </>
                )}
                <Typography color="text.secondary">Ожидаемый уровень p99.9</Typography>
                <Typography>{(plan.predicted_level * 100).toFixed(0)}% диапазона</Typography>
                <Typography color="text.secondary">Формат</Typography>
                <Typography>{plan.pixel_format === 'mono16' ? '16 бит (без потерь)' : '8 бит (MJPEG, с потерями)'}</Typography>
                <Typography color="text.secondary">Замер света</Typography>
                <Typography>
                  {plan.metering_range_nm && plan.metering_rows
                    ? `только спектр ${plan.metering_range_nm[0].toFixed(0)}–${plan.metering_range_nm[1].toFixed(0)} нм (строки кадра ${plan.metering_rows[0]}–${plan.metering_rows[1]})`
                    : 'весь кадр'}
                </Typography>
              </Box>
              {plan.warnings.map((warning) => (
                <Alert key={warning} severity="warning">{warning}</Alert>
              ))}
              {!live?.scan_id && (
                <Box>
                  <Button variant="outlined" onClick={() => onApply(plan)} disabled={disabled}>
                    Применить к съёмке
                  </Button>
                </Box>
              )}
            </Stack>
          )}
        </Stack>
      </CardContent>
    </Card>
  )
}
