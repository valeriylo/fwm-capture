import {
  Alert,
  Box,
  Button,
  FormControl,
  InputLabel,
  LinearProgress,
  MenuItem,
  Select,
  Stack,
  TextField,
  Typography,
} from '@mui/material'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { countOf } from '../utils/format'
import { Disclosure, Panel } from './scan/StepFrame'
import type {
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
  /** The page applies the session's plan itself (scan steps): no «Применить» button. */
  autoApplied?: boolean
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
  autoApplied = false,
}: AutoSetupPanelProps) {
  // 'square' = step mode with the slider profile's calibrated square-pixel step.
  const [samplingMode, setSamplingMode] = useState<SamplingMode | 'square'>('lines')
  const [modeTouched, setModeTouched] = useState(false)
  const [lines, setLines] = useState(1024)
  const [duration, setDuration] = useState(10)
  const [unitsPerLine, setUnitsPerLine] = useState(10)
  const [targetPercent, setTargetPercent] = useState(75)
  const [maxGain, setMaxGain] = useState(12)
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
  const squareStep1x = stageProfile?.units_per_line ?? null
  const binH = baseSettings?.binning?.horizontal ?? 1
  const squareStep = squareStep1x != null ? squareStep1x * binH : null

  useEffect(() => {
    if (!modeTouched && squareStep1x != null) setSamplingMode('square')
  }, [modeTouched, squareStep1x])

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
        // The scan is always the operator's own command (dark frame first).
        start_scan: false,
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
  const fields = running || disabled
  const expectedLines = samplingMode === 'square' && squareStep && distanceUnits ? Math.round(distanceUnits / squareStep) : null
  const sampling = samplingMode === 'square'
    ? `Квадратный пиксель${expectedLines ? `: ≈ ${countOf(expectedLines, 'строка', 'строки', 'строк')} в проходе` : ''}`
    : samplingMode === 'lines'
      ? `${countOf(lines, 'строка', 'строки', 'строк')} в проходе`
      : samplingMode === 'duration'
        ? `Проход за ${duration} с`
        : `Шаг ${unitsPerLine} ед. на строку`
  const rangeMm = stageProfile?.mm_per_unit && distanceUnits ? Math.round(distanceUnits * stageProfile.mm_per_unit) : null

  return (
    <Stack spacing={2}>
      <Panel>
        <Stack spacing={1.5}>
          <Typography>
            {automated
              ? `Каретка встанет в A и пройдёт между A и B${rangeMm ? ` (${rangeMm} мм)` : ''} с включённой камерой: проход на каждый замер.`
              : 'Слайдер без автоуправления: свет меряется в текущем положении. Поставьте под щель самую светлую часть сцены.'}
          </Typography>
          <Typography variant="body2" color="text.secondary">
            {sampling}, уровень сигнала {targetPercent} %, усиление не больше {maxGain} дБ.
          </Typography>
          {needsPoints && <Alert severity="info">Сначала задайте точки A и B.</Alert>}
          {error && <Alert severity="error">{error}</Alert>}
          {live?.error && <Alert severity="error">{live.error}</Alert>}
          {running && live && (
            <Box>
              <Typography variant="body2">{live.message ?? STATE_LABELS[live.state]}</Typography>
              <LinearProgress sx={{ mt: 1 }} />
            </Box>
          )}
          <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 1 }}>
            {!running ? (
              <Button variant={plan ? 'outlined' : 'contained'} onClick={() => start.mutate()}
                disabled={!sessionId || disabled || needsPoints || start.isPending}>
                {plan ? 'Измерить заново' : automated ? 'Измерить свет · проход A ↔ B' : 'Измерить свет'}
              </Button>
            ) : (
              <Button variant="contained" color="error" onClick={() => cancel.mutate()} disabled={cancel.isPending}>
                Остановить замер
              </Button>
            )}
          </Stack>
        </Stack>
      </Panel>

      {plan && (
        <Stack spacing={1}>
          <Typography variant="body2">
            Готово. Ограничивает {LIMIT_LABELS[plan.limiting_factor] ?? plan.limiting_factor}; ожидаемый уровень
            {' '}{(plan.predicted_level * 100).toFixed(0)} % диапазона
            {plan.metering_range_nm ? `, свет мерился по спектру ${plan.metering_range_nm[0].toFixed(0)}–${plan.metering_range_nm[1].toFixed(0)} нм` : ''}.
            {autoApplied ? ' Параметры — в панели «Съёмка».' : ''}
          </Typography>
          {plan.warnings.map((warning) => (
            <Alert key={warning} severity="warning">{warning}</Alert>
          ))}
          {!autoApplied && !live?.scan_id && (
            <Box>
              <Button variant="outlined" onClick={() => onApply(plan)} disabled={disabled}>Применить к съёмке</Button>
            </Box>
          )}
        </Stack>
      )}

      <Disclosure title="Как подбираются параметры">
        <Stack spacing={1.5}>
          <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(190px, 1fr))', gap: 1.5 }}>
            <FormControl fullWidth size="small">
              <InputLabel>Число строк</InputLabel>
              <Select value={samplingMode} label="Число строк" disabled={fields}
                onChange={(event) => {
                  setModeTouched(true)
                  setSamplingMode(event.target.value as SamplingMode | 'square')
                }}>
                <MenuItem value="square" disabled={squareStep1x == null}>Квадратный пиксель</MenuItem>
                <MenuItem value="lines">Задать число строк</MenuItem>
                <MenuItem value="duration">Задать длительность</MenuItem>
                <MenuItem value="step">Задать шаг слайдера</MenuItem>
              </Select>
            </FormControl>
            {samplingMode === 'lines' && (
              <TextField size="small" label="Строк в проходе" type="number" value={lines} onChange={(event) => setLines(Number(event.target.value))} disabled={fields} />
            )}
            {samplingMode === 'duration' && (
              <TextField size="small" label="Длительность, с" type="number" value={duration} onChange={(event) => setDuration(Number(event.target.value))} disabled={fields} />
            )}
            {samplingMode === 'step' && (
              <TextField size="small" label="Ед. координаты на строку" type="number" value={unitsPerLine} onChange={(event) => setUnitsPerLine(Number(event.target.value))} disabled={fields} />
            )}
            <TextField size="small" label="Целевой уровень, %" type="number" value={targetPercent} onChange={(event) => setTargetPercent(Number(event.target.value))} disabled={fields} />
            <TextField size="small" label="Макс. усиление, дБ" type="number" value={maxGain} onChange={(event) => setMaxGain(Number(event.target.value))} disabled={fields} />
          </Box>
          <Typography variant="caption" color="text.secondary">
            {squareStep1x != null
              ? `Квадратный пиксель: шаг ${squareStep1x.toFixed(1)} ед. на строку при биннинге 1` +
                (stageProfile?.mm_per_pixel ? `, пиксель ${stageProfile.mm_per_pixel.toFixed(4)} мм` : '') + '.'
              : 'Масштаб «квадратный пиксель» не откалиброван: число строк задаётся вручную или длительностью.'}
            {' '}Уровень — 99,9-й процентиль кадра от полного диапазона; экспозиция уточняется между проходами.
          </Typography>
          {!!live?.measurements.length && (
            <Box sx={{ display: 'grid', gridTemplateColumns: 'auto repeat(4, minmax(0, 1fr))', columnGap: 2, rowGap: 0.5 }}>
              <Typography variant="caption" color="text.secondary">Замер</Typography>
              <Typography variant="caption" color="text.secondary">Экспозиция</Typography>
              <Typography variant="caption" color="text.secondary">p99,9</Typography>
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
                    <Typography variant="body2">{(level * 100).toFixed(1)} %</Typography>
                    <Typography variant="body2">{(item.saturated_fraction * 100).toFixed(3)} %</Typography>
                    <Typography variant="body2">{VERDICT_LABELS[item.verdict]}</Typography>
                  </Box>
                )
              })}
            </Box>
          )}
        </Stack>
      </Disclosure>
    </Stack>
  )
}
