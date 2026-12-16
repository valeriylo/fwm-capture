// M5 review fixes: probe pixel mapping (utils/cubeGeometry.ts), archive size
// with unknown parts (utils/exportSize.ts) and the dark kept after a failed
// retake (utils/sessionDark.ts).
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const root = process.argv[2]
// Objects made in the vm context have its prototypes: compare plain copies.
const plain = (value) => JSON.parse(JSON.stringify(value))
const ts = require(path.join(root, 'frontend/node_modules/typescript'))

function load(relative) {
  const source = fs.readFileSync(path.join(root, relative), 'utf8')
  const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText
  const module = { exports: {} }
  vm.runInNewContext(compiled, { module, exports: module.exports, Math, Number })
  return module.exports
}

// --- probe mapping -----------------------------------------------------------
const { pickPixel, pixelCentrePercent, lineBandPercent } = load('frontend/src/utils/cubeGeometry.ts')
const samples = 1024
const lines = 1461
// The review's reproduction at 960 × 640: the painted image is 313.98 px wide at
// left 289, inside a 560 px wrapper. A click at x=445 is sample 508, not 287.
const image = { left: 289, top: 162.65625, width: 313.984375, height: 448 }
const wrapper = { left: 289, top: 162.65625, width: 560, height: 448 }
assert.deepEqual(plain(pickPixel(445, 386, image, samples, lines)), { x: 508, y: 728 })
// The old code measured the stretched wrapper: same click, a pixel of the background.
assert.ok(pickPixel(445, 386, wrapper, samples, lines).x < 300)
// The blank gutter beside the image is not the cube.
assert.equal(pickPixel(805, 386, image, samples, lines), null)
// Corners map to the first and last pixel; the far edges are outside.
assert.deepEqual(plain(pickPixel(image.left, image.top, image, samples, lines)), { x: 0, y: 0 })
assert.deepEqual(plain(pickPixel(image.left + image.width - 0.001, image.top + image.height - 0.001, image, samples, lines)), { x: 1023, y: 1460 })
assert.equal(pickPixel(image.left + image.width, image.top, image, samples, lines), null)
assert.equal(pickPixel(image.left - 0.5, image.top, image, samples, lines), null)
assert.equal(pickPixel(300, 300, { left: 0, top: 0, width: 0, height: 0 }, samples, lines), null)
// A picked pixel's marker lands back inside that pixel.
for (const [x, y] of [[0, 0], [508, 728], [1023, 1460]]) {
  const centre = pixelCentrePercent(x, y, samples, lines)
  const back = pickPixel(image.left + (centre.left / 100) * image.width, image.top + (centre.top / 100) * image.height, image, samples, lines)
  assert.deepEqual(plain(back), { x, y })
}
const band = lineBandPercent(285, 557, 1000)
assert.ok(Math.abs(band.top - 28.5) < 1e-9 && Math.abs(band.height - 27.2) < 1e-9)

// --- export size ---------------------------------------------------------------
const { archiveSize, formatBytes } = load('frontend/src/utils/exportSize.ts')
const sizes = { cube: 357 * 2 ** 20, raw: 213 * 2 ** 20, report: null, images: null }
let size = archiveSize(['report'], (id) => sizes[id])
assert.equal(size.label, 'размер при записи') // never «≈ 0 Б»
assert.deepEqual(plain(size.pending), ['report'])
size = archiveSize(['cube', 'report', 'images'], (id) => sizes[id])
assert.equal(size.label, '≈ 357 МБ')
assert.deepEqual(plain(size.pending), ['report', 'images'])
assert.equal(archiveSize([], (id) => sizes[id]).label, '—')
assert.equal(formatBytes(4.2 * 2 ** 20), '4,2 МБ')

// --- dark kept after a failed retake --------------------------------------------
const { usableDark } = load('frontend/src/utils/sessionDark.ts')
const fingerprint = { exposure_us: 190000, gain_db: 6.9, pixel_format: 'mono16', binning: { horizontal: 2, vertical: 2 }, roi: null }
const good = { state: 'completed', settings: fingerprint, file_path: '/rec/dark_1.avi', frame_count: 40, created_at: '' }
assert.equal(usableDark(good), good)
assert.equal(usableDark({ ...good, state: 'failed', file_path: null, error: 'x', previous: good }), good)
assert.equal(usableDark({ ...good, state: 'recording', file_path: null, previous: good }), good)
assert.equal(usableDark({ ...good, state: 'failed', file_path: null, previous: null }), null)
assert.equal(usableDark(null), null)

console.log('review fix checks passed')
