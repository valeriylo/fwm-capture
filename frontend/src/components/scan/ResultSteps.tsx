import { Alert, Box, Button, Stack, Typography } from '@mui/material'
import { Link as RouterLink } from 'react-router-dom'
import { api } from '../../api/client'
import type { ScanWorkflow } from '../../hooks/useScanWorkflow'
import { MONO_FONT } from '../../theme'
import { RgbComposer } from '../RgbComposer'
import { SessionBuildPanel } from '../SessionBuildPanel'
import { StatGrid } from './CaptureSteps'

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
 * Step 9: the built cube in colour (components/RgbComposer, milestone 3) and
 * its files. The full review and export screen is milestone 5.
 */
export function ViewStep({ flow }: { flow: ScanWorkflow }) {
  const result = flow.buildResult
  if (!result) return <Alert severity="info">Сначала соберите куб (шаг «Сборка и отражение»).</Alert>
  return (
    <Stack spacing={2}>
      <Typography sx={{ fontFamily: MONO_FONT, overflowWrap: 'anywhere' }}>{result.hsi_id}</Typography>
      <StatGrid items={[
        { label: 'Строк × точек', value: `${result.height} × ${result.width}` },
        { label: 'Каналов', value: String(result.bands) },
        { label: 'Данные', value: result.reflectance_scale_factor ? 'отражение' : 'сырые − тёмный' },
      ]} />
      <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap', rowGap: 1 }}>
        <Button variant="contained" component={RouterLink} to={`/viewer?hsi=${encodeURIComponent(result.hsi_id)}`}>
          Открыть в просмотре
        </Button>
        <Button variant="outlined" href={api.downloadUrl(result.hsi_path)}>Скачать данные</Button>
        {result.hdr_path && <Button variant="outlined" href={api.downloadUrl(result.hdr_path)}>Скачать .hdr</Button>}
      </Stack>
      <Box sx={{ border: 1, borderColor: 'divider', borderRadius: 2, p: 2, bgcolor: 'background.paper' }}>
        <RgbComposer key={result.hsi_id} info={result} />
      </Box>
    </Stack>
  )
}
