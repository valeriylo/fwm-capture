const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const root = process.argv[2]
const frontendRequire = require('node:module').createRequire(path.join(root, 'frontend/package.json'))
const ts = frontendRequire('typescript')
const source = fs.readFileSync(path.join(root, 'frontend/src/hooks/usePreviewStream.ts'), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText
let index = 0, clock = 1000
const state = [], effects = [], starts = [], sockets = []
const react = {
  useRef(value) { const i = index++; return state[i] ??= { current: value } },
  useState(value) { const i = index++; if (!(i in state)) state[i] = value; return [state[i], next => { state[i] = next }] },
  useEffect(effect) { effects.push(effect) },
}
class Socket {
  static OPEN = 1
  readyState = 1
  constructor() { sockets.push(this) }
  send(value) { assert.equal(value, 'ack') }
  close() { this.readyState = 3 }
}
const moduleObject = { exports: {} }
vm.runInNewContext(compiled, {
  module: moduleObject, exports: moduleObject.exports,
  require: name => name === 'react' ? react : { api: {
    startPreview: async config => starts.push(config), stopPreview: async () => {},
  }, wsStreamUrl: () => 'ws://mock/stream' },
  WebSocket: Socket, Blob, Image: class { async decode() {} },
  URL: { createObjectURL: () => 'blob:mock', revokeObjectURL: () => {} },
  Date: { now: () => clock }, setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
})
const options = { mode: '4x3@40', pixelFormat: 'mono8', statisticsYStart: 1, statisticsYEnd: 3, darkCurrentProfile: 'dark_test' }
function render(enabled = true) {
  index = 0
  return moduleObject.exports.usePreviewStream(enabled, options)
}
async function deliver(metadata) {
  clock += 300
  await sockets[0].onmessage({ data: JSON.stringify({ type: 'frame_stats', roi_y_start: 1, roi_y_end: 3, ...metadata }) })
  await sockets[0].onmessage({ data: new Blob(['mock JPEG']) })
}
;(async () => {
  const first = render()
  first.imgRef.current = { removeAttribute() {} }
  const cleanups = effects.splice(0).map(effect => effect()).filter(Boolean)
  await Promise.resolve()
  assert.equal(starts[0].dark_current_profile, 'dark_test')
  await deliver({ min: 0.25, max: 217.25, bit_depth: 8, raw_max: 255, raw_near_clipped_pixels: 1,
    dark_current: { profile_id: 'dark_test', applied: true, error: null } })
  let current = render()
  assert.equal(current.statistics.min, .25)
  assert.equal(current.statistics.max, 217.25)
  assert.equal(current.statistics.raw_near_clipped_pixels, 1)
  assert.equal(current.darkCurrent.applied, true)
  options.darkCurrentProfile = null
  assert.equal(render().statistics, null) // Do not show old corrected stats after disabling.
  await deliver({ min: 10, max: 240, bit_depth: 8 })
  assert.equal(render().statistics.max, 240)
  options.darkCurrentProfile = 'another'
  assert.equal(render().statistics, null)
  options.darkCurrentProfile = null
  options.pixelFormat = 'mono16'
  await deliver({ min: .125, max: 60123.75, bit_depth: 16 })
  current = render()
  assert.equal(current.statistics.max, 60123.75)
  for (const max of ['65000', 65536, -1, null]) {
    await deliver({ min: .125, max, bit_depth: 16 })
    assert.equal(render().statistics, current.statistics)
  }
  assert.equal(render(false).statistics, null)
  cleanups.forEach(cleanup => cleanup())
  console.log('fractional preview statistics, saturation metadata and profile switching checks passed')
})().catch(error => { console.error(error); process.exitCode = 1 })
