import type { CaptureFingerprint, RecordingConfig, SessionDark } from '../types/api'

/**
 * The session's valid dark (services/acquisition/sessions.py: usable_dark):
 * the current one when completed, else the one a retake (recording or
 * failed) would have replaced.
 */
export function usableDark(dark: SessionDark | null | undefined): SessionDark | null {
  if (!dark) return null
  if (dark.state === 'completed' && dark.file_path) return dark
  const previous = dark.previous
  return previous && previous.state === 'completed' && previous.file_path ? previous : null
}

/**
 * Whether a session dark can be subtracted from a scan taken with `settings`.
 * Mirrors CaptureFingerprint.matches in shared/schemas/acquisition.py (the
 * backend decides for real; this only tells the user before the scan):
 * exposure within 1 %, gain within 0.05 dB, same pixel format, binning and ROI.
 * The frame rate does not matter.
 */
export function darkMatchesSettings(dark: CaptureFingerprint, settings: RecordingConfig): boolean {
  const exposure = settings.exposure_us
  const gain = settings.gain_db ?? 0
  const binning = settings.binning ?? { horizontal: 1, vertical: 1 }
  const roi = settings.roi ?? null
  const darkRoi = dark.roi ?? null
  const sameRoi =
    roi === darkRoi ||
    (!!roi && !!darkRoi && roi.x === darkRoi.x && roi.y === darkRoi.y && roi.width === darkRoi.width && roi.height === darkRoi.height)
  return (
    Math.abs(dark.exposure_us - exposure) <= 0.01 * Math.max(dark.exposure_us, exposure) &&
    Math.abs(dark.gain_db - gain) <= 0.05 &&
    dark.pixel_format === settings.pixel_format &&
    dark.binning.horizontal === binning.horizontal &&
    dark.binning.vertical === binning.vertical &&
    sameRoi
  )
}

/** "190 мс · 6.9 дБ · 2×2" */
export function describeFingerprint(settings: CaptureFingerprint): string {
  const exposure = settings.exposure_us >= 1000 ? `${Math.round(settings.exposure_us / 1000)} мс` : `${settings.exposure_us} мкс`
  return `${exposure} · ${settings.gain_db} дБ · ${settings.binning.horizontal}×${settings.binning.vertical}`
}
