import { Alert, Box, Link, Typography } from '@mui/material'
import { Link as RouterLink, useSearchParams } from 'react-router-dom'
import { ExportPanel } from '../components/review/ExportPanel'
import { ShellSlot } from '../components/shell/ShellSlots'

/** «Выгрузка» of one cube (milestone 5): /viewer/export?hsi=<id>. */
export function ExportPage() {
  const [params] = useSearchParams()
  const hsiId = params.get('hsi') ?? ''
  return (
    <>
      <ShellSlot slot="header">
        <Typography sx={{ color: 'text.secondary' }}>/</Typography>
        {hsiId ? (
          <Link component={RouterLink} to={`/viewer?hsi=${encodeURIComponent(hsiId)}`} color="text.secondary" underline="hover"
            noWrap sx={{ fontSize: 14, fontWeight: 600, minWidth: 0 }}>{hsiId}</Link>
        ) : <Typography noWrap sx={{ fontSize: 14, color: 'text.secondary', minWidth: 0 }}>куб не выбран</Typography>}
        <Typography sx={{ color: 'text.secondary' }}>/</Typography>
        <Typography noWrap sx={{ fontSize: 14, fontWeight: 600, flex: 'none' }}>Выгрузка</Typography>
      </ShellSlot>
      <Box sx={{ p: { xs: 2, md: 3 }, maxWidth: 1180 }}>
        <Typography variant="h5" sx={{ mb: 0.5 }}>Выгрузка</Typography>
        <Typography color="text.secondary" sx={{ mb: 3 }}>Выберите состав ZIP. В файлах сохраняется исходная ориентация куба.</Typography>
        {hsiId ? <ExportPanel hsiId={hsiId} /> : <Alert severity="info">Выберите куб в разделе «Архив съёмок».</Alert>}
      </Box>
    </>
  )
}
