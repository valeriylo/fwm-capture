import { createContext, useContext } from 'react'

export type AppThemeMode = 'dark' | 'light'
export const AppearanceContext = createContext<{
  mode: AppThemeMode
  setMode: (mode: AppThemeMode) => void
} | null>(null)

export function useAppearance() {
  const appearance = useContext(AppearanceContext)
  if (!appearance) throw new Error('Appearance controls require AppThemeProvider')
  return appearance
}
