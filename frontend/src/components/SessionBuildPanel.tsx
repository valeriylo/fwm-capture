import { Alert, Box, Button, Card, CardContent, Chip, LinearProgress, Slider, Stack, Typography } from '@mui/material'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { Link as RouterLink } from 'react-router-dom'
import { api } from '../api/client'
import type { AcquisitionSession, BuildJobStatus, QuicklookInfo, SessionScan } from '../types/api'

const DONE = new Set(['completed', 'failed'])
const IMAGE_HEIGHT = 480

function useBuildJob(jobId: string | null | undefined, live: boolean) {
  // Events keep ['build-job', id] fresh; polling is the fallback without them.
  return useQuery({
    queryKey: ['build-job', jobId],
    queryFn: () => api.getBuildStatus(jobId!),
    enabled: !!jobId,
    refetchInterval: (query) =>
      DONE.has((query.state.data as BuildJobStatus | undefined)?.status ?? '') ? false : live ? 3000 : 700,
  })
}

function JobProgress({ job }: { job: BuildJobStatus | undefined }) {
  if (!job) return null
  if (job.status === 'failed') return <Alert severity="error">{job.error ?? 'Сборка не удалась'}</Alert>
  if (job.status === 'completed') return null
  return (
    <Stack spacing={0.5}>
      <LinearProgress variant="determinate" value={Math.round(job.progress * 100)} />
      <Typography variant="caption" color="text.secondary">{job.message ?? job.status}</Typography>
    </Stack>
  )
}

/** Per-line PTFE share beside the image: green where the line counts as PTFE. */
function WhiteFractionStrip({ quicklook, height }: { quicklook: QuicklookInfo; height: number }) {
  const points = quicklook.white_fraction.map((value, line) => `${value},${line + 0.5}`).join(' ')
  const threshold = quicklook.white_fraction_threshold
  return (
    <svg width={48} height={height} viewBox={`0 0 1 ${quicklook.lines}`} preserveAspectRatio="none" aria-label="Доля PTFE по строкам">
      {quicklook.white_fraction.map((value, line) =>
        value >= threshold ? <rect key={line} x={0} y={line} width={1} height={1} fill="rgba(46,160,67,0.25)" /> : null,
      )}
      <line x1={threshold} x2={threshold} y1={0} y2={quicklook.lines} stroke="currentColor" strokeOpacity={0.4} strokeWidth={0.02} />
      <polyline points={points} fill="none" stroke="currentColor" strokeWidth={0.03} vectorEffect="non-scaling-stroke" />
    </svg>
  )
}

/**
 * Two-stage build of a session scan (milestone 2, minimal UI).
 *
 * 1. Quicklook: raw minus the session dark, in a few seconds, with the
 *    automatic PTFE range pre-selected.
 * 2. The user checks or moves the PTFE range, then builds the reflectance
 *    cube (or a raw − dark cube). The session dark is applied by the backend.
 */
export function SessionBuildPanel({ session, scan, live }: { session: AcquisitionSession; scan: SessionScan; live: boolean }) {
  const queryClient = useQueryClient()
  const [range, setRange] = useState<[number, number] | null>(null)
  const [error, setError] = useState<string | null>(null)

  const quicklookJob = useBuildJob(scan.quicklook_job_id, live)
  const { data: quicklook } = useQuery({
    queryKey: ['quicklook', scan.quicklook_job_id],
    queryFn: () => api.getQuicklook(scan.quicklook_job_id!),
    enabled: quicklookJob.data?.status === 'completed',
    staleTime: Number.POSITIVE_INFINITY,
  })
  const buildJob = useBuildJob(scan.build_job_id, live)
  const { data: result } = useQuery({
    queryKey: ['build-result', scan.build_job_id],
    queryFn: () => api.getBuildResult(scan.build_job_id!),
    enabled: buildJob.data?.status === 'completed',
    staleTime: Number.POSITIVE_INFINITY,
  })

  useEffect(() => {
    if (quicklook) setRange((quicklook.suggested_white_lines as [number, number] | null | undefined) ?? null)
  }, [quicklook])

  const storeSession = (updated: AcquisitionSession) => {
    setError(null)
    queryClient.setQueryData(['acquisition-session-record', updated.session_id], updated)
  }
  const startQuicklook = useMutation({
    mutationFn: () => api.startQuicklook(session.session_id, scan.scan_id),
    onSuccess: storeSession,
    onError: (err: Error) => setError(err.message),
  })
  const startBuild = useMutation({
    mutationFn: (reflectance: boolean) =>
      api.startSessionBuild(session.session_id, scan.scan_id, {
        reflectance,
        white_lines: reflectance ? range : null,
      }),
    onSuccess: storeSession,
    onError: (err: Error) => setError(err.message),
  })

  const name = scan.file_path?.split(/[\\/]/).pop() ?? scan.scan_id
  const quicklookRunning = !!quicklookJob.data && !DONE.has(quicklookJob.data.status)
  const buildRunning = !!buildJob.data && !DONE.has(buildJob.data.status)
  const ptfeLines = range ? range[1] - range[0] : 0
  const enoughPtfe = !!quicklook && ptfeLines >= quicklook.min_white_lines
  const imageWidth = quicklook ? Math.round((IMAGE_HEIGHT * quicklook.samples) / quicklook.lines) : 0

  return (
    <Card>
      <CardContent>
        <Stack spacing={2}>
          <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap' }}>
            <Typography variant="subtitle1" sx={{ flexGrow: 1 }}>Сборка: {name}</Typography>
            <Chip
              size="small"
              color={scan.dark_matches ? 'success' : 'warning'}
              label={scan.dark_matches ? 'Тёмный кадр сессии вычитается' : 'Нет тёмного кадра с этими настройками'}
            />
          </Stack>
          {error && <Alert severity="error">{error}</Alert>}

          <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
            <Button variant={quicklook ? 'outlined' : 'contained'} onClick={() => startQuicklook.mutate()} disabled={startQuicklook.isPending || quicklookRunning}>
              1. Быстрый просмотр
            </Button>
            <Typography variant="caption" color="text.secondary">
              Сырые данные − тёмный кадр, несколько секунд. Проверьте скан и отметьте строки PTFE.
            </Typography>
          </Stack>
          <JobProgress job={quicklookJob.data} />

          {quicklook && scan.quicklook_job_id && (
            <Stack spacing={1}>
              <Stack direction="row" spacing={1} sx={{ alignItems: 'stretch' }}>
                <Box sx={{ position: 'relative', height: IMAGE_HEIGHT, width: imageWidth, flexShrink: 0, bgcolor: 'black' }}>
                  <img
                    src={api.quicklookImageUrl(scan.quicklook_job_id)}
                    alt={`Быстрый просмотр ${name}`}
                    style={{ display: 'block', height: IMAGE_HEIGHT, width: imageWidth }}
                  />
                  {range && (
                    <Box
                      sx={{
                        position: 'absolute',
                        left: 0,
                        right: 0,
                        top: `${(range[0] / quicklook.lines) * 100}%`,
                        height: `${(ptfeLines / quicklook.lines) * 100}%`,
                        border: '2px solid',
                        borderColor: enoughPtfe ? 'success.main' : 'warning.main',
                        bgcolor: 'rgba(46,160,67,0.12)',
                        pointerEvents: 'none',
                      }}
                    />
                  )}
                </Box>
                <WhiteFractionStrip quicklook={quicklook} height={IMAGE_HEIGHT} />
                {/* Vertical slider: value grows upwards, cube lines grow downwards. */}
                <Slider
                  orientation="vertical"
                  sx={{ height: IMAGE_HEIGHT }}
                  min={0}
                  max={quicklook.lines}
                  value={range ? [quicklook.lines - range[1], quicklook.lines - range[0]] : [0, 0]}
                  onChange={(_event, value) => {
                    const [low, high] = value as number[]
                    setRange([quicklook.lines - high, quicklook.lines - low])
                  }}
                  valueLabelDisplay="auto"
                  valueLabelFormat={(value) => `строка ${quicklook.lines - value}`}
                  aria-label="Строки PTFE"
                />
              </Stack>
              <Typography variant="body2">
                {range
                  ? `PTFE: строки ${range[0]}–${range[1]} (${ptfeLines} строк)`
                  : 'Чистая полоса PTFE не найдена автоматически — отметьте строки ползунком.'}
                {quicklook.suggested_white_lines && (
                  <Button size="small" sx={{ ml: 1 }} onClick={() => setRange(quicklook.suggested_white_lines as [number, number])}>
                    Авто: {quicklook.suggested_white_lines[0]}–{quicklook.suggested_white_lines[1]}
                  </Button>
                )}
              </Typography>
              <Typography variant="caption" color="text.secondary">
                {quicklook.lines} строк × {quicklook.samples} точек × {quicklook.bands} каналов
                {quicklook.wavelength_range_nm ? `, ${quicklook.wavelength_range_nm[0].toFixed(0)}–${quicklook.wavelength_range_nm[1].toFixed(0)} нм` : ''}.
                Полоса справа — доля точек строки на уровне PTFE; строка годится от {Math.round(quicklook.white_fraction_threshold * 100)} %.
                Нужно не меньше {quicklook.min_white_lines} строк только с PTFE по всей ширине.
              </Typography>
              {range && !enoughPtfe && (
                <Alert severity="warning">Мало строк PTFE: нужно не меньше {quicklook.min_white_lines}.</Alert>
              )}
            </Stack>
          )}

          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
            <Button
              variant="contained"
              onClick={() => startBuild.mutate(true)}
              disabled={!scan.dark_matches || !enoughPtfe || startBuild.isPending || buildRunning}
            >
              2. Собрать отражение
            </Button>
            <Button variant="outlined" onClick={() => startBuild.mutate(false)} disabled={startBuild.isPending || buildRunning}>
              Без отражения (сырые − тёмный)
            </Button>
          </Stack>
          <JobProgress job={buildJob.data} />
          {result && (
            <Alert
              severity="success"
              action={
                <Button component={RouterLink} to={`/viewer?hsi=${encodeURIComponent(result.hsi_id)}`} size="small">
                  Открыть
                </Button>
              }
            >
              Куб {result.hsi_id}: {result.height}×{result.width}×{result.bands}
              {result.reflectance_scale_factor ? `, отражение ×${result.reflectance_scale_factor}` : ''}
              {result.white_reference_lines ? `, PTFE ${result.white_reference_lines} строк` : ''}.
            </Alert>
          )}
        </Stack>
      </CardContent>
    </Card>
  )
}
