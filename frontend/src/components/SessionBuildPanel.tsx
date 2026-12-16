import { Alert, Box, Button, LinearProgress, Slider, Stack, Typography } from '@mui/material'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { useElementSize } from '../hooks/useElementSize'
import { countOf } from '../utils/format'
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
 * Two-stage build of a session scan (milestone 2).
 *
 * 1. Quicklook: raw minus the session dark, in a few seconds, with the
 *    automatic PTFE range pre-selected.
 * 2. The user checks or moves the PTFE range, then builds the reflectance
 *    cube (or a raw − dark cube). The session dark is applied by the backend.
 *
 * The image is fitted to the window and the range and build buttons sit
 * beside it when there is room, so the action is in view without scrolling.
 * Ranges are half-open [start, end) in the API and shown inclusive.
 */
export function SessionBuildPanel({ session, scan, live }: { session: AcquisitionSession; scan: SessionScan; live: boolean }) {
  const queryClient = useQueryClient()
  const [range, setRange] = useState<[number, number] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [boxRef, box] = useElementSize<HTMLDivElement>()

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
  // Fitted to the window so the build buttons beside it stay in view.
  const imageHeight = Math.max(300, Math.min(IMAGE_HEIGHT, (typeof window !== 'undefined' ? window.innerHeight : 900) - 330))
  const imageWidth = quicklook ? Math.round((imageHeight * quicklook.samples) / quicklook.lines) : 0
  const sideBySide = box.width >= imageWidth + 120 + 300
  const canReflect = scan.dark_matches && enoughPtfe
  const suggested = quicklook?.suggested_white_lines as [number, number] | null | undefined
  const atSuggested = !!suggested && !!range && suggested[0] === range[0] && suggested[1] === range[1]

  const controls = quicklook && (
    <Stack spacing={2} sx={{ flex: '1 1 300px', minWidth: 0, maxWidth: 480 }}>
      <Box>
        <Typography variant="overline" color="text.secondary" sx={{ lineHeight: 1.5 }}>Строки PTFE</Typography>
        <Typography sx={{ fontSize: 18, fontVariantNumeric: 'tabular-nums' }}>
          {range ? <>{formatSpan(range)} <Box component="span" sx={{ color: 'text.secondary', fontSize: 14 }}>· {countOf(ptfeLines, 'строка', 'строки', 'строк')}</Box></> : '—'}
        </Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
          {range
            ? atSuggested ? 'Найдены автоматически. Проверьте на изображении и поправьте ползунком.' : 'Отмечены вручную.'
            : 'Чистая полоса PTFE не найдена — отметьте строки ползунком справа от изображения.'}
          {suggested && !atSuggested && (
            <Button size="small" sx={{ ml: 0.5, verticalAlign: 'baseline', py: 0 }} onClick={() => setRange(suggested)}>
              Вернуть {formatSpan(suggested)}
            </Button>
          )}
        </Typography>
      </Box>
      {range && !enoughPtfe && (
        <Alert severity="warning">Мало строк PTFE: нужно не меньше {quicklook.min_white_lines}.</Alert>
      )}
      {!scan.dark_matches && (
        <Alert severity="warning">Нет тёмного кадра с настройками этого скана: отражение не собрать, только сырые данные.</Alert>
      )}
      <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap', alignItems: 'center' }}>
        <Button variant={result ? 'outlined' : 'contained'} onClick={() => startBuild.mutate(true)}
          disabled={!canReflect || startBuild.isPending || buildRunning}>
          {result?.reflectance_scale_factor ? 'Собрать отражение заново' : 'Собрать отражение'}
        </Button>
        <Button color="inherit" onClick={() => startBuild.mutate(false)} disabled={startBuild.isPending || buildRunning}
          sx={{ color: 'text.secondary' }}>
          Без отражения
        </Button>
      </Stack>
      <JobProgress job={buildJob.data} />
      {result && !buildRunning && (
        <Alert severity="success">
          Собран {result.hsi_id}: {result.height} × {result.width} × {result.bands}
          {result.reflectance_scale_factor ? ', отражение' : ', без отражения'}
          {result.white_reference_lines ? `, PTFE ${countOf(result.white_reference_lines, 'строка', 'строки', 'строк')}` : ''}.
        </Alert>
      )}
      <Typography variant="caption" color="text.secondary">
        {countOf(quicklook.lines, 'строка', 'строки', 'строк')} × {quicklook.samples} точек × {quicklook.bands} каналов
        {quicklook.wavelength_range_nm ? `, ${quicklook.wavelength_range_nm[0].toFixed(0)}–${quicklook.wavelength_range_nm[1].toFixed(0)} нм` : ''}.
        Полоса у изображения — доля точек строки на уровне PTFE; строка годится от {Math.round(quicklook.white_fraction_threshold * 100)} %.
      </Typography>
    </Stack>
  )

  return (
    <Stack spacing={2} ref={boxRef}>
      <Typography variant="body2" color="text.secondary">
        Скан <Box component="span" sx={{ color: 'text.primary', fontFamily: 'inherit' }}>{name}</Box>
        {' · '}{scan.dark_matches ? 'тёмный кадр сессии вычитается' : 'без тёмного кадра'}
      </Typography>
      {error && <Alert severity="error">{error}</Alert>}

      {!quicklook && (
        <Stack spacing={1.5} sx={{ maxWidth: 560 }}>
          <Typography>Быстрый просмотр: сырые данные минус тёмный кадр, несколько секунд. На нём отмечаются строки PTFE.</Typography>
          <Box>
            <Button variant="contained" onClick={() => startQuicklook.mutate()} disabled={startQuicklook.isPending || quicklookRunning}>
              Быстрый просмотр
            </Button>
          </Box>
        </Stack>
      )}
      <JobProgress job={quicklookJob.data} />

      {quicklook && scan.quicklook_job_id && (
        <Stack direction={sideBySide ? 'row' : 'column'} spacing={3} sx={{ alignItems: 'flex-start' }}>
          <Stack direction="row" spacing={1} sx={{ alignItems: 'stretch', flex: 'none' }}>
            <Box sx={{ position: 'relative', height: imageHeight, width: imageWidth, flexShrink: 0, bgcolor: 'black',
              borderRadius: 1, overflow: 'hidden' }}>
              <img src={api.quicklookImageUrl(scan.quicklook_job_id)} alt={`Быстрый просмотр ${name}`}
                style={{ display: 'block', height: imageHeight, width: imageWidth }} />
              {range && (
                <Box sx={{ position: 'absolute', left: 0, right: 0, pointerEvents: 'none',
                  top: `${(range[0] / quicklook.lines) * 100}%`, height: `${(ptfeLines / quicklook.lines) * 100}%`,
                  borderTop: '1.5px dashed', borderBottom: '1.5px dashed', borderColor: enoughPtfe ? 'success.main' : 'warning.main',
                  bgcolor: enoughPtfe ? 'rgba(46,160,67,0.14)' : 'rgba(245,166,35,0.14)' }} />
              )}
            </Box>
            <WhiteFractionStrip quicklook={quicklook} height={imageHeight} />
            {/* Vertical slider: value grows upwards, cube lines grow downwards. */}
            <Slider orientation="vertical" sx={{ height: imageHeight }} min={0} max={quicklook.lines}
              value={range ? [quicklook.lines - range[1], quicklook.lines - range[0]] : [0, 0]}
              onChange={(_event, value) => {
                const [low, high] = value as number[]
                setRange([quicklook.lines - high, quicklook.lines - low])
              }}
              valueLabelDisplay="auto" valueLabelFormat={(value) => `строка ${quicklook.lines - value}`}
              aria-label="Строки PTFE" getAriaValueText={(value) => `строка ${quicklook.lines - value}`} />
          </Stack>
          {controls}
        </Stack>
      )}
      {quicklook && (
        <Box>
          <Button size="small" color="inherit" onClick={() => startQuicklook.mutate()} disabled={startQuicklook.isPending || quicklookRunning}
            sx={{ color: 'text.secondary' }}>
            Обновить быстрый просмотр
          </Button>
        </Box>
      )}
    </Stack>
  )
}

/** A half-open line range [start, end) as people read it: «285–556». */
function formatSpan([start, end]: [number, number]): string {
  return `${start}–${Math.max(start, end - 1)}`
}
