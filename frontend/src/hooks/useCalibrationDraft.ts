import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback } from 'react'
import type { Dispatch, SetStateAction } from 'react'
import type { CalibrationDirectionChoice, CalibrationModelChoice, CalibrationMeasurement, CalibrationReference, CalibrationRegion, CalibrationResult, RestoredCalibrationMeasurements } from '../types/api'

export interface CalibrationDraft {
  objectId: string
  exposure: number
  gain: number
  pixelFormat: string
  binningId: string
  frame: { width: number; height: number }
  region: CalibrationRegion
  searchRegion: Pick<CalibrationRegion, 'y_start' | 'y_end'>
  searchConfirmed: boolean
  minimum: number
  maximum: number
  channels: number
  direction: CalibrationDirectionChoice
  model: CalibrationModelChoice
  useDerivative: boolean
  usePeaks: boolean
  measurements: CalibrationMeasurement[]
  result: CalibrationResult | null
  name: string
  saved: string | null
  error: string | null
  pending: boolean
}

const KEY = ['calibration-draft']
const initial: CalibrationDraft = {
  objectId: '', exposure: 15000, gain: 20, pixelFormat: 'mono8', binningId: '2x2',
  frame: { width: 0, height: 0 }, region: { x_start: 0, x_end: 0, y_start: 539, y_end: 659 },
  searchRegion: { y_start: 539, y_end: 659 }, searchConfirmed: false,
  minimum: 400, maximum: 1000, channels: 120, direction: 'auto', model: 'auto', useDerivative: true, usePeaks: true, measurements: [], result: null,
  name: 'Калибровка', saved: null, error: null, pending: false,
}

export function calibrationSignature(draft: CalibrationDraft) {
  return JSON.stringify({ ids: draft.measurements.map((item) => item.measurement_id),
    minimum: draft.minimum, maximum: draft.maximum, channels: draft.channels, direction: draft.direction ?? 'auto',
    model: draft.model ?? 'auto', useDerivative: draft.useDerivative ?? true,
    searchRegion: draft.searchRegion, usePeaks: draft.usePeaks ?? true })
}

export function reconcileCalibrationReferences(draft: CalibrationDraft, references: CalibrationReference[]): CalibrationDraft {
  let removed = false, renamed = false
  const measurements = draft.measurements.flatMap((measurement) => {
    const reference = references.find((item) => item.id === measurement.object_id)
    if (!reference) { removed = true; return [] }
    if (reference.label === measurement.label) return [measurement]
    renamed = true
    return [{ ...measurement, label: reference.label }]
  })
  const objectId = references.some((item) => item.id === draft.objectId) ? draft.objectId : references[0]?.id ?? ''
  if (!removed && !renamed && objectId === draft.objectId) return draft
  return { ...draft, objectId, measurements,
    ...(removed ? { result: null, saved: null, error: 'Эталон удалён. Его измерения исключены; повторите расчёт.' } : {}) }
}

export function updateSavedCalibrationProfile(draft: CalibrationDraft, profileId: string, displayName?: string): CalibrationDraft {
  if (draft.saved !== profileId) return draft
  // Removing a saved copy does not discard the computed result in this session.
  return displayName === undefined ? { ...draft, saved: null } : { ...draft, name: displayName }
}

export function restoreCalibrationDraft(draft: CalibrationDraft, restored: RestoredCalibrationMeasurements): CalibrationDraft {
  if (draft.measurements.length) return draft
  const last = restored.measurements.at(-1)!
  const binningId = `${last.settings.binning.horizontal}x${last.settings.binning.vertical}`
  return { ...draft, measurements: restored.measurements, objectId: last.object_id,
    frame: { width: last.frame_width, height: last.frame_height }, region: last.region,
    exposure: last.settings.exposure_us ?? 15000, gain: last.settings.gain_db ?? 20,
    pixelFormat: last.settings.pixel_format, binningId, searchRegion: restored.search_region, searchConfirmed: true,
    minimum: restored.minimum_nm, maximum: restored.maximum_nm, channels: restored.channels,
    direction: restored.direction, model: restored.model, useDerivative: restored.use_derivative,
    usePeaks: restored.use_peaks, result: null, saved: null, name: 'Калибровка', error: null }
}

export function useCalibrationDraft() {
  const client = useQueryClient()
  // The existing query cache owns the session across route changes. Mutation
  // callbacks can publish results even after their page has been unmounted.
  const { data: draft } = useQuery({ queryKey: KEY, queryFn: () => initial, initialData: initial,
    enabled: false, staleTime: Infinity, gcTime: Infinity })
  const setter = <K extends keyof CalibrationDraft>(key: K): Dispatch<SetStateAction<CalibrationDraft[K]>> => (value) => {
    client.setQueryData<CalibrationDraft>(KEY, (previous = initial) => {
      const next = typeof value === 'function' ? (value as (old: CalibrationDraft[K]) => CalibrationDraft[K])(previous[key]) : value
      if (next === previous[key]) return previous
      const invalidatesFit = ['measurements', 'minimum', 'maximum', 'channels', 'direction', 'model', 'useDerivative', 'usePeaks', 'searchRegion'].includes(key)
      return { ...previous, [key]: next, ...(invalidatesFit ? { result: null, saved: null } : {}),
        ...(key === 'searchRegion' || key === 'frame' || key === 'binningId' ? { searchConfirmed: false } : {}) }
    })
  }
  const reconcileReferences = useCallback((references: CalibrationReference[]) => client.setQueryData<CalibrationDraft>(KEY,
    (previous = initial) => reconcileCalibrationReferences(previous, references)), [client])
  const updateSavedProfile = useCallback((profileId: string, displayName?: string) => client.setQueryData<CalibrationDraft>(KEY,
    (previous = initial) => updateSavedCalibrationProfile(previous, profileId, displayName)), [client])
  const restoreMeasurements = useCallback((restored: RestoredCalibrationMeasurements) => client.setQueryData<CalibrationDraft>(KEY,
    (previous = initial) => restoreCalibrationDraft(previous, restored)), [client])
  return { draft, setter, reconcileReferences, updateSavedProfile, restoreMeasurements,
    currentSignature: () => calibrationSignature(client.getQueryData<CalibrationDraft>(KEY) ?? initial) }
}
