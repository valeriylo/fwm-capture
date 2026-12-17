import { Box, Typography } from '@mui/material'
import { useRef, useState, type MouseEvent } from 'react'
import { WhiteMask } from '../WhiteMask'
import type { WhiteRoi } from '../../types/api'
import { lineBandPercent, pickPixel, pixelCentrePercent, rasterStyle } from '../../utils/cubeGeometry'

export interface ProbePoint {
  id: number
  /** Sample, across the slit. */
  x: number
  /** Line, along the pass. */
  y: number
  color: string
  name?: string
}

/**
 * The image rotates inside a box fitted to the new aspect ratio. Labels
 * remain upright. Pick on the painted raster to keep probes in cube coordinates.
 */
export function CubeImage({ src, alt, lines, samples, ptfeLines, whiteRoi, points, onPick, dimmed, rotation }: {
  src: string | null
  alt: string
  lines: number
  samples: number
  ptfeLines?: Array<[number, number]> | null
  whiteRoi?: WhiteRoi | null
  points: ProbePoint[]
  onPick: (x: number, y: number) => void
  dimmed?: boolean
  rotation: number
}) {
  const imageRef = useRef<HTMLImageElement>(null)
  const [loadedSrc, setLoadedSrc] = useState<string | null>(null)
  const ready = !!src && loadedSrc === src

  const pick = (event: MouseEvent<HTMLElement>) => {
    const image = imageRef.current
    if (!ready || !image) return
    const hit = pickPixel(event.clientX, event.clientY, image.getBoundingClientRect(), samples, lines, rotation)
    if (hit) onPick(hit.x, hit.y)
  }
  return (
    <Box sx={{ position: 'relative', width: '100%', aspectRatio: rotation % 180 ? lines / samples : samples / lines, bgcolor: 'action.hover',
      lineHeight: 0, borderRadius: 1, overflow: 'hidden', outline: 1, outlineColor: 'divider', outlineOffset: -1,
      opacity: dimmed ? 0.7 : 1, transition: 'opacity .15s' }}>
      {src && <img ref={imageRef} src={src} alt={alt} draggable={false} onClick={pick}
        onLoad={() => setLoadedSrc(src)}
        style={{ ...rasterStyle(rotation, samples, lines), userSelect: 'none', cursor: ready ? 'crosshair' : 'progress' }} />}
      {whiteRoi?.mask ? (
        <div style={{ ...rasterStyle(rotation, samples, lines), pointerEvents: 'none' }}>
          <WhiteMask mask={whiteRoi.mask} roi={whiteRoi} samples={samples} lines={lines} />
        </div>
      ) : ptfeLines?.map(([start, end], index) => {
        const band = lineBandPercent(start, end, lines, rotation)
        return (
          <Box key={`${start}-${end}`} sx={{
            position: 'absolute', pointerEvents: 'none', left: `${band.left}%`, width: `${band.width}%`,
            top: `${band.top}%`, height: `${band.height}%`,
            border: '1.5px dashed', borderColor: 'primary.main', bgcolor: 'rgba(129, 137, 255, 0.12)',
          }}>
            {index === 0 && (
              <Typography component="span" sx={{ position: 'absolute', left: band.left > 50 ? undefined : 4, right: band.left > 50 ? 4 : undefined,
                top: band.top > 50 ? undefined : 4, bottom: band.top > 50 ? 4 : undefined, px: 0.75, py: 0.25, borderRadius: 1,
                bgcolor: 'primary.main', color: 'primary.contrastText', fontSize: 11, fontWeight: 600, lineHeight: 1.4 }}>
                Эталон
              </Typography>
            )}
          </Box>
        )
      })}
      {points.map((point) => {
        const centre = pixelCentrePercent(point.x, point.y, samples, lines, rotation)
        return (
          <Box key={point.id} sx={{
            position: 'absolute', pointerEvents: 'none', width: 14, height: 14, borderRadius: '50%',
            left: `${centre.left}%`, top: `${centre.top}%`,
            transform: 'translate(-50%, -50%)', border: '2px solid #0b0c0e', boxShadow: `0 0 0 2px ${point.color}`,
          }}>
            <Typography noWrap component="span" sx={{ position: 'absolute', left: centre.left > 50 ? undefined : 14, right: centre.left > 50 ? 14 : undefined,
              top: centre.top < 10 ? 4 : -10, px: 0.5, borderRadius: 0.5, maxWidth: 100,
              bgcolor: 'rgba(11, 12, 14, 0.85)', color: point.color, fontSize: 11, fontWeight: 600, lineHeight: 1.4 }}>
              {point.name ? `${point.id} · ${point.name}` : point.id}
            </Typography>
          </Box>
        )
      })}
    </Box>
  )
}
