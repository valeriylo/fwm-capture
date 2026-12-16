/**
 * Screen ↔ cube pixel mapping for the review image (components/review/CubeImage).
 *
 * The rectangle passed in must be the painted raster itself (the <img>
 * element's box), never a wrapper that can be wider or taller than it: a
 * stretched wrapper maps a click on the object to a pixel of the background.
 */
export interface Rect { left: number; top: number; width: number; height: number }

/** Cube pixel (sample across the slit, line along the pass) under a pointer, or null outside the image. */
export function pickPixel(clientX: number, clientY: number, rect: Rect, samples: number, lines: number): { x: number; y: number } | null {
  if (!(rect.width > 0 && rect.height > 0 && samples > 0 && lines > 0)) return null
  const u = (clientX - rect.left) / rect.width
  const v = (clientY - rect.top) / rect.height
  if (!(u >= 0 && u < 1 && v >= 0 && v < 1)) return null
  return { x: Math.min(samples - 1, Math.floor(u * samples)), y: Math.min(lines - 1, Math.floor(v * lines)) }
}

/** Centre of a cube pixel, in percent of the image box (for absolutely placed markers). */
export function pixelCentrePercent(x: number, y: number, samples: number, lines: number): { left: number; top: number } {
  return { left: ((x + 0.5) / samples) * 100, top: ((y + 0.5) / lines) * 100 }
}

/** A run of cube lines [start, end) in percent of the image height. */
export function lineBandPercent(start: number, end: number, lines: number): { top: number; height: number } {
  return { top: (start / lines) * 100, height: ((end - start) / lines) * 100 }
}
