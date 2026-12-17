// Milestone 4: scan step states (utils/scanSteps.ts), the focus measure
// (utils/focusMetric.ts) and the rig calibration labels (constants/calibration.ts).
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const root = process.argv[2]
const ts = require(path.join(root, 'frontend/node_modules/typescript'))

function load(relative, globals = {}) {
  const source = fs.readFileSync(path.join(root, relative), 'utf8')
  const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText
  const module = { exports: {} }
  vm.runInNewContext(compiled, { module, exports: module.exports, Float32Array, Math, Date, ...globals })
  return module.exports
}

const { deriveSteps, suggestedStep, scanForDisplay } = load('frontend/src/utils/scanSteps.ts')
const moving = { plan: { stage_mode: 'automated' }, state: 'acquiring',
  progress: { frames: 1336, expected_frames: 1024, fraction: 1, remaining_s: 0 } }
assert.equal(scanForDisplay(moving).progress.fraction, null)
assert.equal(scanForDisplay(moving).progress.remaining_s, null)
const near = { ...moving, progress: { ...moving.progress, from_position: true, fraction: 0.997 } }
assert.equal(scanForDisplay(near).progress.fraction, 0.99)
assert.equal(scanForDisplay({ ...moving, state: 'post_roll' }).progress.fraction, 1)
assert.equal(scanForDisplay({ ...moving, plan: { stage_mode: 'manual' } }).progress.fraction, 1)

const base = {
  cameraConnected: false, sliderConnected: false, pointsReady: false, rangeMm: null, rangeUnits: null,
  sceneConfirmed: false, focusConfirmed: false, autoSetupRunning: false, plan: null, settingsOverridden: false,
  dark: null, scan: { running: false, fraction: null, completed: 0 }, build: { state: 'none', fraction: null },
}
const byId = (facts) => Object.fromEntries(deriveSteps({ ...base, ...facts }).map((step) => [step.id, step]))

// Nothing connected: the first step is open, and says what is missing.
let steps = byId({})
assert.deepEqual(Object.keys(steps), ['hardware', 'scene', 'range', 'focus', 'autosetup', 'dark', 'scan', 'build', 'view'])
assert.equal(steps.hardware.state, 'todo')
assert.equal(steps.hardware.detail, 'нет камеры')
assert.equal(suggestedStep(deriveSteps(base)), 'hardware')
assert.equal(byId({ cameraConnected: true }).hardware.detail, 'нет слайдера')
assert.equal(byId({ cameraConnected: true }).hardware.state, 'warn')

// Connected, A and B set: the distance is shown in cm when the slider scale is known.
const ready = { cameraConnected: true, sliderConnected: true, pointsReady: true, rangeMm: 201.6, rangeUnits: 531308 }
steps = byId(ready)
assert.equal(steps.hardware.state, 'done')
assert.equal(steps.range.detail, '20,2 см')
assert.equal(byId({ ...ready, rangeMm: null }).range.detail, undefined)
assert.equal(suggestedStep(deriveSteps({ ...base, ...ready })), 'scene')

// Manual checks not confirmed now but implied by a plan are «past», not «done»;
// they do not hold up the suggested step.
const plan = { exposure_us: 190000, gain_db: 6.9, fps: 5 }
steps = byId({ ...ready, plan })
assert.equal(steps.scene.state, 'past')
assert.equal(steps.focus.state, 'past')
assert.equal(byId({ ...ready, plan, sceneConfirmed: true }).scene.state, 'done')
assert.equal(suggestedStep(deriveSteps({ ...base, ...ready, plan })), 'dark')
// Restored A/B ask to be checked.
const restored = byId({ ...ready, pointsRestored: true })
assert.equal(restored.range.state, 'warn')
assert.equal(restored.range.detail, 'проверить')
assert.equal(steps.autosetup.detail, '5 кадр/с')
assert.equal(byId({ ...ready, plan, settingsOverridden: true }).autosetup.state, 'warn')

// Something running is the step to open.
assert.equal(suggestedStep(deriveSteps({ ...base, ...ready, autoSetupRunning: true })), 'autosetup')
steps = byId({ ...ready, plan, scan: { running: true, fraction: 0.61, completed: 0 } })
assert.equal(steps.scan.state, 'active')
assert.equal(steps.scan.detail, '61 %')
assert.equal(suggestedStep(deriveSteps({ ...base, ...ready, plan, scan: { running: true, fraction: 0.61, completed: 0 } })), 'scan')

// The dark is valid only for the current settings.
assert.equal(byId({ dark: { state: 'completed', frames: 35, fits: true } }).dark.detail, '35 кадров')
assert.equal(byId({ dark: { state: 'completed', frames: 35, fits: false } }).dark.state, 'warn')
assert.equal(byId({ dark: { state: 'recording', frames: 12, fits: false } }).dark.state, 'active')

// After the build, the next step is the view.
const built = { ...base, ...ready, plan, sceneConfirmed: true, focusConfirmed: true, dark: { state: 'completed', frames: 35, fits: true },
  scan: { running: false, fraction: null, completed: 2 }, build: { state: 'done', fraction: 1 } }
steps = byId(built)
assert.equal(steps.scan.detail, '2 скана')
assert.equal(steps.build.state, 'done')
assert.equal(suggestedStep(deriveSteps(built)), 'view')
// Away from the rig the session opens on its result, not on «Оборудование».
const offline = { ...built, cameraConnected: false, sliderConnected: false }
assert.equal(suggestedStep(deriveSteps(offline), { cameraConnected: false }), 'view')
assert.equal(suggestedStep(deriveSteps({ ...offline, build: { state: 'none', fraction: null } }), { cameraConnected: false }), 'build')
assert.equal(suggestedStep(deriveSteps({ ...base }), { cameraConnected: false }), 'hardware')
assert.equal(byId({ build: { state: 'running', fraction: 0.4 } }).build.detail, '40 %')

// Focus measure: sharp detail scores higher than the same scene blurred, and
// the score does not change with brightness.
const { slitSharpness } = load('frontend/src/utils/focusMetric.ts')
const width = 200, height = 20
const scene = (blur, gain = 1) => {
  const grey = new Float32Array(width * height)
  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      let sum = 0, count = 0
      for (let k = -blur; k <= blur; k += 1) {
        const xx = Math.min(width - 1, Math.max(0, x + k))
        sum += Math.floor(xx / 8) % 2 ? 200 : 60
        count += 1
      }
      grey[y * width + x] = gain * sum / count
    }
  }
  return grey
}
const sharp = slitSharpness(scene(0), width, height)
const soft = slitSharpness(scene(3), width, height)
assert.ok(sharp > soft * 2, `sharp ${sharp} vs soft ${soft}`)
assert.ok(Math.abs(slitSharpness(scene(0, 0.5), width, height) - sharp) / sharp < 1e-6)
assert.equal(slitSharpness(new Float32Array(width * height), width, height), null)

// The rig's laser calibration is named as such, never as "default".
const calibration = load('frontend/src/constants/calibration.ts')
const laser = { lines: [{ order: 0, used_in_fit: false, wavelength_nm: 0 }, { order: -2, used_in_fit: true, wavelength_nm: 1064 }],
  created_at: '2026-12-14T08:41:23Z', range_nm: [400, 1000], derived: { rows_for_range: [789, 1040] } }
assert.match(calibration.describeLaserCalibration(laser), /^лазер 532 нм · \d\d\.\d\d\.2026$/)
assert.equal(calibration.calibrationProfileLabel({ name: 'default', spectral: laser }), 'Калибровка установки (лазер)')
assert.equal(calibration.calibrationProfileLabel({ name: 'default', spectral: laser, display_name: 'Стенд 2' }), 'Стенд 2')
assert.equal(calibration.calibrationProfileLabel({ name: 'default_2x2', display_name: 'Стандартная · биннинг 2×2' }), 'Стандартная · биннинг 2×2')
assert.equal(calibration.rigLaserCalibration([{ name: 'default_1x1' }, { name: 'default', spectral: laser }]), laser)
assert.equal(calibration.rigLaserCalibration([{ name: 'default' }]), null)

console.log('scan steps, focus measure and calibration label checks passed')


// An old Python process can serve newly rebuilt static files. It must never
// receive an unsupported sweep, start or masked reference. STOP stays usable.
async function verifyAcquisitionCompatibility() {
  const calls = []
  let compatible = false
  const fetch = async (path, options) => {
    if (path.endsWith('/capabilities')) {
      assert.equal(options.cache, 'no-store')
      return { ok: compatible, status: compatible ? 200 : 404,
        json: async () => ({ synchronized_scan: true, white_roi: true }) }
    }
    calls.push({ path, body: options.body && JSON.parse(options.body) })
    return { ok: true, status: 200, json: async () => ({}) }
  }
  const { api } = load('frontend/src/api/client.ts', { fetch })
  const plan = { stage_mode: 'automated', sync_from_setup: true, stage_speed: 3284 }
  await assert.rejects(api.startScan('s', plan), /перезапустите сервер/)
  await assert.rejects(api.startAutoSetup('s', { preset: 'balanced' }), /перезапустите сервер/)
  await assert.rejects(api.startSessionBuild('s', 'a', { white_roi: {} }), /перезапустите сервер/)
  assert.equal(calls.length, 0)
  await api.stopScan('a')
  assert.equal(calls[0].path, '/api/v1/acquisition/scans/a/stop')
  compatible = true
  await api.startScan('s', plan)
  assert.deepEqual(calls[1].body, plan)
}
verifyAcquisitionCompatibility().catch(error => { console.error(error); process.exitCode = 1 })
