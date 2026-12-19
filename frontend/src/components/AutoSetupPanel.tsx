import {
  Alert, Box, Button, FormControl, InputLabel, LinearProgress, MenuItem,
  Select, Stack, TextField, Typography,
} from '@mui/material'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api } from '../api/client'
import type { ScanWorkflow } from '../hooks/useScanWorkflow'
import type { AutoSetupState, AutoSetupStatus, SamplingMode, ScanPreset } from '../types/api'
import { cubeSize, distanceLabel, numberRu, speedLabel, timeLabel } from '../utils/passEstimate'
import { Disclosure, Panel } from './scan/StepFrame'

const TERMINAL = new Set<AutoSetupState>(['completed', 'failed', 'cancelled'])
const MODES = [
  { id: 'base', title: 'Базовый', hint: 'Сначала экспозиция. Усиление только при нехватке света.' },
  { id: 'detail', title: 'Макс. чёткость', hint: 'Меньше смаза вдоль хода. Экспозиция до 60 % периода кадра.' },
  { id: 'balanced', title: 'Баланс', hint: 'Умеренное усиление для более быстрого прохода.' },
  { id: 'fast', title: 'Быстро', hint: 'Выше усиление, короче экспозиция. В слабых каналах больше шума.' },
] as const
const VERDICT = { ok: 'норма', saturated: 'пересвет', too_dark: 'темно' } as const

export function AutoSetupPanel({ flow }: { flow: ScanWorkflow }) {
  const { automated, stageProfile, cameraSettings, rangeMm, rangeUnits, plan, setupId,
    setAutoSetupRunning, setSetupDirty, setupDirty } = flow
  const client = useQueryClient()
  const [preset, setPreset] = useState<ScanPreset>(plan?.preset ?? 'base')
  const [mode, setMode] = useState<SamplingMode | 'preset'>('preset')
  const [lines, setLines] = useState(1024)
  const [duration, setDuration] = useState(Math.round(plan?.expected_duration_s ?? flow.settings.maxDurationS ?? 0))
  const [stepMm, setStepMm] = useState(0.15)
  const [target, setTarget] = useState(Math.round((plan?.target_level ?? 0.75) * 100))
  const [maxGain, setMaxGain] = useState(plan?.max_gain_db ?? 20)
  const [error, setError] = useState<string | null>(null)
  const sessionId = flow.session!.session_id
  const { data: live } = useQuery({
    queryKey: ['auto-setup', setupId],
    queryFn: () => api.getAutoSetup(setupId!),
    enabled: !!setupId,
    refetchOnWindowFocus: false,
    refetchInterval: (q) => !q.state.data || !TERMINAL.has(q.state.data.state) ? 400 : false,
  })
  const calibrated = stageProfile?.units_per_line
  const binH = cameraSettings.binning?.horizontal ?? 1
  const scale = stageProfile?.mm_per_unit
  const step = calibrated ? calibrated * binH : null
  const expectedLines = !automated ? null : mode === 'lines' ? lines
    : mode === 'step' && rangeMm && stepMm > 0 ? Math.round(rangeMm / stepMm)
    : mode === 'duration' ? null
    : step && rangeUnits ? Math.round(rangeUnits / step) : Math.floor((cameraSettings.roi?.width ?? 2048) / binH)
  const update = (value: AutoSetupStatus) => {
    setError(null)
    client.setQueryData(['auto-setup', value.setup_id], value)
    flow.setSetupId(value.setup_id)
  }
  const start = useMutation({
    mutationFn: () => api.startAutoSetup(sessionId, {
      camera_settings: cameraSettings,
      probe_mode: automated ? 'sweep' : 'static',
      preset: automated && mode === 'preset' ? preset : null,
      sampling_mode: !automated || mode === 'preset' ? 'lines' : mode,
      lines: automated && mode === 'lines' ? lines : null,
      duration_s: automated && mode === 'duration' ? duration : null,
      units_per_line: automated && mode === 'step' && scale ? stepMm / scale : null,
      target_level: target / 100,
      max_gain_db: maxGain,
      start_scan: false,
    }),
    onSuccess: update,
    onError: (err: Error) => setError(err.message),
  })
  const select = useMutation({
    mutationFn: (id: ScanPreset) => api.selectPreset(setupId!, id),
    onMutate: () => setSetupDirty(true),
    onSuccess: (status, id) => {
      setPreset(id)
      if (flow.session && status.plan) flow.storeSession({ ...flow.session, plan: status.plan })
      update(status)
    },
    onError: (err: Error) => {
      setSetupDirty(false)
      setError(err.message)
    },
  })
  const running = start.isPending || (!!live && !TERMINAL.has(live.state))
  useEffect(() => { setAutoSetupRunning(running) }, [running, setAutoSetupRunning])
  // Also refresh after polling-only completion. A new result overrides previous manual edits.
  useEffect(() => {
    if (live?.state !== 'completed' || !live.plan) return
    setSetupDirty(false)
    void client.invalidateQueries({ queryKey: ['acquisition-session-record', sessionId] })
    void client.invalidateQueries({ queryKey: ['stage-profile'] })
    void client.invalidateQueries({ queryKey: ['slider-status'] })
    void client.invalidateQueries({ queryKey: ['camera-status'] })
  }, [client, live?.state, live?.setup_id, live?.plan, sessionId, setSetupDirty])

  const disabled = running || select.isPending || flow.scanOpen || flow.darkRunning || flow.busyElsewhere
  const blocked = !flow.pointsReady
  const valid = target > 5 && target <= 95 && maxGain >= 0 && maxGain <= 20 &&
    (!automated || mode === 'preset' || (mode === 'lines' && Number.isInteger(lines) && lines > 0 && lines <= 200000) ||
     (mode === 'duration' && duration > 0 && duration <= 3600) || (mode === 'step' && scale && stepMm > 0))
  const reuse = live?.state === 'completed' && !flow.staleRange && !setupDirty && flow.source === 'auto'
    && mode === 'preset' && automated && live.plan?.setup_id === plan?.setup_id && live.plan?.preset === plan?.preset
  const alternatives = reuse ? live.alternatives : null
  const legacyPlan = !!plan?.stage_speed && !plan.setup_id
  const applied = !flow.staleRange && !setupDirty && flow.source === 'auto' && !running ? plan : null
  const bands = applied?.metering_rows ? applied.metering_rows[1] - applied.metering_rows[0] : null
  const edit = () => setSetupDirty(true)

  return (
    <Stack spacing={2}>
      {automated && (
        <Box role="group" aria-label="Режим съёмки" sx={{ display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, max(136px, 22%)), 1fr))', gap: 1 }}>
          {MODES.map((item) => {
            const selected = mode === 'preset' && preset === item.id
            const result = alternatives?.[item.id]
            const seconds = result?.expected_duration_s
            // A cached motion flag can outlive the final return by one poll.
            // Never turn a click on an existing result into an unmeasured edit.
            const locked = disabled || (!!result && blocked)
            return (
              <Box component="button" type="button" key={item.id} aria-pressed={selected}
                disabled={locked} onClick={() => {
                  if (selected) return
                  if (result) return select.mutate(item.id)
                  setMode('preset')
                  setPreset(item.id)
                  edit()
                }}
                sx={{ display: 'flex', flexDirection: 'column', alignItems: 'stretch', textAlign: 'left', p: 1.5,
                  color: 'text.primary', border: 1, borderColor: selected ? 'primary.main' : 'divider', borderRadius: 2,
                  bgcolor: selected ? 'action.selected' : 'background.paper', cursor: locked ? 'default' : 'pointer',
                  '&:hover': { borderColor: locked ? undefined : 'primary.main' } }}>
                <Typography component="span" variant="subtitle2" color={selected ? 'primary.main' : 'text.primary'}>
                  {item.title}{selected ? ' ✓' : ''}
                </Typography>
                {seconds != null && <Typography component="span" variant="h6" sx={{ mt: 0.5, fontVariantNumeric: 'tabular-nums' }}>
                  ≈ {timeLabel(seconds)}
                </Typography>}
                <Typography component="span" variant="caption" color="text.secondary" sx={{ flex: 1, mt: 0.5 }}>
                  {item.hint}
                </Typography>
                {rangeMm != null && seconds != null && <Typography component="span" variant="body2" sx={{ mt: 1 }}>
                  ≈ {speedLabel(rangeMm, seconds)}
                </Typography>}
                {result && <Typography component="span" variant="caption" color="text.secondary">
                  {numberRu(result.fps, 2)} кадр/с · {numberRu(result.gain_db)} дБ
                </Typography>}
              </Box>
            )
          })}
        </Box>
      )}
      <Panel>
        <Stack spacing={1.25}>
          <Typography variant="body2">
            {alternatives && applied
              ? 'Показан расчёт по одному замеру. При смене режима проверьте, подходит ли тёмный кадр.'
              : automated
              ? `Каретка пройдёт от начала до конца съёмки${rangeMm ? ' (≈ ' + distanceLabel(rangeMm) + ')' : ''} с включённой камерой. После замера она сама вернётся к началу.`
              : 'Слайдер отключён. Замер света на месте. Поставьте под щель самую светлую часть сцены.'}
          </Typography>
          {automated && <Typography variant="body2" color="text.secondary">
            {mode === 'preset' && step && scale ? `Одинаковый шаг по обеим осям ≈ ${numberRu(step * scale, 3)} мм. ` : ''}
            {mode === 'preset' && !step ? 'Без калибровки число строк берётся по ширине кадра. ' : ''}
            {expectedLines ? `В проходе ≈ ${numberRu(expectedLines, 0)} строк. ` : ''}
            {alternatives ? 'Сменить режим можно без повторного прохода.' : 'Время и скорость уточнятся после замера.'}
          </Typography>}
          {automated && blocked && !running && !flow.sliderStatus?.motion_active && <Alert severity="info">Проверьте слайдер и подтвердите начало и конец съёмки на шаге 3.</Alert>}
          {legacyPlan && applied && <Alert severity="info">
            Сохранён замер прежней версии. Для сравнения четырёх режимов и RGB-превью измерьте свет заново.
          </Alert>}
          {flow.staleRange && !running && <Alert severity="warning">Параметры прежнего прохода устарели. Повторите замер.</Alert>}
          {!valid && <Alert severity="warning">Проверьте значения в дополнительных настройках.</Alert>}
          {error && <Alert severity="error">{error}</Alert>}
          {live?.error && <Alert severity="error">{live.error}</Alert>}
          {live?.state === 'cancelled' && <Alert severity="info">Замер остановлен. Прежний план сохранён, если он был.</Alert>}
          {running && <Box>
            <Typography variant="body2">{start.isPending ? 'Подготовка…' : live?.message ?? 'Замер освещённости'}</Typography>
            <LinearProgress sx={{ mt: 1 }} />
          </Box>}
          <Box>
            {!running ? (
              <Button variant={applied ? 'outlined' : 'contained'} onClick={() => start.mutate()}
                disabled={!flow.cameraConnected || disabled || blocked || !valid}>
                {applied ? 'Измерить заново' : automated ? 'Измерить свет · полный проход' : 'Измерить свет'}
              </Button>
            ) : (
              <Button variant="contained" color="error" onClick={() => flow.cancelSetup.mutate()}
                disabled={start.isPending || flow.cancelSetup.isPending}>Остановить замер</Button>
            )}
          </Box>
        </Stack>
      </Panel>

      {applied && (
        <Stack spacing={1}>
          <Typography variant="body2">
            Ожидаемый уровень сигнала — {numberRu(applied.predicted_level * 100)} % при цели {numberRu((applied.target_level ?? 0.75) * 100)} %.
            {applied.expected_lines && bands ? ` Куб ≈ ${cubeSize(cameraSettings, applied.expected_lines, bands)} без исходной записи.` : ''}
          </Typography>
          {applied.warnings.map((warning) => <Alert key={warning} severity="warning">{warning}</Alert>)}
        </Stack>
      )}
      <Disclosure title="Параметры замера и шаг сканирования">
        <Stack spacing={1.5}>
          <Typography variant="body2">
            Один кадр камеры даёт спектры вдоль щели и одну строку изображения. Расстояние между строками равно скорости
            каретки, делённой на частоту кадров. Одинаковый шаг вдоль хода и поперёк сохраняет пропорции объектов.
          </Typography>
          <Typography variant="body2" color="text.secondary">
            Размер куба зависит от числа строк, ширины и числа каналов. Меньше строк — меньше данных, но и меньше деталей
            вдоль хода. При ручном задании шага, строк или времени пропорции могут измениться.
          </Typography>
          <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(210px, 100%), 1fr))', gap: 1.5 }}>
            {automated && <>
              <FormControl size="small">
                <InputLabel>Расчёт прохода</InputLabel>
                <Select label="Расчёт прохода" value={mode} disabled={disabled}
                  onChange={(e) => { setMode(e.target.value as SamplingMode | 'preset'); edit() }}>
                  <MenuItem value="preset">По режиму съёмки</MenuItem>
                  <MenuItem value="lines">Задать число строк</MenuItem>
                  <MenuItem value="duration">Задать время прохода</MenuItem>
                  <MenuItem value="step" disabled={!scale}>Задать шаг в мм</MenuItem>
                </Select>
              </FormControl>
              {mode === 'lines' && <TextField size="small" label="Строк в проходе" type="number" value={lines}
                onChange={(e) => { setLines(Number(e.target.value)); edit() }} disabled={disabled} />}
              {mode === 'duration' && <TextField size="small" label="Время прохода, с" type="number" value={duration}
                onChange={(e) => { setDuration(Number(e.target.value)); edit() }} disabled={disabled} />}
              {mode === 'step' && <TextField size="small" label="Шаг вдоль хода, мм" type="number" value={stepMm}
                slotProps={{ htmlInput: { min: 0.001, step: 0.001 } }}
                onChange={(e) => { setStepMm(Number(e.target.value)); edit() }} disabled={disabled} />}
            </>}
            <TextField size="small" label="Целевой уровень, %" type="number" value={target} disabled={disabled}
              slotProps={{ htmlInput: { min: 6, max: 95 } }}
              onChange={(e) => { setTarget(Number(e.target.value)); edit() }} />
            <TextField size="small" label="Макс. усиление, дБ" type="number" value={maxGain} disabled={disabled}
              slotProps={{ htmlInput: { min: 0, max: 20, step: 0.5 } }}
              onChange={(e) => { setMaxGain(Number(e.target.value)); edit() }} />
          </Box>
          <Typography variant="body2" color="text.secondary">
            Цель — уровень сигнала, ниже которого попадают 99,9 % измерений после вычета уровня чёрного.
            При 75 % остаётся четверть диапазона на блики и неоднородность света. Это рабочий запас, пересвет отдельных
            точек всё ещё возможен. В режимах «Баланс» и «Быстро» программа дополнительно повышает усиление, если это позволяет ускорить проход.
          </Typography>
          {live?.measurements.map((item) => (
            <Typography key={item.pass_index} variant="body2">
              Замер {item.pass_index + 1} · {numberRu(item.exposure_us / 1000, 2)} мс · уровень{' '}
              {numberRu(100 * (item.p999 - item.black_level) / Math.max(item.full_scale - item.black_level, 1))} % ·
              пересвет {numberRu(item.saturated_fraction * 100, 3)} % · {VERDICT[item.verdict]}
            </Typography>
          ))}
        </Stack>
      </Disclosure>
    </Stack>
  )
}
