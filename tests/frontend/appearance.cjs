const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const path = require('node:path')
const root = process.argv[2]
const frontendRequire = require('node:module').createRequire(path.join(root, 'frontend/package.json'))
const React = frontendRequire('react')
const ts = frontendRequire('typescript')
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
const themeModule = load('frontend/src/theme.ts')
const { getContrastRatio } = frontendRequire('@mui/material/styles')
for (const mode of ['light', 'dark']) {
  const theme = themeModule.createAppTheme(mode)
  assert.equal(theme.palette.mode, mode)
  for (const color of [theme.palette.primary.main, theme.palette.warning.main]) {
    assert.ok(getContrastRatio(color, theme.palette.background.paper) >= 4.5)
  }
}
function provider(stored, blocked = false) {
  const storage = new Map([['csbs-theme', stored]])
  let state, initialized = false, appearance
  const react = { ...React,
    useState: initial => {
      if (!initialized) { state = typeof initial === 'function' ? initial() : initial; initialized = true }
      return [state, next => { state = next }]
    },
    useMemo: fn => fn(), useCallback: fn => fn, useContext: () => appearance,
  }
  const hooks = load('frontend/src/hooks/useAppearance.ts', { react })
  const module = load('frontend/src/components/AppThemeProvider.tsx', {
    react, '../hooks/useAppearance': hooks, '@mui/material': { ThemeProvider: 'ThemeProvider', CssBaseline: 'CssBaseline' }, '../theme': themeModule,
  }, { window: { localStorage: {
    getItem: key => { if (blocked) throw new Error('storage denied'); return storage.get(key) },
    setItem: (key, value) => { if (blocked) throw new Error('storage denied'); storage.set(key, value) },
  } } })
  const children = React.createElement('div', { id: 'existing-camera-page' })
  const render = () => {
    const tree = module.AppThemeProvider({ children })
    appearance = tree.props.value
    return tree.props.children
  }
  return { render, value: () => hooks.useAppearance(), storage, children }
}
for (const initial of [undefined, 'unknown', 'dark']) {
  const app = provider(initial)
  assert.equal(app.render().props.theme.palette.mode, 'dark')
}
const app = provider('light')
let tree = app.render()
assert.equal(tree.props.theme.palette.mode, 'light')
assert.equal(tree.props.children[1], app.children)
app.value().setMode('dark')
tree = app.render()
assert.equal(tree.props.theme.palette.mode, 'dark')
assert.equal(app.storage.get('csbs-theme'), 'dark')
assert.equal(tree.props.children[1], app.children)
app.value().setMode('light')
app.render()
assert.equal(provider(app.storage.get('csbs-theme')).render().props.theme.palette.mode, 'light')
const denied = provider('light', true)
assert.equal(denied.render().props.theme.palette.mode, 'dark')
denied.value().setMode('light')
assert.equal(denied.render().props.theme.palette.mode, 'light')
console.log('appearance persistence, restricted storage and page preservation checks passed')
