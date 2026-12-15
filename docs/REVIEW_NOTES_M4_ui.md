# Review notes: milestone 4 — scan workflow screen and app shell

Branch `f/slider-workflow`. Frontend only; no backend or API changes. User
description (Russian): [SCANNER_PIPELINE_RU.md](SCANNER_PIPELINE_RU.md)
«Шаги съёмки», «Интерфейс съёмки».

Code map:

| Area | Files |
|------|-------|
| Shell | `components/Layout.tsx`, `components/shell/` (`ShellSlots.tsx`, `shellSlotsContext.ts`, `StatusBar.tsx`), `theme.ts` |
| Scan screen | `pages/ScanPage.tsx`, `components/scan/` (`StepList`, `StepFrame`, `SetupSteps`, `CaptureSteps`, `ResultSteps`, `AcquisitionInspector`) |
| State | `hooks/useScanWorkflow.ts` (session, settings, scan, dark, build), `hooks/useRigHardware.ts` (camera, slider, jog) |
| Pure logic | `utils/scanSteps.ts` (step states), `utils/focusMetric.ts` + `hooks/useFocusMetric.ts` (focus sharpness) |
| Naming | `constants/calibration.ts`; used by `BuildPage`, `CalibrationPage`, `StatusBar`, `useScanWorkflow` |
| Rig pages | `pages/ConnectionPage.tsx` now composes `components/rig/` (`CameraPanel`, `SliderConnectPanel`, `SliderPointsPanel`) |

## Problems fixed

- The old "Скан слайдером" page was one ~580-line component: setup, auto-setup,
  dark, scan, build and settings were stacked in a single scroll, and the
  rig parameters (exposure, gain, binning, ROI) were always editable next to
  the scan button. A stray edit silently invalidated the session dark.
- Steps 1–9 of the pipeline had no visible order or state; you could not tell
  what was done in a resumed session.
- Profile id `default` was shown as «Ручная спектральная область» /
  «Базовый профиль» although it holds this rig's laser calibration. In the
  build page the same id also means "recording's grid + manual Y rows", and
  both readings were listed under one confusing label. The built-in
  `default_1x1` / `default_2x2` (another rig, rows 1039–1286) were offered with
  no warning, while this rig's laser gives rows 789–1040.
- Opening the app without a camera showed nothing useful; the last session
  could not be built or viewed.

## Decisions

- **Shell.** Permanent sidebar (≥ md) or drawer (< md), a header and a
  status bar. Daily work is «Скан» and «Просмотр»; rarely used pages are
  grouped under «Установка». `/` now redirects to `/scan`.
- **Portals instead of lifted state.** Pages put content into the sidebar
  (step list) and header (session, stop) through `ShellSlot`
  (`createPortal` into elements the layout registers in a context). This
  avoids passing page state up to `Layout` and re-rendering the whole shell
  on every scan progress event.
- **Step states are derived, not stored.** `deriveSteps(facts)` is a pure
  function of what the backend reports (camera, slider, points, plan, dark
  fingerprint match, scan, build) plus two per-session manual checks (scene,
  focus) kept in the in-memory panel state (`useSessionState`, a React Query
  cache entry: kept across page switches, lost on a browser reload). Rule: a later step having happened (a plan
  or a completed scan) marks the manual checks as done, so a resumed session
  does not show them as open. `suggestedStep` opens the running step, else
  the first one not done; the user can pick any step.
- **Settings inspector.** One source of truth for the scan settings
  (`useScanWorkflow.settings`), shown read-only on steps 4–7 with where it came
  from: `auto` (session plan), `dark` (session dark, when there is no plan),
  `default`, or `manual`. Editing is behind «Изменить» and marks the source
  `manual`; «Вернуть автонастройку» restores the plan. A new plan in the
  session is applied once (`appliedPlan` key), so it never overwrites manual
  edits on a reload.
- **Plan applied automatically.** Before, auto-setup ended with «Применить к
  съёмке». Now the plan lands in the inspector directly (`AutoSetupPanel`
  prop `autoApplied`). The plan only describes exposure/gain/fps/speed, and
  the user still confirms by starting the dark and the scan.
- **AutoSetupPanel stays mounted** while other steps are shown (hidden with
  `display: none`). It owns the running job's local state (job id, polling,
  the measured light profile), so switching steps during a run must not
  reset it.
- **Focus measure in the browser.** No backend change: the preview frames are
  same-origin blob URLs, so a canvas can read them. Sharpness =
  mean((I[x+1] − I[x])²) / mean(I)² over the middle half of the rows, skipping
  pixels below 10 % of the frame maximum (dark gaps between spectral lines).
  Dividing by mean² makes it independent of exposure and aperture, so the user
  can change those between readings. Shown as % of the best value since the
  last reset. Horizontal neighbours only: along the slit is the spatial axis,
  vertical is wavelength.
- **Without a camera** the scan screen reads `GET sessions/latest` and never
  creates a session; steps 8–9 work on its scans.
- **Calibration naming.** `RIG_CALIBRATION_PROFILE = 'default'` with a comment
  on both meanings. The build dropdown now lists «Из записи (лазерная
  калибровка установки)», «Из записи, строки Y вручную» (= `default`), then the
  saved profiles without `default`. Choosing a built-in profile while a laser
  calibration exists shows a warning. The calibration page names `default`
  «Калибровка установки (лазер)» with "лазер 532 нм · date · 400–1000 нм =
  строки 789–1040". The laser wavelength is λ / |order| of the first fitted
  non-zero order (the 2nd-order 532 nm line is stored as 1064 nm, order −2).
  A user-given `display_name` still wins.
- **Theme.** Dark, low-contrast greys, one indigo accent, system fonts only
  (the lab PC may be offline). Colours keep ≥ 4.5:1 contrast for primary and
  warning text in both modes (`tests/frontend/appearance.cjs`).

## Not changed on purpose

- Backend, API and the session file format.
- `useCalibrationProfile` still maps a stored legacy `'default'` to `'auto'`;
  `calibration_management.cjs` relies on it.
- `CapturePage` (manual capture) keeps its own settings form: it is a rig
  tool, not part of the scan.
- The «Изменить» edit form keeps the previous field set; no new parameters.

## Tests

- `tests/frontend/scan_steps.cjs` (+ `tests/test_scan_steps_frontend.py`):
  step states for an empty rig, connected rig, plan, manual override,
  running auto-setup / scan / build, dark match and mismatch, finished
  session; focus measure ranks sharp above blurred and ignores brightness;
  calibration labels and laser description.
- `tests/frontend/dark_current.cjs`: the "camera cannot be disconnected while
  dark current records" check now targets `components/rig/CameraPanel`
  (shared by «Оборудование» and step 1) instead of `ConnectionPage`.
- `tests/frontend/calibration_selection.cjs`: loads the new constants module.
- Full suite: 1416 passed, 1 skipped. `tsc -b`, `oxlint`, `vite build` clean.

## Checked by hand (no hardware)

Browser at `http://localhost:8000/scan` with the 2026-12-15 session:
- Every step renders.
- Steps 8–9 work on the real scan: quicklook with the PTFE band, a
  reflectance cube, natural colour.
- The status bar, the build and calibration labels, and the phone-width
  drawer all render correctly.
- No console errors.

**Not yet checked on the rig:** connect, A/B, focus meter on a real slit
image, auto-setup → dark → scan in one pass.

## Questions for review

1. `deriveSteps` treats the scene and focus checks as done once a plan
   exists. Is that too lenient? Someone could re-focus after auto-setup and
   skip the check.
2. Settings that come from the session dark when there is no plan
   (`source: 'dark'`): is it better to apply them silently, or to ask?
3. The focus measure uses only horizontal gradients. For a tilted slit
   image, should it use both axes?
