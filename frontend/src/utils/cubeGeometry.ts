/**
 * Screen ↔ cube pixel mapping for the review image (components/review/CubeImage).
 *
 * The rectangle passed in must be the painted raster itself (the <img>
 * element's box), never a wrapper that can be wider or taller than it: a
 * stretched wrapper maps a click on the object to a pixel of the background.
 */
export interface Rect { left: number; top: number; width: number; height: number }

/** Normalized image coordinates (0..1). Positive quarter turns are clockwise. */
export function rotatePoint(x: number, y: number, rotation: number) {
  switch ((rotation % 360 + 360) % 360) {
    case 90: return { x: 1 - y, y: x }
    case 180: return { x: 1 - x, y: 1 - y }
    case 270: return { x: y, y: 1 - x }
    default: return { x, y }
  }
}

export function unrotatePoint(x: number, y: number, rotation: number) {
  return rotatePoint(x, y, -rotation)
}

/** Place the original raster into a relative box with the *rotated* aspect ratio. */
export function rasterStyle(rotation: number, samples: number, lines: number) {
  const ratio = rotation % 180 ? samples / lines : 1
  return {
    position: 'absolute' as const,
    left: '50%', top: '50%',
    width: `${100 * ratio}%`, height: `${100 / ratio}%`,
    transform: `translate(-50%, -50%) rotate(${rotation}deg)`,
  }
}

/** Cube pixel (sample across the slit, line along the pass) under a pointer, or null outside the image. */
export function pickPixel(clientX: number, clientY: number, rect: Rect, samples: number, lines: number, rotation = 0): { x: number; y: number } | null {
  if (!(rect.width > 0 && rect.height > 0 && samples > 0 && lines > 0)) return null
  const u = (clientX - rect.left) / rect.width
  const v = (clientY - rect.top) / rect.height
  if (!(u >= 0 && u < 1 && v >= 0 && v < 1)) return null
  const { x, y } = unrotatePoint(u, v, rotation)
  return { x: Math.min(samples - 1, Math.floor(x * samples)), y: Math.min(lines - 1, Math.floor(y * lines)) }
}

/** Centre of a cube pixel, in percent of the image box (for absolutely placed markers). */
export function pixelCentrePercent(x: number, y: number, samples: number, lines: number, rotation = 0): { left: number; top: number } {
  const centre = rotatePoint((x + 0.5) / samples, (y + 0.5) / lines, rotation)
  return { left: centre.x * 100, top: centre.y * 100 }
}

/** A run of cube lines [start, end) in percent of the displayed image. */
export function lineBandPercent(start: number, end: number, lines: number, rotation = 0): Rect {
  const a = rotatePoint(0, start / lines, rotation)
  const b = rotatePoint(1, end / lines, rotation)
  return {
    left: Math.min(a.x, b.x) * 100, top: Math.min(a.y, b.y) * 100,
    width: Math.abs(a.x - b.x) * 100, height: Math.abs(a.y - b.y) * 100,
  }
}
