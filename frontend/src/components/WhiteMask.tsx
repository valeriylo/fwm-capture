import { useLayoutEffect, useRef } from 'react'
import type { Roi } from '../types/api'

/** Draw the exact selected pixels in the native raster before display rotation.
 * In review, cropped cubes already begin at the ROI's first sample. */
export function WhiteMask({ mask, roi, samples, lines, editing = false }: {
  mask: Uint8Array | string
  roi: Roi
  samples: number
  lines: number
  editing?: boolean
}) {
  const ref = useRef<HTMLCanvasElement>(null)
  const { width, height } = roi
  useLayoutEffect(() => {
    const context = ref.current?.getContext('2d')
    if (!context) return
    const bits = typeof mask === 'string' ? Uint8Array.from(atob(mask), c => c.charCodeAt(0)) : mask
    const pixels = context.createImageData(width, height)
    const [red, green, blue, alpha] = editing ? [0, 215, 104, 126] : [90, 102, 255, 88]
    for (let i = 0; i < width * height; i++) {
      if (!(bits[i >>> 3] & (128 >>> (i & 7)))) continue
      pixels.data[i * 4] = red
      pixels.data[i * 4 + 1] = green
      pixels.data[i * 4 + 2] = blue
      pixels.data[i * 4 + 3] = alpha
    }
    context.putImageData(pixels, 0, 0)
  }, [mask, width, height, editing])
  return <canvas ref={ref} width={width} height={height} aria-label="Маска белого эталона"
    style={{ position: 'absolute', left: editing ? roi.x / samples * 100 + '%' : 0, top: roi.y / lines * 100 + '%',
      width: width / samples * 100 + '%', height: height / lines * 100 + '%',
      ...(editing ? { outline: '2px dashed #36ff9d', outlineOffset: -2, boxShadow: 'inset 0 0 0 2px #102b20' } : {}) }} />
}
