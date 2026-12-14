import { useEffect, useRef, useState } from 'react'
import { api, wsStreamUrl } from '../api/client'
import type { Binning, PreviewStatistics, Roi } from '../types/api'

// Keep start/stop ordered across effect cleanup, remounts and StrictMode.
let previewCommands: Promise<unknown> = Promise.resolve()
function enqueuePreview(command: () => Promise<unknown>) {
  const result = previewCommands.then(command)
  previewCommands = result.catch(() => undefined)
  return result
}

export function usePreviewStream(
  enabled: boolean,
  options: {
    mode: string
    pixelFormat?: string
    exposureUs?: number
    gainDb?: number | null
    binning?: Binning
    roi?: Roi | null
    statisticsYStart?: number
    statisticsYEnd?: number
    darkCurrentProfile?: string | null
  },
) {
  const imgRef = useRef<HTMLImageElement>(null)
  const [statistics, setStatistics] = useState<PreviewStatistics | null>(null)
  const [error, setError] = useState<string | null>(null)
  const config = JSON.stringify({
    mode: options.mode,
    pixel_format: options.pixelFormat ?? 'mono8',
    max_fps: 30,
    statistics_y_start: options.statisticsYStart,
    statistics_y_end: options.statisticsYEnd,
    dark_current_profile: options.darkCurrentProfile ?? null,
    exposure_us: options.exposureUs,
    gain_db: options.gainDb,
    binning: options.binning,
    roi: options.roi ?? undefined,
  })
  const configRef = useRef(config)
  useEffect(() => { configRef.current = config }, [config])

  useEffect(() => {
    if (!enabled) return
    let cancelled = false
    let retry: ReturnType<typeof setTimeout> | undefined
    const syncPreview = () => {
      enqueuePreview(async () => {
        if (!cancelled) await api.startPreview(JSON.parse(config))
      }).catch((err: Error) => {
        if (!cancelled) {
          setError(`Не удалось запустить превью: ${err.message}`)
          retry = setTimeout(syncPreview, 2000)
        }
      })
    }
    syncPreview()
    return () => {
      cancelled = true
      clearTimeout(retry)
    }
  }, [enabled, config])

  useEffect(() => {
    if (!enabled) return
    let cancelled = false
    let ws: WebSocket | null = null
    let reconnect: ReturnType<typeof setTimeout> | undefined
    const previewImage = imgRef.current
    let displayedUrl: string | null = null
    let lastFrameAt = Date.now()

    const connect = () => {
      if (cancelled) return
      const socket = new WebSocket(`${wsStreamUrl()}?flow=ack&stats=1`)
      ws = socket
      socket.binaryType = 'blob'
      lastFrameAt = Date.now()
      socket.onopen = () => {
        enqueuePreview(async () => {
          if (!cancelled && ws === socket) await api.startPreview(JSON.parse(configRef.current))
        }).catch((err: Error) => {
          if (!cancelled) setError(`Не удалось запустить превью: ${err.message}`)
        })
      }
      let pendingStatistics: PreviewStatistics | null = null
      let lastStatisticsAt = 0
      socket.onmessage = async (event) => {
        if (typeof event.data === 'string') {
          try {
            const data = JSON.parse(event.data)
            const limit = data.bit_depth === 16 ? 65535 : 255
            if (data.type === 'frame_stats' && [8, 16].includes(data.bit_depth)
                && ((Number.isFinite(data.min) && Number.isFinite(data.max)
                  && data.min >= 0 && data.max >= data.min && data.max <= limit)
                  || (data.min === null && data.max === null))) {
              pendingStatistics = {
                min: data.min, max: data.max, bit_depth: data.bit_depth,
                dark_current: data.dark_current,
                raw_max: Number.isInteger(data.raw_max) && data.raw_max >= 0 && data.raw_max <= limit ? data.raw_max : undefined,
                raw_near_clipped_pixels: Number.isInteger(data.raw_near_clipped_pixels) && data.raw_near_clipped_pixels >= 0 ? data.raw_near_clipped_pixels : undefined,
                roi_y_start: data.roi_y_start, roi_y_end: data.roi_y_end,
                frame_height: data.frame_height,
              }
            }
          } catch { /* Ignore unsupported metadata. */ }
          return
        }
        if (!(event.data instanceof Blob)) return
        const frameStatistics = pendingStatistics
        pendingStatistics = null
        const url = URL.createObjectURL(event.data)
        try {
          const image = new Image()
          image.src = url
          await image.decode()
          if (cancelled || ws !== socket || socket.readyState !== WebSocket.OPEN || !imgRef.current) {
            URL.revokeObjectURL(url)
            return
          }
          const previous = displayedUrl
          imgRef.current.src = url
          displayedUrl = url
          if (previous) URL.revokeObjectURL(previous)
          lastFrameAt = Date.now()
          setError(null)
          if (frameStatistics && Date.now() - lastStatisticsAt >= 200) {
            setStatistics(frameStatistics)
            lastStatisticsAt = Date.now()
          }
          socket.send('ack')
        } catch {
          URL.revokeObjectURL(url)
          if (!cancelled && ws === socket) {
            setError('Не удалось декодировать кадр превью. Восстанавливаем поток…')
            socket.close()
          }
        }
      }
      socket.onerror = () => socket.close()
      socket.onclose = () => {
        if (!cancelled && ws === socket) {
          setError('Поток превью прерван. Восстанавливаем соединение…')
          reconnect = setTimeout(connect, 1000)
        }
      }
    }
    connect()
    const watchdog = setInterval(() => {
      // Allow long exposures before treating silence as a stalled stream.
      const exposureMs = (JSON.parse(configRef.current).exposure_us ?? 15000) / 1000
      if (ws?.readyState === WebSocket.OPEN && Date.now() - lastFrameAt > Math.max(5000, exposureMs * 2 + 2000)) {
        ws.close()
      }
    }, 1000)

    return () => {
      cancelled = true
      clearTimeout(reconnect)
      clearInterval(watchdog)
      ws?.close()
      if (displayedUrl) URL.revokeObjectURL(displayedUrl)
      previewImage?.removeAttribute('src')
      enqueuePreview(() => api.stopPreview()).catch(() => undefined)
    }
  }, [enabled])

  const expectedBitDepth = options.pixelFormat === 'mono16' ? 16 : 8
  return {
    imgRef, error: enabled ? error : null,
    darkCurrent: enabled && statistics?.dark_current?.profile_id === (options.darkCurrentProfile ?? null)
      ? statistics.dark_current : null,
    statistics: enabled && !error && statistics?.bit_depth === expectedBitDepth
      && (statistics.dark_current?.profile_id ?? null) === (options.darkCurrentProfile ?? null)
      && statistics.roi_y_start === options.statisticsYStart
      && statistics.roi_y_end === options.statisticsYEnd ? statistics : null,
  }
}
