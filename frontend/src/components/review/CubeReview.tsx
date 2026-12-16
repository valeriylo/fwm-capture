import { Box, Button, Chip, Slider, Stack, ToggleButton, ToggleButtonGroup, Typography, useTheme } from '@mui/material'
import { useQueries } from '@tanstack/react-query'
import { api } from '../../api/client'
import { useSessionState } from '../../hooks/useSessionState'
import type { HsiReview } from '../../types/api'
import { RgbComposer } from '../RgbComposer'
import { CubeImage, type ProbePoint } from './CubeImage'
import { SpectraChart, type SpectrumSeries } from './SpectraChart'

// Distinct on the dark background and apart from the PTFE grey; none relies on red/green alone.
const POINT_COLORS = ['#ff8a4c', '#4cc3ff', '#c58cff', '#ffd34c', '#4cdf9a', '#ff6fae']
// Mean over (2r+1) x (2r+1) pixels around a click (services/hsi/quality.py: point_spectrum).
const PROBE_RADIUS = 1

/**
 * The cube itself: colour or single-band image with the PTFE lines, probe
 * points picked by clicking, and their spectra against the panel's.
 * Used by «Просмотр» (pages/ViewerPage) and step 9 of «Скан».
 */
export function CubeReview({ review }: { review: HsiReview }) {
  const theme = useTheme()
  const info = review.hsi
  const [mode, setMode] = useSessionState<'colour' | 'band'>('review', 'mode', 'colour')
  const [bandIndex, setBandIndex] = useSessionState('review', `band:${info.hsi_id}`, Math.floor(info.bands / 2))
  const [points, setPoints] = useSessionState<ProbePoint[]>('review', `points:${info.hsi_id}`, [])
  const reflectance = !!info.reflectance_scale_factor

  const addPoint = (x: number, y: number) => setPoints((previous) => {
    const kept = previous.slice(-(POINT_COLORS.length - 1))
    const color = POINT_COLORS.find((candidate) => !kept.some((point) => point.color === candidate)) ?? POINT_COLORS[0]
    const id = Math.max(0, ...previous.map((point) => point.id)) + 1
    return [...kept, { id, x, y, color }]
  })

  const spectra = useQueries({
    queries: points.map((point) => ({
      queryKey: ['hsi-spectrum', info.hsi_id, info.hsi_path, point.x, point.y, PROBE_RADIUS],
      queryFn: () => api.getHsiSpectrum(info.hsi_id, point.x, point.y, PROBE_RADIUS),
      staleTime: Number.POSITIVE_INFINITY,
    })),
  })
  const series: SpectrumSeries[] = []
  if (review.ptfe_spectrum) {
    series.push({ id: 'ptfe', label: 'PTFE', color: theme.palette.text.secondary, values: review.ptfe_spectrum, dashed: true })
  }
  points.forEach((point, index) => {
    const data = spectra[index]?.data
    if (data) series.push({ id: String(point.id), label: `${index + 1}`, color: point.color, values: data.mean })
  })

  const image = (src: string | null, loading: boolean) => (
    <CubeImage src={src} alt={`${info.hsi_id}: ${mode === 'colour' ? 'цвет' : `канал ${bandIndex + 1}`}`}
      lines={info.height} samples={info.width} ptfeLines={review.ptfe_lines} points={points} onPick={addPoint} dimmed={loading} />
  )
  const bandSrc = `${api.hsiBandUrl(info.hsi_id, bandIndex)}?source=${encodeURIComponent(info.hsi_path)}`

  return (
    <Stack spacing={2}>
      <ToggleButtonGroup size="small" exclusive value={mode} onChange={(_event, value) => value && setMode(value)}
        aria-label="Изображение куба" sx={{ alignSelf: 'flex-start' }}>
        <ToggleButton value="colour" sx={{ px: 1.5 }}>Цвет</ToggleButton>
        <ToggleButton value="band" sx={{ px: 1.5 }}>Канал</ToggleButton>
      </ToggleButtonGroup>
      <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 3, alignItems: 'flex-start' }}>
        <Box sx={{ flex: '1 1 340px', maxWidth: 560, minWidth: 0 }}>
          {mode === 'colour' ? (
            <RgbComposer key={info.hsi_id} info={info} renderImage={image} />
          ) : (
            <Stack spacing={1.5}>
              <Stack direction="row" spacing={2} sx={{ alignItems: 'center' }}>
                <Slider min={0} max={Math.max(0, info.bands - 1)} value={Math.min(bandIndex, info.bands - 1)}
                  onChange={(_event, value) => setBandIndex(value as number)} aria-label="Канал" />
                <Typography sx={{ minWidth: 140, textAlign: 'right', fontSize: 13 }}>
                  {info.wavelengths_nm[bandIndex] != null ? `${info.wavelengths_nm[bandIndex].toFixed(1)} нм` : ''} · {bandIndex + 1}/{info.bands}
                </Typography>
              </Stack>
              <Typography variant="caption" color="text.secondary">Яркость растянута между 1-м и 99-м процентилем канала.</Typography>
              {image(bandSrc, false)}
            </Stack>
          )}
          <Typography variant="caption" color="text.secondary" component="p" sx={{ mt: 1 }}>
            Сверху вниз — вдоль прохода слайдера, слева направо — вдоль щели.
          </Typography>
        </Box>
        {/* Stays in view while the (tall) image scrolls. */}
        <Box sx={{ flex: '1 1 340px', minWidth: 0, position: { md: 'sticky' }, top: { md: 16 } }}>
          <Stack direction="row" sx={{ alignItems: 'baseline', mb: 1 }}>
            <Typography variant="subtitle2" sx={{ flex: 1 }}>{reflectance ? 'Отражение' : 'Сигнал, отсчёты'}</Typography>
            <Typography variant="caption" color="text.secondary">точка = среднее {2 * PROBE_RADIUS + 1} × {2 * PROBE_RADIUS + 1}</Typography>
          </Stack>
          <SpectraChart wavelengths={info.wavelengths_nm} series={series} reflectance={reflectance}
            weakBelowNm={review.ptfe_window_nm?.[0]} />
          {points.length > 0 && (
            <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap', rowGap: 1, mt: 1.5, alignItems: 'center' }}>
              {points.map((point, index) => (
                <Chip key={point.id} size="small" variant="outlined"
                  icon={<Box component="span" sx={{ width: 8, height: 8, borderRadius: '50%', bgcolor: point.color, ml: '8px !important' }} />}
                  label={`${index + 1} · ${point.x}, ${point.y}${spectra[index]?.isError ? ' · ошибка' : ''}`}
                  onDelete={() => setPoints((previous) => previous.filter((item) => item.id !== point.id))} />
              ))}
              <Button size="small" onClick={() => setPoints([])}>Очистить</Button>
            </Stack>
          )}
        </Box>
      </Box>
    </Stack>
  )
}
