export const DEFAULT_CAPTURE_MODE = '2048x1536@60'

export const RECORDING_FPS_MODES = [
  { id: '2048x1536@30', label: '30 fps' },
  { id: '2048x1536@40', label: '40 fps' },
  { id: '2048x1536@60', label: '60 fps' },
  { id: '2048x1536@120', label: '120 fps' },
] as const

export const CAPTURE_MODES = RECORDING_FPS_MODES

export const PIXEL_FORMAT_OPTIONS = [
  { id: 'mono8', label: '8-bit (MJPEG AVI)' },
  { id: 'mono16', label: '16-bit (AVI → PNG для сборки ГСИ)' },
] as const

export const DEFAULT_PIXEL_FORMAT = 'mono8' as const

// Slider scans: 16-bit keeps all 12 sensor bits losslessly; 8-bit MJPEG is
// lossy and quantises dim bands to a few levels.
export const SCAN_DEFAULT_PIXEL_FORMAT = 'mono16' as const

export function fpsFromMode(mode: string): number {
  const match = mode.match(/@(\d+(?:\.\d+)?)$/)
  return match ? Number(match[1]) : 60
}

export const DEFAULT_BINNING = { horizontal: 1, vertical: 1 } as const

// Built-in calibration profiles exist for these two only (main's pages).
export const BINNING_OPTIONS = [
  { id: '1x1', horizontal: 1, vertical: 1, label: '1×1 (без биннинга)' },
  { id: '2x2', horizontal: 2, vertical: 2, label: '2×2 (4 пикселя → 1)' },
] as const

// Slider scans use the laser calibration, valid for any binning.
export const SCAN_BINNING_OPTIONS = [
  { id: '1x1', horizontal: 1, vertical: 1, label: '1×1 (без биннинга)' },
  { id: '1x2', horizontal: 1, vertical: 2, label: '1×2 (спектр ×2, ширина 2048)' },
  { id: '2x2', horizontal: 2, vertical: 2, label: '2×2 (4 пикселя → 1)' },
] as const

// Sensor (full-res) coordinates. Fallback only: with a spectral calibration
// the Capture page uses the calibration's recommended ROI instead.
export const DEFAULT_ROI = {
  x: 0,
  y: 1054,
  width: 2048,
  height: 240,
}
