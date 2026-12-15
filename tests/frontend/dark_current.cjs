const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const path = require('node:path')
const root = process.argv[2]
const ts = require(path.join(root, 'frontend/node_modules/typescript'))
const frontendRequire = require('node:module').createRequire(path.join(root, 'frontend/package.json'))
const React = frontendRequire('react')
function load(relative, imports = {}, globals = {}) {
  const filename = path.join(root, relative)
  const compiled = ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText
  const module = { exports: {} }
  vm.runInNewContext(compiled, { module, exports: module.exports,
    require: name => Object.hasOwn(imports, name) ? imports[name] : frontendRequire(name), ...globals,
  }, { filename })
  return module.exports
}
function elements(tree, predicate) {
  if (Array.isArray(tree)) return tree.flatMap(child => elements(child, predicate))
  if (!tree || typeof tree !== 'object' || !tree.props) return []
  return [...(predicate(tree) ? [tree] : []), ...elements(tree.props.children, predicate)]
}
function text(tree) {
  if (Array.isArray(tree)) return tree.map(text).join(' ').replace(/\s+/g, ' ').trim()
  if (tree == null || typeof tree === 'boolean') return ''
  return typeof tree === 'object' ? text(tree.props?.children) : String(tree)
}
const button = (tree, label) => elements(tree, node => node.type === 'Button' && text(node) === label)[0]
const field = (tree, label) => elements(tree, node => node.type === 'TextField' && node.props.label === label)[0]
const select = (tree, label) => elements(tree, node => node.type === 'Select' && node.props.label === label)[0]
const checkbox = (tree, label) => elements(tree, node => node.type === 'FormControlLabel' && node.props.label === label)[0].props.control
const mui = new Proxy({}, { get: (_target, key) => String(key) })
const profile = { id: 'dark-test', name: 'Профиль', camera_model: 'Synthetic', camera_serial: '123',
  created_at: '2026-10-09', configuration_count: 180, ranges: { exposure_us: [1000, 40000], gain_db: [0, 24] },
  pixel_formats: ['mono8', 'mono16'], binnings: [{ horizontal: 1, vertical: 1 }, { horizontal: 2, vertical: 2 }],
  frame_count: 2880, mode: '2048x1536@60', bytes: 65536, warnings: [],
}
const running = { job_id: 'first', status: 'running', progress: 0.1, completed_configurations: 18, total_configurations: 180,
  elapsed_seconds: 10, remaining_seconds: null, stage: 'settling_and_averaging', error: null, profile_id: null, warnings: [],
  current_configuration: { exposure_us: 5000, gain_db: 12, pixel_format: 'mono16', binning: { horizontal: 2, vertical: 2 } },
}
function harness(ComponentFile, componentName, extraImports = {}) {
  const states = [], cache = new Map(), calls = []
  let cursor = 0, effects = [], mutations = [], options = []
  const camera = { connected: true, serial: '123', model: 'Synthetic', dark_current_active: false, recording_active: false }
  const data = {
    'camera-status': camera,
    'camera-modes': { modes: [{ id: '2048x1536@60', width: 2048, height: 1536, fps: 60, pixel_formats: ['mono8', 'mono16'] }] },
    'camera-properties': { properties: [{ id: 'ExposureTime', value: 10000, min: 100, max: 1000000 }, { id: 'Gain', value: 4, min: 0, max: 24 }] },
    'dark-current-profiles': { profiles: [profile] }, 'dark-current-active': { job: null },
    'dark-current-plan': { configurations: 180, frames: 3420, estimated_seconds: 90, estimated_bytes: 1024 ** 3, exposures_us: [1000, 40000], gains_db: [0, 24] },
    'recording-files': { files: [{ path: 'scan.raw', name: 'scan.raw' }, { path: 'dark.raw', name: 'dark.raw' }] },
    'recording-name': { output_name: 'scan_001' },
    calibration: { profiles: [{ name: 'default' }, { name: 'default_2x2' }] },
  }
  const errors = {}, fetching = {}, pending = {}
  let debounceReady = true
  const client = {
    cancelQueries: async config => calls.push(['cancel', config.queryKey]),
    invalidateQueries: async config => calls.push(['invalidate', config.queryKey]),
    setQueryData: (key, update) => {
      const before = cache.has(key[0]) ? cache.get(key[0]) : data[key[0]]
      cache.set(key[0], typeof update === 'function' ? update(before) : update)
      calls.push(['set', key])
    },
  }
  const react = { ...React, useState: initial => {
    const index = cursor++
    if (!(index in states)) states[index] = typeof initial === 'function' ? initial() : initial
    return [states[index], value => { states[index] = typeof value === 'function' ? value(states[index]) : value }]
  }, useRef: initial => {
    const index = cursor++
    if (!(index in states)) states[index] = { current: initial }
    return states[index]
  }, useMemo: callback => callback(), useCallback: callback => callback, useEffect: callback => effects.push(callback) }
  const queries = {
    useQueryClient: () => client,
    useQuery: config => {
      options.push(config)
      const key = config.queryKey[0]
      return { data: cache.has(key) ? cache.get(key) : data[key], error: errors[key], isFetching: !!fetching[key],
        isPending: !!pending[key], isSuccess: !errors[key] && !pending[key], refetch: () => calls.push(['refetch', key]) }
    },
    useMutation: config => {
      const index = mutations.push(config) - 1
      return { isPending: false, mutate: snapshot => calls.push(['mutate', index, snapshot]) }
    },
  }
  const api = new Proxy({}, { get: (_target, key) => async (...args) => { calls.push(['api', key, args]); return key === 'startBuild' ? { job_id: 'build', status: 'queued' } : running } })
  const imports = { react, '@mui/material': mui, '@tanstack/react-query': queries,
    '../hooks/useSessionState': { useSessionState: (_page, _field, initial) => react.useState(initial), useSessionRef: (_page, _field, initial) => react.useRef(initial) },
    '../api/client': { api }, '../constants/capture': load('frontend/src/constants/capture.ts'),
    '../constants/calibration': load('frontend/src/constants/calibration.ts'),
    '../hooks/useDebouncedValue': { useDebouncedValue: value => debounceReady ? value : 'previous inputs' },
    '../hooks/useCalibrationProfile': { useCalibrationProfile: () => ({ profile: 'recorded', setProfile: () => {} }), calibrationDirectionCaption: () => '' },
    '../hooks/useSpectralRows': { useSpectralRows: () => ({ rows: { start: 1, end: 2 }, valid: true }) },
    '../components/SpectralCalibrationCard': { SpectralCalibrationCard: () => null },
    '../components/StageCalibrationCard': { StageCalibrationCard: () => null },
    'react-router-dom': { Link: 'Link', useNavigate: () => () => {} }, ...extraImports,
  }
  const component = load(ComponentFile, imports)[componentName]
  return { data, errors, fetching, pending, calls, cache, camera, client,
    render: () => { cursor = 0; effects = []; mutations = []; options = []; return component() },
    flush: () => effects.forEach(effect => effect()), mutations: () => mutations, options: () => options,
    setDebounce: ready => { debounceReady = ready },
  }
}
;(async () => {
  const page = harness('frontend/src/pages/DarkCurrentPage.tsx', 'DarkCurrentPage')
  let tree = page.render()
  page.flush(); tree = page.render()
  const catalog = elements(tree, node => node.type === 'Card' && node.props.component === 'aside' && node.props['aria-label'] === 'Сохранённые профили')[0]
  assert.ok(catalog)
  assert.equal(elements(catalog, node => node.type === 'Accordion').length, 0)
  assert.equal(select(tree, 'Режим камеры'), undefined)
  assert.equal(select(tree, 'Частота кадров').props.value, '2048x1536@60')
  assert.deepEqual(elements(select(tree, 'Частота кадров'), node => node.type === 'MenuItem').map(node => node.props.value), ['2048x1536@60', '2048x1536@120'])
  assert.equal(JSON.parse(page.options().find(option => option.queryKey[0] === 'dark-current-plan').queryKey[1]).mode, '2048x1536@60')
  assert.ok(!text(tree).includes('Область сенсора и подготовка'))
  assert.ok(!elements(tree, node => node.type === 'TextField' && node.props.size === 'small').length)
  const parameterColumn = elements(tree, node => node.type === 'Stack').find(node => {
    const cards = elements(node, item => item.type === 'Card')
    return cards.length === 2 && cards[0].props['aria-label'] === 'Параметры измерения' && cards[1].props['aria-label'] === 'Диапазоны камеры'
  })
  assert.ok(parameterColumn)
  for (const label of ['Диапазоны камеры', 'Параметры измерения', 'Запуск съёмки']) {
    assert.equal(elements(tree, node => node.type === 'Card' && node.props['aria-label'] === label).length, 1)
  }
  assert.ok(!elements(tree, node => node.type === 'Typography' && node.props.children === 'Темновые токи').length)
  assert.ok(elements(tree, node => node.type === 'Accordion').every(node => !node.props.defaultExpanded))
  assert.equal(field(tree, 'Экспозиция от, мкс').props.value, 2500)
  assert.equal(field(tree, 'Экспозиция до, мкс').props.value, 40000)
  assert.equal(field(tree, 'Усиление до, дБ').props.value, 24)
  assert.equal(field(tree, 'Точек экспозиции').props.value, 9)
  assert.equal(field(tree, 'Точек усиления').props.value, 5)
  assert.equal(elements(tree, node => node.type === 'FormControlLabel' && ['1×2', '2×1'].includes(node.props.label)).length, 0)
  assert.ok(text(tree).includes('примерно 1 мин 30 с'))
  assert.ok(text(tree).includes('Место для сбора: до 1.0 ГБ'))
  assert.ok(text(tree).includes('после прогрева камеры'))
  assert.ok(text(tree).includes('Режим: 2048×1536 · 60 кадров/с'))
  assert.equal(button(tree, 'Начать съёмку').props.disabled, true)
  checkbox(tree, 'Объектив закрыт: свет не попадает на сенсор').props.onChange({ target: { checked: true } })
  tree = page.render()
  assert.equal(button(tree, 'Начать съёмку').props.disabled, false)
  page.pending['dark-current-active'] = true
  assert.equal(button(page.render(), 'Начать съёмку').props.disabled, true)
  page.pending['dark-current-active'] = false
  page.errors['dark-current-plan'] = new Error('Формат не поддерживается')
  tree = page.render()
  assert.equal(button(tree, 'Начать съёмку').props.disabled, true)
  assert.ok(text(tree).includes('Формат не поддерживается'))
  delete page.errors['dark-current-plan']
  field(tree, 'Экспозиция до, мкс').props.onChange({ target: { value: '2500' } })
  field(tree, 'Усиление до, дБ').props.onChange({ target: { value: '0' } })
  tree = page.render()
  assert.equal(field(tree, 'Точек экспозиции').props.value, 1)
  assert.equal(field(tree, 'Точек усиления').props.value, 1)
  assert.equal(field(tree, 'Точек усиления').props.disabled, true)
  page.setDebounce(false)
  tree = page.render()
  assert.equal(button(tree, 'Начать съёмку').props.disabled, true)
  assert.ok(!text(tree).includes('Место для сбора: до')) // The old estimate cannot describe changed inputs.
  page.setDebounce(true)
  for (const label of ['8 бит', '16 бит']) checkbox(tree, label).props.onChange({ target: { checked: false } })
  assert.equal(button(page.render(), 'Начать съёмку').props.disabled, true)
  checkbox(page.render(), '16 бит').props.onChange({ target: { checked: true } })
  tree = page.render()
  field(tree, 'Кадров на точку').props.onChange({ target: { value: '129' } })
  assert.equal(button(page.render(), 'Начать съёмку').props.disabled, true)
  field(page.render(), 'Кадров на точку').props.onChange({ target: { value: '16' } })
  tree = page.render()
  select(tree, 'Частота кадров').props.onChange({ target: { value: '2048x1536@120' } })
  tree = page.render()
  const plan120 = page.options().find(option => option.queryKey[0] === 'dark-current-plan')
  assert.equal(JSON.parse(plan120.queryKey[1]).mode, '2048x1536@120')
  await plan120.queryFn()
  assert.equal(page.calls.at(-1)[2][0].mode, '2048x1536@120')
  button(tree, 'Начать съёмку').props.onClick()
  const snapshot = page.calls.at(-1)[2]
  assert.equal(snapshot.exposure_points, 1)
  assert.equal(snapshot.gain_points, 1)
  assert.equal(snapshot.roi, null)
  assert.equal(snapshot.mode, '2048x1536@120')
  assert.deepEqual([...snapshot.pixel_formats], ['mono16'])
  await page.mutations()[0].mutationFn(snapshot)
  assert.equal(page.calls.at(-1)[1], 'startDarkCurrent')
  assert.equal(page.calls.at(-1)[2][0].mode, '2048x1536@120')
  page.mutations()[0].onSuccess(running)
  tree = page.render()
  assert.equal(field(tree, 'Экспозиция от, мкс').props.disabled, true)
  assert.equal(select(tree, 'Частота кадров').props.disabled, true)
  assert.equal(button(tree, 'Начать съёмку').props.disabled, true)
  assert.ok(text(tree).includes('Осталось примерно —')) // Unknown ETA stays unknown.
  assert.ok(text(tree).includes('Усреднение кадров'))
  assert.ok(!text(tree).includes('settling_and_averaging'))
  for (const [stage, label] of [['saving', 'Сохранение измерения'], ['restoring', 'Восстановление настроек'], ['finalizing', 'Проверка и сохранение профиля']]) {
    page.data['dark-current-job'] = { ...running, stage, progress: 1 }
    page.render(); page.flush()
    assert.ok(text(page.render()).includes(label)) // 100% captured still has a visible save/restore phase.
  }
  const cancelling = { ...running, status: 'cancelling' }
  await page.mutations()[1].onSuccess(cancelling)
  page.data['dark-current-job'] = running
  page.render(); page.flush(); tree = page.render()
  assert.ok(button(tree, 'Отмена запрошена').props.disabled)
  const completed = { ...running, status: 'completed', stage: 'completed', progress: 1, completed_configurations: 180, profile_id: 'dark-test', remaining_seconds: 0 }
  page.data['dark-current-job'] = completed
  page.render(); page.flush(); tree = page.render()
  assert.ok(text(tree).includes('Профиль сохранён'))
  assert.equal(text(tree).match(/Профиль сохранён/g).length, 1)
  page.data['dark-current-job'] = running
  page.render(); page.flush(); tree = page.render()
  assert.ok(text(tree).includes('Профиль сохранён'))
  assert.ok(!button(tree, 'Отменить съёмку'))
  assert.ok(page.calls.some(([action, key]) => action === 'invalidate' && key[0] === 'dark-current-profiles'))
  // New mount restores the server-owned task; a stale status of another job cannot overwrite it.
  const reconnect = harness('frontend/src/pages/DarkCurrentPage.tsx', 'DarkCurrentPage')
  const recoveredRequest = { name: 'Профиль после перезагрузки', mode: '2048x1536@120',
    exposure_min_us: 1200, exposure_max_us: 9600, exposure_points: 2, gain_min_db: 3, gain_max_db: 15, gain_points: 2,
    frame_count: 6, pixel_formats: ['mono8', 'mono16'], binnings: [{ horizontal: 1, vertical: 1 }, { horizontal: 2, vertical: 2 }, { horizontal: 1, vertical: 2 }, { horizontal: 2, vertical: 1 }],
    roi: { x: 0, y: 16, width: 512, height: 256 },
  }
  const recoveredJob = { ...running, job_id: 'persisted', total_configurations: 32, completed_configurations: 1, request: recoveredRequest }
  reconnect.data['dark-current-active'] = { job: recoveredJob }
  reconnect.camera.dark_current_active = true
  reconnect.render(); reconnect.flush(); reconnect.render(); reconnect.flush(); tree = reconnect.render()
  assert.equal(button(tree, 'Начать съёмку').props.disabled, true)
  assert.ok(button(tree, 'Отменить съёмку'))
  assert.equal(reconnect.options().find(option => option.queryKey[0] === 'camera-properties').enabled, false)
  assert.equal(field(tree, 'Название профиля').props.value, recoveredRequest.name)
  assert.equal(field(tree, 'Экспозиция от, мкс').props.value, 1200)
  assert.equal(field(tree, 'Экспозиция до, мкс').props.value, 9600)
  assert.equal(field(tree, 'Усиление от, дБ').props.value, 3)
  assert.equal(field(tree, 'Усиление до, дБ').props.value, 15)
  assert.equal(field(tree, 'Точек экспозиции').props.value, 2)
  assert.equal(field(tree, 'Точек усиления').props.value, 2)
  assert.equal(field(tree, 'Кадров на точку').props.value, 6)
  assert.equal(field(tree, 'Y'), undefined)
  assert.equal(field(tree, 'Ширина'), undefined)
  assert.equal(field(tree, 'Высота'), undefined)
  assert.equal(select(tree, 'Режим камеры'), undefined)
  for (const label of ['8 бит', '16 бит', '1×1 (без биннинга)', '2×2 (4 пикселя → 1)', '1×2', '2×1', 'Объектив закрыт: свет не попадает на сенсор']) {
    assert.equal(checkbox(tree, label).props.checked, true)
  }
  const restoredBody = JSON.parse(reconnect.options().find(option => option.queryKey[0] === 'dark-current-plan').queryKey[1])
  assert.deepEqual(restoredBody.binnings, recoveredRequest.binnings)
  assert.equal(restoredBody.mode, '2048x1536@120')
  assert.equal(select(tree, 'Частота кадров').props.value, '2048x1536@120')
  assert.equal(select(tree, 'Частота кадров').props.disabled, true)
  assert.equal(restoredBody.roi, null)
  assert.equal(reconnect.data['dark-current-active'].job.request.mode, recoveredRequest.mode)
  reconnect.data['dark-current-job'] = completed
  reconnect.render(); reconnect.flush(); tree = reconnect.render()
  assert.ok(!text(tree).includes('Профиль сохранён'))
  reconnect.data['dark-current-job'] = { ...recoveredJob, status: 'completed', stage: 'completed', progress: 1, completed_configurations: 32 }
  reconnect.render(); reconnect.flush(); reconnect.render(); reconnect.flush(); tree = reconnect.render()
  assert.equal(checkbox(tree, 'Объектив закрыт: свет не попадает на сенсор').props.checked, false)
  // Edits for another run survive both camera-property refresh and repeated status snapshots.
  reconnect.camera.dark_current_active = false
  field(tree, 'Название профиля').props.onChange({ target: { value: 'Следующий сбор' } })
  reconnect.render(); reconnect.flush(); tree = reconnect.render()
  assert.equal(field(tree, 'Название профиля').props.value, 'Следующий сбор')
  assert.equal(field(tree, 'Экспозиция от, мкс').props.value, 1200)
  assert.ok(reconnect.calls.some(([action, key]) => action === 'invalidate' && key[0] === 'camera-properties'))
  select(tree, 'Частота кадров').props.onChange({ target: { value: '2048x1536@60' } })
  reconnect.render(); reconnect.flush(); tree = reconnect.render()
  assert.equal(select(tree, 'Частота кадров').props.value, '2048x1536@60') // Late polls cannot undo the next run's choice.
  const legacy = harness('frontend/src/pages/DarkCurrentPage.tsx', 'DarkCurrentPage')
  const legacyJob = { ...recoveredJob, job_id: 'legacy40', request: { ...recoveredRequest, mode: '2048x1536@40' } }
  legacy.data['dark-current-active'] = { job: legacyJob }
  legacy.camera.dark_current_active = true
  legacy.render(); legacy.flush(); legacy.render(); legacy.flush(); tree = legacy.render()
  assert.equal(select(tree, 'Частота кадров'), undefined)
  assert.equal(field(tree, 'Частота кадров').props.value, '40 FPS')
  assert.equal(field(tree, 'Частота кадров').props.disabled, true)
  assert.equal(legacy.data['dark-current-active'].job.request.mode, '2048x1536@40')
  assert.equal(JSON.parse(legacy.options().find(option => option.queryKey[0] === 'dark-current-plan').queryKey[1]).mode, '2048x1536@60')
  legacy.camera.dark_current_active = false
  legacy.data['dark-current-job'] = { ...legacyJob, status: 'completed', stage: 'completed' }
  legacy.render(); legacy.flush(); legacy.render(); legacy.flush(); tree = legacy.render()
  assert.equal(select(tree, 'Частота кадров').props.value, '2048x1536@60')
  // A property cache captured by an older UI during collection must not seed a new form before refresh.
  const refreshed = harness('frontend/src/pages/DarkCurrentPage.tsx', 'DarkCurrentPage')
  refreshed.data['camera-properties'].properties[0].value = 3750
  refreshed.fetching['camera-properties'] = true
  refreshed.render(); refreshed.flush(); tree = refreshed.render()
  assert.equal(field(tree, 'Экспозиция от, мкс').props.value, 1000)
  assert.equal(field(tree, 'Экспозиция до, мкс').props.value, 60000)
  refreshed.data['camera-properties'].properties[0].value = 15000
  refreshed.fetching['camera-properties'] = false
  refreshed.render(); refreshed.flush(); tree = refreshed.render()
  assert.equal(field(tree, 'Экспозиция от, мкс').props.value, 3750)
  assert.equal(field(tree, 'Экспозиция до, мкс').props.value, 60000)
  // User/recovered inputs remain authoritative even when the restored hardware settings arrive later.
  reconnect.data['camera-properties'].properties[0].value = 15000
  reconnect.render(); reconnect.flush(); tree = reconnect.render()
  assert.equal(field(tree, 'Экспозиция от, мкс').props.value, 1200)
  assert.equal(field(tree, 'Название профиля').props.value, 'Следующий сбор')
  for (const [status, label] of [['completed', 'Профиль сохранён'], ['cancelled', 'Съёмка отменена'], ['failed', 'Съёмка не завершена']]) {
    const terminal = harness('frontend/src/pages/DarkCurrentPage.tsx', 'DarkCurrentPage')
    terminal.data['dark-current-active'] = { job: { ...completed, status, stage: status } }
    terminal.render(); terminal.flush()
    const labels = text(terminal.render()).split(label)
    assert.equal(labels.length, 2) // Exactly one terminal heading; the stage must not duplicate it.
  }
  // Rename/delete are reviewable dialogs; successful deletion updates the shared catalog immediately.
  button(page.render(), 'Переименовать').props.onClick()
  tree = page.render()
  assert.equal(elements(tree, node => node.type === 'Dialog')[0].props.open, true)
  const dialog = elements(tree, node => node.type === 'Dialog')[0]
  field(dialog, 'Название профиля').props.onChange({ target: { value: 'Новое имя' } })
  tree = page.render()
  const renamed = { ...profile, name: 'Новое имя' }
  await page.mutations()[2].onSuccess(renamed, { action: 'rename', profile, name: renamed.name })
  assert.equal(page.cache.get('dark-current-profiles').profiles[0].name, 'Новое имя')
  tree = page.render()
  button(tree, 'Удалить').props.onClick()
  tree = page.render()
  assert.ok(text(elements(tree, node => node.type === 'Dialog')[0]).includes('Уже собранные HSI останутся доступными'))
  await page.mutations()[2].onSuccess(null, { action: 'delete', profile: renamed, name: renamed.name })
  assert.equal(page.cache.get('dark-current-profiles').profiles.length, 0)

  const build = harness('frontend/src/pages/BuildPage.tsx', 'BuildPage')
  tree = build.render(); build.flush(); tree = build.render()
  assert.equal(select(tree, 'Коррекция тёмного тока').props.value, 'none')
  await build.mutations()[0].mutationFn()
  let payload = build.calls.at(-1)[2][0]
  assert.equal(payload.dark_current_profile, null)
  assert.equal(payload.dark_current_path, null)
  select(tree, 'Коррекция тёмного тока').props.onChange({ target: { value: 'profile' } })
  tree = build.render()
  assert.equal(button(tree, 'Build').props.disabled, true)
  select(tree, 'Профиль тёмного тока').props.onChange({ target: { value: profile.id } })
  tree = build.render()
  assert.equal(button(tree, 'Build').props.disabled, false)
  await build.mutations()[0].mutationFn()
  payload = build.calls.at(-1)[2][0]
  assert.equal(payload.dark_current_profile, profile.id)
  assert.equal(payload.dark_current_path, null)
  select(tree, 'Коррекция тёмного тока').props.onChange({ target: { value: 'file' } })
  tree = build.render()
  select(tree, 'Файл тёмного тока').props.onChange({ target: { value: 'dark.raw' } })
  tree = build.render()
  await build.mutations()[0].mutationFn()
  payload = build.calls.at(-1)[2][0]
  assert.equal(payload.dark_current_path, 'dark.raw')
  assert.equal(payload.dark_current_profile, null)
  select(tree, 'Источник (запись)').props.onChange({ target: { value: 'dark.raw' } })
  assert.equal(button(build.render(), 'Build').props.disabled, true)
  select(build.render(), 'Коррекция тёмного тока').props.onChange({ target: { value: 'profile' } })
  build.data['dark-current-profiles'] = undefined
  build.pending['dark-current-profiles'] = true
  tree = build.render(); build.flush()
  assert.equal(select(tree, 'Профиль тёмного тока').props.value, '')
  assert.equal(select(tree, 'Коррекция тёмного тока').props.value, 'profile')
  build.data['dark-current-profiles'] = { profiles: [profile] }
  build.pending['dark-current-profiles'] = false
  tree = build.render()
  assert.equal(select(tree, 'Профиль тёмного тока').props.value, profile.id)
  build.data['dark-current-profiles'] = { profiles: [] }
  build.render(); build.flush(); tree = build.render()
  assert.equal(select(tree, 'Коррекция тёмного тока').props.value, 'none')
  assert.ok(text(tree).includes('Выбранный профиль тёмного тока удалён'))

  let previewEnabled
  const preview = { usePreviewStream: enabled => { previewEnabled = enabled; return { imgRef: { current: null }, error: null, statistics: null } } }
  const capture = harness('frontend/src/pages/CapturePage.tsx', 'CapturePage', {
    '../hooks/usePreviewStream': preview,
    '../hooks/useSpectralRows': { useSpectralRows: () => ({ rows: { start: 1, end: 2 }, valid: true, setRows: () => {} }), validSpectralRows: () => true },
    '../components/PreviewRange': { PreviewRange: () => null },
    '../components/RecordingDiagnostics': { RecordingDiagnostics: () => null },
    '../components/ZifonScanOverview': { ZifonScanOverview: () => null },
  })
  capture.data['zifon-status'] = { connected: false }
  tree = capture.render()
  assert.equal(previewEnabled, true)
  assert.equal(button(tree, 'Начать съёмку').props.disabled, false)
  capture.camera.dark_current_active = true
  tree = capture.render()
  assert.equal(previewEnabled, false)
  assert.equal(button(tree, 'Начать съёмку').props.disabled, true)
  assert.equal(select(tree, 'Глубина цвета').props.disabled, true)
  // The camera cannot be disconnected while it records dark current
  // (components/rig/CameraPanel, shared by «Оборудование» and the scan step).
  const { CameraPanel } = load('frontend/src/components/rig/CameraPanel.tsx', { '@mui/material': mui })
  const hardware = { cameraStatus: { connected: true, dark_current_active: false }, cameraError: null, serial: '',
    setSerial: () => {}, setSerialTouched: () => {}, rememberedSerial: null,
    connectCamera: { isPending: false, mutate: () => {} }, disconnectCamera: { isPending: false, mutate: () => {} } }
  assert.equal(button(CameraPanel({ hw: hardware }), 'Отключить').props.disabled, false)
  hardware.cameraStatus.dark_current_active = true
  assert.equal(button(CameraPanel({ hw: hardware }), 'Отключить').props.disabled, true)
  const draft = { objectId: 'ref', exposure: 10000, gain: 4, pixelFormat: 'mono8', binningId: '1x1',
    frame: { width: 2048, height: 1536 }, region: { x_start: 0, x_end: 100, y_start: 10, y_end: 100 },
    searchRegion: { y_start: 10, y_end: 100 }, searchConfirmed: true, usePeaks: true,
    minimum: 400, maximum: 1000, channels: 120, measurements: [], result: null, name: 'Fit', saved: null, error: null, pending: false,
  }
  const calibration = harness('frontend/src/pages/CalibrationPage.tsx', 'CalibrationPage', {
    '../hooks/usePreviewStream': preview,
    '../hooks/useCalibrationDraft': { calibrationSignature: () => 'signature', useCalibrationDraft: () => ({
      draft, setter: () => () => {}, reconcileReferences: () => {}, updateSavedProfile: () => {}, currentSignature: () => 'signature',
    }) },
    '../components/SpectrumChart': { SpectrumChart: () => null },
  })
  calibration.data['calibration-references'] = { revision: 'one', objects: [{ id: 'ref', label: 'Reference', wavelengths_nm: [400, 500, 600], intensity: [1, 2, 1] }] }
  tree = calibration.render()
  assert.equal(previewEnabled, true)
  assert.equal(button(tree, 'Добавить измерение объекта').props.disabled, false)
  calibration.camera.dark_current_active = true
  tree = calibration.render()
  assert.equal(previewEnabled, false)
  assert.equal(button(tree, 'Добавить измерение объекта').props.disabled, true)

  const apiCalls = []
  const { api } = load('frontend/src/api/client.ts', {}, { fetch: async (url, init) => {
    apiCalls.push({ url, init })
    return { ok: true, status: init?.method === 'DELETE' ? 204 : 200, json: async () => ({}) }
  } })
  await api.planDarkCurrent(snapshot)
  await api.startDarkCurrent(snapshot)
  await api.getActiveDarkCurrent()
  const id = 'profile/тест'
  await api.getDarkCurrentJob(id)
  await api.cancelDarkCurrent(id)
  await api.listDarkCurrentProfiles()
  await api.renameDarkCurrentProfile(id, 'Имя')
  assert.equal(await api.deleteDarkCurrentProfile(id), undefined)
  assert.deepEqual(apiCalls.map(call => call.init.method ?? 'GET'), ['POST', 'POST', 'GET', 'GET', 'POST', 'GET', 'PATCH', 'DELETE'])
  for (const index of [3, 4, 6, 7]) assert.ok(apiCalls[index].url.includes(encodeURIComponent(id)))
  assert.equal(apiCalls[0].init.body, JSON.stringify(snapshot))
  assert.equal(apiCalls[6].init.body, JSON.stringify({ name: 'Имя' }))
  console.log('dark-current workflow and API checks passed')
})().catch(error => { console.error(error); process.exitCode = 1 })
