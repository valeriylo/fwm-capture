/**
 * Focus aid for step 4: sharpness of the scene along the slit.
 *
 * In a preview frame the x axis runs along the slit (the scene) and the y
 * axis is wavelength. Scene detail is sharp when neighbouring pixels along x
 * differ strongly, so the measure is the mean squared difference between
 * horizontal neighbours divided by the mean level squared. Dividing by the
 * level keeps the number nearly unchanged when the light or the aperture
 * changes, so only focus moves it. It is relative: the UI compares it with
 * the best value seen while turning the focus ring.
 *
 * Pixels darker than DARK_FRACTION of the frame maximum are skipped (outside
 * the spectrum, or no light), so noise there does not count as detail.
 */
export const DARK_FRACTION = 0.1

/** `grey`: one value per pixel, row by row. Returns null when there is too little signal. */
export function slitSharpness(grey: ArrayLike<number>, width: number, height: number): number | null {
  let max = 0
  for (let i = 0; i < width * height; i += 1) if (grey[i] > max) max = grey[i]
  if (max <= 0) return null
  const floor = max * DARK_FRACTION
  let sumSquares = 0
  let sumLevel = 0
  let count = 0
  for (let y = 0; y < height; y += 1) {
    const row = y * width
    for (let x = 0; x + 1 < width; x += 1) {
      const a = grey[row + x]
      const b = grey[row + x + 1]
      if (a < floor || b < floor) continue
      const d = b - a
      sumSquares += d * d
      sumLevel += (a + b) / 2
      count += 1
    }
  }
  if (count < 100) return null
  const mean = sumLevel / count
  return (sumSquares / count) / (mean * mean)
}

/** Green channel of RGBA canvas data (the preview is grey, so any channel works). */
export function greyFromRgba(rgba: ArrayLike<number>, pixels: number): Float32Array {
  const grey = new Float32Array(pixels)
  for (let i = 0; i < pixels; i += 1) grey[i] = rgba[i * 4 + 1]
  return grey
}
