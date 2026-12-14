import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Checkbox,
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
import { useMutation, useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api/client'
import { SpectralCalibrationCard } from '../components/SpectralCalibrationCard'
import type { BuildJobStatus } from '../types/api'

function optionalRow(value: string): number | null {
  if (value.trim() === '') return null
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

export function BuildPage() {
  const navigate = useNavigate()
  const [sourcePath, setSourcePath] = useState('')
  const [darkPath, setDarkPath] = useState('')
  // White reference: 'scene' = PTFE-only lines of the scan itself; a path = separate PTFE recording.
  const [white, setWhite] = useState<string>('scene')
  const [trimToMotion, setTrimToMotion] = useState(true)
  const [outputName, setOutputName] = useState('hsi_001')
  const [outputFormat, setOutputFormat] = useState<'tiff' | 'envi'>('tiff')
  const [profile, setProfile] = useState('default')
  // Empty = rows and wavelengths from the recording's metadata (spectral calibration).
  const [roiYStart, setRoiYStart] = useState('')
  const [roiYEnd, setRoiYEnd] = useState('')
  const [job, setJob] = useState<BuildJobStatus | null>(null)
  const [error, setError] = useState<string | null>(null)

  const { data: files } = useQuery({
    queryKey: ['recording-files'],
    queryFn: api.listRecordingFiles,
  })

  const { data: calibration } = useQuery({
    queryKey: ['calibration'],
    queryFn: api.getCalibration,
  })

  const { data: jobStatus } = useQuery({
    queryKey: ['build-job', job?.job_id],
    queryFn: () => api.getBuildStatus(job!.job_id),
    enabled: !!job && !['completed', 'failed'].includes(job.status),
    refetchInterval: 1000,
  })

  useEffect(() => {
    if (jobStatus) setJob(jobStatus)
  }, [jobStatus])

  useEffect(() => {
    const first = files?.files?.[0]
    if (first && !sourcePath) setSourcePath(first.path)
  }, [files, sourcePath])

  // Dark recordings from the Capture page are named dark_<exp>ms_<gain>dB_<binning>_<HHMM>.
  const [darkTouched, setDarkTouched] = useState(false)
  useEffect(() => {
    if (darkTouched || darkPath) return
    const darks = (files?.files ?? []).filter((f) => f.name.startsWith('dark_') && f.path !== sourcePath)
    if (darks.length) setDarkPath(darks[darks.length - 1].path)
  }, [files, darkPath, darkTouched, sourcePath])

  const startBuild = useMutation({
    mutationFn: () =>
      api.startBuild({
        source_path: sourcePath,
        calibration_profile: profile,
        output_name: outputName,
        output_format: outputFormat,
        dark_current_path: darkPath || null,
        white_from_scene: !!darkPath && white === 'scene',
        white_reference_path: darkPath && white !== 'scene' && white !== 'none' ? white : null,
        trim_to_motion: trimToMotion,
        roi_y_start: optionalRow(roiYStart),
        roi_y_end: optionalRow(roiYEnd),
      }),
    onSuccess: (data) => {
      setError(null)
      setJob({ job_id: data.job_id, status: data.status, progress: 0 })
    },
    onError: (err: Error) => setError(err.message),
  })

  const openResult = useMutation({
    mutationFn: () => api.getBuildResult(job!.job_id),
    onSuccess: (result) => navigate(`/viewer?hsi=${encodeURIComponent(result.hsi_id)}`),
    onError: (err: Error) => setError(err.message),
  })

  const running = job && ['queued', 'running'].includes(job.status)

  return (
    <Stack spacing={3}>
      <Typography variant="h5">Сборка HSI</Typography>
      {error && <Alert severity="error">{error}</Alert>}

      <Card>
        <CardContent>
          <Stack spacing={2}>
            <FormControl fullWidth>
              <InputLabel>Источник (запись)</InputLabel>
              <Select
                value={sourcePath}
                label="Источник (запись)"
                onChange={(e) => setSourcePath(e.target.value)}
              >
                {(files?.files ?? []).map((f) => (
                  <MenuItem key={f.path} value={f.path}>
                    {f.name}
                  </MenuItem>
                ))}
              </Select>
            </FormControl>

            <FormControl fullWidth>
              <InputLabel>Тёмный ток (необязательно)</InputLabel>
              <Select
                value={darkPath}
                label="Тёмный ток (необязательно)"
                onChange={(e) => {
                  setDarkTouched(true)
                  setDarkPath(e.target.value)
                }}
              >
                <MenuItem value="">
                  <em>Без вычитания</em>
                </MenuItem>
                {(files?.files ?? [])
                  .filter((f) => f.path !== sourcePath)
                  .map((f) => (
                    <MenuItem key={f.path} value={f.path}>
                      {f.name}
                    </MenuItem>
                  ))}
              </Select>
            </FormControl>

            <FormControl fullWidth disabled={!darkPath}>
              <InputLabel>Белый эталон (PTFE)</InputLabel>
              <Select value={white} label="Белый эталон (PTFE)" onChange={(e) => setWhite(e.target.value)}>
                <MenuItem value="scene">PTFE в этой записи (строки без объектов)</MenuItem>
                <MenuItem value="none">
                  <em>Без белого эталона (сырые отсчёты)</em>
                </MenuItem>
                {(files?.files ?? [])
                  .filter((f) => f.path !== sourcePath && f.path !== darkPath)
                  .map((f) => (
                    <MenuItem key={f.path} value={f.path}>
                      {f.name}
                    </MenuItem>
                  ))}
              </Select>
            </FormControl>
            <Typography variant="caption" color="text.secondary">
              {!darkPath
                ? 'Коэффициент отражения считается при заданном тёмном токе (запись с крышкой на объективе при тех же экспозиции, усилении и ROI).'
                : white === 'none'
                  ? 'Куб = отсчёты минус тёмный ток.'
                  : 'Куб = коэффициент отражения × 10000 (uint16): (сигнал − рассеянный свет − тёмный) / ((PTFE − тёмный) × карта освещённости) × 0.99. Для «PTFE в этой записи» нужны полоса чистого PTFE по всей ширине линии в начале или конце прохода и полоса PTFE вдоль всего прохода рядом с объектами (по ней строится карта освещённости).'}
            </Typography>

            <FormControlLabel
              control={<Checkbox checked={trimToMotion} onChange={(e) => setTrimToMotion(e.target.checked)} />}
              label="Только строки движения (без pre/post-roll)"
            />

            <FormControl fullWidth>
              <InputLabel>Калибровка</InputLabel>
              <Select value={profile} label="Калибровка" onChange={(e) => setProfile(e.target.value)}>
                {(calibration?.profiles ?? [{ name: 'default' }]).map((p) => (
                  <MenuItem key={p.name} value={p.name}>
                    {p.name}
                  </MenuItem>
                ))}
              </Select>
            </FormControl>

            <Typography variant="subtitle2">ROI по высоте кадра (Y, постобработка)</Typography>
            <Box sx={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 1 }}>
              <TextField
                label="Y начало"
                type="number"
                placeholder="авто"
                value={roiYStart}
                onChange={(e) => setRoiYStart(e.target.value)}
              />
              <TextField
                label="Y конец"
                type="number"
                placeholder="авто"
                value={roiYEnd}
                onChange={(e) => setRoiYEnd(e.target.value)}
              />
            </Box>
            <Typography variant="caption" color="text.secondary">
              {optionalRow(roiYStart) == null && optionalRow(roiYEnd) == null
                ? 'Пусто = строки 400–1000 нм и длины волн из метаданных записи (спектральная калибровка)'
                : `Каналов: ${Math.max(0, (optionalRow(roiYEnd) ?? 0) - (optionalRow(roiYStart) ?? 0))}; длины волн пересчитываются по калибровке записи`}
            </Typography>

            <TextField
              label="Имя результата"
              value={outputName}
              onChange={(e) => setOutputName(e.target.value)}
            />

            <FormControl fullWidth>
              <InputLabel>Формат куба</InputLabel>
              <Select
                value={outputFormat}
                label="Формат куба"
                onChange={(e) => setOutputFormat(e.target.value as 'tiff' | 'envi')}
              >
                <MenuItem value="tiff">TIFF (.tiff)</MenuItem>
                <MenuItem value="envi">ENVI (.dat + .hdr)</MenuItem>
              </Select>
            </FormControl>

            <Button
              variant="contained"
              onClick={() => startBuild.mutate()}
              disabled={!sourcePath || !!running || startBuild.isPending}
            >
              Build
            </Button>
          </Stack>
        </CardContent>
      </Card>

      <SpectralCalibrationCard profile={profile} recordings={files?.files ?? []} />

      {job && (
        <Card>
          <CardContent>
            <Typography variant="subtitle1" gutterBottom>
              Задача {job.job_id} — {job.status}
            </Typography>
            <LinearProgress
              variant="determinate"
              value={Math.round(job.progress * 100)}
              sx={{ mb: 1 }}
            />
            <Typography color="text.secondary">
              {Math.round(job.progress * 100)}% {job.stage ? `— ${job.stage}` : ''}{' '}
              {job.message ?? ''}
            </Typography>
            {job.error && <Alert severity="error" sx={{ mt: 2 }}>{job.error}</Alert>}
            {job.status === 'completed' && (
              <Button sx={{ mt: 2 }} variant="outlined" onClick={() => openResult.mutate()}>
                Открыть в просмотре
              </Button>
            )}
          </CardContent>
        </Card>
      )}
    </Stack>
  )
}
