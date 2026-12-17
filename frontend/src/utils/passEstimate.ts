import type { RecordingConfig } from '../types/api'

export const numberRu = (value: number, digits = 1) =>
  value.toLocaleString('ru-RU', { maximumFractionDigits: digits })

export const distanceLabel = (mm: number) =>
  mm < 10 ? `${numberRu(mm, 2)} мм` : `${numberRu(mm / 10)} см`

export function timeLabel(seconds: number) {
  const total = Math.round(seconds)
  if (!total) return '< 1 с'
  return total < 60 ? `${total} с` : `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`
}

export function speedLabel(distanceMm: number, seconds: number) {
  return `${numberRu(distanceMm / seconds, 2)} мм/с`
}

/** ENVI uint16 payload, excluding raw frames, preview, extra products and disk overhead. */
export function cubeSize(camera: RecordingConfig, lines: number, bands: number) {
  const columns = Math.floor((camera.roi?.width ?? 2048) / (camera.binning?.horizontal || 1))
  const bytes = columns * lines * bands * 2
  return bytes >= 2 ** 30 ? `${numberRu(bytes / 2 ** 30, 2)} ГБ` : `${numberRu(bytes / 2 ** 20, 0)} МБ`
}
