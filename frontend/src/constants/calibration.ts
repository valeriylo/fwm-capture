import type { CalibrationProfile, SpectralCalibration } from '../types/api'

/**
 * The calibration directory that holds this rig's laser spectral calibration
 * (backend: services/calibration/device_import.py, LASER_CALIBRATED_PROFILE).
 *
 * The same id has a second meaning in a build request: "the recording's own
 * wavelength grid, optionally with Y rows set by hand"
 * (services/hsi/service.py, HSIBuilderAdapter._select_calibration). The UI
 * never shows the id itself: it shows one of the labels below, so the two
 * meanings are not confused with each other or with the built-in
 * default_1x1 / default_2x2 profiles (another rig's rows).
 */
export const RIG_CALIBRATION_PROFILE = 'default'

export const RIG_CALIBRATION_LABEL = 'Калибровка установки (лазер)'
export const MANUAL_ROWS_LABEL = 'Из записи, строки Y вручную'

export function rigLaserCalibration(profiles: CalibrationProfile[] | undefined): SpectralCalibration | null {
  return profiles?.find((profile) => profile.name === RIG_CALIBRATION_PROFILE)?.spectral ?? null
}

/** "лазер 532 нм · 14.12.2026" from a laser calibration, for status lines. */
export function describeLaserCalibration(spectral: SpectralCalibration): string {
  // A line seen in the n-th diffraction order sits at n × λ: 532 nm in the
  // 2nd order is recorded as 1064 nm.
  const line = spectral.lines.find((item) => item.used_in_fit && item.order !== 0 && (item.wavelength_nm ?? 0) > 0)
  const laser = line ? line.wavelength_nm! / Math.abs(line.order) : null
  const date = spectral.created_at ? new Date(spectral.created_at) : null
  const parts = [laser ? `лазер ${laser.toFixed(0)} нм` : 'лазер']
  if (date && !Number.isNaN(date.getTime())) parts.push(date.toLocaleDateString('ru-RU'))
  return parts.join(' · ')
}

/** Label of a calibration profile in lists (CalibrationPage). */
export function calibrationProfileLabel(profile: CalibrationProfile): string {
  if (profile.name === RIG_CALIBRATION_PROFILE) {
    return profile.display_name ?? (profile.spectral ? RIG_CALIBRATION_LABEL : 'Базовый профиль')
  }
  return profile.display_name ?? profile.name
}
