import FolderZipOutlinedIcon from '@mui/icons-material/FolderZipOutlined'
import { Alert, Button, LinearProgress, Stack } from '@mui/material'
import { useQuery } from '@tanstack/react-query'
import { Link as RouterLink } from 'react-router-dom'
import { api } from '../../api/client'
import type { ScanWorkflow } from '../../hooks/useScanWorkflow'
import { CubeReview } from '../review/CubeReview'
import { SessionBuildPanel } from '../SessionBuildPanel'

/**
 * Step 8: quicklook, PTFE lines, reflectance cube (components/SessionBuildPanel,
 * milestone 2). Builds the latest completed scan of the session; the session
 * dark is subtracted by the backend.
 */
export function BuildStep({ flow }: { flow: ScanWorkflow }) {
  if (!flow.session || !flow.buildScan) return <Alert severity="info">Сначала завершите скан (шаг «Скан»).</Alert>
  return <SessionBuildPanel key={flow.buildScan.scan_id} session={flow.session} scan={flow.buildScan} live={flow.live} />
}

/**
 * Step 9: the built cube (components/review/CubeReview, milestone 5): colour,
 * spectra at clicked points, and where each part of it came from with its
 * check. Export is its own screen (pages/ExportPage).
 */
export function ViewStep({ flow }: { flow: ScanWorkflow }) {
  const result = flow.buildResult
  const review = useQuery({
    // The build job id changes on a rebuild under the same name.
    queryKey: ['hsi-review', result?.hsi_id, flow.buildScan?.build_job_id],
    queryFn: () => api.getHsiReview(result!.hsi_id),
    enabled: !!result,
  })
  if (!result) return <Alert severity="info">Сначала соберите куб (шаг «Сборка и КСЯ»).</Alert>
  const id = encodeURIComponent(result.hsi_id)
  const actions = (
    <>
      <Button variant="contained" startIcon={<FolderZipOutlinedIcon />} component={RouterLink} to={`/viewer/export?hsi=${id}`}>Выгрузка</Button>
      <Button variant="outlined" component={RouterLink} to={`/viewer?hsi=${id}`}>Открыть в архиве съёмок</Button>
    </>
  )
  return (
    <Stack spacing={2}>
      {review.isPending && <LinearProgress />}
      {review.error && <Alert severity="error">{review.error.message}</Alert>}
      {review.data ? <CubeReview review={review.data} actions={actions} /> : <Stack direction="row" spacing={1}>{actions}</Stack>}
    </Stack>
  )
}
