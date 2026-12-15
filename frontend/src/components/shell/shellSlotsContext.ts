import { createContext } from 'react'

/** DOM targets in the shell that pages fill through <ShellSlot> (see ShellSlots.tsx). */
export interface ShellSlotElements {
  sidebar: HTMLElement | null
  header: HTMLElement | null
}

export const ShellSlotsContext = createContext<ShellSlotElements>({ sidebar: null, header: null })
