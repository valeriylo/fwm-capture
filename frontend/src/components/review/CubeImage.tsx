import { Box, Typography } from '@mui/material'
import { useRef, useState, type MouseEvent } from 'react'
import { lineBandPercent, pickPixel, pixelCentrePercent } from '../../utils/cubeGeometry'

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
 * The overlay box shrinks to the painted image, and hits are measured on the
 * <img> itself (utils/cubeGeometry), so a ring, the PTFE band and the
 * requested pixel always refer to the same place, whatever the layout around
 * stretches. Clicks before the image has loaded are ignored.
 */
export function CubeImage({ src, alt, lines, samples, ptfeLines, points, onPick, dimmed, maxHeight }: {
  src: string | null
  alt: string
  lines: number
  samples: number
  ptfeLines?: Array<[number, number]> | null
  points: ProbePoint[]
  onPick: (x: number, y: number) => void
  dimmed?: boolean
  /** CSS max-height of the image; the width follows the cube's aspect ratio. */
  maxHeight?: string
}) {
  const imageRef = useRef<HTMLImageElement>(null)
  const [loadedSrc, setLoadedSrc] = useState<string | null>(null)
  const ready = !!src && loadedSrc === src

  const pick = (event: MouseEvent<HTMLElement>) => {
    const image = imageRef.current
    if (!ready || !image) return
    const hit = pickPixel(event.clientX, event.clientY, image.getBoundingClientRect(), samples, lines)
    if (hit) onPick(hit.x, hit.y)
  }
  if (!src) {
    return <Box sx={{ height: 320, borderRadius: 1, bgcolor: 'action.hover' }} aria-hidden="true" />
  }
  return (
    <Box sx={{ position: 'relative', display: 'inline-block', width: 'fit-content', maxWidth: '100%', alignSelf: 'flex-start',
      lineHeight: 0, borderRadius: 1, overflow: 'hidden', outline: 1, outlineColor: 'divider', outlineOffset: -1,
      opacity: dimmed ? 0.7 : 1, transition: 'opacity .15s' }}>
      <img ref={imageRef} src={src} alt={alt} draggable={false} onClick={pick}
        onLoad={() => setLoadedSrc(src)}
        style={{ display: 'block', maxWidth: '100%', maxHeight: maxHeight ?? 'min(70vh, 760px)', userSelect: 'none',
          cursor: ready ? 'crosshair' : 'progress' }} />
      {ptfeLines?.map(([start, end], index) => {
        const band = lineBandPercent(start, end, lines)
        return (
          <Box key={`${start}-${end}`} sx={{
            position: 'absolute', left: 0, right: 0, pointerEvents: 'none', top: `${band.top}%`, height: `${band.height}%`,
            borderTop: '1.5px dashed', borderBottom: '1.5px dashed', borderColor: 'primary.main', bgcolor: 'rgba(129, 137, 255, 0.12)',
          }}>
            {index === 0 && (
              <Typography component="span" sx={{ position: 'absolute', left: 6, top: 6, px: 0.75, py: 0.25, borderRadius: 1,
                bgcolor: 'primary.main', color: 'primary.contrastText', fontSize: 11, fontWeight: 600, lineHeight: 1.4 }}>
                PTFE
              </Typography>
            )}
          </Box>
        )
      })}
      {points.map((point) => {
        const centre = pixelCentrePercent(point.x, point.y, samples, lines)
        return (
          <Box key={point.id} sx={{
            position: 'absolute', pointerEvents: 'none', width: 14, height: 14, borderRadius: '50%',
            left: `${centre.left}%`, top: `${centre.top}%`,
            transform: 'translate(-50%, -50%)', border: '2px solid #0b0c0e', boxShadow: `0 0 0 2px ${point.color}`,
          }}>
            <Typography component="span" sx={{ position: 'absolute', left: 14, top: -6, px: 0.5, borderRadius: 0.5,
              bgcolor: 'rgba(11, 12, 14, 0.85)', color: point.color, fontSize: 11, fontWeight: 600, lineHeight: 1.4 }}>
              {point.id}
            </Typography>
          </Box>
        )
      })}
    </Box>
  )
}
