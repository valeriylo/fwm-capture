import { createTheme } from '@mui/material/styles'
import type { PaletteMode } from '@mui/material'

export function createAppTheme(mode: PaletteMode) {
  return createTheme({
    palette: {
      mode,
      primary: { main: mode === 'dark' ? '#4fc3f7' : '#006b99' },
      secondary: { main: mode === 'dark' ? '#81c784' : '#2e7d32' },
      warning: { main: mode === 'dark' ? '#fbbf24' : '#8a5900' },
      background: mode === 'dark'
        ? { default: '#0f1419', paper: '#1a2332' }
        : { default: '#f3f6fa', paper: '#ffffff' },
    },
    typography: {
      fontFamily: '"Segoe UI", "Roboto", "Helvetica", "Arial", sans-serif',
    },
    shape: { borderRadius: 10 },
    components: {
      MuiContainer: { styleOverrides: { root: {
        paddingLeft: 'max(16px, env(safe-area-inset-left))',
        paddingRight: 'max(16px, env(safe-area-inset-right))',
      } } },
      MuiDialogTitle: { styleOverrides: { root: { paddingTop: 'max(16px, env(safe-area-inset-top))' } } },
      MuiButton: { styleOverrides: { root: {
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
      MuiCard: { styleOverrides: { root: { minWidth: 0 } } },
      MuiCardContent: { styleOverrides: { root: {
        '@media (max-width: 599.95px)': { padding: 16, '&:last-child': { paddingBottom: 16 } },
      } } },
      MuiTypography: { styleOverrides: { root: { overflowWrap: 'anywhere' } } },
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
