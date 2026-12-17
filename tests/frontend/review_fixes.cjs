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
  vm.runInNewContext(compiled, { module, exports: module.exports, Math, Number, btoa })
  return module.exports
}

// --- probe mapping -----------------------------------------------------------
const { pickPixel, pixelCentrePercent, lineBandPercent, rotatePoint, unrotatePoint, rasterStyle } = load('frontend/src/utils/cubeGeometry.ts')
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
// The view rotates, the source coordinates and the spectrum request do not.
for (const [angle, corner] of [[0, [0, 0]], [90, [0, 1460]], [180, [1023, 1460]], [270, [1023, 0]]]) {
  const rect = angle % 180 ? { ...image, width: image.height, height: image.width } : image
  assert.deepEqual(plain(pickPixel(rect.left, rect.top, rect, samples, lines, angle)), { x: corner[0], y: corner[1] })
  assert.equal(pickPixel(rect.left + rect.width, rect.top, rect, samples, lines, angle), null)
  for (const [x, y] of [[0, 0], [23, 577], [1023, 1460]]) {
    const centre = pixelCentrePercent(x, y, samples, lines, angle)
    const back = pickPixel(rect.left + centre.left / 100 * rect.width, rect.top + centre.top / 100 * rect.height, rect, samples, lines, angle)
    assert.deepEqual(plain(back), { x, y })
  }
  const point = rotatePoint(0.625, 0.25, angle)
  assert.deepEqual(plain(unrotatePoint(point.x, point.y, angle)), { x: 0.625, y: 0.25 })
}
assert.deepEqual(plain(lineBandPercent(0, 25, 100, 90)), { left: 75, top: 0, width: 25, height: 100 })
assert.deepEqual(plain(lineBandPercent(0, 25, 100, 270)), { left: 0, top: 0, width: 25, height: 100 })
assert.equal(rasterStyle(90, 500, 1000).width, '50%')
assert.equal(rasterStyle(90, 500, 1000).height, '200%')

// --- white reference: drags, threshold, packed pixels, missing support ----------
const { dragRectangle, selectWhite, encodeSelection } = load('frontend/src/utils/whiteSelection.ts')
const roi = dragRectangle({ x: 4, y: 3 }, { x: 1, y: 1 })
assert.deepEqual(plain(roi), { x: 1, y: 1, width: 4, height: 3 })
const preview = { width: 5, data: new Uint8Array([
  255, 255, 255, 255, 255,
  255, 100, 120, 180, 0,
  255, 101, 0, 190, 0,
  255, 99, 150, 0, 255,
].flatMap(v => [v, v, v, 255])) }
const selected = selectWhite(preview, roi, 100, 2)
assert.equal(selected.count, 7)
assert.equal(selected.supported, 3)
assert.deepEqual(plain(selected.contiguous), { x: 1, y: 1, width: 3, height: 3 })
assert.deepEqual([...Buffer.from(encodeSelection(selected.bits), 'base64')], [0b11101010, 0b01010000])
assert.equal(selectWhite(preview, roi, 0, 2).supported, 4)
assert.equal(selectWhite(preview, roi, 255, 2).contiguous, null)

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
