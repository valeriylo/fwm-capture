# Review notes: UI pass after the da0e3f9 review

Branch `f/slider-workflow`. Frontend only. The bug fixes from the same review
are a separate commit (`fix(review): …`).

## What changed, by screen

| Screen | Change | Files |
|--------|--------|-------|
| Step rail | Phases «Подготовка / Съёмка / Результат». New state `past`: a manual check not confirmed now but implied by later work (scene, focus), or A/B restored from last time («проверить»). Outlined check, not filled. | `utils/scanSteps.ts`, `scan/StepList.tsx` |
| Landing | Without a camera the session opens on its result: «Просмотр» if a cube is built, else «Сборка» if a scan is done. | `utils/scanSteps.ts: suggestedStep` |
| Step frame | «Дальше: …» only once the step is done (restored A/B must be set again first). Focus moves to the step heading. | `scan/StepFrame.tsx`, `pages/ScanPage.tsx` |
| Auto-setup | One panel: what will move, one sentence of settings, one button. Sampling, target and gain under «Как подбираются параметры», with the probe table. No «Сразу запустить скан»: the scan is always the operator's command. | `AutoSetupPanel.tsx` |
| Dark frame | One message per state: recording (n of 35), valid for these settings (retake is a quiet link), taken with other settings, none yet. A failed retake says the previous dark still holds. | `scan/CaptureSteps.tsx: DarkStep` |
| Scan | Without a fitting dark the main action is «Записать тёмный кадр»; recording anyway is the secondary «Скан без отражения». Stop is shown for the whole scan (moving to A included), here and in the header, and hidden when nothing runs. | `CaptureSteps.tsx: ScanRunStep`, `ScanPage.tsx` |
| Inspector | «Параметры съёмки» with the source as a caption (no chip). | `scan/AcquisitionInspector.tsx` |
| A/B points | Restored-points warning first, before any go-to button. Pass rail A → B with the carriage (outside the pass: pinned and marked). Readouts beside their own set/go buttons; «Новая точка A сбрасывает B» said. | `rig/SliderPointsPanel.tsx` |
| Build | Image fitted to the window, PTFE range and build buttons beside it. Ranges shown inclusive (`285–556 · 272 строки`; API stays half-open). | `SessionBuildPanel.tsx` |
| Review (Viewer and step 9) | One workspace: toolbar (Цвет/Канал, preset dropdown, brightness), image fitted to height, spectra beside it from 620 px of container width, «Как получен куб» as a third column from 1180 px, else below. Layout follows the measured container, not the window. | `review/CubeReview.tsx`, `RgbComposer.tsx`, `hooks/useElementSize.ts` |
| Chart | Drawn at its measured CSS width: labels stay 11 px (were ~6 px at 960). Light theme uses darker point hues. Empty and «6 points used» hints. | `review/SpectraChart.tsx` |
| Calibration | Columns wrap by space (preview never under 420 px; was 196 px at 1280). Placeholder instead of a broken image without a camera frame. | `pages/CalibrationPage.tsx` |
| Theme | Primary button text has contrast in both themes; text wraps at word boundaries («Съё/мка» no more). Responsive borders use full shorthands (a bare `borderLeft: 1` took the text colour). | `theme.ts`, `ScanPage.tsx`, `CapturePage.tsx` |

Russian plurals: `utils/format.ts` (`countOf(1461, 'строка', 'строки', 'строк')`).

## How it was checked

- `npm run build`, `oxlint`, `tests/frontend/*.cjs`, full `pytest`.
- Screens at 1280×850 and 960×640 in both themes against the real API with
  a copy of the data folder; camera and slider status faked, every hardware
  command refused. Nothing moved and no file in `data/` changed.

## Not checked

- On the rig: auto-setup, dark, scan and stop with real hardware.
- Keyboard-only use of the image (probe points stay mouse-only).
