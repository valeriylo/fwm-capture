const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const path = require('node:path')
const root = process.argv[2]
const ts = require(path.join(root, 'frontend/node_modules/typescript'))
const frontendRequire = require('node:module').createRequire(path.join(root, 'frontend/package.json'))
let draft, refs, previewSettings, calls = []
const jsx = frontendRequire('react/jsx-runtime')
const react = {
  useEffect: () => {}, useMemo: fn => fn(), useRef: initial => { const ref = { current: initial }; refs.push(ref); return ref },
  useState: initial => [initial, () => {}],
}
const measurementApi = { measureCalibration: (...args) => calls.push(['measure', ...args]), solveCalibration: (...args) => calls.push(['solve', ...args]) }
const requireMock = name => {
  if (name === 'react') return react
  if (name === 'react/jsx-runtime') return jsx
  if (name === '@mui/material') return new Proxy({}, { get: (_target, key) => key })
  if (name === '@mui/icons-material/ExpandMore') return 'ExpandMore'
  if (name === '@tanstack/react-query') return {
    useQueryClient: () => ({}), useQuery: ({ queryKey }) => ({ data: queryKey[0] === 'camera-status'
      ? { connected: true } : queryKey[0] === 'calibration-references'
        ? { objects: [{ id: 'target', label: 'Target', wavelengths_nm: [400, 700, 1000], intensity: [0, 1, 0] }] }
        : { profiles: [] } }),
    useMutation: options => ({ isPending: false, mutate: value => options.mutationFn(value) }),
  }
  if (name === 'react-router-dom') return { useNavigate: () => () => {} }
  if (name.endsWith('/useSessionState')) return { useSessionState: (_page, _key, initial) => [initial, () => {}] }
  if (name.endsWith('/useCalibrationDraft')) return { calibrationSignature: () => 'signature', useCalibrationDraft: () => ({
    draft, setter: key => value => { draft = { ...draft, [key]: typeof value === 'function' ? value(draft[key]) : value } },
    reconcileReferences: () => {}, updateSavedProfile: () => {}, currentSignature: () => 'signature',
  }) }
  if (name.endsWith('/useDebouncedValue')) return { useDebouncedValue: value => value }
  if (name.endsWith('/useSpectralRows')) return { useSpectralRows: () => ({ rows: { start: 100, end: 300 } }) }
  if (name.endsWith('/useCalibrationProfile')) return { useCalibrationProfile: () => ({ setProfile: () => {} }) }
  if (name.endsWith('/usePreviewStream')) return { usePreviewStream: (_enabled, settings) => { previewSettings = settings; return { imgRef: { current: null } } } }
  if (name.endsWith('/capture')) return { DEFAULT_CAPTURE_MODE: '2048x1536@60', BINNING_OPTIONS: [{ id: '1x1' }, { id: '2x2', horizontal: 2, vertical: 2 }] }
  if (name.endsWith('/SpectrumChart')) return { SpectrumChart: 'SpectrumChart' }
  if (name.endsWith('/constants/calibration')) {
    const exported = { exports: {} }
    const source = fs.readFileSync(path.join(root, 'frontend/src/constants/calibration.ts'), 'utf8')
    vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText,
      { module: exported, exports: exported.exports })
    return exported.exports
  }
  if (name.endsWith('/api/client')) return { api: measurementApi }
  throw new Error(`Unexpected module: ${name}`)
}
const filename = path.join(root, 'frontend/src/pages/CalibrationPage.tsx')
const moduleObject = { exports: {} }
const compiled = ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
}).outputText
vm.runInNewContext(compiled, { module: moduleObject, exports: moduleObject.exports, require: requireMock }, { filename })
const { CalibrationPage } = moduleObject.exports
function render(changes = {}) {
  draft = { objectId: 'target', exposure: 15000, gain: 20, pixelFormat: 'mono8', binningId: '2x2',
    frame: { width: 400, height: 500 }, region: { x_start: 100, x_end: 200, y_start: 100, y_end: 300 },
    searchRegion: { y_start: 100, y_end: 300 }, searchConfirmed: false,
    minimum: 400, maximum: 1000, channels: 120, measurements: [], result: null, name: 'Test', saved: null,
    error: null, pending: false, ...changes }
  refs = []
  const nodes = []
  function visit(node) {
    if (Array.isArray(node)) return node.forEach(visit)
    if (!node || typeof node !== 'object' || !node.props) return
    nodes.push(node)
    visit(node.props.children)
  }
  visit(CalibrationPage())
  const text = node => Array.isArray(node) ? node.map(text).join('') : node && typeof node === 'object' ? text(node.props?.children) : node ?? ''
  return {
    field: label => nodes.find(node => node.type === 'TextField' && node.props.label === label),
    button: label => nodes.find(node => node.type === 'Button' && (node.props['aria-label'] ?? text(node)) === label),
    preview: nodes.find(node => node.props.onPointerDown), nodes,
  }
}
const event = (x, y) => ({ clientX: x, clientY: y, pointerId: 1,
  currentTarget: { getBoundingClientRect: () => ({ left: 10, top: 20, width: 200, height: 250 }), setPointerCapture: () => {} } })
let page = render()
for (const label of ['Эталон и камера', 'Preview и область измерения', 'Измерения и расчёт']) {
  assert.equal(page.nodes.filter(node => node.type === 'Card' && node.props['aria-label'] === label).length, 1)
}
assert.ok(page.nodes.filter(node => node.type === 'Accordion').every(node => !node.props.defaultExpanded))
assert.equal(page.nodes.find(node => node.props['aria-label'] === 'Сохранённые профили').props.component, 'aside')
assert.equal(page.nodes.find(node => node.props['aria-label'] === 'Эталон и спектр').type, 'Box')
for (const label of ['Глубина сигнала', 'Направление спектра', 'Модель спектральной шкалы']) {
  assert.equal(page.nodes.some(node => node.props.label === label), false)
}
page = render({ pixelFormat: 'mono16', searchConfirmed: true })
assert.equal(previewSettings.pixelFormat, 'mono8')
page.button('Добавить измерение объекта').props.onClick()
assert.equal(calls.at(-1)[3].pixel_format, 'mono8')
calls = []
page = render()

assert.equal(page.field('X начало'), undefined)
assert.equal(page.field('X конец'), undefined)
assert.equal(page.button('Добавить измерение объекта').props.disabled, true)
page.preview.props.onPointerDown(event(10, 20))
page.preview.props.onPointerUp(event(110, 220))
assert.equal(draft.region.x_start, 100) // No selection before confirmation.
assert.equal(page.button('Подтвердить диапазон Y').props.disabled, false)
page.button('Подтвердить диапазон Y').props.onClick()
assert.equal(draft.searchConfirmed, true)
page = render({ searchConfirmed: true })
assert.equal(page.field('X начало'), undefined)
assert.equal(page.field('X конец'), undefined)
assert.equal(page.field('Y начало объекта'), undefined)
assert.equal(page.field('Y конец объекта'), undefined)
page.preview.props.onPointerDown(event(10, 30)) // The first detector column must work too.
page.preview.props.onPointerMove(event(110, 245))
page.preview.props.onPointerUp(event(110, 50))
assert.equal(draft.region.x_start, 0)
assert.equal(draft.region.x_end, 200)
assert.equal(draft.region.y_start, 100)
assert.equal(draft.region.y_end, 300)
assert.equal(draft.searchRegion.y_start, 100)
assert.equal(draft.searchRegion.y_end, 300)
page = render(draft) // React publishes the edited range before the next button action.
page.button('Добавить измерение объекта').props.onClick()
const measuredRegion = calls.find(call => call[0] === 'measure')[2]
assert.deepEqual(JSON.parse(JSON.stringify(measuredRegion)), { x_start: 0, x_end: 200, y_start: 100, y_end: 300 })
for (const searchRegion of [{ y_start: 0, y_end: 500 }, { y_start: 100, y_end: 116 }, { y_start: 100, y_end: 501 }]) {
  page = render({ searchRegion, searchConfirmed: true })
  assert.equal(page.button('Добавить измерение объекта').props.disabled, true)
  assert.equal(page.field('X начало'), undefined)
  assert.equal(page.field('X конец'), undefined)
  page.preview.props.onPointerDown(event(10, 20))
  page.preview.props.onPointerUp(event(110, 220))
  assert.equal(draft.region.x_start, 100)
  assert.equal(draft.region.x_end, 200)
}
const measurement = { measurement_id: 'measurement', object_id: 'target', label: 'Target', frame_count: 8, bit_depth: 8,
  saturated_fraction: 0, region: { x_start: 0, x_end: 200, y_start: 100, y_end: 300 } }
page = render({ searchConfirmed: true, measurements: [measurement] })
assert.equal(page.button('Рассчитать калибровку').props.disabled, false)
page.button('Рассчитать калибровку').props.onClick()
assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1)[8])), { y_start: 100, y_end: 300 })
assert.equal(calls.at(-1)[9], true)
page = render({ searchConfirmed: true, measurements: [measurement], direction: 'decreasing', model: 'linear', useDerivative: false, usePeaks: false })
page.button('Рассчитать калибровку').props.onClick()
assert.equal(calls.at(-1)[5], 'decreasing')
assert.equal(calls.at(-1)[6], 'linear')
assert.equal(calls.at(-1)[7], false)
assert.equal(calls.at(-1)[9], false)
page = render({ searchConfirmed: true, measurements: [measurement], searchRegion: { y_start: 100, y_end: 301 } })
assert.equal(page.button('Рассчитать калибровку').props.disabled, true)
console.log('calibration Y confirmation and X-only selection checks passed')
