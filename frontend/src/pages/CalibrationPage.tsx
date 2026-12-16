import { useEffect, useMemo, useRef, useState } from 'react'
import type { PointerEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import {
  Accordion, AccordionDetails, AccordionSummary, Alert, Box, Button, Card, CardContent,
  Chip, Dialog, DialogActions, DialogContent, DialogContentText, DialogTitle,
  FormControl, InputLabel, LinearProgress, MenuItem, Select, Stack, TextField, Typography,
} from '@mui/material'
import ExpandMoreIcon from '@mui/icons-material/ExpandMore'
import { useSessionState } from '../hooks/useSessionState'
import { api } from '../api/client'
import type { CalibrationDirectionChoice, CalibrationModelChoice, CalibrationProfile } from '../types/api'
import { BINNING_OPTIONS, DEFAULT_CAPTURE_MODE } from '../constants/capture'
import { useDebouncedValue } from '../hooks/useDebouncedValue'
import { usePreviewStream } from '../hooks/usePreviewStream'
import { useSpectralRows } from '../hooks/useSpectralRows'
import { calibrationDirectionCaption, forgetCalibrationProfile, useCalibrationProfile } from '../hooks/useCalibrationProfile'
import { SpectrumChart } from '../components/SpectrumChart'
import { calibrationSignature, useCalibrationDraft } from '../hooks/useCalibrationDraft'
import { RIG_CALIBRATION_PROFILE, calibrationProfileLabel, describeLaserCalibration } from '../constants/calibration'

type ManagementAction = {
  kind: 'profile' | 'reference'
  action: 'rename' | 'delete'
  id: string
  label: string
  name: string
}

export function CalibrationPage() {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { rows } = useSpectralRows()
  const { setProfile } = useCalibrationProfile()
  const { draft, setter, reconcileReferences, updateSavedProfile, restoreMeasurements, currentSignature } = useCalibrationDraft()
  const { objectId, exposure, gain, binningId, frame, region, minimum, maximum, channels,
    searchRegion, searchConfirmed, direction = 'auto', model = 'auto', useDerivative = true, usePeaks = true,
    measurements, result, name, saved, error } = draft
  const setObjectId = setter('objectId'), setExposure = setter('exposure'), setGain = setter('gain')
  const pixelFormat = 'mono8'
  const setBinningId = setter('binningId')
  const setFrame = setter('frame'), setRegion = setter('region')
  const setSearchRegion = setter('searchRegion'), setSearchConfirmed = setter('searchConfirmed')
  const setMinimum = setter('minimum'), setMaximum = setter('maximum'), setChannels = setter('channels')
  const setMeasurements = setter('measurements'), setResult = setter('result')
  const setName = setter('name'), setSaved = setter('saved'), setError = setter('error'), setPending = setter('pending')
  const pointerStart = useRef<number | null>(null)
  const profileFileInput = useRef<HTMLInputElement>(null)
  const [importBinning, setImportBinning] = useSessionState<1 | 2>('calibration', 'importBinning', 2)
  const [profileImportMessage, setProfileImportMessage] = useState<{ severity: 'success' | 'error'; text: string } | null>(null)
  const referenceFileInput = useRef<HTMLInputElement>(null)
  const [importMessage, setImportMessage] = useState<{ severity: 'success' | 'error'; text: string } | null>(null)
  const [management, setManagement] = useState<ManagementAction | null>(null)
  const [managementError, setManagementError] = useState<string | null>(null)
  const [managementMessage, setManagementMessage] = useState<string | null>(null)
  const { data: camera } = useQuery({ queryKey: ['camera-status'], queryFn: api.getCameraStatus, refetchInterval: 2000 })
  const references = useQuery({ queryKey: ['calibration-references'], queryFn: api.getCalibrationReferences })
  const profiles = useQuery({ queryKey: ['calibration'], queryFn: api.getCalibration })
  const selected = references.data?.objects.find((item) => item.id === objectId)
  const exposurePreview = useDebouncedValue(exposure, 350)
  const gainPreview = useDebouncedValue(gain, 350)
  const binning = useMemo(() => {
    const option = BINNING_OPTIONS.find((item) => item.id === binningId) ?? BINNING_OPTIONS[1]
    return { horizontal: option.horizontal, vertical: option.vertical }
  }, [binningId])
  const preview = usePreviewStream(!!camera?.connected && !camera.recording_active && !camera.dark_current_active, {
    mode: DEFAULT_CAPTURE_MODE, pixelFormat, exposureUs: exposurePreview, gainDb: gainPreview, binning,
  })
  useEffect(() => {
    if (references.data) reconcileReferences(references.data.objects)
  }, [references.data, reconcileReferences])
  useEffect(() => {
    if (profiles.data && saved && !profiles.data.profiles.some((profile) => profile.name === saved)) updateSavedProfile(saved)
  }, [profiles.data, saved, updateSavedProfile])
  const manage = useMutation({
    onMutate: async (snapshot: ManagementAction) => {
      setManagementError(null); setManagementMessage(null); setPending(true)
      await queryClient.cancelQueries({ queryKey: [snapshot.kind === 'reference' ? 'calibration-references' : 'calibration'] })
    },
    mutationFn: async (snapshot: ManagementAction) => {
      if (snapshot.kind === 'reference') return { kind: 'reference' as const, catalog: snapshot.action === 'rename'
        ? await api.renameCalibrationReference(snapshot.id, snapshot.name.trim()) : await api.deleteCalibrationReference(snapshot.id) }
      const profile = snapshot.action === 'rename' ? await api.renameCalibrationProfile(snapshot.id, snapshot.name.trim())
        : (await api.deleteCalibrationProfile(snapshot.id), undefined)
      return { kind: 'profile' as const, profile }
    },
    onSuccess: async (response, snapshot) => {
      if (response.kind === 'reference') {
        queryClient.setQueryData(['calibration-references'], response.catalog)
        reconcileReferences(response.catalog.objects)
        await queryClient.invalidateQueries({ queryKey: ['calibration-references'] })
      } else {
        queryClient.setQueryData<{ profiles: CalibrationProfile[] }>(['calibration'], (previous) => previous ? {
          profiles: previous.profiles.flatMap((profile) => profile.name !== snapshot.id ? [profile]
            : response.profile ? [response.profile] : []),
        } : previous)
        if (snapshot.action === 'delete') {
          forgetCalibrationProfile(snapshot.id)
          updateSavedProfile(snapshot.id)
        } else updateSavedProfile(snapshot.id, response.profile?.display_name ?? snapshot.name.trim())
        await queryClient.invalidateQueries({ queryKey: ['calibration'] })
      }
      setManagementMessage(snapshot.action === 'rename' ? `Название «${snapshot.label}» изменено на «${snapshot.name.trim()}».`
        : `${snapshot.kind === 'profile' ? 'Профиль' : 'Эталон'} «${snapshot.label}» удалён.`)
      setManagement(null)
    },
    onError: (err: Error) => setManagementError(err.message),
    onSettled: () => setPending(false),
  })
  const openManagement = (kind: ManagementAction['kind'], action: ManagementAction['action'], id: string, label: string) => {
    setManagementError(null)
    setManagement({ kind, action, id, label, name: label })
  }
  const importReferences = useMutation({
    onMutate: () => { setImportMessage(null); setPending(true) },
    onSettled: () => setPending(false),
    mutationFn: (file: File) => {
      if (file.size > 2 * 1024 * 1024) throw new Error('Размер JSON превышает 2 МБ. Выберите файл меньшего размера.')
      return api.importCalibrationReferences(file)
    },
    onSuccess: (catalog) => {
      queryClient.setQueryData(['calibration-references'], { revision: catalog.revision, objects: catalog.objects })
      const importedId = catalog.imported_ids[0]
      if (importedId) setObjectId(importedId)
      const firstLabel = catalog.objects.find((item) => item.id === importedId)?.label
      setImportMessage({ severity: 'success', text: `Загружено объектов: ${catalog.imported_ids.length}.${firstLabel ? ` Выбран «${firstLabel}».` : ''}` })
    },
    onError: (err: Error) => setImportMessage({ severity: 'error', text: err.message }),
  })
  const importProfile = useMutation({
    onMutate: () => { setProfileImportMessage(null); setPending(true) },
    onSettled: () => setPending(false),
    mutationFn: ({ file, binning }: { file: File; binning: 1 | 2 }) => {
      if (file.size > 2 * 1024 * 1024) throw new Error('Размер JSON превышает 2 МБ.')
      return api.importCalibrationProfile(file, binning)
    },
    onSuccess: async (profile) => {
      await queryClient.invalidateQueries({ queryKey: ['calibration'] })
      setProfileImportMessage({ severity: 'success', text: `Калибровка «${profile.display_name ?? profile.name}» импортирована. Выберите её на вкладке «Съёмка» или «Сборка HSI».` })
    },
    onError: (err: Error) => setProfileImportMessage({ severity: 'error', text: err.message }),
  })
  const signature = calibrationSignature(draft)
  const capture = useMutation({
    onMutate: () => setPending(true),
    onSettled: () => setPending(false),
    mutationFn: () => api.measureCalibration(objectId, { ...region, ...searchRegion }, {
      mode: DEFAULT_CAPTURE_MODE, pixel_format: pixelFormat, exposure_us: exposure, gain_db: gain,
      binning, roi: null, frame_width: frame.width, frame_height: frame.height,
    }),
    onSuccess: (measurement) => { setMeasurements((items) => [...items, measurement]); setError(null) },
    onError: (err: Error) => setError(err.message),
  })
  const remove = useMutation({
    onMutate: () => setPending(true),
    mutationFn: (id: string) => api.removeCalibrationMeasurement(id),
    onSettled: (_, _err, id) => { setMeasurements((items) => items.filter((item) => item.measurement_id !== id)); setPending(false) },
  })
  const solve = useMutation({
    onMutate: () => setPending(true),
    onSettled: () => setPending(false),
    mutationFn: (snapshot: { signature: string; ids: string[]; minimum: number; maximum: number; channels: number;
      direction: CalibrationDirectionChoice; model: CalibrationModelChoice; useDerivative: boolean;
      searchRegion: typeof searchRegion; usePeaks: boolean }) =>
      api.solveCalibration(snapshot.ids, snapshot.minimum, snapshot.maximum, snapshot.channels, snapshot.direction, snapshot.model, snapshot.useDerivative, snapshot.searchRegion, snapshot.usePeaks),
    onSuccess: (data, snapshot) => {
      if (snapshot.signature !== currentSignature()) { setError('Параметры изменились. Повторите расчёт.'); return }
      setResult(data); setSaved(null); setError(null)
    },
    onError: (err: Error) => setError(err.message),
  })
  const save = useMutation({
    onMutate: async () => {
      setPending(true)
      await queryClient.cancelQueries({ queryKey: ['calibration'] })
    },
    onSettled: () => setPending(false),
    mutationFn: () => api.saveCalibration(name.trim(), result!.result_id),
    onSuccess: (profile) => {
      queryClient.setQueryData<{ profiles: CalibrationProfile[] }>(['calibration'], (previous) => ({
        profiles: [...(previous?.profiles ?? []).filter((item) => item.name !== profile.name), profile],
      }))
      setSaved(profile.name); setError(null); queryClient.invalidateQueries({ queryKey: ['calibration'] })
    },
    onError: (err: Error) => setError(err.message),
  })
  const restore = useMutation({
    onMutate: () => setPending(true),
    onSettled: () => setPending(false),
    mutationFn: api.restoreCalibrationMeasurements,
    onSuccess: (data) => { restoreMeasurements(data); setManagementMessage('Измерения восстановлены. Проверьте настройки и повторите расчёт.'); setError(null) },
    onError: (err: Error) => setError(err.message),
  })
  const busy = draft.pending || capture.isPending || solve.isPending || save.isPending || remove.isPending || importReferences.isPending || importProfile.isPending || manage.isPending || restore.isPending
  const searchValid = Object.values(searchRegion).every(Number.isInteger)
    && searchRegion.y_start >= 0 && searchRegion.y_end <= frame.height && searchRegion.y_end - searchRegion.y_start >= 17
    && searchRegion.y_end - searchRegion.y_start < frame.height
  const regionValid = Number.isInteger(region.x_start) && Number.isInteger(region.x_end)
    && region.x_start >= 0 && region.x_end > region.x_start && region.x_end <= frame.width
  const staleSearch = measurements.some((item) => item.region.y_start !== searchRegion.y_start || item.region.y_end !== searchRegion.y_end)
  const rangeValid = Number.isFinite(minimum) && Number.isFinite(maximum) && minimum < maximum
    && Number.isInteger(channels) && channels >= 2 && channels <= 2048
  const resultModel = result?.model ?? (result?.method === 'monotonic_polynomial_normalized' ? 'nonlinear' : 'linear')
  const staleReferences = measurements.some((item) => {
    const reference = references.data?.objects.find((current) => current.id === item.object_id)
    if (!reference) return true
    return item.object_reference_revision && reference.revision
      ? item.object_reference_revision !== reference.revision
      : item.reference_revision !== references.data?.revision
  })
  const onFrame = () => {
    const image = preview.imgRef.current
    if (!image?.naturalWidth) return
    const next = { width: image.naturalWidth, height: image.naturalHeight }
    if (next.width !== frame.width || next.height !== frame.height) {
      setFrame(next)
      const start = Math.max(0, Math.min(rows.start, next.height - 17))
      setSearchRegion({ y_start: start, y_end: Math.min(next.height, Math.max(start + 17, rows.end)) })
      setRegion({ x_start: Math.floor(next.width / 4), x_end: Math.floor(next.width * 3 / 4),
        y_start: Math.min(rows.start, next.height - 2), y_end: Math.min(rows.end, next.height) })
    }
  }
  const coordinate = (event: PointerEvent<HTMLDivElement>) => {
    const bounds = event.currentTarget.getBoundingClientRect()
    return Math.max(0, Math.min(frame.width, Math.round((event.clientX - bounds.left) / bounds.width * frame.width)))
  }
  const updateObjectRange = (event: PointerEvent<HTMLDivElement>) => {
    if (pointerStart.current === null || busy || !searchConfirmed || !searchValid) return
    const point = coordinate(event), start = pointerStart.current
    setRegion({ ...region, x_start: Math.min(start, point), x_end: Math.max(start, point) })
  }
  return <Stack spacing={2}>
    {(error || references.error) && <Alert severity="error">{error ?? (references.error as Error).message}</Alert>}
    {managementMessage && <Alert severity="success" onClose={() => setManagementMessage(null)}>{managementMessage}</Alert>}
    {references.isPending && <LinearProgress />}
    {!camera?.connected && <Alert severity="info">Для измерений подключите камеру на вкладке «Подключение». Эталоны и сохранённые результаты доступны без камеры.</Alert>}
    {camera?.dark_current_active && <Alert severity="info">Камера снимает тёмный ток. Измерение эталонов доступно после завершения или отмены съёмки.</Alert>}
    {camera?.recording_active && <Alert severity="info">Дождитесь завершения съёмки, чтобы измерить эталоны.</Alert>}
    {/* Wraps by the space it has: the preview never shrinks below 420 px;
        the results column moves under it before that. */}
    <Box sx={{ display: 'flex', flexWrap: 'wrap', alignItems: 'flex-start', gap: 2 }}>
      <Card component="aside" aria-label="Сохранённые профили" sx={{ flex: '1 1 220px', maxWidth: { xs: '100%', md: 260 }, minWidth: 0 }}><CardContent>
        <Stack spacing={2} sx={{ maxHeight: { xs: 280, lg: 'calc(100dvh - 180px)' }, overflowY: 'auto' }}>
          <Typography>Сохранённые профили</Typography>
          {profiles.isPending && <LinearProgress />}
          {profiles.error && <Alert severity="error">{(profiles.error as Error).message}</Alert>}
          {profiles.data?.profiles.length === 0 && <Typography color="text.secondary">Сохранённых профилей пока нет.</Typography>}
          {(profiles.data?.profiles ?? []).map((profile) => {
            const label = calibrationProfileLabel(profile)
            const rig = profile.name === RIG_CALIBRATION_PROFILE
            const grid = profile.result
            return <Box key={profile.name} sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
              <Box sx={{ flex: '1 1 220px', minWidth: 0, overflowWrap: 'anywhere' }}>
                <Typography>{label}</Typography>
                <Typography variant="caption" color="text.secondary">{grid
                  ? `${grid.wavelengths_nm.length} каналов · ${grid.wavelengths_nm[0].toFixed(1)}–${grid.wavelengths_nm.at(-1)!.toFixed(1)} нм`
                  : rig && profile.spectral
                    ? `${describeLaserCalibration(profile.spectral)} · ${profile.spectral.range_nm[0]}–${profile.spectral.range_nm[1]} нм = строки ${Math.round(profile.spectral.derived.rows_for_range[0])}–${Math.round(profile.spectral.derived.rows_for_range[1])}`
                    : 'Ручная спектральная область'}{rig || profile.builtin ? ' · нельзя удалить' : ''}</Typography>
              </Box>
              {!!profile.provenance?.measurements?.length && <Button disabled={busy || measurements.length > 0}
                onClick={() => restore.mutate(profile.name)} aria-label={`Восстановить измерения ${label}`}>Восстановить измерения</Button>}
              <Button disabled={busy} onClick={() => openManagement('profile', 'rename', profile.name, label)} aria-label={`Переименовать профиль ${label}`}>Переименовать</Button>
              <Button color="error" disabled={busy || rig || profile.builtin || !!camera?.recording_active} onClick={() => openManagement('profile', 'delete', profile.name, label)} aria-label={`Удалить профиль ${label}`}>Удалить</Button>
            </Box>
          })}
          {camera?.recording_active && <Typography variant="caption" color="text.secondary">Удаление профилей доступно после завершения записи и её обработки.</Typography>}
          {measurements.length > 0 && <Typography variant="caption" color="text.secondary">Чтобы восстановить другой набор, сначала удалите текущие измерения.</Typography>}
        </Stack>
      </CardContent></Card>
      <Card component="section" aria-label="Preview и область измерения" sx={{ flex: '999 1 420px', minWidth: 0 }}><CardContent><Stack spacing={1}>
        <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr 1fr', lg: 'minmax(0, 1fr) minmax(0, 1fr) auto' }, gap: 1 }}>
          {([['y_start', 'Y начало поиска'], ['y_end', 'Y конец поиска']] as const).map(([key, label]) =>
            <TextField key={key} label={label} type="number" value={searchRegion[key]} disabled={busy}
              onChange={(event) => setSearchRegion({ ...searchRegion, [key]: Number(event.target.value) })} />)}
          <Button variant="outlined" sx={{ gridColumn: { xs: '1 / -1', lg: 'auto' } }}
            aria-label={searchConfirmed ? 'Диапазон Y подтверждён' : 'Подтвердить диапазон Y'}
            disabled={busy || !searchValid || searchConfirmed} onClick={() => setSearchConfirmed(true)}>
            {searchConfirmed ? 'Y подтверждён' : 'Подтвердить Y'}
          </Button>
        </Box>
        {!searchValid && frame.height > 0 && <Alert severity="warning">Укажите от 17 строк до неполной высоты кадра. Конец диапазона не включается.</Alert>}
        {preview.error && <Alert severity="warning">{preview.error}</Alert>}
        <Box sx={{ position: 'relative', width: '100%', maxWidth: frame.width && frame.height ? `calc(clamp(260px, calc(100dvh - 420px), 560px) * ${frame.width / frame.height})` : undefined, alignSelf: 'center', minHeight: frame.width ? undefined : 200, bgcolor: '#000', borderRadius: 1, overflow: 'hidden', touchAction: 'none', cursor: busy ? 'wait' : searchConfirmed && searchValid ? 'crosshair' : 'default' }}
          onPointerDown={(event) => { if (!busy && frame.width && searchConfirmed && searchValid) { event.currentTarget.setPointerCapture(event.pointerId); pointerStart.current = coordinate(event) } }}
          onPointerMove={updateObjectRange} onPointerUp={(event) => { updateObjectRange(event); pointerStart.current = null }} onPointerCancel={() => { pointerStart.current = null }}>
          <img ref={preview.imgRef} alt="Preview для выделения объекта калибровки" onLoad={onFrame} draggable={false}
            style={{ width: '100%', display: camera?.connected && !preview.error ? 'block' : 'none' }} />
          {(!camera?.connected || preview.error) && (
            <Box sx={{ height: 200, display: 'grid', placeItems: 'center', color: 'grey.500', fontSize: 13, textAlign: 'center', px: 2 }}>
              {camera?.connected ? 'Нет кадра с камеры' : 'Камера не подключена: изображения нет'}
            </Box>
          )}
          {searchValid && <Box aria-label="Диапазон поиска по Y" sx={{ pointerEvents: 'none', position: 'absolute',
            left: 0, width: '100%', top: `${searchRegion.y_start / frame.height * 100}%`, height: `${(searchRegion.y_end - searchRegion.y_start) / frame.height * 100}%`,
            borderTop: '1px dashed #fbbf24', borderBottom: '1px dashed #fbbf24' }} />}
          {regionValid && searchValid && searchConfirmed && <Box aria-label="Выделенная полоса объекта по X" sx={{ pointerEvents: 'none', position: 'absolute',
            left: `${region.x_start / frame.width * 100}%`, top: `${searchRegion.y_start / frame.height * 100}%`,
            width: `${(region.x_end - region.x_start) / frame.width * 100}%`, height: `${(searchRegion.y_end - searchRegion.y_start) / frame.height * 100}%`,
            border: '2px solid #38bdf8', bgcolor: 'rgba(56,189,248,.12)' }} />}
        </Box>
        <Typography variant="caption" color="text.secondary">{!camera?.connected ? 'Подключите камеру, чтобы выделить и измерить объект.' : !frame.width ? 'Ожидание кадра камеры…' : searchConfirmed ? 'Выделите объект по X на изображении.' : 'Подтвердите диапазон Y, чтобы выделить и измерить объект.'}</Typography>
        {frame.width > 0 && !regionValid && <Alert severity="warning">Выделите ненулевую полосу по X внутри кадра.</Alert>}
        <Button variant="contained" disabled={busy || !searchConfirmed || !searchValid || !camera?.connected || camera.recording_active || camera.dark_current_active || !regionValid || !selected || !!preview.error || exposure !== exposurePreview || gain !== gainPreview}
          onClick={() => { setError(null); capture.mutate() }}>{capture.isPending ? 'Измеряем 8 кадров…' : 'Добавить измерение объекта'}</Button>
      </Stack></CardContent></Card>
      <Stack spacing={1.5} sx={{ minWidth: 0, flex: '1 1 440px', maxWidth: { xs: '100%', xl: 560 } }}>
        <Card component="section" aria-label="Эталон и камера"><CardContent sx={{ p: 1.5, '&:last-child': { pb: 1.5 } }}><Stack spacing={0.75}>
          <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
            <FormControl fullWidth sx={{ minWidth: 0 }}><InputLabel>Эталон</InputLabel>
              <Select value={selected ? objectId : ''} label="Эталон" disabled={busy || references.isPending || !references.data?.objects.length} onChange={(event) => setObjectId(event.target.value)}>
                {(references.data?.objects ?? []).map((item) => <MenuItem key={item.id} value={item.id}>{item.label}</MenuItem>)}
              </Select></FormControl>
            <Button variant="outlined" disabled={busy} onClick={() => referenceFileInput.current?.click()} sx={{ flexShrink: 0, whiteSpace: 'nowrap' }}>
              {importReferences.isPending ? 'Загружаем…' : 'Загрузить JSON'}
            </Button>
            <input ref={referenceFileInput} type="file" accept=".json,application/json" aria-label="Загрузить JSON эталонов" disabled={busy} style={{ display: 'none' }}
              onChange={(event) => {
                const file = event.currentTarget.files?.[0]
                event.currentTarget.value = ''
                if (file && !busy) importReferences.mutate(file)
              }} />
          </Stack>
          {importReferences.isPending && <LinearProgress aria-label="Загрузка эталонов" />}
          {importMessage && <Alert severity={importMessage.severity}>{importMessage.text}</Alert>}
          {references.data?.objects.length === 0 && <Alert severity="info">Эталонов пока нет. Загрузите JSON, чтобы добавить объект.</Alert>}
          {selected && <Box component="section" aria-label="Эталон и спектр">
          <Typography sx={{ mb: 1 }}>Эталон и спектр</Typography>
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'minmax(0, 1fr)', sm: 'minmax(0, 1fr) 180px' }, alignItems: 'center', gap: 1 }}>
          <SpectrumChart title={`Эталон: ${selected!.label}`} x={selected!.wavelengths_nm} series={[{ label: 'Эталон', values: selected!.intensity, color: 'primary.main' }]} showLegend={false} />
          <Box sx={{ display: 'flex', flexDirection: { xs: 'row', sm: 'column' }, flexWrap: 'wrap' }}>
            <Button disabled={busy} onClick={() => openManagement('reference', 'rename', selected.id, selected!.label)}>Переименовать эталон</Button>
            <Button color="error" disabled={busy} onClick={() => openManagement('reference', 'delete', selected.id, selected!.label)}>Удалить эталон</Button>
          </Box>
          </Box>
          </Box>}
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr 1fr', sm: '1fr 1fr 1.3fr' }, gap: 1 }}>
            <TextField label="Экспозиция, мкс" type="number" value={exposure} disabled={busy} onChange={(event) => setExposure(Number(event.target.value))} />
            <TextField label="Усиление, дБ" type="number" value={gain} disabled={busy} onChange={(event) => setGain(Number(event.target.value))} />
            <FormControl fullWidth sx={{ gridColumn: { xs: '1 / -1', sm: 'auto' } }}><InputLabel>Биннинг</InputLabel><Select value={binningId} label="Биннинг" disabled={busy || measurements.length > 0} onChange={(event) => setBinningId(event.target.value)}>
              {BINNING_OPTIONS.map((item) => <MenuItem key={item.id} value={item.id}>{item.label}</MenuItem>)}</Select></FormControl>
          </Box>
          <Accordion disableGutters><AccordionSummary expandIcon={<ExpandMoreIcon />}>Импорт калибровки</AccordionSummary><AccordionDetails><Stack spacing={2}>
            <Stack direction="column" spacing={2}>
              <FormControl sx={{ minWidth: 220 }}><InputLabel id="import-binning-label">Биннинг файла</InputLabel>
                <Select labelId="import-binning-label" value={importBinning} label="Биннинг файла" disabled={busy} onChange={(event) => setImportBinning(Number(event.target.value) as 1 | 2)}>
                  <MenuItem value={1}>1×1 (без биннинга)</MenuItem><MenuItem value={2}>2×2</MenuItem>
                </Select></FormControl>
              <Button variant="contained" disabled={busy} onClick={() => profileFileInput.current?.click()}>
                {importProfile.isPending ? 'Импортируем…' : 'Импортировать калибровку JSON'}
              </Button>
              <input ref={profileFileInput} type="file" accept=".json,application/json" aria-label="Файл готовой калибровки" hidden onChange={(event) => {
                const file = event.target.files?.[0]
                event.target.value = ''
                if (file && !busy) importProfile.mutate({ file, binning: importBinning })
              }} />
            </Stack>
            {importProfile.isPending && <LinearProgress aria-label="Импорт калибровки" />}
            {profileImportMessage && <Alert severity={profileImportMessage.severity}>{profileImportMessage.text}</Alert>}
          </Stack></AccordionDetails></Accordion>
        </Stack></CardContent></Card>
        <Card component="section" aria-label="Измерения и расчёт"><CardContent sx={{ p: 1.5, '&:last-child': { pb: 1.5 } }}><Stack spacing={1}>
          <Accordion disableGutters><AccordionSummary expandIcon={<ExpandMoreIcon />}>Измерения · {measurements.length}</AccordionSummary><AccordionDetails>
          {measurements.length === 0 ? <Typography color="text.secondary">Пока нет измерений. Добавьте первый объект; затем можно выбрать другой эталон и повторить.</Typography> : measurements.map((item) =>
            <Box key={item.measurement_id} sx={{ display: 'flex', alignItems: 'center', gap: 2, flexWrap: 'wrap' }}>
              <Box sx={{ flexGrow: 1 }}><Typography>{item.label} · {item.frame_count} кадров · {item.bit_depth} бит</Typography>
                <Typography variant="caption" color="text.secondary">X {item.region.x_start}–{item.region.x_end}, Y {item.region.y_start}–{item.region.y_end} · пересвет {(item.saturated_fraction * 100).toFixed(1)}%</Typography></Box>
              <Button color="inherit" disabled={busy} onClick={() => remove.mutate(item.measurement_id)} aria-label={`Удалить измерение ${item.label}`}>Удалить</Button>
            </Box>)}
          </AccordionDetails></Accordion>
          {staleReferences && <Alert severity="warning">Эталоны изменились. Удалите старые измерения и снимите объекты повторно.</Alert>}
          {staleSearch && <Alert severity="warning">Диапазон Y изменился. Удалите прежние измерения и повторите их в новом диапазоне.</Alert>}
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'minmax(0, 1fr)', sm: 'repeat(3, minmax(0, 1fr))' }, gap: 1 }}>
            <TextField label="Начало диапазона, нм" type="number" value={minimum} disabled={busy} onChange={(event) => setMinimum(Number(event.target.value))} />
            <TextField label="Конец диапазона, нм" type="number" value={maximum} disabled={busy} onChange={(event) => setMaximum(Number(event.target.value))} />
            <TextField label="Спектральных каналов" type="number" value={channels} disabled={busy} onChange={(event) => setChannels(Number(event.target.value))} />

          </Box>
          {!rangeValid && <Alert severity="warning">Начало должно быть меньше конца; число каналов — целое от 2 до 2048.</Alert>}
          <Button variant="contained" disabled={busy || !measurements.length || !rangeValid || !searchConfirmed || !searchValid || staleSearch || staleReferences} onClick={() => {
            setError(null); setResult(null); setSaved(null)
            solve.mutate({ signature, ids: measurements.map((item) => item.measurement_id), minimum, maximum, channels, direction, model, useDerivative, searchRegion, usePeaks })
          }}>{solve.isPending ? 'Подбираем область и сетку…' : 'Рассчитать калибровку'}</Button>
          {busy && <LinearProgress />}
        </Stack></CardContent></Card>
      </Stack>
    </Box>
    {result && <Accordion id="calibration-result" disableGutters><AccordionSummary expandIcon={<ExpandMoreIcon />}>Результат калибровки{result.warnings.length ? ' · есть предупреждения' : ''}</AccordionSummary><AccordionDetails><Stack spacing={2}>
      <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
        <Chip label={`Y ${result.roi_y_start}–${result.roi_y_end} (конец не включается)`} />
        <Chip label={`${result.wavelengths_nm.length} каналов`} />
        <Chip label={`Ошибка формы ${(result.normalized_rmse * 100).toFixed(1)}%`} />
        <Chip label={resultModel === 'nonlinear' ? 'Нелинейная модель' : 'Линейная модель'} />
      </Box>
      <Typography variant="body2">{result.use_derivative ? 'Подгонка сигнала и первой производной' : 'Подгонка сигнала'}</Typography>
      {result.use_peaks && <Typography variant="body2">Сопоставлено локальных максимумов: {result.matched_peak_count ?? 0}</Typography>}
      <Typography variant="body2">{calibrationDirectionCaption(result)}</Typography>
      {result.direction_source && <Typography variant="caption" color="text.secondary">{
        result.direction_source === 'diffraction_orders' ? 'Направление определено автоматически по геометрии дифракционных порядков.'
          : result.direction_source === 'manual' ? 'Направление задано вручную.' : 'Направление выбрано по сходству спектров.'
      }</Typography>}
      {result.direction_check && <Typography variant="caption" color="text.secondary">
        Нулевой порядок: Y{result.direction_check.zero_order_row.toFixed(1)}; выбранная линия: Y{result.direction_check.selected_line_row.toFixed(1)}; зеркальная линия: Y{result.direction_check.mirror_line_row.toFixed(1)}.
      </Typography>}
      <Typography variant="caption" color="text.secondary">{resultModel === 'nonlinear' ? 'Нелинейное' : 'Линейное'} соответствие длины волны строке; дробные строки интерполируются при сборке.</Typography>
      {result.warnings.map((warning, index) => <Alert key={index} severity="warning">{warning}</Alert>)}
      {result.object_fits.map((fit) => <Box key={fit.measurement_id}>
        <Typography variant="subtitle2">{measurements.find((item) => item.measurement_id === fit.measurement_id)?.label ?? fit.object_id} · корреляция {fit.correlation.toFixed(3)}</Typography>
        <SpectrumChart title={`Сравнение спектров ${fit.object_id}`} x={fit.wavelengths_nm} series={[
          { label: 'Эталон', values: fit.reference_normalized, color: 'primary.main' },
          { label: 'Камера, нормализовано', values: fit.measured_normalized, color: 'warning.main' },
        ]} />
      </Box>)}
      <Accordion disableGutters><AccordionSummary expandIcon={<ExpandMoreIcon />}>Диагностика подгонки</AccordionSummary>
        <AccordionDetails><Stack spacing={2}>
          <Typography variant="body2">Метод: {result.method}</Typography>
          <Typography variant="body2">Первая производная: {result.use_derivative ? 'включена' : 'выключена'}</Typography>
          {result.use_peaks && <>
            <Typography variant="body2">Вес максимумов: {result.peak_weight}; вес формы: 1; вес производной: {result.use_derivative ? '0.15' : '0'}.</Typography>
            {result.object_fits.map((fit) => <Box key={fit.measurement_id}>
              <Typography variant="subtitle2">{measurements.find((item) => item.measurement_id === fit.measurement_id)?.label ?? fit.object_id}</Typography>
              {fit.peak_matches?.map((peak, index) => <Typography key={index} variant="body2">
                {peak.wavelength_nm.toFixed(1)} нм: ожидается Y {peak.expected_row.toFixed(2)}; {peak.measured_row === null ? 'максимум не найден' : `найден Y ${peak.measured_row.toFixed(2)} · Δ ${peak.residual_rows!.toFixed(2)} строки`}
              </Typography>)}
            </Box>)}
          </>}
          {result.use_derivative && <>
            <Typography variant="body2">Ошибка производной (относительная): {result.derivative_rmse != null && Number.isFinite(result.derivative_rmse) ? result.derivative_rmse.toFixed(3) : '—'}</Typography>
            <Typography variant="caption" color="text.secondary">Производная нормализованного сигнала по длине волны, 1/нм, после мягкого сглаживания. Относительная ошибка безразмерная.</Typography>
            {result.object_fits.map((fit) => <Box key={fit.measurement_id}>
              <Typography variant="subtitle2">{measurements.find((item) => item.measurement_id === fit.measurement_id)?.label ?? fit.object_id} · ошибка производной {fit.derivative_rmse != null && Number.isFinite(fit.derivative_rmse) ? fit.derivative_rmse.toFixed(3) : '—'}</Typography>
              {fit.reference_derivative?.length === fit.wavelengths_nm.length && fit.measured_derivative?.length === fit.wavelengths_nm.length
                && <SpectrumChart title={`Первая производная ${fit.object_id}, 1/нм`} x={fit.wavelengths_nm} series={[
                  { label: 'Эталон, производная', values: fit.reference_derivative, color: 'primary.main' },
                  { label: 'Камера, производная', values: fit.measured_derivative, color: 'warning.main' },
                ]} />}
            </Box>)}
          </>}
        </Stack></AccordionDetails>
      </Accordion>
      <Accordion disableGutters><AccordionSummary expandIcon={<ExpandMoreIcon />}>Сетка длин волн и строк</AccordionSummary><AccordionDetails>
        <Typography variant="caption" component="p" sx={{ overflowWrap: 'anywhere' }}>Длины волн, нм: {result.wavelengths_nm.map((value) => value.toFixed(2)).join(', ')}</Typography>
        <Typography variant="caption" component="p" sx={{ overflowWrap: 'anywhere', mt: 1 }}>Строки Y: {result.spectral_sampling_rows.map((value) => value.toFixed(3)).join(', ')}</Typography>
      </AccordionDetails></Accordion>
      <TextField label="Название профиля" value={name} disabled={busy || !!saved} onChange={(event) => setName(event.target.value)} slotProps={{ htmlInput: { maxLength: 120 } }} />
      {saved ? <><Alert severity="success">Профиль «{name}» сохранён и доступен в съёмке и сборке.</Alert>
        <Box sx={{ display: 'flex', gap: 2, flexWrap: 'wrap' }}>
          <Button variant="contained" onClick={() => { setProfile(saved); navigate('/capture') }}>Использовать в съёмке</Button>
          <Button variant="outlined" onClick={() => { setProfile(saved); navigate('/build') }}>Использовать в сборке</Button>
        </Box></> : <Button variant="contained" disabled={busy || !name.trim()} onClick={() => save.mutate()}>{save.isPending ? 'Сохраняем…' : 'Сохранить калибровку'}</Button>}
    </Stack></AccordionDetails></Accordion>}
    <Dialog open={!!management} onClose={() => { if (!manage.isPending) setManagement(null) }} maxWidth="sm" fullWidth aria-labelledby="calibration-management-title">
      {management && <>
        <DialogTitle id="calibration-management-title">{management.action === 'rename' ? 'Переименовать' : 'Удалить'} {management.kind === 'profile' ? 'профиль' : 'эталон'}</DialogTitle>
        <DialogContent>
          {management.action === 'rename' ? <TextField autoFocus fullWidth margin="dense" label="Название" value={management.name} disabled={manage.isPending}
            onChange={(event) => setManagement({ ...management, name: event.target.value })}
            slotProps={{ htmlInput: { maxLength: management.kind === 'profile' ? 120 : 200 } }} />
            : <DialogContentText>Удалить «{management.label}»? {management.kind === 'reference'
              ? 'Измерения этого эталона будут исключены из текущего расчёта. Сохранённые калибровки сохранятся.'
              : 'Профиль перестанет быть доступен для новой съёмки и сборки. Записи с сохранённой сеткой и готовые кубы сохранятся.'}</DialogContentText>}
          {managementError && <Alert severity="error" sx={{ mt: 2 }}>{managementError}</Alert>}
          {management.kind === 'profile' && management.action === 'delete' && camera?.recording_active && <Alert severity="warning" sx={{ mt: 2 }}>Дождитесь завершения записи и её обработки.</Alert>}
          {manage.isPending && <LinearProgress sx={{ mt: 2 }} aria-label="Сохранение изменений" />}
        </DialogContent>
        <DialogActions>
          <Button autoFocus={management.action === 'delete'} disabled={manage.isPending} onClick={() => setManagement(null)}>Отмена</Button>
          <Button variant="contained" color={management.action === 'delete' ? 'error' : 'primary'} disabled={manage.isPending || (management.action === 'rename' && !management.name.trim()) || (management.kind === 'profile' && management.action === 'delete' && !!camera?.recording_active)}
            onClick={() => manage.mutate({ ...management })}>{manage.isPending ? 'Сохраняем…' : management.action === 'rename' ? 'Сохранить' : 'Удалить'}</Button>
        </DialogActions>
      </>}
    </Dialog>
  </Stack>
}
