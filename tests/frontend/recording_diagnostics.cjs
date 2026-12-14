const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const path = require('node:path')
const { createRequire } = require('node:module')
const root = process.argv[2]
const frontendRequire = createRequire(path.join(root, 'frontend/package.json'))
const ts = frontendRequire('typescript')
const React = frontendRequire('react')
const { renderToStaticMarkup } = frontendRequire('react-dom/server')
function load(relative, imports = {}) {
  const filename = path.join(root, relative)
  const compiled = ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText
  const module = { exports: {} }
  vm.runInNewContext(compiled, { module, exports: module.exports,
    require: name => Object.hasOwn(imports, name) ? imports[name] : frontendRequire(name),
  }, { filename })
  return module.exports
}
const diagnostics = load('frontend/src/components/RecordingDiagnostics.tsx')
const previewRange = load('frontend/src/components/PreviewRange.tsx')
const { RecordingDiagnostics } = diagnostics
const { ZifonScanOverview } = load('frontend/src/components/ZifonScanOverview.tsx')
function text(status) {
  return renderToStaticMarkup(React.createElement(RecordingDiagnostics, { status }))
    .replace(/<style\b[^>]*>[\s\S]*?<\/style>/g, '').replace(/<[^>]+>/g, '')
}
const completed = {
  recording_id: 'one', status: 'completed', elapsed_s: 99, frame_count: 9900,
  capture_elapsed_s: 10, processing_elapsed_s: 2,
  diagnostics: { camera_fps: 59.2, writer_fps: 58.9, actual_fps: 60,
    delivered_frames: 592, written_frames: 589, io_queue_depth: 0, queue_capacity: 8,
    dropped_frames: null, frame_number_gaps: null, actual_format: 'raw', warnings: [],
    write_ms_avg: 0, stream_statistics: { transmission_errors: 0, underruns: null, ignored: 0 },
  },
}
let rendered = text(completed)
assert.ok(rendered.includes('FPS камеры59.2'))
assert.ok(rendered.includes('FPS записи58.9'))
assert.ok(rendered.includes('Получено кадров592'))
assert.ok(rendered.includes('Записано кадров589'))
assert.ok(rendered.includes('Очередь0 / 8'))
assert.ok(rendered.includes('Пропуски, не менее—'))
assert.ok(rendered.includes('Время съёмки10.0 с'))
assert.ok(rendered.includes('Завершение и обработка2.0 с'))
assert.ok(rendered.includes('Формат: RAW без сжатия'))
assert.ok(rendered.includes('Запись кадра, среднее0.00 мс'))
assert.ok(!rendered.includes('9900') && !rendered.includes('99.0'))
assert.ok(!rendered.includes('Пропущено') && !rendered.includes('Ошибки передачи:'))
for (const unavailable of [null, undefined, NaN, Infinity]) {
  assert.ok(text({ ...completed, diagnostics: { camera_fps: unavailable } }).includes('FPS камеры—'))
}
assert.ok(text({ ...completed, diagnostics: { camera_fps: 0 } }).includes('FPS камеры0.0'))
rendered = text({ ...completed, diagnostics: { ...completed.diagnostics,
  dropped_frames: 3, warnings: ['Диск заполнен'], stream_statistics: { transmission_errors: 2, underruns: 0 },
} })
assert.ok(rendered.includes('Пропущено не менее 3 кадров.'))
assert.ok(rendered.includes('Ошибки передачи: 2.'))
assert.ok(rendered.includes('Диск заполнен'))
assert.ok(!rendered.includes('Нехватка буферов:'))
rendered = text({ recording_id: 'legacy', status: 'completed', elapsed_s: 2, frame_count: 120 })
assert.ok(rendered.includes('FPS камеры—') && rendered.includes('FPS записи—'))
assert.ok(rendered.includes('Кадров (старый статус)120'))

const states = []
let cursor = 0, effects = [], mutations = [], poll, cameraConnected = true
const calls = []
const submittedConfigs = []
let headState = { connected: false, h: 80, fresh: true, can_control: true, capabilities: { scan: false } }, headError = false
let nameSuggestion = { output_name: 'scan_001' }, nameFetching = false, nameError
let meterJob = null, calibrationResult = null, previewConfig, previewDark = null
const darkCatalog = [{ id: "dark_test", name: "Тестовый тёмный", mode: "2048x1536@60", camera_serial: "TEST" }]
const queryClient = {
  cancelQueries: async options => calls.push(['cancel', options.queryKey]),
  invalidateQueries: options => calls.push(['invalidate', options.queryKey]),
  setQueryData: (key, value) => { if (key[0] === 'exposure-scan') meterJob = value },
}
const react = { ...React,
  useState: initial => {
    const index = cursor++
    if (!(index in states)) states[index] = typeof initial === 'function' ? initial() : initial
    return [states[index], value => { states[index] = typeof value === 'function' ? value(states[index]) : value }]
  },
  useMemo: callback => callback(), useEffect: callback => effects.push(callback),
}
const api = {
  startRecording: async config => { calls.push(['start', config]); return { recording_id: 'one', status: 'recording' } },
  stopRecording: async () => completed,
  moveZifon: async (direction, seconds) => { calls.push(['head-move', { direction, seconds }]); return headState },
  setZifonSpeed: async (axis, value) => { calls.push(['head-speed', { axis, value }]); headState.h_speed = value; return headState },
  saveZifonCenter: async () => { headState.center = { h: headState.h, v: 25 }; return headState },
  checkZifonPosition: async (side, angle, speed) => { calls.push(['edge', { side, angle, speed }]); return headState },
  startExposureScan: async config => { calls.push(['meter-start', config]); return meterJob },
  cancelExposureScan: async () => { calls.push(['meter-cancel']); return { ...meterJob, status: 'cancelling' } },
}
const queries = {
  useQueryClient: () => queryClient,
  useQuery: options => ({ data: options.queryKey[0] === 'dark-current-profiles' ? { profiles: darkCatalog } : options.queryKey[0] === 'camera-status' ? { connected: cameraConnected, serial: 'TEST' }
    : options.queryKey[0] === 'calibration' ? { profiles: [{ name: 'default', result: calibrationResult }] }
    : options.queryKey[0] === 'recording-name' ? nameSuggestion
    : options.queryKey[0] === 'zifon-status' ? headState
    : options.queryKey[0] === 'exposure-scan' ? meterJob : poll,
      isError: options.queryKey[0] === 'zifon-status' && headError,
      isFetching: options.queryKey[0] === 'recording-name' && nameFetching,
      error: options.queryKey[0] === 'recording-name' ? nameError : undefined }),
  useMutation: options => { mutations.push(options); return { isPending: false, mutate: config => submittedConfigs.push(config) } },
}
const mui = new Proxy({}, { get: (_target, key) => String(key) })
const { CapturePage } = load('frontend/src/pages/CapturePage.tsx', {
  react, '@mui/material': mui, '@tanstack/react-query': queries,
  '../hooks/useSessionState': { useSessionState: (_page, _field, initial) => react.useState(_field === 'useRoi' ? true : initial) },
  '../constants/capture': load('frontend/src/constants/capture.ts'),
  '../hooks/useDebouncedValue': { useDebouncedValue: value => value },
  '../hooks/useCalibrationProfile': { useCalibrationProfile: () => ({ profile: 'default', setProfile: () => {} }), calibrationDirectionCaption: () => '' },
  '../hooks/useSpectralRows': { useSpectralRows: () => ({ rows: { start: 1, end: 2 }, valid: true, setRows: () => {} }), validSpectralRows: () => true },
  '../hooks/usePreviewStream': { usePreviewStream: (_enabled, config) => { previewConfig = config; return { imgRef: {}, error: null, statistics: null, darkCurrent: previewDark } } },
  '../components/PreviewRange': previewRange,
  '../components/RecordingDiagnostics': diagnostics,
  '../components/ZifonScanOverview': { ZifonScanOverview },
  '../api/client': { api },
})
function render() { cursor = 0; effects = []; mutations = []; return CapturePage() }
function overview(tree) { return elements(tree, item => item.type === ZifonScanOverview)[0].props }
function elements(tree, predicate) {
  if (Array.isArray(tree)) return tree.flatMap(child => elements(child, predicate))
  if (!tree || typeof tree !== 'object' || !tree.props) return []
  return [...(predicate(tree) ? [tree] : []), ...elements(tree.props.children, predicate)]
}
function content(tree) {
  if (Array.isArray(tree)) return tree.map(content).join('')
  return tree && typeof tree === 'object' ? content(tree.props?.children) : String(tree ?? '')
}
function field(tree, label) { return elements(tree, item => item.type === 'TextField' && item.props.label === label)[0] }
function button(tree, label) { return elements(tree, item => item.type === 'Button' && item.props.children === label)[0] }
async function clickStart(tree) {
  button(tree, 'Начать съёмку').props.onClick()
  const snapshot = submittedConfigs.at(-1)
  mutations[0].onMutate(snapshot)
  await mutations[0].mutationFn(snapshot)
}
function select(tree, label) { return elements(tree, item => item.type === 'Select' && item.props.label === label)[0] }
;(async () => {
  let tree = render()
  const disconnectedHead = headState
  headState = undefined
  assert.equal(button(render(), 'Начать съёмку').props.disabled, true)
  headState = disconnectedHead
  headError = true
  assert.equal(button(render(), 'Начать съёмку').props.disabled, true)
  headError = false
  assert.equal(field(tree, 'Имя файла').props.value, 'scan_001')
  assert.ok(!elements(tree, item => item.type === 'Typography').some(item => ['Сканирующая съёмка', 'Превью'].includes(item.props.children)))
  nameFetching = true
  assert.equal(button(render(), 'Начать съёмку').props.disabled, true)
  field(render(), 'Имя файла').props.onChange({ target: { value: 'my_scan' } })
  nameSuggestion = { output_name: 'scan_099' }
  nameFetching = false
  tree = render()
  assert.equal(field(tree, 'Имя файла').props.value, 'my_scan')
  field(tree, 'Имя файла').props.onChange({ target: { value: '' } })
  assert.equal(button(render(), 'Начать съёмку').props.disabled, true)
  field(render(), 'Имя файла').props.onChange({ target: { value: 'scan_005' } })
  tree = render()
  assert.equal(select(tree, 'Формат записи').props.value, 'raw')
  assert.equal(select(tree, 'Формат записи').props.disabled, false)
  await clickStart(tree)
  assert.equal(calls.at(-1)[1].output_name, 'scan_005')
  assert.equal(calls.at(-1)[1].recording_format, 'raw')
  assert.equal(calls.at(-1)[1].roi, undefined) // A hidden, cached manual ROI is not applied.
  assert.equal(calls.at(-1)[1].pixel_format, 'mono8')
  select(tree, 'Формат записи').props.onChange({ target: { value: 'mkv' } })
  tree = render()
  await clickStart(tree)
  assert.equal(calls.at(-1)[1].recording_format, 'mkv')
  assert.equal(calls.at(-1)[1].pixel_format, 'mono8')
  select(tree, 'Формат записи').props.onChange({ target: { value: 'avi' } })
  select(tree, 'Глубина цвета').props.onChange({ target: { value: 'mono16' } })
  tree = render()
  await clickStart(tree)
  assert.equal(calls.at(-1)[1].recording_format, 'avi')
  assert.equal(calls.at(-1)[1].pixel_format, 'mono16')
  mutations[0].onSuccess({ recording_id: 'one', status: 'recording', elapsed_s: 1, frame_count: 60 })
  headState.connected = true
  assert.equal(select(render(), 'Формат записи').props.value, 'avi') // Keep the running normal recording's mode.
  headState.connected = false
  tree = render()
  assert.equal(field(tree, 'Имя файла').props.value, 'scan_005')
  assert.equal(select(tree, 'Формат записи').props.disabled, true)
  assert.equal(select(tree, 'Глубина цвета').props.disabled, true)
  await mutations[1].onSuccess(completed)
  assert.ok(calls.some(([action, key]) => action === 'cancel' && key.join('/') === 'recording/one'))
  for (const key of ['recordings', 'recording-files']) {
    assert.ok(calls.some(([action, query]) => action === 'invalidate' && query[0] === key))
  }
  // This cached poll predates Stop and must not replace the completed snapshot.
  poll = { recording_id: 'one', status: 'recording', elapsed_s: 1, frame_count: 60 }
  render(); effects.forEach(effect => effect())
  tree = render()
  assert.equal(elements(tree, item => item.type === RecordingDiagnostics)[0].props.status, completed)
  assert.equal(select(tree, 'Формат записи').props.disabled, false)
  nameSuggestion = { output_name: 'scan_006' }
  assert.equal(field(render(), 'Имя файла').props.value, 'scan_006')
  // Auto-completion has the same catalog invalidation contract as manual Stop.
  poll = undefined
  mutations[0].onSuccess({ recording_id: 'two', status: 'recording', elapsed_s: 0, frame_count: 0 })
  poll = completed // A previous recording's late result has no ownership of this one.
  calls.length = 0
  render(); effects.forEach(effect => effect())
  tree = render()
  assert.equal(elements(tree, item => item.type === RecordingDiagnostics)[0].props.status.status, 'recording')
  assert.equal(calls.length, 0)
  poll = { ...completed, recording_id: 'two', status: 'processing' }
  render(); effects.forEach(effect => effect())
  poll = { ...completed, recording_id: 'two', status: 'recording' }
  render(); effects.forEach(effect => effect())
  tree = render()
  assert.equal(elements(tree, item => item.type === RecordingDiagnostics)[0].props.status.status, 'processing')
  poll = { ...completed, recording_id: 'two' }
  calls.length = 0
  render(); effects.forEach(effect => effect())
  tree = render()
  assert.equal(elements(tree, item => item.type === RecordingDiagnostics)[0].props.status.recording_id, 'two')
  assert.equal(elements(tree, item => item.type === RecordingDiagnostics)[0].props.status.status, 'completed')
  assert.deepEqual(calls.map(([, key]) => [...key]), [['recordings'], ['recording-files']])
  nameSuggestion = { output_name: 'scan_007' }
  assert.equal(field(render(), 'Имя файла').props.value, 'scan_007')
  mutations[0].onError(new Error('Name became occupied'))
  assert.ok(calls.some(([action, key]) => action === 'invalidate' && key[0] === 'recording-name'))
  nameSuggestion = undefined
  nameError = new Error('Storage unavailable')
  tree = render()
  assert.equal(button(tree, 'Начать съёмку').props.disabled, true)
  assert.ok(field(tree, 'Имя файла').props.helperText.includes('Укажите имя вручную'))
  field(tree, 'Имя файла').props.onChange({ target: { value: 'manual_retry' } })
  assert.equal(button(render(), 'Начать съёмку').props.disabled, false)
  cameraConnected = false
  tree = render()
  assert.ok(elements(tree, item => item.type === 'Alert').some(item => content(item).includes('Сначала подключите камеру')))
  assert.equal(elements(tree, item => item.type === ZifonScanOverview).length, 1)
  cameraConnected = true
  headState.connected = true
  tree = render()
  assert.equal(field(tree, 'Макс. длительность (с)'), undefined)
  assert.equal(select(tree, 'Формат записи').props.value, 'raw')
  assert.equal(select(tree, 'Формат записи').props.disabled, false)
  assert.deepEqual(elements(select(tree, 'Формат записи'), item => item.type === 'MenuItem')
    .map(item => item.props.value), ['raw', 'mkv', 'avi'])
  assert.equal(button(tree, 'Начать съёмку').props.disabled, true) // v4.7
  headState.capabilities.scan = true
  tree = render()
  assert.equal(button(tree, 'Начать съёмку').props.disabled, true) // Center is required.
  overview(tree).onSaveCenter()
  await mutations[2].mutationFn(submittedConfigs.at(-1))
  tree = render()
  assert.equal(button(tree, 'Начать съёмку').props.disabled, false)
  assert.equal(field(tree, 'Направление прохода'), undefined)
  overview(tree).onAngleChange(180)
  headState.h = 200
  assert.equal(button(render(), 'Начать съёмку').props.disabled, true) // Would cross 360.
  headState.h = 80
  overview(render()).onAngleChange(5)
  overview(render()).onSpeedChange(2)
  await mutations[2].mutationFn(submittedConfigs.at(-1))
  assert.equal(calls.at(-1)[0], 'head-speed')
  assert.equal(calls.at(-1)[1].value, 2)
  tree = render()
  select(tree, 'Формат записи').props.onChange({ target: { value: 'avi' } })
  tree = render()
  button(tree, 'Начать съёмку').props.onClick()
  const syncConfig = submittedConfigs.at(-1)
  assert.equal(select(tree, 'Режим съёмки'), undefined)
  const mainPanel = elements(tree, item => item.type === 'Stack' && item.props.sx?.order?.lg === 0)[0]
  assert.equal(elements(mainPanel, item => item.type === 'Stack' && item.props.spacing === 1.5
    && Array.isArray(item.props.children) && item.props.children.every(child => !child)).length, 0) // No empty banner adding a top gap.
  const sidebar = elements(tree, item => item.props.component === 'aside')[0]
  const leftSettings = elements(tree, item => item.type === 'Card' && item.props['aria-label'] === 'Настройки съёмки')[0]
  const previewCard = elements(tree, item => item.type === 'Card' && item.props['aria-label'] === 'Предпросмотр и калибровка')[0]
  assert.equal(select(leftSettings, 'Калибровка для съёмки'), undefined)
  assert.ok(select(previewCard, 'Калибровка для съёмки'))
  assert.ok(!content(tree).includes('ROI (область сенсора)'))
  assert.equal(elements(tree, item => item.props.label === 'Использовать ROI').length, 0)
  assert.equal(elements(tree, item => item.type === 'Typography' && item.props.children === 'Биннинг').length, 0)
  assert.equal(elements(previewCard, item => item.type === previewRange.PreviewRange)[0].props.showHeading, false)
  assert.equal(select(sidebar, 'Калибровка для съёмки'), undefined)
  assert.ok(field(sidebar, 'Exposure (µs)'))
  assert.ok(field(sidebar, 'Gain (dB)'))
  assert.ok(select(sidebar, 'Глубина цвета'))
  assert.ok(button(sidebar, 'Начать съёмку'))
  assert.equal(elements(tree, item => item.type === 'TextField' && item.props.label === 'Exposure (µs)').length, 1)
  const overviewProps = elements(tree, item => item.type === ZifonScanOverview)[0].props
  assert.equal(overviewProps.angleDeg, 5)
  assert.equal(overviewProps.speed, 2)
  assert.equal(overviewProps.head, headState)
  assert.equal(overviewProps.ready, true)
  assert.equal(syncConfig.zifon_scan.center_h, 80)
  assert.equal(field(tree, 'Начало прохода'), undefined)
  assert.equal(field(tree, 'Угол прохода, °'), undefined)
  assert.equal(field(tree, 'Скорость головки H'), undefined)
  assert.equal(syncConfig.max_duration_s, null)
  assert.equal(syncConfig.recording_format, 'avi')
  assert.equal(syncConfig.pixel_format, 'mono16')
  assert.equal(syncConfig.zifon_scan.direction, 'right')
  assert.equal(syncConfig.zifon_scan.speed, 2)
  assert.equal(syncConfig.zifon_scan.angle_deg, 5)
  headError = true
  assert.equal(button(render(), 'Начать съёмку').props.disabled, true)
  assert.equal(elements(render(), item => item.type === ZifonScanOverview)[0].props.apiError, true)
  headError = false
  mutations[0].onSuccess({ recording_id: 'sync', status: 'recording', zifon_scan: {
    phase: 'moving', result: null, progress_deg: 2, requested_deg: 5, current_h: 78, speed: 2,
  } })
  tree = render()
  headState.connected = false // Losing the head cannot switch a running scan to normal mode.
  assert.equal(select(render(), 'Формат записи').props.value, 'avi')
  headState.connected = true
  assert.equal(button(tree, 'Остановить съёмку').props.disabled, false)
  assert.equal(overview(tree).disabled, true)
  assert.equal(elements(tree, item => item.type === 'Typography' && item.props.role === 'status').length, 0)
  assert.equal(elements(tree, item => item.props['aria-label'] === 'Пройденный угол').length, 0)
  assert.equal(elements(tree, item => item.type === RecordingDiagnostics)[0].props.status.recording_id, 'sync')
  await mutations[1].onSuccess({ ...completed, recording_id: 'sync', zifon_scan: {
    phase: 'cancelled', result: 'cancelled', progress_deg: 2, requested_deg: 5, current_h: 78, speed: 2, stop_confirmed: true,
  } })
  assert.equal(elements(render(), item => item.type === 'Typography' && item.props.role === 'status').length, 0)
  assert.equal(elements(render(), item => item.type === RecordingDiagnostics)[0].props.status.status, 'completed')
  headState.connected = false
  tree = render()
  assert.ok(field(tree, 'Макс. длительность (с)'))
  assert.equal(select(tree, 'Формат записи').props.value, 'avi') // Preserve ordinary inputs.
  tree = render()
  overview(tree).onMove('left')
  await mutations[2].mutationFn(submittedConfigs.at(-1))
  assert.equal(calls.at(-1)[1].direction, 'left')
  assert.equal(calls.at(-1)[1].seconds, 1)
  overview(render()).onSaveCenter()
  await mutations[2].mutationFn(submittedConfigs.at(-1))
  headState.connected = true
  overview(render()).onAngleChange(4)
  tree = render()
  assert.equal(field(tree, 'Начало прохода'), undefined)
  assert.equal(overview(tree).positionReady, true)
  const selectedCaptureSpeed = overview(tree).speed
  for (const side of ['left', 'center', 'right']) {
    overview(render()).onPosition(side)
    await mutations[2].mutationFn(submittedConfigs.at(-1))
    assert.equal(calls.at(-1)[0], 'edge')
    assert.equal(calls.at(-1)[1].side, side)
    assert.equal(calls.at(-1)[1].speed, 6)
    assert.equal(overview(render()).speed, selectedCaptureSpeed)
  }
  button(render(), 'Начать съёмку').props.onClick()
  assert.equal(submittedConfigs.at(-1).zifon_scan.center_h, 80)
  assert.equal(submittedConfigs.at(-1).zifon_scan.speed, selectedCaptureSpeed)
  tree = render()
  const meterLabel = 'Быстрое сканирование'
  assert.equal(button(tree, meterLabel).props.disabled, false)
  assert.ok(!content(tree).includes('Три измерения ROI'))
  assert.ok(!content(tree).includes('По умолчанию 0–20'))
  assert.ok(!content(tree).includes('Возврат на левый край на H6, затем'))
  assert.ok(!content(tree).includes('Предел экспозиции'))
  assert.equal(elements(tree, item => item.type === 'Typography' && item.props.children === 'Камера').length, 0)
  select(tree, 'Глубина цвета').props.onChange({ target: { value: 'mono8' } })
  assert.equal(field(tree, 'Максимальная экспозиция (мкс)'), undefined)
  assert.equal(field(tree, 'Gain от (дБ)').props.value, 0)
  assert.equal(field(tree, 'Gain до (дБ)').props.value, 20)
  field(tree, 'Gain до (дБ)').props.onChange({ target: { value: '-1' } })
  assert.equal(button(render(), meterLabel).props.disabled, true)
  field(render(), 'Gain до (дБ)').props.onChange({ target: { value: '18' } })
  assert.equal(button(render(), meterLabel).props.disabled, false)
  await mutations[3].mutationFn()
  const meterConfig = calls.at(-1)[1]
  assert.equal(meterConfig.scan.center_h, 80)
  assert.equal(meterConfig.scan.angle_deg, 4)
  assert.equal(meterConfig.y_start, 1)
  assert.equal(meterConfig.y_end, 2)
  assert.equal(meterConfig.gain_min_db, 0)
  assert.equal(meterConfig.gain_max_db, 18)
  assert.equal(meterConfig.max_exposure_us, 500000)
  assert.equal(meterConfig.pixel_format, 'mono8')
  assert.equal(meterConfig.dark_current_profile, null)
  meterJob = { job_id: 'meter1', status: 'running', phase: 'measuring', pass_index: 2,
    direction: 'left', progress_deg: 2, request: meterConfig, brightness_method: 'roi_absolute_max',
    passes: [{ pass_index: 1, direction: 'right', maximum: 255, minimum: 0, full_scale: 255,
      bright_fraction: .85, near_clipped_fraction: .000001, near_clipped_pixels: 1, settings: { exposure_us: 8000, gain_db: 0 } }],
    warnings: [], camera_serial: 'TEST', left_h: 78, right_h: 82 }
  tree = render()
  assert.equal(elements(tree, item => item.type === ZifonScanOverview)[0].props.scan, null)
  assert.ok(!content(tree).includes('максимум ROI'))
  assert.ok(!content(tree).includes('у потолка:'))
  assert.equal(button(tree, meterLabel).props.disabled, true)
  assert.equal(button(tree, 'Начать съёмку').props.disabled, true)
  assert.equal(overview(tree).ready, false)
  assert.equal(field(tree, 'Exposure (µs)').props.disabled, true)
  assert.equal(button(tree, 'Остановить съёмку').props.disabled, false)
  await mutations[4].mutationFn()
  assert.equal(calls.at(-1)[0], 'meter-cancel')
  meterJob = { ...meterJob, status: 'completed', verified: true, recommended_pass_index: 2,
    recommended: { exposure_us: 4200, gain_db: 0 } }
  render(); effects.forEach(effect => effect())
  tree = render()
  assert.equal(field(tree, 'Exposure (µs)').props.value, 4200)
  assert.equal(field(tree, 'Gain (dB)').props.value, 0)
  assert.ok(!content(tree).includes('Применено по замеру'))
  assert.equal(button(tree, 'Вернуть исходные Exposure/Gain'), undefined)
  field(tree, 'Exposure (µs)').props.onChange({ target: { value: '5000' } })
  render(); effects.forEach(effect => effect())
  assert.equal(field(render(), 'Exposure (µs)').props.value, 5000) // Completed polling must not undo a manual edit.
  calibrationResult = { roi_y_start: 1, roi_y_end: 2, wavelengths_nm: [400, 900],
    geometry: { binning: { horizontal: 2, vertical: 2 }, roi: null, mode: '2048x1536@60' } }
  const calibratedPreview = elements(render(), item => item.type === 'Card' && item.props['aria-label'] === 'Предпросмотр и калибровка')[0]
  const previewItems = elements(calibratedPreview, () => true)
  const rangeIndex = previewItems.findIndex(item => item.type === previewRange.PreviewRange)
  const infoIndex = previewItems.findIndex(item => item.type === 'Alert' && content(item).includes('Профиль задаёт Y'))
  const selectIndex = previewItems.findIndex(item => item.type === 'Select' && item.props.label === 'Калибровка для съёмки')
  const imageIndex = previewItems.findIndex(item => item.type === 'img' && item.props.alt === 'preview')
  assert.ok(infoIndex > rangeIndex && rangeIndex >= 0)
  assert.ok(selectIndex >= 0 && selectIndex < imageIndex)
  select(render(), 'Темновой профиль').props.onChange({ target: { value: 'dark_test' } })
  tree = render()
  assert.equal(previewConfig.darkCurrentProfile, 'dark_test')
  assert.ok(!Object.hasOwn(syncConfig, 'dark_current_profile'))
  previewDark = { profile_id: 'dark_test', applied: false, error: 'Несовместимый режим' }
  assert.ok(content(render()).includes('Коррекция не применяется:'))
  previewDark = { profile_id: 'dark_test', applied: true, error: null }
  assert.ok(content(render()).includes('Темновой профиль применён к Preview и измерениям'))
  render()
  await mutations[3].mutationFn()
  assert.equal(calls.at(-1)[1].dark_current_profile, 'dark_test')
  select(render(), 'Темновой профиль').props.onChange({ target: { value: '' } })
  render()
  assert.equal(previewConfig.darkCurrentProfile, null)
  await mutations[3].mutationFn()
  assert.equal(calls.at(-1)[1].dark_current_profile, null)
  console.log('recording diagnostics rendering, format payload, frozen status, and catalog checks passed')
})().catch(error => { console.error(error); process.exitCode = 1 })

for (const bitDepth of [8, 16]) {
  const props = { bitDepth, statistics: { min: 10, max: 100 } }
  const visible = renderToStaticMarkup(React.createElement(previewRange.PreviewRange, props))
  const hidden = renderToStaticMarkup(React.createElement(previewRange.PreviewRange, { ...props, showHeading: false }))
  assert.ok(visible.includes('Диапазон в спектральной области'))
  assert.ok(!hidden.includes('Диапазон в спектральной области'))
  assert.ok(hidden.includes('Мин.: 10') && hidden.includes('Макс.: 100'))
  assert.ok(hidden.includes(bitDepth === 8 ? '255' : '65535'))
}

{
  const corrected = { min: 0, max: 217.25, bit_depth: 8, raw_max: 255, raw_near_clipped_pixels: 1 }
  const saturated = renderToStaticMarkup(React.createElement(previewRange.PreviewRange, { bitDepth: 8, statistics: corrected }))
  assert.ok(saturated.includes('Макс.: 217.3'))
  assert.ok(saturated.includes('Насыщение исходного сигнала камеры'))
  const safe = renderToStaticMarkup(React.createElement(previewRange.PreviewRange, { bitDepth: 8, statistics: { ...corrected, raw_max: 240, raw_near_clipped_pixels: 0 } }))
  assert.ok(!safe.includes('Насыщение исходного сигнала камеры'))
}
