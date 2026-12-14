import { useCallback, useMemo, useState } from 'react'
import type { PropsWithChildren } from 'react'
import { CssBaseline, ThemeProvider } from '@mui/material'
import { createAppTheme } from '../theme'

import { AppearanceContext } from '../hooks/useAppearance'
import type { AppThemeMode } from '../hooks/useAppearance'

const STORAGE_KEY = 'csbs-theme'

function initialMode(): AppThemeMode {
  try {
    return window.localStorage.getItem(STORAGE_KEY) === 'light' ? 'light' : 'dark'
  } catch {
    return 'dark'
  }
}

export function AppThemeProvider({ children }: PropsWithChildren) {
  const [mode, updateMode] = useState<AppThemeMode>(initialMode)
  const setMode = useCallback((next: AppThemeMode) => {
    updateMode(next)
    try {
      window.localStorage.setItem(STORAGE_KEY, next)
    } catch {
      // Storage can be unavailable in a restricted webview; the choice still applies.
    }
  }, [])
  const theme = useMemo(() => createAppTheme(mode), [mode])
  const appearance = useMemo(() => ({ mode, setMode }), [mode, setMode])

  return <AppearanceContext.Provider value={appearance}>
    <ThemeProvider theme={theme}>
      <CssBaseline enableColorScheme />
      {children}
    </ThemeProvider>
  </AppearanceContext.Provider>
}

