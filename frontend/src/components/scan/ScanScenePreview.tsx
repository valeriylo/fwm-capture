import { Box, LinearProgress, Typography } from '@mui/material'
import { useState } from 'react'
import { api } from '../../api/client'
import { MONO_FONT } from '../../theme'
import type { ScanStatus } from '../../types/api'

/**
 * The still image is from the light probe. The marker follows the current
 * pass. The server only attaches an image for matching plans and A/B points.
 */
export function ScanScenePreview({ scan }: { scan: ScanStatus }) {
  const [failed, setFailed] = useState<string | null>(null)
  const id = scan.scene_preview_id
  const { stage_start: a, stage_end: b, stage_mode: mode } = scan.plan
  const fraction = scan.progress?.fraction
  if (!id || id === failed || mode !== 'automated' || a == null || b == null || scan.state === 'stage_unavailable') {
    return fraction == null ? <LinearProgress /> : <LinearProgress variant="determinate" value={fraction * 100} />
  }

  const percent = (fraction ?? 0) * 100
  const reverse = a > b
  const estimated = scan.state === 'acquiring' && !scan.progress?.from_position
  return (
    <Box component="figure" sx={{
      m: 0, p: 1.5, borderRadius: 2, bgcolor: '#101419', color: '#f5f9fa',
      display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 2, flexWrap: 'wrap',
    }}>
      <Box sx={{ position: 'relative', maxWidth: '100%', overflow: 'hidden', borderRadius: 1 }}>
        <Box component="img" alt="Сцена по пробному проходу"
          src={api.scenePreviewUrl(scan.session_id, id)} onError={() => setFailed(id)}
          sx={{ display: 'block', maxWidth: '100%', maxHeight: 'min(38vh, 360px)' }} />
        <Box sx={{
          position: 'absolute', top: 0, bottom: 0, [reverse ? 'right' : 'left']: 0,
          width: `${percent}%`, bgcolor: 'rgba(0, 212, 184, 0.36)',
          [reverse ? 'borderLeft' : 'borderRight']: '2px solid #00ffdc',
          '@media (prefers-reduced-motion: no-preference)': { transition: 'width 300ms linear' },
        }} />
      </Box>
      <Box component="figcaption" sx={{ textAlign: 'center' }}>
        <Typography variant="body2" sx={{ color: '#b4c3cd' }}>RGB из автонастройки</Typography>
        <Typography role="progressbar" aria-label="Пройденная часть сцены"
          aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(percent)}
          sx={{ fontFamily: MONO_FONT, fontSize: 32, fontWeight: 600, lineHeight: 1.4 }}>
          {estimated ? '≈ ' : ''}{Math.round(percent)} %
        </Typography>
        <Typography variant="body2" sx={{ color: '#6bf4e3' }}>
          {reverse ? 'конец ← начало' : 'начало → конец'}{estimated ? ' · по времени' : ''}
        </Typography>
      </Box>
    </Box>
  )
}
