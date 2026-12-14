import { useEffect, useState } from 'react'

const STORAGE_KEY = 'csbs-spectral-rows'
interface SpectralRows { start: number; end: number }
export function validSpectralRows(rows: SpectralRows) {
  return Number.isInteger(rows.start) && Number.isInteger(rows.end)
    && rows.start >= 0 && rows.end > rows.start
}

// These rows are in the captured frame, after sensor ROI and binning.
export function useSpectralRows() {
  const [rows, setRows] = useState<SpectralRows>(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? 'null')
      if (saved && validSpectralRows(saved)) return saved
    } catch { /* Use the established build defaults. */ }
    return { start: 539, end: 659 }
  })
  useEffect(() => {
    if (validSpectralRows(rows)) {
      try { localStorage.setItem(STORAGE_KEY, JSON.stringify(rows)) } catch { /* Storage unavailable. */ }
    }
  }, [rows])
  return { rows, setRows, valid: validSpectralRows(rows) }
}
