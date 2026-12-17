import { Alert, Box, Button, LinearProgress, Stack, Typography } from '@mui/material'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api } from '../api/client'
import { WhiteReference } from './WhiteReference'
import type { AcquisitionSession, BuildJobStatus, SessionBuildRequest, SessionScan } from '../types/api'

const DONE = new Set(['completed', 'failed'])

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

export function SessionBuildPanel({ session, scan, live }: { session: AcquisitionSession; scan: SessionScan; live: boolean }) {
  const queryClient = useQueryClient()
  const [error, setError] = useState<string | null>(null)

  const quicklookJob = useBuildJob(scan.quicklook_job_id, live)
  const { data: quicklook, error: quicklookError } = useQuery({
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
    mutationFn: (request: SessionBuildRequest) => api.startSessionBuild(session.session_id, scan.scan_id, request),
    onSuccess: storeSession,
    onError: (err: Error) => setError(err.message),
  })

  const name = scan.file_path?.split(/[\\/]/).pop() ?? scan.scan_id
  const quicklookRunning = quicklookJob.isLoading || (!!quicklookJob.data && !DONE.has(quicklookJob.data.status))
  const buildRunning = buildJob.isLoading || (!!buildJob.data && !DONE.has(buildJob.data.status))
  const busy = startBuild.isPending || startQuicklook.isPending || buildRunning || quicklookRunning
  return (
    <Stack spacing={1.5}>
      <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between' }}>
        <Typography variant="body2" color="text.secondary" sx={{ overflowWrap: 'anywhere' }}>
          {name} · {scan.dark_matches ? 'тёмный кадр сессии вычитается' : 'без тёмного кадра'}
        </Typography>
        {quicklook && <Button size="small" color="inherit" disabled={busy} onClick={() => startQuicklook.mutate()}>
          Обновить быстрый просмотр
        </Button>}
      </Stack>
      {(error || quicklookError) && <Alert severity="error">{error ?? quicklookError?.message}</Alert>}
      <JobProgress job={quicklookJob.data} />
      <JobProgress job={buildJob.data} />
      {result && !buildRunning && (
        <Alert severity="success">
          Куб {result.hsi_id} собран · {result.width} × {result.height} × {result.bands} · {result.reflectance_scale_factor ? 'КСЯ' : 'отсчёты камеры'}
        </Alert>
      )}
      {quicklook && scan.quicklook_job_id ? (
        <WhiteReference key={scan.quicklook_job_id} src={api.quicklookImageUrl(scan.quicklook_job_id)}
          info={quicklook} dark={scan.dark_matches} busy={busy} onBuild={body => startBuild.mutate(body)} result={result} />
      ) : (
        <Stack spacing={1.5} sx={{ maxWidth: 560 }}>
          <Typography>На быстром просмотре можно повернуть снимок и выделить белый эталон для расчёта КСЯ.</Typography>
          <Box>
            <Button variant="contained" disabled={busy} onClick={() => startQuicklook.mutate()}>Быстрый просмотр</Button>
          </Box>
        </Stack>
      )}
    </Stack>
  )
}
