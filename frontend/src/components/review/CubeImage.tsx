import { Box, Typography } from '@mui/material'
import type { MouseEvent } from 'react'

export interface ProbePoint {
  id: number
  /** Sample, across the slit. */
  x: number
  /** Line, along the pass. */
  y: number
  color: string
}

/**
 * A cube image (lines down, samples across) with the white-reference lines
 * and the probe points drawn over it. A click adds a probe point.
 *
 * Overlays are placed in percent of the cube grid, so they stay on the right
 * pixels whatever size the image is shown at.
 */
export function CubeImage({ src, alt, lines, samples, ptfeLines, points, onPick, dimmed }: {
  src: string | null
  alt: string
  lines: number
  samples: number
  ptfeLines?: Array<[number, number]> | null
  points: ProbePoint[]
  onPick: (x: number, y: number) => void
  dimmed?: boolean
}) {
  const pick = (event: MouseEvent<HTMLDivElement>) => {
    const box = event.currentTarget.getBoundingClientRect()
    if (!box.width || !box.height) return
    const x = Math.floor(((event.clientX - box.left) / box.width) * samples)
    const y = Math.floor(((event.clientY - box.top) / box.height) * lines)
    if (x >= 0 && x < samples && y >= 0 && y < lines) onPick(x, y)
  }
  if (!src) {
    return <Box sx={{ height: 320, borderRadius: 2, bgcolor: 'action.hover' }} aria-hidden="true" />
  }
  return (
    <Box
      onClick={pick}
      sx={{ position: 'relative', display: 'inline-block', lineHeight: 0, cursor: 'crosshair', borderRadius: 1,
        overflow: 'hidden', border: 1, borderColor: 'divider', opacity: dimmed ? 0.7 : 1, transition: 'opacity .15s' }}
    >
      <img src={src} alt={alt} draggable={false}
        style={{ display: 'block', maxWidth: '100%', maxHeight: 'min(70vh, 760px)', userSelect: 'none' }} />
      {ptfeLines?.map(([start, end], index) => (
        <Box key={`${start}-${end}`} sx={{
          position: 'absolute', left: 0, right: 0, pointerEvents: 'none',
          top: `${(start / lines) * 100}%`, height: `${((end - start) / lines) * 100}%`,
          border: '1.5px dashed', borderColor: 'primary.main', bgcolor: 'rgba(129, 137, 255, 0.12)',
        }}>
          {index === 0 && (
            <Typography component="span" sx={{ position: 'absolute', left: 6, top: 6, px: 0.75, py: 0.25, borderRadius: 1,
              bgcolor: 'primary.main', color: 'primary.contrastText', fontSize: 11, fontWeight: 600, lineHeight: 1.4 }}>
              PTFE
            </Typography>
          )}
        </Box>
      ))}
      {points.map((point, index) => (
        <Box key={point.id} sx={{
          position: 'absolute', pointerEvents: 'none', width: 14, height: 14, borderRadius: '50%',
          left: `${((point.x + 0.5) / samples) * 100}%`, top: `${((point.y + 0.5) / lines) * 100}%`,
          transform: 'translate(-50%, -50%)', border: '2px solid #0b0c0e', boxShadow: `0 0 0 2px ${point.color}`,
        }}>
          <Typography component="span" sx={{ position: 'absolute', left: 14, top: -6, px: 0.5, borderRadius: 0.5,
            bgcolor: 'rgba(11, 12, 14, 0.85)', color: point.color, fontSize: 11, fontWeight: 600, lineHeight: 1.4 }}>
            {index + 1}
          </Typography>
        </Box>
      ))}
    </Box>
  )
}
