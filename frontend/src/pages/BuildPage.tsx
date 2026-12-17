import {
  Alert,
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
  Typography,
} from '@mui/material'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { Link as RouterLink, useNavigate } from 'react-router-dom'
import { calibrationDirectionCaption, useCalibrationProfile } from '../hooks/useCalibrationProfile'
import { useSpectralRows } from '../hooks/useSpectralRows'
import { useSessionState } from '../hooks/useSessionState'
import { api } from '../api/client'
import { SpectralCalibrationCard } from '../components/SpectralCalibrationCard'
import { StageCalibrationCard } from '../components/StageCalibrationCard'
import type { BuildJobStatus } from '../types/api'
import { MANUAL_ROWS_LABEL, RIG_CALIBRATION_PROFILE, rigLaserCalibration } from '../constants/calibration'

export function BuildPage() {
  const navigate = useNavigate()
  const [sourcePath, setSourcePath] = useSessionState('build', 'sourcePath', '')
  const [darkPath, setDarkPath] = useSessionState('build', 'darkPath', '')
  const [darkMode, setDarkMode] = useSessionState<'none' | 'profile' | 'file'>('build', 'darkMode', 'none')
  const [darkProfileId, setDarkProfileId] = useSessionState('build', 'darkProfileId', '')
  const [outputFormat, setOutputFormat] = useSessionState<'tiff' | 'envi'>('build', 'outputFormat', 'tiff')
  const { profile: storedProfile, setProfile } = useCalibrationProfile('recorded')
  const profile = storedProfile === 'auto' ? 'recorded' : storedProfile
  const { rows: manualRows, valid: spectralRowsValid } = useSpectralRows()
  const [job, setJob] = useSessionState<BuildJobStatus | null>('build', 'job', null)
  // White reference: 'scene' = PTFE-only lines of the scan itself, 'none' = raw counts,
  // a path = separate PTFE recording. Reflectance needs a dark level (profile or file).
  const [white, setWhite] = useSessionState<string>('build', 'white', 'scene')
  const [trimToMotion, setTrimToMotion] = useSessionState('build', 'trimToMotion', true)
  const [error, setError] = useState<string | null>(null)

  const { data: files } = useQuery({
    queryKey: ['recording-files'],
    queryFn: api.listRecordingFiles,
  })

  const { data: calibration, error: calibrationError } = useQuery({
    queryKey: ['calibration'],
    queryFn: api.getCalibration,
  })

  const darkProfiles = useQuery({ queryKey: ['dark-current-profiles'], queryFn: api.listDarkCurrentProfiles })
  const selectedDarkProfile = darkProfiles.data?.profiles.find((item) => item.id === darkProfileId)
  const darkUnavailable = darkMode === 'profile' && (!selectedDarkProfile || !!darkProfiles.error)

  useEffect(() => {
    if (darkProfiles.isSuccess && darkProfileId && !darkProfiles.data.profiles.some((item) => item.id === darkProfileId)) {
      setDarkProfileId(''); setDarkMode('none')
      setError('Выбранный профиль тёмного тока удалён. Коррекция отключена; при необходимости выберите другой профиль.')
    }
  }, [darkProfiles.isSuccess, darkProfiles.data, darkProfileId, setDarkProfileId, setDarkMode])

  const selectedProfile = calibration?.profiles.find((item) => item.name === profile)
  const selected = selectedProfile?.result
  // RIG_CALIBRATION_PROFILE here means «из записи, строки Y вручную» (constants/calibration.ts).
  const manualRowsMode = profile === RIG_CALIBRATION_PROFILE
  const profileUnavailable = profile !== 'recorded' && !manualRowsMode && !selectedProfile
  const laser = rigLaserCalibration(calibration?.profiles)
  const spectralRows = selected ? { start: selected.roi_y_start, end: selected.roi_y_end } : manualRows

  const { data: jobStatus } = useQuery({
    queryKey: ['build-job', job?.job_id],
    queryFn: () => api.getBuildStatus(job!.job_id),
    enabled: !!job && !['completed', 'failed'].includes(job.status),
    refetchInterval: 1000,
  })

  useEffect(() => {
    if (calibration && profileUnavailable) {
      setProfile('recorded')
      setError('Выбранный профиль недоступен. Выбрана сетка из записи.')
    }
  }, [calibration, profileUnavailable, setProfile])

  useEffect(() => {
    if (jobStatus) setJob(jobStatus)
  }, [jobStatus, setJob])

  useEffect(() => {
    const first = files?.files?.[0]
    if (first && !sourcePath) setSourcePath(first.path)
  }, [files, sourcePath, setSourcePath])

  // Dark recordings from the Capture page are named dark_<exp>ms_<gain>dB_<binning>_<HHMM>:
  // until the user picks a dark mode, preselect the latest one as a file.
  const [darkTouched, setDarkTouched] = useState(false)
  useEffect(() => {
    if (darkTouched || darkMode !== 'none' || darkPath) return
    const darks = (files?.files ?? []).filter((f) => f.name.startsWith('dark_') && f.path !== sourcePath)
    if (darks.length) {
      setDarkPath(darks[darks.length - 1].path)
      setDarkMode('file')
    }
  }, [files, darkPath, darkMode, darkTouched, sourcePath, setDarkPath, setDarkMode])
  const hasDark = darkMode === 'profile' ? !!selectedDarkProfile : darkMode === 'file' ? !!darkPath && darkPath !== sourcePath : false

  const startBuild = useMutation({
    mutationFn: () =>
      api.startBuild({
        source_path: sourcePath,
        calibration_profile: profile,
        output_format: outputFormat,
        dark_current_path: darkMode === 'file' ? darkPath || null : null,
        dark_current_profile: darkMode === 'profile' ? darkProfileId || null : null,
        ...(manualRowsMode ? { roi_y_start: spectralRows.start, roi_y_end: spectralRows.end } : {}),
        white_from_scene: hasDark && white === 'scene',
        white_reference_path: hasDark && white !== 'scene' && white !== 'none' ? white : null,
        trim_to_motion: trimToMotion,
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
      {calibrationError && <Alert severity="error">{(calibrationError as Error).message}</Alert>}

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
              <InputLabel id="dark-correction-label">Коррекция тёмного тока</InputLabel>
              <Select labelId="dark-correction-label" value={darkMode} label="Коррекция тёмного тока" disabled={!!running || startBuild.isPending}
                onChange={(event) => { setDarkTouched(true); setDarkMode(event.target.value as 'none' | 'profile' | 'file') }}>
                <MenuItem value="none">Без коррекции</MenuItem>
                <MenuItem value="profile">Сохранённый профиль</MenuItem>
                <MenuItem value="file">Отдельный файл</MenuItem>
              </Select>
            </FormControl>
            {darkMode === 'profile' && <>
              <FormControl fullWidth><InputLabel id="dark-profile-label">Профиль тёмного тока</InputLabel>
                <Select labelId="dark-profile-label" value={selectedDarkProfile ? darkProfileId : ''} label="Профиль тёмного тока" disabled={!!running || startBuild.isPending || darkProfiles.isPending}
                  onChange={(event) => setDarkProfileId(event.target.value)}>
                  {(darkProfiles.data?.profiles ?? []).map((item) => <MenuItem key={item.id} value={item.id}>{item.name}{item.mode ? ` · ${item.mode.replace('x', '×').replace('@', ' · ')} кадров/с` : ''}</MenuItem>)}
                </Select></FormControl>
              {darkProfiles.error && <Alert severity="error">{(darkProfiles.error as Error).message}</Alert>}
              {darkProfiles.data?.profiles.length === 0 && <Alert severity="info">Пока нет профилей. Снимите первый на вкладке «Темновые токи».</Alert>}
              {selectedDarkProfile && <Typography variant="caption" color="text.secondary">Режим: {selectedDarkProfile.mode ? `${selectedDarkProfile.mode.replace('x', '×').replace('@', ' · ')} кадров/с · ` : 'не указан · '}{selectedDarkProfile.ranges.exposure_us[0]}–{selectedDarkProfile.ranges.exposure_us[1]} мкс · {selectedDarkProfile.ranges.gain_db[0]}–{selectedDarkProfile.ranges.gain_db[1]} дБ · {selectedDarkProfile.configuration_count} конфигураций.</Typography>}
              {selectedDarkProfile?.warnings.map((warning) => <Alert key={warning} severity="warning">{warning}</Alert>)}
              <Typography variant="caption" color="text.secondary">Программа подбирает темновой сигнал по экспозиции и усилению записи. Камера, режим, глубина, биннинг и ROI должны совпадать; параметры — входить в диапазон профиля.</Typography>
              <Button component={RouterLink} to="/dark-current" size="small">Управление профилями тёмного тока</Button>
            </>}
            {darkMode === 'file' && <FormControl fullWidth>
              <InputLabel id="dark-file-label">Файл тёмного тока</InputLabel>
              <Select labelId="dark-file-label" value={darkPath} label="Файл тёмного тока" disabled={!!running || startBuild.isPending}
                onChange={(event) => { setDarkTouched(true); setDarkPath(event.target.value) }}>
                {(files?.files ?? []).filter((file) => file.path !== sourcePath).map((file) => <MenuItem key={file.path} value={file.path}>{file.name}</MenuItem>)}
              </Select>
            </FormControl>}
            {darkMode === 'file' && (!darkPath || darkPath === sourcePath) && <Typography variant="caption" color="text.secondary">Выберите отдельную запись с закрытым объективом.</Typography>}

            <FormControl fullWidth disabled={!hasDark}>
              <InputLabel>Белый эталон</InputLabel>
              <Select value={white} label="Белый эталон" onChange={(e) => setWhite(e.target.value)}>
                <MenuItem value="scene">Найти полосу эталона в записи</MenuItem>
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
              {!hasDark
                ? 'Для оценки коэффициента спектральной яркости (КСЯ) нужен тёмный кадр с теми же экспозицией, усилением и областью сенсора.'
                : white === 'none'
                  ? 'Куб = отсчёты минус тёмный ток.'
                  : white === 'scene'
                    ? 'Автопоиск предполагает белую полосу на всю ширину щели и белый фон вдоль прохода для карты освещения. Яркие объекты могут исказить результат. Выбрать область вручную можно на шаге «Сборка и КСЯ».'
                    : 'Для оценки КСЯ нужна запись белого эталона при тех же условиях. Принятый КСЯ эталона равен 0,99 во всех каналах.'}
            </Typography>

            <FormControlLabel
              control={<Checkbox checked={trimToMotion} onChange={(e) => setTrimToMotion(e.target.checked)} />}
              label="Только строки движения (без pre/post-roll)"
            />

            <FormControl fullWidth>
              <InputLabel>Калибровка</InputLabel>
              <Select value={profile === 'recorded' || manualRowsMode || selectedProfile ? profile : ''} label="Калибровка" onChange={(e) => setProfile(e.target.value)}>
                <MenuItem value="recorded">Из записи{laser ? ' (лазерная калибровка установки)' : ' (сохранённая при съёмке сетка)'}</MenuItem>
                <MenuItem value={RIG_CALIBRATION_PROFILE}>{MANUAL_ROWS_LABEL}</MenuItem>
                {(calibration?.profiles ?? []).filter((p) => p.name !== RIG_CALIBRATION_PROFILE).map((p) => (
                  <MenuItem key={p.name} value={p.name}>{p.display_name ?? p.name}</MenuItem>
                ))}
              </Select>
            </FormControl>

            {profile === 'recorded' ? <Typography variant="body2" color="text.secondary">Сборка использует область Y и сетку длин волн из метаданных выбранной записи.</Typography> : <>
              <Typography variant="subtitle2">Спектральная область Y: {spectralRows.start}–{spectralRows.end}</Typography>
              <Typography variant="caption" color="text.secondary">Каналов: {selected?.wavelengths_nm.length ?? Math.max(0, spectralRows.end - spectralRows.start)}.
                {selected ? ` Диапазон ${selected.wavelengths_nm[0].toFixed(1)}–${selected.wavelengths_nm.at(-1)!.toFixed(1)} нм. Геометрия записи должна совпадать с профилем.` : ' Настраивается под Preview на вкладке «Съёмка».'}
              </Typography>
              {calibrationDirectionCaption(selected) && <Typography variant="caption" color="text.secondary">{calibrationDirectionCaption(selected)}</Typography>}
              {selectedProfile?.builtin && laser && (
                <Alert severity="warning">
                  Профиль из поставки описывает строки сенсора другой установки. Для этой установки есть лазерная
                  калибровка: выберите «Из записи».
                </Alert>
              )}</>}

            <Typography variant="caption" color="text.secondary">
              Имя итогового файла совпадает с именем источника.
            </Typography>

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
              disabled={!sourcePath || darkUnavailable || (darkMode === 'file' && (!darkPath || darkPath === sourcePath)) || profileUnavailable || (manualRowsMode && !spectralRowsValid) || !!running || startBuild.isPending}
            >
              Build
            </Button>
          </Stack>
        </CardContent>
      </Card>

      {/* The laser calibration is one per rig and always lives in
          RIG_CALIBRATION_PROFILE (constants/calibration.ts), whatever
          calibration the build above uses. */}
      <SpectralCalibrationCard profile={RIG_CALIBRATION_PROFILE} recordings={files?.files ?? []} />
      <StageCalibrationCard recordings={files?.files ?? []} />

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
                Открыть в архиве съёмок
              </Button>
            )}
          </CardContent>
        </Card>
      )}
    </Stack>
  )
}
