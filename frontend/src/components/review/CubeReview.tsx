import RotateRightIcon from '@mui/icons-material/RotateRight'
import { Box, Button, Slider, Stack, ToggleButton, ToggleButtonGroup, Typography, useTheme } from '@mui/material'
import { useQueries } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { api } from '../../api/client'
import { useElementSize } from '../../hooks/useElementSize'
import { useSessionState } from '../../hooks/useSessionState'
import type { HsiReview } from '../../types/api'
import { RgbComposer } from '../RgbComposer'
import { CubeImage, type ProbePoint } from './CubeImage'
import { ProbeList } from './ProbeList'
import { ReviewSections } from './ReviewSections'
import { PLOT_OFFSET, SpectraChart, type SpectrumSeries } from './SpectraChart'

// Bright rings on the cube image and matching dark strokes on a white chart.
const IMAGE_COLORS = ['#ff8a4c', '#4cc3ff', '#c58cff', '#ffd34c', '#4cdf9a', '#ff6fae']
const LIGHT_CHART_COLORS = ['#d4561a', '#0a85c2', '#8a4fd6', '#a87a00', '#138a57', '#cf2f74']
const PROBE_RADIUS = 1
// Beside the image the plot frame takes the image's height, but no less.
const MIN_PLOT_HEIGHT = 200
const PASS_DIRECTION = ['↓', '←', '↑', '→']
const SLIT_DIRECTION = ['→', '↓', '←', '↑']

/**
 * One workspace for the last scan step and the archive. Only the view rotates.
 * `toolbarAction` ends the toolbar row, always in view; `actions` follow the spectra.
 */
export function CubeReview({ review, actions, toolbarAction }: { review: HsiReview; actions?: ReactNode; toolbarAction?: ReactNode }) {
  const theme = useTheme()
  const [rootRef, root] = useElementSize<HTMLDivElement>()
  const [imageRef, image] = useElementSize<HTMLDivElement>()
  const info = review.hsi
  const [mode, setMode] = useSessionState<'colour' | 'band'>('review', 'mode', 'colour')
  const [bandIndex, setBandIndex] = useSessionState('review', `band:${info.hsi_id}`, Math.floor(info.bands / 2))
  // A rebuild under the same name starts with no probes and no previous image.
  const revision = info.revision ?? ''
  const cubeKey = `${info.hsi_id}:${revision}`
  const [points, setPoints] = useSessionState<ProbePoint[]>('review', `points:${cubeKey}`, [])
  const [rotation, setRotation] = useSessionState('review', `rotation:${cubeKey}`, 0)
  const reflectance = !!info.reflectance_scale_factor
  const unit = reflectance ? 'reflectance' : 'counts'
  const chartColor = (id: number) => (theme.palette.mode === 'light' ? LIGHT_CHART_COLORS : IMAGE_COLORS)[id - 1]

  // Keep each number and colour until removed, even after deleting a neighbour.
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
  // Never plot a response read from another build or in other units.
  const current = (index: number) => {
    const data = spectra[index]?.data
    if (!data || data.unit !== unit || (data.revision && revision && data.revision !== revision)) return undefined
    return data.mean.length === info.wavelengths_nm.length ? data : undefined
  }
  const series: SpectrumSeries[] = []
  if (review.ptfe_spectrum) {
    series.push({ id: 'ptfe', label: 'Белый эталон', color: theme.palette.text.secondary, values: review.ptfe_spectrum, dashed: true })
  }
  points.forEach((point, index) => {
    const data = current(index)
    const label = point.name ? `${point.id} · ${point.name}` : `Точка ${point.id}`
    if (data) series.push({ id: String(point.id), label, legend: `${label}  (${point.x}, ${point.y})`,
      color: chartColor(point.id), values: data.mean })
  })

  const aspect = rotation % 180 ? info.height / info.width : info.width / info.height
  // The chart gets the space a tall/narrow raster leaves free. Avoid a small
  // landscape thumbnail next to a narrow chart by stacking on short widths.
  const sideBySide = root.width >= (aspect > 1.2 ? 820 : 680)
  const imageWidth = `min(${sideBySide ? (aspect > 1.2 ? '48%' : '44%') : '100%'}, calc(clamp(320px, 60vh, 780px) * ${aspect}))`
  const shownBand = Math.min(Math.max(0, bandIndex), Math.max(0, info.bands - 1))
  const bandSrc = `${api.hsiBandUrl(info.hsi_id, shownBand)}?source=${encodeURIComponent(info.hsi_path)}&rev=${encodeURIComponent(revision)}`
  const modeSwitch = (
    <>
      <ToggleButtonGroup size="small" exclusive value={mode} onChange={(_event, value) => value && setMode(value)}
        aria-label="Изображение куба" sx={{ height: 40 }}>
        <ToggleButton value="colour" sx={{ px: 1.75 }}>Цвет</ToggleButton>
        <ToggleButton value="band" sx={{ px: 1.75 }}>Канал</ToggleButton>
      </ToggleButtonGroup>
      <Button color="inherit" variant="outlined" size="small" startIcon={<RotateRightIcon />}
        sx={{ height: 40, minWidth: 84, borderColor: 'divider', fontVariantNumeric: 'tabular-nums' }}
        aria-label="Повернуть ГСИ на 90°" title="Повернуть на 90° по часовой стрелке. Файл куба не изменится."
        onClick={() => setRotation((angle) => (angle + 90) % 360)}>{rotation}°</Button>
    </>
  )

  const workspace = (src: string | null, loading: boolean) => (
    <Box sx={{ display: 'flex', alignItems: sideBySide ? 'flex-start' : 'center', flexDirection: sideBySide ? 'row' : 'column',
      gap: sideBySide ? 3 : 1.5, minWidth: 0 }}>
      {/* Side by side, the image starts and ends with the plot frame. */}
      <Box sx={{ width: imageWidth, flex: 'none', pt: sideBySide ? `${PLOT_OFFSET}px` : 0 }}>
        <Box ref={imageRef}>
          <CubeImage src={src} alt={`${info.hsi_id}: ${mode === 'colour' ? 'цвет' : `канал ${shownBand + 1}`}`}
            lines={info.height} samples={info.width} ptfeLines={review.ptfe_lines} whiteRoi={review.white_roi}
            points={points} onPick={addPoint} dimmed={loading} rotation={rotation} />
        </Box>
        <Stack direction="row" spacing={1.5} useFlexGap sx={{ mt: 0.75, justifyContent: 'center', flexWrap: 'wrap' }}>
          <Typography variant="caption" color="text.secondary">
            Проход {PASS_DIRECTION[rotation / 90]} · Щель {SLIT_DIRECTION[rotation / 90]}
          </Typography>
          {review.white_roi?.mask && <Typography variant="caption" color="text.secondary">
            <Box component="span" sx={{ display: 'inline-block', width: 9, height: 9, bgcolor: '#8189ff', mr: 0.5 }} />
            Маска эталона
          </Typography>}
        </Stack>
      </Box>
      <Box sx={{ minWidth: 0, flex: sideBySide ? 1 : 'none', width: sideBySide ? undefined : '100%' }}>
        <SpectraChart wavelengths={info.wavelengths_nm} series={series} reflectance={reflectance}
          weakBelowNm={review.ptfe_window_nm?.[0]} height={root.width >= 1024 ? 330 : 270}
          plotHeight={sideBySide ? Math.max(MIN_PLOT_HEIGHT, image.height) : undefined}
          hsiId={info.hsi_id} loading={points.some((_, index) => !current(index))} probeSize={2 * PROBE_RADIUS + 1}
          hint={points.length ? (full ? 'Все 6 точек заняты. Уберите одну, чтобы добавить новую.' : undefined)
            : 'Укажите точку на изображении, чтобы увидеть её спектр.'} />
        {review.ptfe_spectrum && (
          <Typography component="div" variant="caption" sx={{ display: 'flex', gap: 1, alignItems: 'center', color: 'text.secondary' }}>
            <Box component="span" sx={{ width: 22, borderTop: '2px dashed' }} />Белый эталон
          </Typography>
        )}
        {points.length > 0 && <ProbeList key={cubeKey} points={points} setPoints={setPoints} chartColor={chartColor}
          errors={spectra.map((query, index) => !query.isPending && !current(index))} />}
        {actions && <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap', mt: 2 }}>{actions}</Stack>}
      </Box>
    </Box>
  )

  return (
    <Box ref={rootRef} sx={{ minWidth: 0 }}>
      {mode === 'colour' ? (
        <RgbComposer key={cubeKey} info={info} renderImage={workspace} leading={modeSwitch} trailing={toolbarAction} />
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
            {toolbarAction && <Box sx={{ ml: 'auto' }}>{toolbarAction}</Box>}
          </Stack>
          <Typography variant="caption" color="text.secondary">Яркость растянута между 1-м и 99-м процентилем канала.</Typography>
          {workspace(bandSrc, false)}
        </Stack>
      )}
      <Box component="section" aria-label="Как получен куб" sx={{ mt: 2.5 }}>
        <Typography variant="subtitle2" sx={{ mb: 1 }}>Как получен куб</Typography>
        <ReviewSections sections={review.sections} width={root.width} />
      </Box>
    </Box>
  )
}
