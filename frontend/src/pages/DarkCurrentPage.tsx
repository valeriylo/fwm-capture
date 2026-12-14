import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link as RouterLink } from 'react-router-dom'
import {
  Accordion, AccordionDetails, AccordionSummary, Alert, Box, Button, Card, CardContent,
  Checkbox, Dialog, DialogActions, DialogContent, DialogContentText, DialogTitle,
  FormControl, FormControlLabel, InputLabel, LinearProgress, MenuItem, Select, Stack, TextField, Typography,
} from '@mui/material'
import ExpandMoreIcon from '@mui/icons-material/ExpandMore'
import { useSessionState, useSessionRef } from '../hooks/useSessionState'
import { api } from '../api/client'
import { BINNING_OPTIONS, fpsFromMode } from '../constants/capture'
import { useDebouncedValue } from '../hooks/useDebouncedValue'
import type { DarkCurrentJob, DarkCurrentProfile, DarkCurrentRequest } from '../types/api'

const DARK_CURRENT_MODES = [
  { id: '2048x1536@60', label: '60 FPS' },
  { id: '2048x1536@120', label: '120 FPS' },
] as const

const activeStatus = (job: DarkCurrentJob | null) => !!job && ['running', 'cancelling'].includes(job.status)
const statusLabels = { running: 'Сбор данных', cancelling: 'Завершаем текущую конфигурацию…', completed: 'Профиль сохранён', cancelled: 'Съёмка отменена', failed: 'Съёмка не завершена' }
const stageLabels: Record<string, string> = {
  preparing: 'Подготовка камеры', settling_and_averaging: 'Усреднение кадров', saving: 'Сохранение измерения',
  restoring: 'Восстановление настроек', finalizing: 'Проверка и сохранение профиля',
  completed: statusLabels.completed, cancelled: statusLabels.cancelled, failed: statusLabels.failed,
}
function duration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return '—'
  if (seconds < 60) return `${Math.ceil(seconds)} с`
  return `${Math.floor(seconds / 60)} мин ${Math.ceil(seconds % 60)} с`
}
function size(bytes: number): string {
  return bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(1)} ГБ` : `${(bytes / 1024 ** 2).toFixed(1)} МБ`
}
// A cancelled/completed snapshot cannot be reopened by a late poll.
function advance(current: DarkCurrentJob, update: DarkCurrentJob): DarkCurrentJob {
  if (current.job_id !== update.job_id || !activeStatus(current)) return current
  if (current.status === 'cancelling' && update.status === 'running') return current
  if (update.completed_configurations < current.completed_configurations) return current
  return update
}
type Management = { action: 'rename' | 'delete'; profile: DarkCurrentProfile; name: string }

export function DarkCurrentPage() {
  const queryClient = useQueryClient()
  const [name, setName] = useSessionState('dark-current', 'name', 'Тёмный ток')
  const [savedMode, setMode] = useSessionState<string>('dark-current', 'mode', DARK_CURRENT_MODES[0].id)
  const mode = DARK_CURRENT_MODES.find(option => option.id === savedMode)?.id ?? DARK_CURRENT_MODES[0].id
  const [exposureMin, setExposureMin] = useSessionState('dark-current', 'exposureMin', 1000)
  const [exposureMax, setExposureMax] = useSessionState('dark-current', 'exposureMax', 60000)
  const [gainMin, setGainMin] = useSessionState('dark-current', 'gainMin', 0)
  const [gainMax, setGainMax] = useSessionState('dark-current', 'gainMax', 20)
  const [exposurePoints, setExposurePoints] = useSessionState('dark-current', 'exposurePoints', 9)
  const [gainPoints, setGainPoints] = useSessionState('dark-current', 'gainPoints', 5)
  const [frameCount, setFrameCount] = useSessionState('dark-current', 'frameCount', 16)
  const [formats, setFormats] = useSessionState<Array<'mono8' | 'mono16'>>('dark-current', 'formats', ['mono8', 'mono16'])
  const [binningIds, setBinningIds] = useSessionState<string[]>('dark-current', 'binningIds', ['1x1', '2x2'])
  const [covered, setCovered] = useSessionState('dark-current', 'covered', false)
  const [job, setJob] = useSessionState<DarkCurrentJob | null>('dark-current', 'job', null)
  const [error, setError] = useState<string | null>(null)
  const [management, setManagement] = useState<Management | null>(null)
  const [managementError, setManagementError] = useState<string | null>(null)
  const edited = useSessionRef('dark-current', 'edited', false)
  const seeded = useSessionRef<string | null>('dark-current', 'seeded', null)
  const recoveredJob = useSessionRef<string | null>('dark-current', 'recoveredJob', null)
  const camera = useQuery({ queryKey: ['camera-status'], queryFn: api.getCameraStatus, refetchInterval: 2000 })
  const properties = useQuery({ queryKey: ['camera-properties', camera.data?.serial], queryFn: api.getProperties,
    enabled: !!camera.data?.connected && !camera.data.dark_current_active && !activeStatus(job) })
  const profiles = useQuery({ queryKey: ['dark-current-profiles'], queryFn: api.listDarkCurrentProfiles })
  const active = useQuery({ queryKey: ['dark-current-active'], queryFn: api.getActiveDarkCurrent, refetchInterval: 2000 })
  const poll = useQuery({ queryKey: ['dark-current-job', job?.job_id], queryFn: () => api.getDarkCurrentJob(job!.job_id),
    enabled: activeStatus(job), refetchInterval: 1000 })
  const busy = activeStatus(job) || !!camera.data?.dark_current_active
  const cameraBusy = busy || !!camera.data?.recording_active
  const exposureProperty = properties.data?.properties.find((item) => item.id === 'ExposureTime')
  const gainProperty = properties.data?.properties.find((item) => item.id === 'Gain')

  useEffect(() => {
    if (!properties.data || properties.isFetching || properties.error || !camera.data?.connected || cameraBusy) return
    const cameraId = camera.data.serial ?? camera.data.model ?? 'connected'
    if (seeded.current === cameraId) return
    seeded.current = cameraId
    if (edited.current) return
    const currentExposure = typeof exposureProperty?.value === 'number' ? exposureProperty.value : 15000
    const lower = Math.max(exposureProperty?.min ?? 1, currentExposure / 4)
    const upper = Math.max(lower, Math.min(exposureProperty?.max ?? currentExposure * 4, currentExposure * 4))
    setExposureMin(lower); setExposureMax(upper)
    setGainMin(Math.max(0, gainProperty?.min ?? 0)); setGainMax(Math.max(0, gainProperty?.max ?? 20))
  }, [properties.data, properties.isFetching, properties.error, camera.data, cameraBusy, exposureProperty, gainProperty, edited, seeded, setExposureMin, setExposureMax, setGainMin, setGainMax])
  useEffect(() => {
    const candidate = active.data?.job
    if (!candidate) return
    setJob((current) => !current ? candidate : current.job_id === candidate.job_id ? advance(current, candidate)
      : activeStatus(current) ? current : candidate)
  }, [active.data, setJob])
  useEffect(() => {
    if (!poll.data || poll.data.job_id !== job?.job_id) return
    setJob((current) => current ? advance(current, poll.data!) : current)
  }, [poll.data, job?.job_id, setJob])
  useEffect(() => {
    if (!job?.request || recoveredJob.current === job.job_id) return
    // Preserve the immutable submitted settings across navigation/reload,
    // without letting subsequent polls replace edits for the next run.
    recoveredJob.current = job.job_id
    edited.current = true
    const snapshot = job.request
    setName(snapshot.name)
    setMode(DARK_CURRENT_MODES.find(option => option.id === snapshot.mode)?.id ?? DARK_CURRENT_MODES[0].id)
    setExposureMin(snapshot.exposure_min_us); setExposureMax(snapshot.exposure_max_us); setExposurePoints(snapshot.exposure_points)
    setGainMin(snapshot.gain_min_db); setGainMax(snapshot.gain_max_db); setGainPoints(snapshot.gain_points)
    setFrameCount(snapshot.frame_count); setFormats([...snapshot.pixel_formats])
    setBinningIds(snapshot.binnings.map((item) => `${item.horizontal}x${item.vertical}`))
    setCovered(activeStatus(job))
  }, [job, edited, recoveredJob, setName, setMode, setExposureMin, setExposureMax, setExposurePoints, setGainMin, setGainMax, setGainPoints, setFrameCount, setFormats, setBinningIds, setCovered])
  useEffect(() => {
    if (!job || activeStatus(job)) return
    setCovered(false)
    queryClient.invalidateQueries({ queryKey: ['dark-current-profiles'] })
    queryClient.invalidateQueries({ queryKey: ['camera-status'] })
    queryClient.invalidateQueries({ queryKey: ['camera-properties'] })
    queryClient.setQueryData(['dark-current-active'], { job: null })
  }, [job, queryClient, setCovered])

  const binningOptions = useMemo(() => {
    const options: Array<{ id: string; horizontal: number; vertical: number; label: string }> = [...BINNING_OPTIONS]
    for (const item of job?.request?.binnings ?? []) {
      const id = `${item.horizontal}x${item.vertical}`
      if (!options.some((option) => option.id === id)) options.push({ ...item, id, label: `${item.horizontal}×${item.vertical}` })
    }
    return options
  }, [job?.request])
  // New collections use 60/120 FPS and the full sensor; active jobs keep their immutable request.
  const request: DarkCurrentRequest = useMemo(() => ({ name: name.trim(), mode,
    exposure_min_us: exposureMin, exposure_max_us: exposureMax, exposure_points: exposureMin === exposureMax ? 1 : exposurePoints,
    gain_min_db: gainMin, gain_max_db: gainMax, gain_points: gainMin === gainMax ? 1 : gainPoints,
    frame_count: frameCount, pixel_formats: formats,
    binnings: binningOptions.filter((item) => binningIds.includes(item.id)).map(({ horizontal, vertical }) => ({ horizontal, vertical })),
    roi: null,
  }), [name, mode, exposureMin, exposureMax, exposurePoints, gainMin, gainMax, gainPoints, frameCount, formats, binningIds, binningOptions])
  const pointCountValid = (value: number, same: boolean) => Number.isInteger(value) && value >= (same ? 1 : 2) && value <= 65
  const valid = !!request.name && request.name.length <= 200 && Array.from(request.name).every((char) => char.charCodeAt(0) >= 32)
    && [exposureMin, exposureMax, gainMin, gainMax].every(Number.isFinite)
    && exposureMin > 0 && exposureMax >= exposureMin && gainMin >= 0 && gainMax >= gainMin
    && pointCountValid(request.exposure_points, exposureMin === exposureMax) && pointCountValid(request.gain_points, gainMin === gainMax)
    && Number.isInteger(frameCount) && frameCount >= 2 && frameCount <= 128 && formats.length > 0 && request.binnings.length > 0
    && request.exposure_points * request.gain_points * formats.length * request.binnings.length <= 2048
  const signature = JSON.stringify(request)
  const debounced = useDebouncedValue(signature, 400)
  const plan = useQuery({ queryKey: ['dark-current-plan', signature], queryFn: () => api.planDarkCurrent(request),
    enabled: valid && !!camera.data?.connected && !cameraBusy && signature === debounced, retry: false })
  const start = useMutation({
    onMutate: async () => {
      setError(null)
      await queryClient.cancelQueries({ queryKey: ['dark-current-active'] })
    },
    mutationFn: (snapshot: DarkCurrentRequest) => api.startDarkCurrent(snapshot),
    onSuccess: (data) => { setJob(data); queryClient.setQueryData(['dark-current-active'], { job: data }); queryClient.invalidateQueries({ queryKey: ['camera-status'] }) },
    onError: (err: Error) => { setError(err.message); queryClient.invalidateQueries({ queryKey: ['dark-current-active'] }) },
  })
  const cancel = useMutation({
    mutationFn: (id: string) => api.cancelDarkCurrent(id),
    onSuccess: async (data) => {
      await queryClient.cancelQueries({ queryKey: ['dark-current-job', data.job_id] })
      await queryClient.cancelQueries({ queryKey: ['dark-current-active'] })
      setJob((current) => current ? advance(current, data) : current)
    },
    onError: (err: Error) => setError(err.message),
  })
  const manage = useMutation({
    onMutate: async () => { setManagementError(null); await queryClient.cancelQueries({ queryKey: ['dark-current-profiles'] }) },
    mutationFn: async (snapshot: Management) => snapshot.action === 'rename'
      ? api.renameDarkCurrentProfile(snapshot.profile.id, snapshot.name.trim()) : (await api.deleteDarkCurrentProfile(snapshot.profile.id), null),
    onSuccess: async (renamed, snapshot) => {
      queryClient.setQueryData<{ profiles: DarkCurrentProfile[] }>(['dark-current-profiles'], (previous) => previous ? {
        profiles: previous.profiles.flatMap((item) => item.id !== snapshot.profile.id ? [item] : renamed ? [renamed] : []),
      } : previous)
      await queryClient.invalidateQueries({ queryKey: ['dark-current-profiles'] })
      setManagement(null)
    },
    onError: (err: Error) => setManagementError(err.message),
  })
  const disabled = cameraBusy || start.isPending
  const edit = () => { edited.current = true; setError(null) }
  const jobMode = job?.request?.mode
  const lockedLegacyMode = busy && jobMode && !DARK_CURRENT_MODES.some(option => option.id === jobMode) ? jobMode : null
  const configuration = job?.current_configuration
  const stageLabel = activeStatus(job) && job ? stageLabels[job.stage] : undefined
  const ready = valid && covered && !!camera.data?.connected && !disabled && !active.isPending && !active.error
    && !!plan.data && !plan.error && !plan.isFetching && signature === debounced
  const fields = [{ label: 'Экспозиция от, мкс', value: exposureMin, set: setExposureMin }, { label: 'Экспозиция до, мкс', value: exposureMax, set: setExposureMax },
    { label: 'Усиление от, дБ', value: gainMin, set: setGainMin }, { label: 'Усиление до, дБ', value: gainMax, set: setGainMax }]

  return <Stack spacing={2}>
    {error && <Alert severity="error">{error}</Alert>}
    {camera.error && <Alert severity="error">{(camera.error as Error).message}</Alert>}
    {!camera.data?.connected && <Alert severity="info">Для съёмки подключите камеру на вкладке «Подключение». Сохранённые профили доступны в боковой панели.</Alert>}
    {camera.data?.recording_active && <Alert severity="info">Дождитесь завершения записи и её обработки.</Alert>}
    {active.error && <Alert severity="error" action={<Button color="inherit" onClick={() => active.refetch()}>Повторить</Button>}>Не удалось проверить активную съёмку: {(active.error as Error).message}</Alert>}
    {busy && !job && <Alert severity="info">Камера снимает тёмный ток. Восстанавливаем состояние задачи…</Alert>}
    <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'minmax(0, 1fr)', lg: 'minmax(240px, 0.85fr) minmax(0, 1.3fr) 300px' }, gap: 2, alignItems: 'start',
      '& .MuiTextField-root': { minWidth: 0 } }}>
        <Card component="aside" aria-label="Сохранённые профили" sx={{ maxHeight: { xs: 280, lg: 'calc(100dvh - 180px)' }, overflowY: 'auto' }}><CardContent><Stack spacing={1.5}>
          <Typography variant="h6">Сохранённые профили{profiles.data ? ` · ${profiles.data.profiles.length}` : ''}</Typography>
          {profiles.isPending && <LinearProgress aria-label="Загрузка профилей тёмного тока" />}
          {profiles.error && <Alert severity="error" action={<Button color="inherit" onClick={() => profiles.refetch()}>Повторить</Button>}>{(profiles.error as Error).message}</Alert>}
          {profiles.data?.profiles.length === 0 && <Typography color="text.secondary">Пока нет профилей. Завершённая съёмка сохранит первый профиль автоматически.</Typography>}
          {profiles.data?.profiles.map((profile) => <Box key={profile.id} sx={{ py: 1, borderBottom: 1, borderColor: 'divider', overflowWrap: 'anywhere' }}>
            <Typography sx={{ fontWeight: 600 }}>{profile.name}</Typography>
            <Typography variant="body2" color="text.secondary">{profile.camera_model ?? 'Камера'}{profile.camera_serial ? ` · ${profile.camera_serial}` : ''} · {profile.configuration_count} конфигураций · {size(profile.bytes)}</Typography>
            <Typography variant="body2" color="text.secondary">Режим: {profile.mode ? `${profile.mode.replace('x', '×').replace('@', ' · ')} кадров/с` : 'не указан'}</Typography>
            <Typography variant="body2" color="text.secondary">{profile.ranges.exposure_us[0]}–{profile.ranges.exposure_us[1]} мкс · {profile.ranges.gain_db[0]}–{profile.ranges.gain_db[1]} дБ · {profile.pixel_formats.map((format) => format === 'mono16' ? '16 бит' : '8 бит').join(', ')} · {profile.binnings.map((item) => `${item.horizontal}×${item.vertical}`).join(', ')}</Typography>
            {profile.warnings.map((warning) => <Typography key={warning} color="warning.main" variant="body2">{warning}</Typography>)}
            <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1, mt: 1 }}>
              <Button disabled={manage.isPending} onClick={() => { setManagementError(null); setManagement({ action: 'rename', profile, name: profile.name }) }}>Переименовать</Button>
              <Button color="error" disabled={manage.isPending || busy} onClick={() => { setManagementError(null); setManagement({ action: 'delete', profile, name: profile.name }) }}>Удалить</Button>
            </Box>
          </Box>)}
        </Stack></CardContent></Card>
      <Stack spacing={2} sx={{ minWidth: 0 }}>
        <Card component="section" aria-label="Параметры измерения"><CardContent><Stack spacing={1.5}>
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: 'repeat(3, minmax(0, 1fr))' }, gap: 2 }}>
            <TextField label="Точек экспозиции" type="number" value={request.exposure_points} disabled={disabled || exposureMin === exposureMax}
              onChange={(event) => { edit(); setExposurePoints(Number(event.target.value)) }} />
            <TextField label="Точек усиления" type="number" value={request.gain_points} disabled={disabled || gainMin === gainMax}
              onChange={(event) => { edit(); setGainPoints(Number(event.target.value)) }} />
            <TextField label="Кадров на точку" type="number" value={frameCount} disabled={disabled} onChange={(event) => { edit(); setFrameCount(Number(event.target.value)) }} />
          </Box>
          <Box component="fieldset" sx={{ m: 0, border: 0, p: 0 }}><Typography component="legend" variant="subtitle2">Глубина сигнала</Typography>
            {(['mono8', 'mono16'] as const).map((format) => <FormControlLabel key={format} label={format === 'mono8' ? '8 бит' : '16 бит'} control={<Checkbox checked={formats.includes(format)} disabled={disabled}
              onChange={(event) => { edit(); setFormats((current) => event.target.checked ? [...current, format] : current.filter((item) => item !== format)) }} />} />)}</Box>
          <Box component="fieldset" sx={{ m: 0, border: 0, p: 0 }}><Typography component="legend" variant="subtitle2">Биннинг сенсора</Typography>
            {binningOptions.map((option) => <FormControlLabel key={option.id} label={option.label} control={<Checkbox checked={binningIds.includes(option.id)} disabled={disabled}
              onChange={(event) => { edit(); setBinningIds((current) => event.target.checked ? [...current, option.id] : current.filter((item) => item !== option.id)) }} />} />)}</Box>
        </Stack></CardContent></Card>
        <Card component="section" aria-label="Диапазоны камеры"><CardContent><Stack spacing={2}>
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: 'minmax(0, 2fr) minmax(0, 1fr)' }, gap: 2 }}>
            <TextField label="Название профиля" value={name} disabled={disabled} onChange={(event) => { edit(); setName(event.target.value) }} slotProps={{ htmlInput: { maxLength: 200 } }} />
            {lockedLegacyMode ? <TextField label="Частота кадров" value={`${fpsFromMode(lockedLegacyMode)} FPS`} disabled />
              : <FormControl fullWidth><InputLabel id="dark-current-fps-label">Частота кадров</InputLabel>
                <Select labelId="dark-current-fps-label" label="Частота кадров" value={mode} disabled={disabled} onChange={event => { edit(); setMode(event.target.value) }}>
                  {DARK_CURRENT_MODES.map(option => <MenuItem key={option.id} value={option.id}>{option.label}</MenuItem>)}
                </Select>
              </FormControl>}
          </Box>
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' }, gap: 2 }}>
            {fields.map(({ label, value, set }) => <TextField key={label} label={label} type="number" value={value} disabled={disabled}
              onChange={(event) => { edit(); set(Number(event.target.value)) }} />)}
          </Box>
        </Stack></CardContent></Card>
      </Stack>
      <Stack spacing={2} sx={{ minWidth: 0 }}>
        <Card component="section" aria-label="Запуск съёмки"><CardContent><Stack spacing={1.5}>
          {!valid && <Alert severity="warning">Проверьте диапазоны, число точек и кадров. Выберите хотя бы одну глубину и биннинг; не более 2048 конфигураций.</Alert>}
          {valid && !cameraBusy && camera.data?.connected && (plan.isFetching || signature !== debounced) && <Typography color="text.secondary">Оцениваем съёмку…</Typography>}
          {plan.error && !cameraBusy && <Alert severity="error" action={<Button color="inherit" onClick={() => plan.refetch()}>Повторить</Button>}>{(plan.error as Error).message}</Alert>}
          {plan.data && valid && signature === debounced && !cameraBusy && <Box role="status">
            <Typography>{plan.data.configurations} конфигураций · {plan.data.frames} кадров · примерно {duration(plan.data.estimated_seconds)}</Typography>
            <Typography color="text.secondary">Место для сбора: до {size(plan.data.estimated_bytes)}</Typography>
            {plan.data.warnings?.map((warning) => <Alert key={warning} severity="warning">{warning}</Alert>)}
          </Box>}
          <FormControlLabel label="Объектив закрыт: свет не попадает на сенсор" control={<Checkbox checked={covered} disabled={disabled} onChange={(event) => setCovered(event.target.checked)} />} />
          {!covered && !busy && <Typography variant="caption" color="text.secondary">Закройте объектив после прогрева камеры.</Typography>}
          <Button variant="contained" disabled={!ready} onClick={() => start.mutate(request)}>{start.isPending ? 'Запускаем…' : 'Начать съёмку'}</Button>
        </Stack></CardContent></Card>
        {job && <Card component="section" aria-label="Состояние съёмки"><CardContent><Stack spacing={1} role="status">
          <Typography variant="h6">{statusLabels[job.status]}</Typography>
          <LinearProgress variant="determinate" value={Math.max(0, Math.min(100, job.progress * 100))} aria-label="Прогресс съёмки тёмного тока" />
          {stageLabel && <Typography color="text.secondary">{stageLabel}</Typography>}
          <Typography>{job.completed_configurations} / {job.total_configurations} конфигураций · {Math.round(job.progress * 100)}%</Typography>
          <Typography color="text.secondary">Прошло {duration(job.elapsed_seconds)}{activeStatus(job) ? ` · Осталось примерно ${duration(job.remaining_seconds)}` : ''}</Typography>
          {poll.error && <Alert severity="warning">Статус временно недоступен. Съёмка продолжает выполняться; ожидаем повторное соединение.</Alert>}
          {job.error && <Alert severity="error">{job.error}</Alert>}
          {job.warnings.map((warning) => <Alert key={warning} severity="warning">{warning}</Alert>)}
          {configuration && <Accordion disableGutters><AccordionSummary expandIcon={<ExpandMoreIcon />}>Текущее измерение</AccordionSummary>
            <AccordionDetails>
              <Typography variant="body2">{configuration.exposure_us ?? '—'} мкс · {configuration.gain_db ?? '—'} дБ · {configuration.pixel_format === 'mono16' ? '16 бит' : configuration.pixel_format === 'mono8' ? '8 бит' : '—'}
            {configuration.binning ? ` · ${configuration.binning.horizontal}×${configuration.binning.vertical}` : ''}
            {configuration.frame_rate != null ? ` · ${configuration.frame_rate.toFixed(1)} FPS` : ''}</Typography>
            </AccordionDetails></Accordion>}
          {job.status === 'cancelled' && <Typography color="text.secondary">Незавершённый профиль не сохранён.</Typography>}
          {job.status === 'completed' && <Button component={RouterLink} to="/build" variant="outlined">Выбрать профиль при сборке HSI</Button>}
          {activeStatus(job) && <Button color="warning" variant="outlined" disabled={job.status === 'cancelling' || cancel.isPending} onClick={() => cancel.mutate(job.job_id)}>
            {job.status === 'cancelling' ? 'Отмена запрошена' : 'Отменить съёмку'}</Button>}
        </Stack></CardContent></Card>}
      </Stack>
    </Box>
    <Dialog open={!!management} onClose={() => { if (!manage.isPending) setManagement(null) }} fullWidth maxWidth="sm" aria-labelledby="dark-current-management-title">
      <DialogTitle id="dark-current-management-title">{management?.action === 'rename' ? 'Переименовать профиль' : 'Удалить профиль тёмного тока?'}</DialogTitle>
      <DialogContent><Stack spacing={2} sx={{ pt: 1 }}>
        {management?.action === 'rename' ? <TextField autoFocus fullWidth label="Название профиля" value={management.name} disabled={manage.isPending} slotProps={{ htmlInput: { maxLength: 200 } }}
          onChange={(event) => setManagement((current) => current ? { ...current, name: event.target.value } : current)} />
          : <DialogContentText sx={{ overflowWrap: 'anywhere' }}>Профиль «{management?.profile.name}» будет удалён. Уже собранные HSI останутся доступными.</DialogContentText>}
        {managementError && <Alert severity="error">{managementError}</Alert>}
      </Stack></DialogContent>
      <DialogActions><Button disabled={manage.isPending} onClick={() => setManagement(null)}>Отмена</Button>
        <Button variant="contained" color={management?.action === 'delete' ? 'error' : 'primary'} disabled={!management || manage.isPending || (management.action === 'delete' ? busy : !management.name.trim() || management.name.trim().length > 200)}
          onClick={() => { if (management) manage.mutate(management) }}>{manage.isPending ? 'Сохраняем…' : management?.action === 'delete' ? 'Удалить' : 'Сохранить'}</Button></DialogActions>
    </Dialog>
  </Stack>
}
