import { Box, Button, Chip, Slider, Stack, ToggleButton, ToggleButtonGroup, Typography, useTheme } from '@mui/material'
import { useQueries } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { api } from '../../api/client'
import { useElementSize } from '../../hooks/useElementSize'
import { useSessionState } from '../../hooks/useSessionState'
import type { HsiReview } from '../../types/api'
import { RgbComposer } from '../RgbComposer'
import { CubeImage, type ProbePoint } from './CubeImage'
import { ReviewSections } from './ReviewSections'
import { SpectraChart, type SpectrumSeries } from './SpectraChart'

// Bright rings on the cube image (any theme: they sit on the picture). None
// relies on red/green alone, and all stay apart from the PTFE grey.
const IMAGE_COLORS = ['#ff8a4c', '#4cc3ff', '#c58cff', '#ffd34c', '#4cdf9a', '#ff6fae']
// The same hues, darker, for lines on the light theme's white chart.
const LIGHT_CHART_COLORS = ['#d4561a', '#0a85c2', '#8a4fd6', '#a87a00', '#138a57', '#cf2f74']
// Mean over (2r+1) x (2r+1) pixels around a click (services/hsi/quality.py: point_spectrum).
const PROBE_RADIUS = 1

// Container widths (CSS px of the space the review really has).
const SIDE_BY_SIDE = 620 // image and chart next to each other
const CHECKS_BESIDE = 1180 // «Как получен куб» as a third column

/**
 * The cube workspace, the same in «Просмотр» (pages/ViewerPage) and step 9
 * of «Скан»: a toolbar (colour or band), the image fitted to the window
 * height with the PTFE lines and probe points, the spectra next to it, and
 * where the cube came from — beside them when there is room, else below.
 * Layout follows the measured width of the workspace, not the window.
 */
export function CubeReview({ review, actions }: { review: HsiReview; actions?: ReactNode }) {
  const theme = useTheme()
  const [rootRef, root] = useElementSize<HTMLDivElement>()
  const info = review.hsi
  const [mode, setMode] = useSessionState<'colour' | 'band'>('review', 'mode', 'colour')
  const [bandIndex, setBandIndex] = useSessionState('review', `band:${info.hsi_id}`, Math.floor(info.bands / 2))
  // Points belong to one build of the cube: a rebuild under the same name
  // (new revision) starts with none, so no old value is plotted under new units.
  const revision = info.revision ?? ''
  const [points, setPoints] = useSessionState<ProbePoint[]>('review', `points:${info.hsi_id}:${revision}`, [])
  const reflectance = !!info.reflectance_scale_factor
  const unit = reflectance ? 'reflectance' : 'counts'
  const chartColor = (id: number) => (theme.palette.mode === 'light' ? LIGHT_CHART_COLORS : IMAGE_COLORS)[id - 1]

  // Each point keeps its number and colour until removed; when all are in
  // use, a click on the image adds nothing (the operator removes one first).
  const addPoint = (x: number, y: number) => setPoints((previous) => {
    if (previous.some((point) => point.x === x && point.y === y)) return previous
    const id = Array.from({ length: IMAGE_COLORS.length }, (_, index) => index + 1)
      .find((candidate) => !previous.some((point) => point.id === candidate))
    if (id == null) return previous
    return [...previous, { id, x, y, color: IMAGE_COLORS[id - 1] }]
  })
  const full = points.length >= IMAGE_COLORS.length

  const spectra = useQueries({
    queries: points.map((point) => ({
      queryKey: ['hsi-spectrum', info.hsi_id, revision, point.x, point.y, PROBE_RADIUS],
      queryFn: () => api.getHsiSpectrum(info.hsi_id, point.x, point.y, PROBE_RADIUS),
      staleTime: Number.POSITIVE_INFINITY,
    })),
  })
  // A response read from another build (or in other units) is never plotted.
  const current = (index: number) => {
    const data = spectra[index]?.data
    if (!data || data.unit !== unit || (data.revision && revision && data.revision !== revision)) return undefined
    return data.mean.length === info.wavelengths_nm.length ? data : undefined
  }
  const series: SpectrumSeries[] = []
  if (review.ptfe_spectrum) {
    series.push({ id: 'ptfe', label: 'PTFE', color: theme.palette.text.secondary, values: review.ptfe_spectrum, dashed: true })
  }
  points.forEach((point, index) => {
    const data = current(index)
    if (data) series.push({ id: String(point.id), label: String(point.id), color: chartColor(point.id), values: data.mean })
  })

  const sideBySide = root.width >= SIDE_BY_SIDE
  const checksBeside = root.width >= CHECKS_BESIDE
  // Fitted to the window height when image and chart share a row; the width
  // follows the cube's aspect ratio.
  const imageMaxHeight = sideBySide ? 'max(320px, calc(100vh - 250px))' : 'min(70vh, 640px)'

  const image = (src: string | null, loading: boolean) => (
    <CubeImage src={src} alt={`${info.hsi_id}: ${mode === 'colour' ? 'цвет' : `канал ${bandIndex + 1}`}`}
      lines={info.height} samples={info.width} ptfeLines={review.ptfe_lines} points={points} onPick={addPoint}
      dimmed={loading} maxHeight={imageMaxHeight} />
  )
  const shownBand = Math.min(Math.max(0, bandIndex), Math.max(0, info.bands - 1))
  const bandSrc = `${api.hsiBandUrl(info.hsi_id, shownBand)}?source=${encodeURIComponent(info.hsi_path)}&rev=${encodeURIComponent(revision)}`

  const modeSwitch = (
    <ToggleButtonGroup size="small" exclusive value={mode} onChange={(_event, value) => value && setMode(value)}
      aria-label="Изображение куба" sx={{ height: 40 }}>
      <ToggleButton value="colour" sx={{ px: 1.75 }}>Цвет</ToggleButton>
      <ToggleButton value="band" sx={{ px: 1.75 }}>Канал</ToggleButton>
    </ToggleButtonGroup>
  )

  const viewer = mode === 'colour' ? (
    <RgbComposer key={info.hsi_id} info={info} renderImage={image} leading={modeSwitch} />
  ) : (
    <Stack spacing={1.5}>
      <Stack direction="row" spacing={1.5} useFlexGap sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 1 }}>
        {modeSwitch}
        <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center', flex: '1 1 280px', maxWidth: 520 }}>
          <Slider size="small" min={0} max={Math.max(0, info.bands - 1)} value={shownBand}
            onChange={(_event, value) => setBandIndex(value as number)} aria-label="Канал"
            aria-valuetext={`${info.wavelengths_nm[shownBand]?.toFixed(1) ?? ''} нм`} />
          <Typography variant="body2" sx={{ flex: 'none', minWidth: 118, textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>
            {info.wavelengths_nm[shownBand] != null ? `${info.wavelengths_nm[shownBand].toFixed(1)} нм` : ''}
            <Box component="span" sx={{ color: 'text.secondary' }}> · {shownBand + 1}/{info.bands}</Box>
          </Typography>
        </Stack>
      </Stack>
      <Typography variant="caption" color="text.secondary">Яркость растянута между 1-м и 99-м процентилем канала.</Typography>
      {image(bandSrc, false)}
    </Stack>
  )

  const chart = (
    <Box sx={{ minWidth: 0 }}>
      <Stack direction="row" sx={{ alignItems: 'baseline', mb: 1, columnGap: 1, flexWrap: 'wrap' }}>
        <Typography variant="subtitle2" sx={{ flex: 1 }}>{reflectance ? 'Отражение' : 'Сигнал, отсчёты'}</Typography>
        <Typography variant="caption" color="text.secondary">точка — среднее {2 * PROBE_RADIUS + 1} × {2 * PROBE_RADIUS + 1} пикселя</Typography>
      </Stack>
      <SpectraChart wavelengths={info.wavelengths_nm} series={series} reflectance={reflectance}
        weakBelowNm={review.ptfe_window_nm?.[0]} height={sideBySide ? 300 : 260}
        hint={points.length ? (full ? 'Все 6 точек заняты: уберите одну, чтобы добавить новую' : undefined)
          : 'Укажите точку на изображении — здесь появится её спектр'} />
      {points.length > 0 && (
        <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap', mt: 1.5, alignItems: 'center' }}>
          {points.map((point, index) => (
            <Chip key={point.id} size="small" variant="outlined"
              icon={<Box component="span" sx={{ width: 8, height: 8, borderRadius: '50%', bgcolor: chartColor(point.id), ml: '8px !important' }} />}
              label={`${point.id} · ${point.x}, ${point.y}${spectra[index]?.isError ? ' · ошибка' : ''}`}
              onDelete={() => setPoints((previous) => previous.filter((item) => item.id !== point.id))}
              aria-label={`Точка ${point.id}: ${point.x}, ${point.y}. Delete — убрать`} />
          ))}
          <Button size="small" color="inherit" onClick={() => setPoints([])} sx={{ color: 'text.secondary' }}>Убрать все</Button>
        </Stack>
      )}
      <Typography variant="caption" color="text.secondary" component="p" sx={{ mt: 1.5 }}>
        На изображении сверху вниз — вдоль прохода слайдера, слева направо — вдоль щели.
      </Typography>
      {actions && <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap', mt: 2 }}>{actions}</Stack>}
    </Box>
  )

  const checks = (
    <Box component="section" aria-label="Как получен куб" sx={{ minWidth: 0 }}>
      <Typography variant="subtitle2" sx={{ mb: 0.25 }}>Как получен куб</Typography>
      <ReviewSections sections={review.sections} columns={!checksBeside && root.width >= 640 ? 2 : 1} />
    </Box>
  )

  return (
    <Box ref={rootRef} sx={{ display: 'flex', gap: 3, alignItems: 'flex-start', flexDirection: checksBeside ? 'row' : 'column', minWidth: 0 }}>
      <Box sx={{ display: 'flex', flexDirection: sideBySide ? 'row' : 'column', gap: 3, flex: '1 1 auto', minWidth: 0, width: '100%',
        alignItems: 'flex-start' }}>
        <Box sx={{ flex: sideBySide ? '0 1 auto' : 'none', minWidth: 0, maxWidth: sideBySide ? '58%' : '100%' }}>{viewer}</Box>
        {/* Stays in view while a tall image scrolls. */}
        <Box sx={{ flex: '1 1 300px', minWidth: 0, width: sideBySide ? undefined : '100%', position: sideBySide ? 'sticky' : 'static', top: 16,
          pt: sideBySide ? 7 : 0 }}>
          {chart}
        </Box>
      </Box>
      <Box sx={checksBeside
        ? { flex: '0 0 300px', borderLeft: `1px solid ${theme.palette.divider}`, pl: 3, alignSelf: 'stretch' }
        : { width: '100%', borderTop: `1px solid ${theme.palette.divider}`, pt: 2 }}>
        {checks}
      </Box>
    </Box>
  )
}
