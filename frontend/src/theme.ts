import { createTheme } from '@mui/material/styles'
import type { PaletteMode } from '@mui/material'

/** Numbers that change (levels, times, coordinates) use tabular digits. */
export const MONO_FONT = 'ui-monospace, "SF Mono", "JetBrains Mono", Menlo, Consolas, monospace'

// Dense dark look after Linear / Specim (docs/REVIEW_NOTES_M4_ui.md). System
// fonts only: the lab PC may be offline, so nothing is fetched from the web.
const DARK = {
  default: '#0b0c0e', paper: '#111215', sidebar: '#0e0f11', divider: '#1f2126',
  text: '#e4e5e9', secondary: '#9ba0aa', primary: '#8189ff',
}

export function createAppTheme(mode: PaletteMode) {
  const dark = mode === 'dark'
  return createTheme({
    palette: {
      mode,
      // Dark text on the light indigo: white on #8189ff is only 3:1.
      primary: dark ? { main: DARK.primary, contrastText: '#0e1030' } : { main: '#4b52d0', contrastText: '#ffffff' },
      secondary: { main: dark ? '#3fcf8e' : '#1f7a4d' },
      success: { main: dark ? '#3fcf8e' : '#1f7a4d' },
      error: { main: dark ? '#e5484d' : '#c62a2f' },
      warning: { main: dark ? '#f5b94a' : '#8a5900' },
      info: { main: dark ? '#6aa8ff' : '#1f5fbf' },
      divider: dark ? DARK.divider : '#e2e5eb',
      text: dark ? { primary: DARK.text, secondary: DARK.secondary } : { primary: '#16181d', secondary: '#5b616e' },
      background: dark
        ? { default: DARK.default, paper: DARK.paper }
        : { default: '#f6f7f9', paper: '#ffffff' },
    },
    typography: {
      fontFamily: 'Inter, system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif',
      fontSize: 14,
      h5: { fontSize: 20, fontWeight: 600, letterSpacing: '-0.01em' },
      h6: { fontSize: 16, fontWeight: 600 },
      subtitle1: { fontWeight: 600 },
      subtitle2: { fontWeight: 600 },
      button: { textTransform: 'none', fontWeight: 500 },
    },
    shape: { borderRadius: 8 },
    components: {
      MuiPaper: { styleOverrides: { root: { backgroundImage: 'none' } } },
      MuiAppBar: { styleOverrides: { root: { backgroundImage: 'none' } } },
      MuiButtonBase: { defaultProps: { disableRipple: false } },
      MuiTab: { styleOverrides: { root: { textTransform: 'none' } } },
      MuiContainer: { styleOverrides: { root: {
        paddingLeft: 'max(16px, env(safe-area-inset-left))',
        paddingRight: 'max(16px, env(safe-area-inset-right))',
      } } },
      MuiDialogTitle: { styleOverrides: { root: { paddingTop: 'max(16px, env(safe-area-inset-top))' } } },
      MuiButton: { defaultProps: { disableElevation: true }, styleOverrides: { root: {
        touchAction: 'manipulation',
        '@media (max-width: 599.95px)': { minHeight: 44 },
      } } },
      MuiIconButton: { styleOverrides: { root: {
        '@media (max-width: 599.95px)': { minWidth: 44, minHeight: 44 },
      } } },
      MuiInputBase: { styleOverrides: { root: { minWidth: 0 }, input: {
        '@media (max-width: 599.95px)': { fontSize: 16 },
      } } },
      MuiMenuItem: { styleOverrides: { root: {
        '@media (max-width: 599.95px)': { minHeight: 48, whiteSpace: 'normal', overflowWrap: 'anywhere' },
      } } },
      MuiCard: {
        defaultProps: { variant: 'outlined' },
        styleOverrides: { root: { minWidth: 0, borderColor: dark ? DARK.divider : '#e2e5eb' } },
      },
      MuiCardContent: { styleOverrides: { root: {
        '@media (max-width: 599.95px)': { padding: 16, '&:last-child': { paddingBottom: 16 } },
      } } },
      // Long words wrap only when they cannot fit (never «Съё|мка»); paths
      // and ids that need breaking anywhere set it themselves.
      MuiTypography: { styleOverrides: { root: { overflowWrap: 'break-word' } } },
      MuiDialog: { styleOverrides: { paper: { minWidth: 0 } } },
      MuiDialogContent: { styleOverrides: { root: {
        minHeight: 0,
        '@media (max-width: 599.95px)': { paddingLeft: 16, paddingRight: 16 },
      } } },
      MuiDialogActions: { styleOverrides: { root: {
        flexShrink: 0,
        '@media (max-width: 599.95px)': {
          flexWrap: 'wrap', gap: 8, padding: 16,
          paddingBottom: 'max(16px, env(safe-area-inset-bottom))',
        },
      } } },
    },
  })
}
