import { useCallback, useEffect, useState } from 'react'
import type { CalibrationResult } from '../types/api'

const KEY = 'csbs-calibration-profile'
const EVENT = 'csbs-calibration-profile-changed'
const DEFAULTS_VERSION_KEY = 'csbs-calibration-defaults-v1'

export function forgetCalibrationProfile(profileId: string) {
  try {
    if (localStorage.getItem(KEY) === profileId) localStorage.removeItem(KEY)
  } catch { /* Storage can be unavailable. */ }
  window.dispatchEvent(new CustomEvent(EVENT, { detail: { removed: profileId } }))
}

export function calibrationDirectionCaption(result?: Pick<CalibrationResult, 'spectral_sampling_rows' | 'wavelengths_nm'> | null): string | null {
  const rows = result?.spectral_sampling_rows, wavelengths = result?.wavelengths_nm
  if (!rows || !wavelengths || rows.length < 2 || wavelengths.length !== rows.length) return null
  const firstRow = rows[0], lastRow = rows.at(-1)!, firstNm = wavelengths[0], lastNm = wavelengths.at(-1)!
  if (![firstRow, lastRow, firstNm, lastNm].every(Number.isFinite) || firstRow === lastRow) return null
  const direction = lastRow > firstRow ? 'Длина волны растёт с Y.' : 'Длина волны уменьшается с Y.'
  return `${firstNm.toFixed(1)} нм → Y${firstRow.toFixed(3)}; ${lastNm.toFixed(1)} нм → Y${lastRow.toFixed(3)}. ${direction}`
}

export function useCalibrationProfile(fallback = 'auto') {
  const [profile, update] = useState(() => {
    try {
      const stored = localStorage.getItem(KEY)
      // Upgrade the former placeholder selection once; retain saved profiles
      // and any subsequent explicit choice of the manual spectral region.
      const value = stored === 'default' && !localStorage.getItem(DEFAULTS_VERSION_KEY) ? 'auto' : stored
      if (value !== stored && value) localStorage.setItem(KEY, value)
      localStorage.setItem(DEFAULTS_VERSION_KEY, '1')
      return value || fallback
    } catch { return fallback }
  })
  const setProfile = useCallback((value: string) => {
    update(value)
    try { localStorage.setItem(KEY, value) } catch { /* Storage can be unavailable. */ }
    window.dispatchEvent(new CustomEvent(EVENT, { detail: { value } }))
  }, [])
  useEffect(() => {
    const synchronize = (event: Event) => {
      if (event instanceof StorageEvent) {
        if (event.key === KEY) update(event.newValue || fallback)
        return
      }
      const { value, removed } = (event as CustomEvent<{ value?: string; removed?: string }>).detail
      if (value !== undefined) update(value)
      else if (removed) update((previous) => previous === removed ? fallback : previous)
    }
    window.addEventListener(EVENT, synchronize)
    window.addEventListener('storage', synchronize)
    return () => {
      window.removeEventListener(EVENT, synchronize)
      window.removeEventListener('storage', synchronize)
    }
  }, [fallback])
  return { profile, setProfile }
}
