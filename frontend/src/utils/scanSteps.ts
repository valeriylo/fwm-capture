/**
 * The nine steps of a slider scan (docs/SCANNER_PIPELINE_RU.md) and their
 * state, computed from what the backend already knows. A pure function so
 * the rules are testable (tests/frontend/scan_steps.cjs).
 *
 * Steps are a guide, not a lock: any step can be opened; the buttons inside
 * a step have their own conditions (no scan without A and B, etc.).
 */

import type { ScanStatus } from '../types/api'

/** A frame counter is not evidence that the carriage has arrived at B. */
export function scanForDisplay(scan: ScanStatus | null): ScanStatus | null {
  const p = scan?.progress
  if (!scan || !p || scan.plan.stage_mode !== 'automated' || scan.state !== 'acquiring') return scan
  // An older server can keep streaming a frame-based percentage after a UI update.
  const legacy = p.from_position == null
  const fraction = legacy || p.fraction == null ? null : Math.min(0.99, p.fraction)
  const remaining_s = legacy || !p.remaining_s ? null : p.remaining_s
  return { ...scan, progress: { ...p, fraction, remaining_s } }
}

export type StepId = 'hardware' | 'scene' | 'range' | 'focus' | 'autosetup' | 'dark' | 'scan' | 'build' | 'view'

/**
 * done: checked now; past: not re-checked, but taken as given earlier in this
 * session (scene and focus once a plan or scan exists); active: running now; warn: done but no longer valid; todo: not yet.
 */
export type StepState = 'done' | 'past' | 'active' | 'warn' | 'todo'

/** The steps grouped as the operator thinks of them; the ids stay the same. */
export const PHASES: Array<{ title: string; steps: StepId[] }> = [
  { title: 'Подготовка', steps: ['hardware', 'scene', 'range', 'focus'] },
  { title: 'Съёмка', steps: ['autosetup', 'dark', 'scan'] },
  { title: 'Результат', steps: ['build', 'view'] },
]

export interface StepInfo {
  id: StepId
  title: string
  state: StepState
  /** One short fact shown beside the title (distance, frames, progress). */
  detail?: string
}

export interface WorkflowFacts {
  cameraConnected: boolean
  sliderConnected: boolean
  pointsReady: boolean
  /** A and B were restored from a previous session and not set again since. */
  pointsRestored?: boolean
  /** A↔B in mm when the slider scale is calibrated, else null. */
  rangeMm: number | null
  rangeUnits: number | null
  /** Manual checks, confirmed by the operator in this session. */
  sceneConfirmed: boolean
  focusConfirmed: boolean
  autoSetupRunning: boolean
  plan: { exposure_us: number; gain_db: number; fps: number } | null
  /** The capture settings were changed by hand after auto-setup. */
  settingsOverridden: boolean
  dark: { state: string; frames: number; fits: boolean } | null
  scan: { running: boolean; fraction: number | null; completed: number }
  /** Build of the latest completed scan. */
  build: { state: 'none' | 'running' | 'done' | 'failed'; fraction: number | null }
}

export const STEP_TITLES: Record<StepId, string> = {
  hardware: 'Оборудование',
  scene: 'Сцена и эталон',
  range: 'Начало и конец съёмки',
  focus: 'Фокус и диафрагма',
  autosetup: 'Автонастройка',
  dark: 'Тёмный кадр',
  scan: 'Скан',
  build: 'Сборка и КСЯ',
  view: 'Просмотр и выгрузка',
}

const percent = (fraction: number | null) => (fraction == null ? undefined : `${Math.round(fraction * 100)} %`)

export function deriveSteps(f: WorkflowFacts): StepInfo[] {
  const later = f.plan != null || f.scan.completed > 0
  const step = (id: StepId, state: StepState, detail?: string): StepInfo => ({ id, title: STEP_TITLES[id], state, detail })

  const hardware = f.cameraConnected && f.sliderConnected
    ? step('hardware', 'done')
    : step('hardware', f.cameraConnected || f.sliderConnected ? 'warn' : 'todo',
      !f.cameraConnected ? 'нет камеры' : 'нет слайдера')

  // A manual check not confirmed in this session, but a later step was done:
  // shown as «past» (taken as given), not as checked now.
  const scene = step('scene', f.sceneConfirmed ? 'done' : later ? 'past' : 'todo')
  const rangeDetail = f.rangeMm != null ? `${(f.rangeMm / 10).toLocaleString('ru-RU', { maximumFractionDigits: 1 })} см` : undefined
  const range = f.pointsReady
    ? step('range', f.pointsRestored ? 'warn' : 'done', f.pointsRestored ? 'проверить' : rangeDetail)
    : step('range', 'todo')
  const focus = step('focus', f.focusConfirmed ? 'done' : later ? 'past' : 'todo')

  const autosetup = f.autoSetupRunning
    ? step('autosetup', 'active', 'замер')
    : f.plan
      ? step('autosetup', f.settingsOverridden ? 'warn' : 'done',
        f.settingsOverridden ? 'вручную' : `${f.plan.fps.toLocaleString('ru-RU')} кадр/с`)
      : step('autosetup', 'todo')

  let dark: StepInfo
  if (!f.dark) dark = step('dark', 'todo')
  else if (f.dark.state === 'recording') dark = step('dark', 'active', `${f.dark.frames} кадров`)
  else if (f.dark.state === 'completed') dark = step('dark', f.dark.fits ? 'done' : 'warn', f.dark.fits ? `${f.dark.frames} кадров` : 'не совпадает')
  else if (f.dark.state === 'failed') dark = step('dark', 'warn', 'ошибка')
  else dark = step('dark', 'todo')

  const scan = f.scan.running
    ? step('scan', 'active', percent(f.scan.fraction))
    : step('scan', f.scan.completed > 0 ? 'done' : 'todo', f.scan.completed > 1 ? `${f.scan.completed} скана` : undefined)

  const build = f.build.state === 'running'
    ? step('build', 'active', percent(f.build.fraction))
    : f.build.state === 'done'
      ? step('build', 'done')
      : f.build.state === 'failed' ? step('build', 'warn', 'ошибка') : step('build', 'todo')

  // The last step has nothing to finish: it is where the session ends up.
  const view = step('view', 'todo')
  return [hardware, scene, range, focus, autosetup, dark, scan, build, view]
}

/**
 * The step to open: one that is running; away from the rig (no camera) the
 * result of the session; else the first one not done.
 */
export function suggestedStep(steps: StepInfo[], context: { cameraConnected?: boolean } = {}): StepId {
  const active = steps.find((item) => item.state === 'active')
  if (active) return active.id
  const byId = Object.fromEntries(steps.map((item) => [item.id, item])) as Record<StepId, StepInfo>
  if (context.cameraConnected === false) {
    if (byId.build?.state === 'done') return 'view'
    if (byId.scan?.state === 'done') return 'build'
  }
  const settled = (state: StepState) => state === 'done' || state === 'past'
  return (steps.find((item) => !settled(item.state)) ?? steps[steps.length - 1]).id
}
