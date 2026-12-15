import { useCallback, useEffect, useRef, useState } from 'react'
import type { RefObject } from 'react'
import { greyFromRgba, slitSharpness } from '../utils/focusMetric'

const INTERVAL_MS = 500
const MAX_WIDTH = 1024

/**
 * Reads the preview <img> twice a second and returns the slit sharpness
 * (utils/focusMetric.ts) and the best value since the last reset. Only the
 * middle half of the rows is used: the spectrum's centre, at full
 * resolution, because scaling the image down would blur the very detail
 * being measured.
 */
export function useFocusMetric(imgRef: RefObject<HTMLImageElement | null>, enabled: boolean) {
  const [value, setValue] = useState<number | null>(null)
  const [best, setBest] = useState<number | null>(null)
  const canvas = useRef<HTMLCanvasElement | null>(null)
  const lastSrc = useRef<string | null>(null)

  useEffect(() => {
    if (!enabled) return undefined
    const timer = window.setInterval(() => {
      const img = imgRef.current
      if (!img || !img.complete || !img.naturalWidth || img.src === lastSrc.current) return
      lastSrc.current = img.src
      const width = Math.min(img.naturalWidth, MAX_WIDTH)
      const x0 = Math.floor((img.naturalWidth - width) / 2)
      const y0 = Math.floor(img.naturalHeight / 4)
      const height = Math.max(1, Math.floor(img.naturalHeight / 2))
      canvas.current ??= document.createElement('canvas')
      const target = canvas.current
      target.width = width
      target.height = height
      const context = target.getContext('2d', { willReadFrequently: true })
      if (!context) return
      context.drawImage(img, x0, y0, width, height, 0, 0, width, height)
      const pixels = context.getImageData(0, 0, width, height).data
      const sharpness = slitSharpness(greyFromRgba(pixels, width * height), width, height)
      setValue(sharpness)
      if (sharpness != null) setBest((previous) => (previous == null || sharpness > previous ? sharpness : previous))
    }, INTERVAL_MS)
    return () => window.clearInterval(timer)
  }, [enabled, imgRef])

  const reset = useCallback(() => {
    setBest(null)
    setValue(null)
  }, [])
  return { value: enabled ? value : null, best, reset }
}
