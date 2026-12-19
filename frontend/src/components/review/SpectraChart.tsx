import DownloadIcon from '@mui/icons-material/Download'
import { Alert, Box, Button, Stack, Typography, useTheme } from '@mui/material'
import { useRef, useState, type MouseEvent } from 'react'
import { useElementSize } from '../../hooks/useElementSize'
import { MONO_FONT } from '../../theme'
import { saveSpectraPng } from './saveSpectraPng'

export interface SpectrumSeries {
  id: string
  label: string
  /** Long legend for the PNG, including the position in the source cube. */
  legend?: string
  color: string
  values: number[]
  dashed?: boolean
}

// Drawn in CSS pixels at the measured width: labels stay 11 px and lines
// 2 px whatever the plot's size (a fixed viewBox shrank them to ~6 px).
const LEFT = 44
const RIGHT = 18
const TOP = 12
const AXIS = 54 // strip, wavelength labels and the unit under the plot
// One-line title row above the plot. Beside the cube image, CubeReview moves
// the image down by PLOT_OFFSET so the image and the plot frame share a top.
const HEADER = 36
const HEADER_GAP = 8
export const PLOT_OFFSET = HEADER + HEADER_GAP + TOP

// Approximate colours of the visible range for the strip under the x axis.
const SPECTRUM_STOPS: Array<[number, string]> = [
  [400, '#6d2bd9'], [450, '#2f5cff'], [490, '#1fb6d9'], [530, '#2fc67a'], [570, '#e8d63a'],
  [600, '#f08a2a'], [650, '#d9363e'], [700, '#5a1d22'], [760, '#2f3136'],
]

/** Axis maximum: 1.1 for reflectance (white = 1), else a round number above the data. */
function axisMax(values: number[], reflectance: boolean): number {
  const high = Math.max(0, ...values.filter(Number.isFinite))
  if (reflectance) return Math.max(1.1, Math.ceil(high * 10) / 10)
  if (high <= 0) return 1
  const power = 10 ** Math.floor(Math.log10(high))
  return Math.ceil(high / power) * power
}

function format(value: number, reflectance: boolean): string {
  return reflectance ? value.toFixed(2).replace('.', ',') : Math.round(value).toString()
}

/**
 * Spectra of the probe points over wavelength, with the PTFE panel as a
 * dashed reference. Below ``weakBelowNm`` the lamp gives little light and the
 * values are noisy; that band is shaded and does not set the y scale (values
 * above the axis are drawn at the top; the hover readout gives them exactly).
 * Hovering shows every value at the nearest band.
 */
export function SpectraChart({ wavelengths, series, reflectance, weakBelowNm, height = 280, plotHeight, hint, hsiId, loading, probeSize }: {
  wavelengths: number[]
  series: SpectrumSeries[]
  reflectance: boolean
  weakBelowNm?: number | null
  /** Total height in CSS px. */
  height?: number
  /** Height of the plot frame alone, to match an image beside it; overrides height. */
  plotHeight?: number
  /** Shown under the plot while nothing is hovered. */
  hint?: string
  hsiId: string
  loading: boolean
  probeSize: number
}) {
  const theme = useTheme()
  const [hover, setHover] = useState<number | null>(null)
  const [saveError, setSaveError] = useState('')
  const [saving, setSaving] = useState(false)
  const svgRef = useRef<SVGSVGElement>(null)
  const [boxRef, box] = useElementSize<HTMLDivElement>()
  const WIDTH = Math.max(280, box.width || 560)
  const HEIGHT = plotHeight != null ? TOP + plotHeight + AXIS : height
  const PLOT_BOTTOM = HEIGHT - AXIS
  if (wavelengths.length < 2) return <Alert severity="info">Для графика нужны длины волн хотя бы двух каналов.</Alert>
  const title = reflectance ? 'Спектры КСЯ' : 'Сигнал, отсчёты'
  const windowText = `Среднее в окне ${probeSize} × ${probeSize}`
  const download = async () => {
    if (!svgRef.current) return
    setSaving(true)
    setSaveError('')
    try {
      await saveSpectraPng(svgRef.current, `${title} · ${windowText}`, hsiId, series,
        theme.palette.background.paper, theme.palette.text.primary)
    } catch {
      setSaveError('Не удалось создать PNG графика.')
    } finally {
      setSaving(false)
    }
  }
  const low = wavelengths[0]
  const high = wavelengths[wavelengths.length - 1]
  const xOf = (nm: number) => LEFT + ((nm - low) / (high - low)) * (WIDTH - LEFT - RIGHT)
  // Noise in the weakly lit band must not set the scale: it is clipped at the top.
  const lit = (index: number) => !weakBelowNm || wavelengths[index] >= weakBelowNm
  const top = axisMax(series.flatMap((item) => item.values.filter((_value, index) => lit(index))), reflectance)
  const yOf = (value: number) => PLOT_BOTTOM - (Math.max(0, Math.min(value, top)) / top) * (PLOT_BOTTOM - TOP)
  const tickStep = WIDTH < 380 ? 200 : WIDTH < 720 ? 100 : 50
  const ticks = Array.from({ length: Math.floor(high / tickStep) - Math.ceil(low / tickStep) + 1 },
    (_, index) => (Math.ceil(low / tickStep) + index) * tickStep)
  const levels = reflectance ? [0, 0.5, 1].filter((value) => value <= top) : [0, top / 2, top]

  const onMove = (event: MouseEvent<SVGSVGElement>) => {
    const rect = event.currentTarget.getBoundingClientRect()
    const nm = low + (((event.clientX - rect.left) / rect.width) * WIDTH - LEFT) / (WIDTH - LEFT - RIGHT) * (high - low)
    let best = 0
    wavelengths.forEach((value, index) => {
      if (Math.abs(value - nm) < Math.abs(wavelengths[best] - nm)) best = index
    })
    setHover(nm < low - 5 || nm > high + 5 ? null : best)
  }

  const line = (values: number[]) =>
    values.map((value, index) => `${index ? 'L' : 'M'}${xOf(wavelengths[index]).toFixed(1)} ${yOf(value).toFixed(1)}`).join(' ')

  return (
    <Box ref={boxRef} sx={{ minWidth: 0 }}>
      <Stack direction="row" sx={{ alignItems: 'center', columnGap: 1, height: HEADER, mb: `${HEADER_GAP}px` }}>
        <Typography variant="subtitle2" noWrap sx={{ flex: 'none' }}>{title}</Typography>
        <Typography variant="caption" color="text.secondary" noWrap sx={{ flex: '1 1 auto', minWidth: 0 }}>{windowText}</Typography>
        <Button size="small" variant="outlined" startIcon={<DownloadIcon />} onClick={download} sx={{ flex: 'none' }}
          disabled={saving || loading || !series.length} aria-label="Скачать график PNG">PNG</Button>
      </Stack>
      {saveError && <Alert severity="error" onClose={() => setSaveError('')}>{saveError}</Alert>}
      <svg ref={svgRef} viewBox={`0 0 ${WIDTH} ${HEIGHT}`} width={WIDTH} height={HEIGHT} role="img" style={{ width: '100%', height: 'auto', display: 'block' }}
        aria-label={`Спектры: ${series.map((item) => item.label).join(', ') || 'нет точек'}`}
        onMouseMove={onMove} onMouseLeave={() => setHover(null)}>
        <defs>
          <linearGradient id="spectrum-strip" x1="0" x2="1" y1="0" y2="0">
            {SPECTRUM_STOPS.map(([nm, color]) => (
              <stop key={nm} offset={Math.max(0, Math.min(1, (nm - low) / (high - low)))} stopColor={color} />
            ))}
          </linearGradient>
        </defs>
        {weakBelowNm && weakBelowNm > low && (
          <g>
            <rect x={LEFT} y={TOP} width={xOf(weakBelowNm) - LEFT} height={PLOT_BOTTOM - TOP} fill={theme.palette.warning.main} opacity={0.1} />
            <text x={LEFT + 4} y={PLOT_BOTTOM - 6} fontSize="11" fill={theme.palette.warning.main}>мало света</text>
          </g>
        )}
        {levels.map((value) => (
          <g key={value}>
            <line x1={LEFT} x2={WIDTH - RIGHT} y1={yOf(value)} y2={yOf(value)} stroke={theme.palette.divider} />
            <text x={LEFT - 6} y={yOf(value) + 4} textAnchor="end" fontSize="11" fontFamily={MONO_FONT} fill={theme.palette.text.secondary}>
              {format(value, reflectance)}
            </text>
          </g>
        ))}
        {series.map((item) => (
          <path key={item.id} d={line(item.values)} fill="none" stroke={item.color} strokeWidth={item.dashed ? 1.5 : 2}
            strokeDasharray={item.dashed ? '5 4' : undefined} strokeLinejoin="round" />
        ))}
        {hover != null && wavelengths[hover] != null && (
          <line data-cursor="" x1={xOf(wavelengths[hover])} x2={xOf(wavelengths[hover])} y1={TOP} y2={PLOT_BOTTOM}
            stroke={theme.palette.text.secondary} strokeDasharray="3 3" />
        )}
        <rect x={LEFT} y={PLOT_BOTTOM + 6} width={WIDTH - LEFT - RIGHT} height={5} rx={2} fill="url(#spectrum-strip)" />
        {ticks.map((nm) => (
          <text key={nm} x={xOf(nm)} y={PLOT_BOTTOM + 26} textAnchor="middle" fontSize="11" fontFamily={MONO_FONT} fill={theme.palette.text.secondary}>
            {nm}
          </text>
        ))}
        <text x={WIDTH / 2} y={HEIGHT - 6} textAnchor="middle" fontSize="11" fill={theme.palette.text.secondary}>Длина волны, нм</text>
      </svg>
      <Typography component="div" sx={{ minHeight: 22, fontFamily: MONO_FONT, fontSize: 12, color: 'text.secondary',
        display: 'flex', flexWrap: 'wrap', columnGap: 1.5, overflowWrap: 'anywhere' }}>
        {hover == null || wavelengths[hover] == null ? (
          <span>{hint ?? (series.length ? 'Наведите на график, чтобы увидеть значения' : 'Нажмите на изображение, чтобы добавить точку')}</span>
        ) : (
          <>
            <span style={{ color: theme.palette.text.primary }}>{wavelengths[hover].toFixed(0)} нм</span>
            {series.map((item) => (
              <span key={item.id} style={{ color: item.color }}>{item.label} {format(item.values[hover], reflectance)}</span>
            ))}
          </>
        )}
      </Typography>
    </Box>
  )
}
