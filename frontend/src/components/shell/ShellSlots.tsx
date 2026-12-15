import { useContext } from 'react'
import type { ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { ShellSlotsContext } from './shellSlotsContext'
import type { ShellSlotElements } from './shellSlotsContext'

/**
 * Places in the app shell (components/Layout.tsx) that a page can fill:
 * the sidebar under «Скан» (the scan steps) and the top bar (session title,
 * state, primary action). A portal keeps the content owned by the page, so
 * its state and callbacks stay in the page and nothing is copied into the
 * shell's state on every render.
 */
export function ShellSlot({ slot, children }: { slot: keyof ShellSlotElements; children: ReactNode }) {
  const target = useContext(ShellSlotsContext)[slot]
  return target ? createPortal(children, target) : null
}
