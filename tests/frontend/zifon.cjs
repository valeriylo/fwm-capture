const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const path = require('node:path')
const root = process.argv[2]
const req = require('node:module').createRequire(path.join(root, 'frontend/package.json'))
const ts = req('typescript')
const calls = [], session = new Map(), modules = new Map()
const state = { connected: false, can_control: false, phase: 'disconnected', fault: false,
  operation: null, may_be_moving: false, capabilities: { vertical: false, points: false }, points: { A: null, B: null } }
let apiError = null, pending = false, closed = false
const catalog = { ports: [{ device: 'COM_TEST', description: 'ESP32' }] }
const api = new Proxy({}, { get: (_, name) => (...args) => { calls.push([name, args]); return Promise.resolve(state) } })
const imports = {
  react: { useState: initial => [typeof initial === 'function' ? initial() : initial, () => {}], useEffect: () => {} },
  '@mui/material': new Proxy({}, { get: (_, key) => String(key) }),
  '@tanstack/react-query': {
    useQueryClient: () => ({ setQueryData: () => {} }),
    useQuery: ({ queryKey }) => queryKey[0] === 'zifon-status'
      ? { data: state, isError: !!apiError, error: apiError }
      : { data: catalog, refetch: () => {} },
    useMutation: () => ({ isPending: pending, mutate: action => action() }),
  },
  '../api/client': { api },
  '../hooks/useSessionState': { useSessionState: (_, field, initial) => [session.has(field) ? session.get(field) : initial, value => session.set(field, value)] },
}
function load(file) {
  if (modules.has(file)) return modules.get(file).exports
  const moduleObject = { exports: {} }; modules.set(file, moduleObject)
  const compiled = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText
  vm.runInNewContext(compiled, { module: moduleObject, exports: moduleObject.exports,
    require: name => {
      if (imports[name]) return imports[name]
      if (name.startsWith('.')) {
        const base = path.resolve(path.dirname(file), name)
        return load(fs.existsSync(base+'.tsx') ? base+'.tsx' : base+'.ts')
      }
      return req(name)
    } })
  return moduleObject.exports
}
function expand(tree) {
  if (Array.isArray(tree)) return tree.map(expand)
  if (!tree || typeof tree !== 'object' || !tree.props) return tree
  if (typeof tree.type === 'function') return expand(tree.type(tree.props))
  return { ...tree, props: { ...tree.props, children: expand(tree.props.children) } }
}
const Connection = load(path.join(root, 'frontend/src/components/ZifonConnection.tsx')).ZifonConnection
const Control = load(path.join(root, 'frontend/src/components/ZifonControl.tsx')).ZifonControl
const connection = () => expand(Connection())
const render = () => expand(Control({ onClose: () => { closed = true } }))
function nodes(tree) {
  if (Array.isArray(tree)) return tree.flatMap(nodes)
  if (!tree || typeof tree !== 'object' || !tree.props) return []
  return [tree, ...nodes(tree.props.children)]
}
function text(tree) {
  if (Array.isArray(tree)) return tree.map(text).join(' ')
  return tree && typeof tree === 'object' ? text(tree.props?.children) : String(tree ?? '')
}
const button = (tree, label) => nodes(tree).find(n => n.type === 'Button' && text(n).replace(/\s+/g, ' ').trim() === label)
const field = (tree, label) => nodes(tree).find(n => n.type === 'TextField' && n.props.label === label)
let tree = connection()
assert.equal(button(tree, 'Подключить ESP32').props.disabled, true)
assert.equal(button(tree, 'Влево'), undefined)
assert.equal(field(tree, 'Скорость H'), undefined)
field(tree, 'USB-порт ESP32').props.onChange({ target: { value: 'COM_TEST' } })
tree = connection()
assert.equal(button(tree, 'Подключить ESP32').props.disabled, false)
button(tree, 'Подключить ESP32').props.onClick()
assert.deepEqual(calls.pop(), ['connectZifon', ['COM_TEST']])
Object.assign(state, { connected: true, port: 'COM_TEST', h: null, v: null, fresh: false, age_ms: null })
tree = render()
assert.ok(text(tree).includes('Ожидаем ответ головки'))
assert.equal(button(tree, 'Влево').props.disabled, true)
assert.equal(field(tree, 'Скорость H').props.value, '')
Object.assign(state, { h: 346, v: 18.1, h_speed: 8, v_speed: 8, age_ms: 5000 })
assert.ok(text(render()).includes('Ожидаем ответ головки'))
Object.assign(state, { fresh: true, age_ms: 20, can_control: true, head_connected: true })
tree = render()
assert.equal(button(tree, 'Влево').props.disabled, false)
button(tree, 'Влево').props.onClick()
assert.deepEqual(calls.pop(), ['moveZifon', ['right', 1]])
button(tree, 'Вправо').props.onClick()
assert.deepEqual(calls.pop(), ['moveZifon', ['left', 1]])
field(tree, 'Скорость H').props.onChange({ target: { value: '1' } })
assert.deepEqual(calls.pop(), ['setZifonSpeed', ['H', 1]])
assert.equal(button(tree, 'Вверх').props.disabled, true)
assert.equal(button(tree, 'Сохранить A').props.disabled, true)
assert.ok(text(tree).includes('нужна новая прошивка'))
Object.assign(state.capabilities, { vertical: true, points: true, experimental: true })
tree = render()
for (const [label, direction] of [['Вверх', 'up'], ['Вниз', 'down']]) {
  assert.equal(button(tree, label).props.disabled, false)
  button(tree, label).props.onClick()
  assert.deepEqual(calls.pop(), ['moveZifon', [direction, 1]])
}
assert.equal(button(tree, 'Перейти в A').props.disabled, true)
button(tree, 'Сохранить A').props.onClick()
assert.deepEqual(calls.pop(), ['setZifonPoint', ['A']])
state.points.A = { h: 346, v: 18.1 }
tree = render()
assert.ok(text(tree).includes('H 346.0° · V 18.1°'))
assert.equal(button(tree, 'Перейти в A').props.disabled, false)
button(tree, 'Перейти в A').props.onClick()
assert.deepEqual(calls.pop(), ['gotoZifonPoint', ['A']])
assert.ok(button(tree, 'Перезаписать A'))
field(tree, 'Поворот, с').props.onChange({ target: { value: '3' } })
assert.equal(field(render(), 'Поворот, с').props.value, 3)
Object.assign(state, { operation: 'goto_a', phase: 'queued', can_control: false })
tree = render()
for (const label of ['Вправо', 'Вверх', 'Сохранить B', 'Перейти в A']) assert.equal(button(tree, label).props.disabled, true)
assert.equal(button(tree, 'Остановить').props.disabled, false)
button(tree, 'Остановить').props.onClick()
assert.deepEqual(calls.pop(), ['stopZifon', []])
button(tree, 'Закрыть').props.onClick()
assert.ok(closed)
assert.ok(text(tree).includes('Закрытие окна не останавливает'))
Object.assign(state, { fault: true, may_be_moving: true, phase: 'fault' })
tree = render()
assert.ok(button(tree, 'Головка выключена — подтвердить'))
assert.ok(text(tree).includes('не отключает её питание'))
assert.ok(button(connection(), 'Головка выключена — подтвердить'))
apiError = new Error('server unavailable')
state.can_control = true
tree = render()
for (const label of ['Влево', 'Вниз', 'Перейти в A']) assert.equal(button(tree, label).props.disabled, true)
assert.ok(text(tree).includes('не обновляются'))
assert.ok(text(tree).includes('Если головка движется, выключите её питание'))
console.log('ZIFON separate window, firmware capabilities, A/B, busy/fault/API-loss states passed')
Object.assign(state, { head_connected: true, fresh: false, control_mode: 'live', age_ms: 250, fault: false, operation: null })
apiError = null
tree = render()
const diagnostics = nodes(tree).find(n => n.type === 'Accordion')
assert.ok(diagnostics && !diagnostics.props.defaultExpanded)
assert.ok(text(diagnostics).includes('Возраст данных'))
Object.assign(state, { max_gap_ms: 180, feedback_count: 700, radio_gap_count: 0 })
Object.assign(state.capabilities, { vertical_poll: true, link_diag: true })
const linkDetails = nodes(render()).find(n => n.type === 'Accordion')
assert.ok(text(linkDetails).includes('180') && text(linkDetails).includes('700'))
assert.ok(!text(render()).includes('наклон может прерываться'))
const mainText = nodes(tree).filter(n => n.type === 'Typography' && !nodes(diagnostics).includes(n)).map(text).join(' ')
assert.ok(!mainText.includes('Возраст данных'))
assert.ok(nodes(tree).find(n => n.type === 'Chip' && n.props.label === 'Головка на связи'))
pending = true
assert.equal(button(render(), 'Влево').props.disabled, true)
const layout = fs.readFileSync(path.join(root, 'frontend/src/components/Layout.tsx'), 'utf8')
assert.match(layout, /aria-labelledby="zifon-window-title"/)
assert.match(layout, /<DialogTitle id="zifon-window-title">Zyfon<\/DialogTitle>/)
assert.match(layout, /<ZifonControl onClose=/)

// The panel owns the centered plan and exposes guarded motion targets.
const Overview = load(path.join(root, 'frontend/src/components/ZifonScanOverview.tsx')).ZifonScanOverview
const overviewHead = { connected: true, head_connected: true, fresh: true,
  h: 100, v: 25, h_speed: 6, center: { h: 100, v: 25 } }
const overviewCalls = []
const overview = (props = {}) => expand(Overview({ angleDeg: 60, speed: 3,
  head: overviewHead, updatedAt: Date.now(), apiError: false,
  ready: true, positionReady: true, disabled: false,
  onAngleChange: value => overviewCalls.push(['angle', value]),
  onSpeedChange: value => overviewCalls.push(['speed', value]),
  onMove: side => overviewCalls.push(['move', side]),
  onPosition: side => overviewCalls.push(['position', side]),
  onSaveCenter: () => overviewCalls.push(['center']), ...props }))
const svg = tree => nodes(tree).find(n => n.props.component === 'svg')
const target = (tree, label) => nodes(tree).find(n => n.props.role === 'button' && n.props['aria-label'] === label)
const move = (tree, side) => nodes(tree).find(n => n.type === 'Button' && n.props['aria-label'] === `Повернуть ${side}`)
let summary = overview()
assert.ok(!text(summary).includes('На связи'))
for (const removed of ['Относительно центра', 'Правее центра', 'Левее центра', 'Проход симметрично центру', 'Начало', 'Конец']) {
  assert.ok(!text(summary).includes(removed))
}
assert.equal(field(summary, 'Угол прохода, °').props.value, 60)
assert.equal(field(summary, 'Скорость H').props.value, 3)
field(summary, 'Угол прохода, °').props.onChange({ target: { value: '90' } })
field(summary, 'Скорость H').props.onChange({ target: { value: '5' } })
assert.deepEqual(overviewCalls.splice(0), [['angle', 90], ['speed', 5]])
assert.ok(svg(overview({ angleDeg: 90, speed: 5 })).props['aria-label'].includes('90 градусов. Скорость съёмки H5'))
for (const [h, rotation] of [[70, 30], [130, -30]]) {
  summary = overview({ head: { ...overviewHead, h } })
  assert.ok(nodes(summary).some(n => n.props.transform === `rotate(${rotation} 160 174)`))
}
summary = overview({ head: { ...overviewHead, h: 1, center: { h: 359, v: 25 } } })
assert.ok(svg(summary).props['aria-label'].includes('−2.0°'))
summary = overview({ head: { ...overviewHead, h: 359, center: { h: 1, v: 25 } } })
assert.ok(svg(summary).props['aria-label'].includes('+2.0°'))
summary = overview({ scan: { requested_deg: 40, speed: 4 }, disabled: true })
assert.equal(field(summary, 'Угол прохода, °').props.value, 40)
assert.equal(field(summary, 'Скорость H').props.value, 4)
assert.equal(field(summary, 'Угол прохода, °').props.disabled, true)
const targets = [['Перейти на левый край', 'right'], ['Вернуться в центр', 'center'], ['Перейти на правый край', 'left']]
for (const [label, side] of targets) {
  const line = target(overview(), label)
  assert.equal(line.props['aria-disabled'], false)
  assert.equal(line.props.tabIndex, 0)
  line.props.onClick()
  let prevented = false
  line.props.onKeyDown({ key: 'Enter', preventDefault: () => { prevented = true } })
  assert.ok(prevented)
  line.props.onKeyDown({ key: ' ', preventDefault: () => {} })
  assert.deepEqual(overviewCalls.splice(0), [['position', side], ['position', side], ['position', side]])
}
move(overview(), 'влево').props.onClick()
move(overview(), 'вправо').props.onClick()
button(overview(), 'Обновить центр кадра').props.onClick()
assert.deepEqual(overviewCalls.splice(0), [['move', 'right'], ['move', 'left'], ['center']])
for (const props of [{ apiError: true }, { updatedAt: Date.now() - 5000 }, { head: { ...overviewHead, fresh: false } },
  { disabled: true }, { ready: false }]) {
  summary = overview(props)
  assert.equal(move(summary, 'влево').props.disabled, true)
  assert.equal(button(summary, 'Обновить центр кадра').props.disabled, true)
  for (const [label] of targets) {
    const line = target(summary, label)
    assert.equal(line.props['aria-disabled'], true)
    line.props.onClick()
    line.props.onKeyDown({ key: 'Enter', preventDefault: () => {} })
  }
  assert.deepEqual(overviewCalls.splice(0), [])
}
for (const props of [{ apiError: true }, { updatedAt: Date.now() - 5000 }, { head: { ...overviewHead, fresh: false } }]) {
  summary = overview(props)
  assert.ok(svg(summary).props['aria-label'].includes('Последнее известное'))
  assert.ok(nodes(summary).some(n => n.props.strokeDasharray === '4 4'))
}
summary = overview({ head: { ...overviewHead, center: null } })
assert.ok(button(summary, 'Задать центр кадра'))
assert.ok(svg(summary).props['aria-label'].includes('неизвестно'))
for (const [label] of targets) assert.equal(target(summary, label).props['aria-disabled'], true)
summary = overview({ head: { ...overviewHead, v: 26 } })
assert.ok(text(summary).includes('Наклон изменился'))
assert.equal(target(summary, 'Вернуться в центр').props['aria-disabled'], true)
summary = overview({ head: { ...overviewHead, h: 150 } })
assert.ok(!text(summary).includes('Камера вне угла прохода'))
assert.ok(svg(summary).props['aria-label'].includes('−50.0°'))
assert.ok(nodes(summary).some(n => n.props.transform === 'rotate(-50 160 174)' && n.props.sx?.color === 'warning.main'))
summary = overview({ head: undefined, updatedAt: 0 })
assert.ok(text(summary).includes('Zyfon не подключена'))
for (const angleDeg of [0, 1, 2.1, NaN, Infinity, 181]) {
  summary = overview({ angleDeg })
  assert.equal(field(summary, 'Угол прохода, °').props.error, true)
  assert.equal(target(summary, 'Вернуться в центр').props['aria-disabled'], true)
  assert.ok(!svg(summary).props['aria-label'].includes('NaN'))
}
assert.equal(button(overview(), 'Остановить головку'), undefined)
assert.ok(!text(overview()).includes('Обзор Zyfon'))
assert.ok(!text(overview()).includes('Головка сейчас'))
console.log('ZIFON interactive centered panel, keyboard targets, motion guards and stale feedback checks passed')

// Direct SPI controller uses the same guarded API without claiming an ESP32.
catalog.ports = [{ device: 'nrf24://spi0', description: 'nRF24L01 · Raspberry Pi SPI0' }]
session.set('zifon-port', 'nrf24://spi0')
Object.assign(state, { connected: false, port: null, phase: 'disconnected', fault: false })
apiError = null; pending = false
tree = connection()
assert.ok(field(tree, 'Контроллер Zyfon'))
assert.equal(button(tree, 'Подключить контроллер').props.disabled, false)
button(tree, 'Подключить контроллер').props.onClick()
assert.deepEqual(calls.pop(), ['connectZifon', ['nrf24://spi0']])
Object.assign(state, { connected: true, port: 'nrf24://spi0' })
assert.ok(nodes(connection()).some(n => n.type === 'Chip' && n.props.label === 'SPI-контроллер подключён'))
console.log('Direct SPI controller selection and labels passed')
