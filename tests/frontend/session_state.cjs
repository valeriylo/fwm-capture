const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const root = process.argv[2]
const frontendRequire = require('node:module').createRequire(path.join(root, 'frontend/package.json'))
const ts = frontendRequire('typescript')
const React = frontendRequire('react')
const { renderToStaticMarkup } = frontendRequire('react-dom/server')
const { QueryClient, QueryClientProvider } = frontendRequire('@tanstack/react-query')
const source = fs.readFileSync(path.join(root, 'frontend/src/hooks/useSessionState.ts'), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText
const moduleObject = { exports: {} }
vm.runInNewContext(compiled, { module: moduleObject, exports: moduleObject.exports, require: frontendRequire })
const { useSessionState, useSessionRef } = moduleObject.exports
const client = new QueryClient()
let setters, flags
function Panel({ name }) {
  const [exposure, setExposure] = useSessionState(name, 'exposure', 15000)
  const [format, setFormat] = useSessionState(name, 'format', 'mono8')
  const [job, setJob] = useSessionState(name, 'job', null)
  flags = useSessionRef(name, 'edited', false)
  setters = { setExposure, setFormat, setJob }
  return React.createElement('span', null, JSON.stringify({ exposure, format, job, edited: flags.current }))
}
function render(name, queryClient = client) {
  return renderToStaticMarkup(React.createElement(QueryClientProvider, { client: queryClient }, React.createElement(Panel, { name })))
}
assert.ok(render('capture').includes('15000'))
setters.setExposure(27000)
setters.setFormat('mono16')
flags.current = true
const lateCompletion = setters.setJob
assert.ok(render('calibration').includes('15000'))
setters.setExposure(9000)
// Completion while a different route is mounted belongs to the original panel.
lateCompletion({ job_id: 'one', status: 'completed' })
let capture = render('capture')
assert.ok(capture.includes('27000'))
assert.ok(capture.includes('mono16'))
assert.ok(capture.includes('completed'))
assert.ok(capture.includes('true'))
setters.setExposure(value => value + 1000)
assert.ok(render('capture').includes('28000'))
assert.ok(render('calibration').includes('9000'))
assert.ok(render('capture', new QueryClient()).includes('15000'))
for (const query of client.getQueryCache().getAll()) assert.equal(query.options.gcTime, Infinity)
client.clear()
console.log('panel remount, isolated settings, late completion and session lifetime checks passed')
