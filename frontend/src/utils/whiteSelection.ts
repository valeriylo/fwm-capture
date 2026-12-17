import type { Roi } from '../types/api'

type Pixel = { x: number; y: number }

/** Include both end pixels, whichever way the user draws. */
export function dragRectangle(a: Pixel, b: Pixel): Roi {
  return {
    x: Math.min(a.x, b.x), y: Math.min(a.y, b.y),
    width: Math.abs(b.x - a.x) + 1, height: Math.abs(b.y - a.y) + 1,
  }
}

/** The visible mask is the build input. Pack in original quicklook order so
 * rotations and the subsequent stray-light correction cannot change it. */
export function selectWhite(image: ImageData, roi: Roi, threshold: number, minimum: number) {
  const bits = new Uint8Array(Math.ceil(roi.width * roi.height / 8))
  const counts = new Uint32Array(roi.width)
  let count = 0
  for (let y = 0; y < roi.height; y++) {
    const row = (y + roi.y) * image.width + roi.x
    for (let x = 0; x < roi.width; x++) {
      if (image.data[4 * (row + x)] < threshold) continue // grayscale PNG
      const i = y * roi.width + x
      bits[i >>> 3] |= 128 >>> (i & 7)
      counts[x]++
      count++
    }
  }
  let supported = 0
  let start = 0
  let widest = 0
  let offset = 0
  for (let x = 0; x < roi.width; x++) {
    if (counts[x] < minimum) {
      start = x + 1
    } else {
      supported++
      if (x - start + 1 > widest) {
        widest = x - start + 1
        offset = start
      }
    }
  }
  return {
    bits, count, supported,
    contiguous: widest ? { ...roi, x: roi.x + offset, width: widest } : null,
  }
}

export function encodeSelection(bits: Uint8Array): string {
  let raw = ''
  for (let i = 0; i < bits.length; i += 8192) raw += String.fromCharCode(...bits.subarray(i, i + 8192))
  return btoa(raw)
}
