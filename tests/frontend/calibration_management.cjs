const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const path = require('node:path')
const root = process.argv[2]
const ts = require(path.join(root, 'frontend/node_modules/typescript'))
function load(relative, globals = {}) {
  const filename = path.join(root, relative)
  const compiled = ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText
  const module = { exports: {} }
  vm.runInNewContext(compiled, { module, exports: module.exports, require: () => ({}), ...globals }, { filename })
  return module.exports
}
const { calibrationSignature, reconcileCalibrationReferences: reconcile, updateSavedCalibrationProfile: savedProfile, restoreCalibrationDraft: restore } = load('frontend/src/hooks/useCalibrationDraft.ts')
const result = { result_id: 'fit-original', object_fits: [] }
const draft = { objectId: 'a', measurements: [{ measurement_id: '1', object_id: 'a', label: 'A' }, { measurement_id: '2', object_id: 'b', label: 'B' }], result, saved: 'profile-id', name: 'Profile', pending: true }
const references = [{ id: 'a', label: 'A' }, { id: 'b', label: 'B' }]
assert.equal(reconcile(draft, references), draft)
const renamed = reconcile(draft, [{ id: 'a', label: 'Renamed A' }, references[1]])
assert.equal(renamed.measurements[0].label, 'Renamed A')
assert.equal(renamed.result, result)
assert.equal(renamed.saved, 'profile-id')
assert.equal(calibrationSignature(renamed), calibrationSignature(draft))
assert.equal(draft.measurements[0].label, 'A')
const deleted = reconcile(draft, [references[1]])
assert.equal(deleted.measurements.length, 1)
assert.equal(deleted.measurements[0].measurement_id, '2')
assert.equal(deleted.objectId, 'b')
assert.equal(deleted.result, null)
assert.equal(deleted.saved, null)
assert.equal(deleted.pending, true)
assert.notEqual(calibrationSignature(deleted), calibrationSignature(draft))
assert.equal(draft.measurements.length, 2)
const empty = reconcile(draft, [])
assert.equal(empty.objectId, '')
assert.equal(empty.measurements.length, 0)
const unused = { ...draft, measurements: [draft.measurements[0]] }
assert.equal(reconcile(unused, [references[0]]), unused)
const renamedProfile = savedProfile(draft, 'profile-id', 'New name')
assert.equal(renamedProfile.name, 'New name')
assert.equal(renamedProfile.saved, 'profile-id')
assert.equal(renamedProfile.result, result)
assert.equal(savedProfile(draft, 'profile-id').saved, null)
assert.equal(savedProfile(draft, 'profile-id').result, result)
assert.equal(savedProfile(draft, 'other'), draft)
assert.equal(calibrationSignature(draft), calibrationSignature({ ...draft, model: 'auto', useDerivative: true }))
assert.notEqual(calibrationSignature(draft), calibrationSignature({ ...draft, model: 'linear' }))
assert.notEqual(calibrationSignature(draft), calibrationSignature({ ...draft, useDerivative: false }))

const restored = { measurements: [{ measurement_id: 'restored', object_id: 'laser', frame_width: 1024, frame_height: 768,
  region: { x_start: 426, x_end: 471, y_start: 570, y_end: 765 },
  settings: { exposure_us: 12000, gain_db: 20, pixel_format: 'mono8', binning: { horizontal: 2, vertical: 2 } } }],
  search_region: { y_start: 570, y_end: 765 }, minimum_nm: 400, maximum_nm: 950, channels: 120,
  direction: 'auto', model: 'auto', use_derivative: false, use_peaks: true }
assert.equal(restore(draft, restored), draft)
const recovered = restore({ ...draft, measurements: [], error: 'Old error' }, restored)
assert.equal(recovered.measurements, restored.measurements)
assert.equal(recovered.objectId, 'laser')
assert.equal(recovered.region, restored.measurements[0].region)
assert.equal(recovered.searchRegion, restored.search_region)
assert.equal(recovered.searchConfirmed, true)
assert.equal(recovered.binningId, '2x2')
assert.equal(recovered.exposure, 12000)
assert.equal(recovered.maximum, 950)
assert.equal(recovered.useDerivative, false)
assert.equal(recovered.usePeaks, true)
assert.equal(recovered.result, null)
assert.equal(recovered.saved, null)
assert.equal(recovered.error, null)

let cachedDraft
const client = { getQueryData: () => cachedDraft, setQueryData: (_key, update) => { cachedDraft = update(cachedDraft) } }
const { useCalibrationDraft } = load('frontend/src/hooks/useCalibrationDraft.ts', { require: name => name === 'react'
  ? { useCallback: callback => callback }
  : { useQueryClient: () => client, useQuery: options => { cachedDraft ??= options.initialData; return { data: cachedDraft } } },
})
let session = useCalibrationDraft()
assert.equal(session.draft.model, 'auto')
assert.equal(session.draft.useDerivative, true)
assert.equal(session.draft.usePeaks, true)
assert.equal(session.draft.searchConfirmed, false)
cachedDraft = { ...session.draft, ...draft }
session = useCalibrationDraft()
const originalSignature = session.currentSignature()
session.setter('model')('linear')
assert.equal(cachedDraft.result, null)
assert.equal(cachedDraft.saved, null)
assert.notEqual(session.currentSignature(), originalSignature)
assert.equal(cachedDraft.measurements, draft.measurements)
cachedDraft = { ...cachedDraft, result, saved: 'profile-id' }
session.setter('useDerivative')(false)
assert.equal(cachedDraft.result, null)
assert.equal(cachedDraft.saved, null)
cachedDraft = { ...cachedDraft, result, saved: 'profile-id' }
session.setter('name')('Renamed fit')
assert.equal(cachedDraft.result, result)
assert.equal(cachedDraft.saved, 'profile-id')
const fitSignature = session.currentSignature()
session.setter('searchConfirmed')(true)
session.setter('searchRegion')({ y_start: 100, y_end: 300 })
assert.equal(cachedDraft.searchConfirmed, false)
assert.equal(cachedDraft.result, null)
assert.equal(cachedDraft.saved, null)
assert.equal(cachedDraft.measurements, draft.measurements)
assert.notEqual(session.currentSignature(), fitSignature)
cachedDraft = { ...cachedDraft, result, saved: 'profile-id', searchConfirmed: true }
session.setter('frame')({ width: 100, height: 500 })
assert.equal(cachedDraft.searchConfirmed, false)
cachedDraft = { ...cachedDraft, result, saved: 'profile-id' }
session.setter('usePeaks')(false)
assert.equal(cachedDraft.result, null)
assert.equal(cachedDraft.saved, null)

const frontendRequire = require('node:module').createRequire(path.join(root, 'frontend/package.json'))
const React = frontendRequire('react')
const { renderToStaticMarkup } = frontendRequire('react-dom/server')
const { SpectrumChart } = load('frontend/src/components/SpectrumChart.tsx', { require: frontendRequire })
const chart = renderToStaticMarkup(React.createElement(SpectrumChart, {
  title: 'Первая производная, 1/нм', x: [400, 410, 650],
  series: [{ label: 'Эталон, производная', values: [0.01, -0.01, 0.02], color: '#38bdf8' }],
}))
const plottedX = chart.match(/points="([^"]+)"/)[1].split(' ').map(point => Number(point.split(',')[0]))
assert.equal(plottedX[0], 48)
assert.ok(Math.abs(plottedX[1] - 68.16) < 1e-6) // 410nm stays near 400nm instead of halfway to 650nm.
assert.equal(plottedX[2], 552)

const window = new EventTarget()
const storage = new Map([['csbs-calibration-profile', 'initial']])
const localStorage = { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key) }
const states = []
class FakeStorageEvent extends Event { constructor(key, newValue) { super('storage'); this.key = key; this.newValue = newValue } }
const react = { useCallback: fn => fn, useEffect: fn => fn(), useState: initialize => {
  const index = states.push(initialize()) - 1
  return [states[index], value => { states[index] = typeof value === 'function' ? value(states[index]) : value }]
} }
const { useCalibrationProfile, forgetCalibrationProfile } = load('frontend/src/hooks/useCalibrationProfile.ts', {
  require: () => react, window, localStorage, CustomEvent, StorageEvent: FakeStorageEvent,
})
const capture = useCalibrationProfile('default')
useCalibrationProfile('recorded')
capture.setProfile('chosen')
assert.deepEqual(states, ['chosen', 'chosen'])
forgetCalibrationProfile('other')
assert.equal(storage.get('csbs-calibration-profile'), 'chosen')
assert.deepEqual(states, ['chosen', 'chosen'])
forgetCalibrationProfile('chosen')
assert.equal(storage.has('csbs-calibration-profile'), false)
assert.deepEqual(states, ['default', 'recorded'])
window.dispatchEvent(new FakeStorageEvent('csbs-calibration-profile', 'another-tab'))
assert.deepEqual(states, ['another-tab', 'another-tab'])
storage.set('csbs-calibration-profile', 'default')
storage.delete('csbs-calibration-defaults-v1')
const migrated = useCalibrationProfile()
assert.equal(migrated.profile, 'auto')
assert.equal(storage.get('csbs-calibration-profile'), 'auto')
migrated.setProfile('default')
assert.equal(useCalibrationProfile().profile, 'default')

;(async () => {
  const calls = []
  const { api } = load('frontend/src/api/client.ts', { fetch: async (url, init) => {
    calls.push({ url, init })
    return { ok: true, status: init.method === 'DELETE' && url.includes('/profiles/') ? 204 : 200,
      json: async () => ({ revision: 'catalog', objects: [] }) }
  } })
  const id = 'мой/эталон'
  await api.renameCalibrationReference(id, 'Новое имя')
  await api.deleteCalibrationReference(id)
  await api.renameCalibrationProfile(id, 'Профиль')
  assert.equal(await api.deleteCalibrationProfile(id), undefined)
  for (const call of calls) assert.ok(call.url.endsWith(encodeURIComponent(id)))
  assert.deepEqual(calls.map(call => call.init.method), ['PATCH', 'DELETE', 'PATCH', 'DELETE'])
  assert.equal(calls[0].init.body, JSON.stringify({ name: 'Новое имя' }))
  assert.equal(calls[2].init.body, JSON.stringify({ name: 'Профиль' }))
  for (const dotId of ['.', '..']) {
    await api.renameCalibrationReference(dotId, 'Dot reference')
    await api.deleteCalibrationReference(dotId)
  }
  for (const call of [calls[0], calls[1], ...calls.slice(4)]) {
    const url = new URL(call.url, 'http://localhost')
    assert.equal(url.pathname, '/api/v1/calibration/references')
    assert.ok([id, '.', '..'].includes(url.searchParams.get('object_id')))
  }
  calls.length = 0
  await api.solveCalibration(['measurement'], 400, 1000, 120)
  await api.solveCalibration(['measurement'], 400, 1000, 120, 'decreasing', 'linear', false)
  assert.deepEqual(calls.map(call => JSON.parse(call.init.body)), [
    { measurement_ids: ['measurement'], minimum_nm: 400, maximum_nm: 1000, channels: 120, direction: 'auto', model: 'auto', use_derivative: true, use_peaks: true },
    { measurement_ids: ['measurement'], minimum_nm: 400, maximum_nm: 1000, channels: 120, direction: 'decreasing', model: 'linear', use_derivative: false, use_peaks: true },
  ])
  await api.solveCalibration(['measurement'], 400, 1000, 120, 'auto', 'auto', true, { y_start: 100, y_end: 300 }, false)
  assert.deepEqual(JSON.parse(calls.at(-1).init.body).search_region, { y_start: 100, y_end: 300 })
  assert.equal(JSON.parse(calls.at(-1).init.body).use_peaks, false)
  calls.length = 0
  const file = { name: 'Моя калибровка.json' }
  await api.importCalibrationProfile(file, 2)
  const importUrl = new URL(calls[0].url, 'http://localhost')
  assert.equal(importUrl.pathname, '/api/v1/calibration/profiles/import')
  assert.equal(importUrl.searchParams.get('filename'), file.name)
  assert.equal(importUrl.searchParams.get('binning'), '2')
  assert.equal(calls[0].init.method, 'POST')
  assert.equal(calls[0].init.body, file)
  calls.length = 0
  await api.restoreCalibrationMeasurements(id)
  assert.equal(calls[0].url, `/api/v1/calibration/profiles/${encodeURIComponent(id)}/measurements`)
  assert.equal(calls[0].init.method, 'POST')
  console.log('calibration management state, shared selection, and API checks passed')
})().catch(error => { console.error(error); process.exitCode = 1 })
