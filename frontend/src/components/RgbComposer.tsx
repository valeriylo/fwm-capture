import { Alert, Box, Button, Chip, LinearProgress, Slider, Stack, TextField, Typography } from '@mui/material'
import { useQuery } from '@tanstack/react-query'
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { api } from '../api/client'
import { useDebouncedValue } from '../hooks/useDebouncedValue'
import { useSessionState } from '../hooks/useSessionState'
import type { HsiInfo, RgbSynthesisRequest } from '../types/api'

type Choice = string // a backend preset id, 'custom' or 'simplified'

const CHANNELS = [
  { label: 'R', color: '#e5484d' },
  { label: 'G', color: '#30a46c' },
  { label: 'B', color: '#3e63dd' },
] as const

/**
 * Colour image of a cube (milestone 3). Presets come from the backend
 * (GET /hsi/rgb-presets); "Свои длины волн" picks R, G, B in nm; the legacy
 * CSBS preview stays available. The image re-renders on every change.
 *
 * Scaling is decided by the backend (services/hsi/rgb.py): reflectance cubes
 * use a fixed scale (reflectance 1 = white), raw cubes a per-channel white
 * patch. "Яркость" multiplies before the sRGB curve.
 *
 * ``renderImage`` (milestone 5) lets the review screen draw the image itself,
 * with its PTFE band and probe points over it; by default the composer shows
 * the image with a PNG download.
 */
export function RgbComposer({ info, renderImage }: {
  info: HsiInfo
  renderImage?: (imageUrl: string | null, loading: boolean) => ReactNode
}) {
  const [choice, setChoice] = useSessionState<Choice>('viewer', 'rgbChoice', 'natural')
  const [custom, setCustom] = useSessionState<[number, number, number]>('viewer', 'rgbCustomNm', [640, 550, 460])
  const [windowNm, setWindowNm] = useSessionState('viewer', 'rgbWindowNm', 10)
  const [brightness, setBrightness] = useSessionState('viewer', 'rgbBrightness', 1)
  const [imageUrl, setImageUrl] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)

  const { data: presets = [] } = useQuery({
    queryKey: ['rgb-presets'],
    queryFn: api.getRgbPresets,
    staleTime: Number.POSITIVE_INFINITY,
  })
  const preset = presets.find((item) => item.id === choice)
  const range: [number, number] = info.wavelengths_nm.length
    ? [info.wavelengths_nm[0], info.wavelengths_nm[info.wavelengths_nm.length - 1]]
    : [400, 1000]
  const reflectance = !!info.reflectance_scale_factor

  const request: RgbSynthesisRequest | null = useMemo(() => {
    if (choice === 'simplified') return { mode: 'simplified' }
    if (choice === 'custom') return { mode: 'wavelengths', wavelengths_nm: custom, window_nm: windowNm, brightness }
    if (!preset) return null
    return preset.mode === 'natural'
      ? { mode: 'natural', brightness }
      : { mode: 'wavelengths', wavelengths_nm: preset.wavelengths_nm ?? undefined, window_nm: windowNm, brightness }
  }, [choice, custom, windowNm, brightness, preset])
  const debouncedRequest = useDebouncedValue(request, 300)

  // The previous image stays on screen until the next one arrives; each
  // object URL is released when it is replaced or the panel closes.
  const shownUrl = useRef<string | null>(null)
  const showImage = (url: string | null) => {
    if (shownUrl.current) URL.revokeObjectURL(shownUrl.current)
    shownUrl.current = url
    setImageUrl(url)
  }
  useEffect(() => () => {
    if (shownUrl.current) URL.revokeObjectURL(shownUrl.current)
  }, [])

  useEffect(() => {
    if (!debouncedRequest) return undefined
    const controller = new AbortController()
    setLoading(true)
    setError(null)
    api
      .fetchHsiRgb(info.hsi_id, debouncedRequest, controller.signal)
      .then((blob) => showImage(URL.createObjectURL(blob)))
      .catch((err: Error) => {
        if (err.name !== 'AbortError') setError(err.message)
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
    // A rebuild under the same name changes the revision: the image is fetched again.
  }, [debouncedRequest, info.hsi_id, info.hsi_path, info.revision])

  const options = [
    ...presets.map((item) => ({ id: item.id, label: item.label })),
    { id: 'custom', label: 'Свои длины волн' },
    { id: 'simplified', label: 'Упрощённый (как в CSBS)' },
  ]
  const usesWavelengths = choice === 'custom' || preset?.mode === 'wavelengths'
  const shownNm = choice === 'custom' ? custom : preset?.wavelengths_nm ?? null

  return (
    <Stack spacing={2}>
      <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap', rowGap: 1 }}>
        {options.map((option) => (
          <Chip
            key={option.id}
            label={option.label}
            color={choice === option.id ? 'primary' : 'default'}
            variant={choice === option.id ? 'filled' : 'outlined'}
            onClick={() => setChoice(option.id)}
          />
        ))}
      </Stack>

      <Typography variant="body2" color="text.secondary">
        {choice === 'simplified'
          ? 'Старый предпросмотр CSBS: каналы 500 / 550 / 650 нм в порядке R / G / B (красный и синий переставлены) и одна растяжка по минимуму и максимуму. Оставлен для сравнения со старыми снимками.'
          : choice === 'custom'
            ? 'Каждый канал — среднее каналов куба в окне вокруг выбранной длины волны.'
            : preset?.description}
      </Typography>

      {choice === 'custom' && (
        <Stack spacing={1}>
          {CHANNELS.map((channel, index) => (
            <Stack key={channel.label} direction="row" spacing={2} sx={{ alignItems: 'center' }}>
              <Typography sx={{ width: 20, color: channel.color, fontWeight: 600 }}>{channel.label}</Typography>
              <Slider
                min={Math.ceil(range[0])}
                max={Math.floor(range[1])}
                step={1}
                value={custom[index]}
                onChange={(_event, value) =>
                  setCustom((previous) => {
                    const next: [number, number, number] = [...previous]
                    next[index] = value as number
                    return next
                  })
                }
                valueLabelDisplay="auto"
                valueLabelFormat={(value) => `${value} нм`}
                sx={{ color: channel.color }}
                aria-label={`${channel.label}, нм`}
              />
              <Typography sx={{ width: 64, textAlign: 'right' }}>{custom[index]} нм</Typography>
            </Stack>
          ))}
        </Stack>
      )}

      {choice !== 'simplified' && (
        <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} sx={{ alignItems: { sm: 'center' } }}>
          <Typography sx={{ minWidth: 120 }}>Яркость ×{brightness.toFixed(2)}</Typography>
          <Slider
            min={-2}
            max={2}
            step={0.05}
            value={Math.log2(brightness)}
            onChange={(_event, value) => setBrightness(Number((2 ** (value as number)).toFixed(3)))}
            scale={(value) => 2 ** value}
            valueLabelDisplay="auto"
            valueLabelFormat={(value) => `×${value.toFixed(2)}`}
            aria-label="Яркость"
            sx={{ maxWidth: 320 }}
          />
          <Button size="small" onClick={() => setBrightness(1)} disabled={brightness === 1}>
            ×1
          </Button>
          {usesWavelengths && (
            <TextField
              size="small"
              type="number"
              label="Окно, нм"
              value={windowNm}
              onChange={(event) => setWindowNm(Math.max(0, Math.min(100, Number(event.target.value))))}
              sx={{ width: 110 }}
            />
          )}
        </Stack>
      )}

      <Typography variant="caption" color="text.secondary" sx={{ display: renderImage ? 'none' : undefined }}>
        {choice === 'simplified'
          ? ''
          : reflectance
            ? 'Куб отражения: шкала фиксированная — отражение 1.0 (PTFE) белое, один и тот же объект одинаков на всех сканах.'
            : 'Куб без отражения: белым становится 99.5-й процентиль каждого канала (баланс по самому светлому).'}
        {shownNm && choice !== 'simplified' ? ` R ${shownNm[0]} · G ${shownNm[1]} · B ${shownNm[2]} нм, окно ${windowNm} нм.` : ''}
      </Typography>

      {loading && !renderImage && <LinearProgress />}
      {error && <Alert severity="error">{error}</Alert>}
      {renderImage ? renderImage(imageUrl, loading) : imageUrl && (
        <Stack spacing={1}>
          <Box sx={{ bgcolor: '#111', borderRadius: 2, p: 1, textAlign: 'center', opacity: loading ? 0.6 : 1 }}>
            <img src={imageUrl} alt={`Цветосинтез ${info.hsi_id}`} style={{ maxWidth: '100%', maxHeight: 560 }} />
          </Box>
          <Box>
            <Button size="small" variant="outlined" href={imageUrl} download={`${info.hsi_id}_${choice}.png`}>
              Скачать PNG
            </Button>
          </Box>
        </Stack>
      )}
    </Stack>
  )
}
