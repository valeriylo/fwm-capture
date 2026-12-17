# Next steps after fecfa1b / 335401d

Branch `f/slider-workflow`, pushed to the fork at `335401d`, 18 commits ahead of
upstream `origin/main` (`e64ac91`) and 0 behind. Drawn up on 2026-12-17 from the
external review packet (`docs/claude/m5-da0e3f9/`), `ROADMAP.md`, the
`REVIEW_NOTES_*` files and a read-only sweep of the code. Every item below was
checked against the code at `335401d`: 69 are open or partly done, 3 are done or
not a problem. Nothing has run on the rig since these two commits.

## Order and why

| # | Phase | Rig | Lamp | Size |
|---|-------|-----|------|------|
| 1 | Motion safety in code | no | no | ~10 items, mostly S/M |
| 2 | Rig dry run without the lamp | yes | no | half a day on the rig |
| 3 | Workflow robustness | no | no | ~16 items, two L |
| 4 | New lamp and a full lit run | yes | yes | waits for the lamp |
| 5 | Honest checks, review and export | no | no | ~14 items |
| 6 | Packaging, docs and upstream | partly | no | ~6 items |
| 7 | Polish and later | no | no | backlog |

Phases 3 and 5 do not need the rig or each other and can run in parallel with
waiting for the lamp. Phase 2 needs phase 1 first: today the software can move
the carriage toward unverified coordinates.

### Phase 1 in short

1. Motion mode follows the live slider. The session's `stage_mode` is set once
   when the session is created (`services/acquisition/service.py:106`), and the
   screen reads it (`useScanWorkflow.ts:244`). Auto-setup asks the live slider
   (`:602`). If the camera connects before the slider, the screen says
   "measured in place" while the backend sweeps A ↔ B.
2. The backend refuses go-to, auto-setup and scan toward restored, unconfirmed
   A/B, and offers a confirm that does not move anything.
   `points_restored_at` is reported but never checked. The 2026-12-15 restore
   was about 400 mm off.
3. Slider СТОП also cancels the running scan or auto-setup job.
4. Jog STOP goes ahead of queued heartbeats, with at most one heartbeat pending.
   The server stops the carriage when a jog request fails or Bluetooth drops
   mid-jog.
5. `/slider/stop` and `/slider/jog` map `TimeoutError` (they return 500 today)
   and fall back to a stop on a fresh link.
6. Slider errors and «Остановка не подтверждена» show where the operator jogs
   and in the status bar.
7. Not in any source document:
   - software travel limits (`move_to` accepts any coordinate);
   - one controlling client for motion (two tabs can jog against each other);
   - a stop on shutdown while a go-to is in flight.
8. Tests with fakes for every path above.

### Phase 2 in short

Run the worktree code against a chosen data folder. Clear the stale 2026-12-15
A/B first. With the lens cap on:

- connect, set A/B, confirm restored points;
- go to A and B;
- jog and СТОП;
- switch the slider off mid-jog;
- Stop during the move to A, during the pass and during an auto-setup sweep;
- close the app mid-move, and check that a firmware go-to stops at its target
  when the server dies;
- record a dark.

Write the operator SOP from what is observed: what to do on «Остановка не
подтверждена», after a Bluetooth drop, and when restored points look wrong.

## Decisions needed

1. Restored A/B. What confirms them? A «Точки верны» button with no motion is
   the proposal. Drop them automatically when the coordinate at connect falls
   outside the travel limits.
2. Slider СТОП during a job. Cancel the whole scan or auto-setup (proposed), or
   pause and ask?
3. Rig data folder. Use the main checkout's `data/` to keep the calibration and
   stage profile, and clear the stale A/B (proposed). Or start from a clean
   folder?
4. Manual edit of a setting after auto-setup. Recompute slider speed from the
   stage profile and the new frame rate, so pixels stay square and the pass
   reaches B (proposed). Or keep the plan's speed?
5. Replacement lamp. Halogen again, halogen plus a blue/LED supplement, or a
   broadband source with 400–430 nm output? Fixed on the carriage or static? Or
   drop the 400–430 nm channels?
6. QC thresholds: velocity CV 0.10 or 0.15, and which lines clipping is
   counted on. Best decided after the lit run.
7. Clipping full scale: from the dtype maximum, or from the capture's real bit
   depth and alignment stored with the recording?
8. Upstream PR to Liptee/fwm-capture. After phase 2 is the proposal. It will
   carry the rig-specific calibration default and two tracked runtime files
   (`data/.desktop-port`, `data/.desktop.lock`) that should be untracked first.
9. `docs/claude/`. Ignore it in git (proposed), commit it, or move it out of the
   repo?

## All items by phase

### Phase 1 — Motion safety in code (no rig)

- **Make UI, auto-setup and scan use the live slider for the motion mode** — P0 · S · open
  - Evidence: session.stage_mode is written only by _hardware_fields() in create_session/resume_or_create_session (services/acquisition/service.py:96-130). get_session/getAcquisitionSession just return the stored record. build_scan_plan uses session.stage_mode (planning.py:47,77). _execute_auto_setup decides from the live slider (service.py:602-605). Frontend: automated = record?.stage_mode === 'automated' (useScanWorkflow.ts:244); the resume query is keyed by camera serial with staleTime Infinity (91-97); refreshSession is exported (357) but no component calls it. So if the camera connects before the slider, AutoSetupPanel.tsx:169 says the light is measured in place while the backend drives to A and sweeps, and the scan step offers manual «Начать запись». Quick fix (S): re-resume the session when slider connected/control_available changes, and recompute stage_mode in start_scan. The full fix is the preflight item.
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md S1; docs/claude/m5-da0e3f9/06-implementation.md slice 3; code: services/acquisition/service.py, planning.py, useScanWorkflow.ts
- **Block motion toward restored, unverified A/B and add a no-motion confirm** — P0 · M · open
  - Evidence: Done in 335401d: the restored warning comes first (SliderPointsPanel.tsx:111-118), and «Дальше» is blocked on the range step (ScanPage.tsx:76). Not gated anywhere: connect() calls _restore_points(), which sets _points_restored_at (slider/service.py:296-313). points_ready ignores it (825-835). goto_point (398-410), /slider/move, the auto-setup sweep (acquisition/service.py:602-614) and start_scan never read it. UI gotoBlocked omits 'restored' (SliderPointsPanel.tsx:68). AutoSetupPanel needsPoints and ScanRunStep canStart (CaptureSteps.tsx:153) test points_ready only. scanSteps.ts:83-84 marks restored as 'past', and suggestedStep treats 'past' as settled, so the rail skips ahead. The only clear path is set_point, and set_point('a') also clears B (609-611). On 2026-12-15 restored A/B were about 400 mm off.
  - **Decide:** What counts as confirming restored points? Options: a 'Точки верны' button after the operator eyeballs the carriage at the current coordinate; a slow go-to A that the operator watches; or always re-set A and B. Should restored points be dropped automatically when the motor coordinate looks reset (for example coordinate near 0 at connect)?
  - Sources: docs/claude/m5-da0e3f9/01-operator-experience.md §1; docs/REVIEW_NOTES_UI_pass.md; code: services/slider/service.py, services/acquisition/service.py, SliderPointsPanel.tsx, scanSteps.ts
- **Show slider errors and unconfirmed stop where the operator jogs, and globally** — P0 · S · open
  - Evidence: useRigHardware sets sliderError for set-point, go-to, jog and «Остановка не подтверждена» (useRigHardware.ts:81-163). The only renderer is SliderConnectPanel.tsx:16 (step 1 / Connection page). SliderPointsPanel renders status.error only (line 99), so a failed go-to or unconfirmed stop is invisible in step 3. Each page creates its own useRigHardware, so the error state is per page.
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md S1; 01-operator-experience.md §1
- **Send jog STOP ahead of queued heartbeats; one pending heartbeat; confirm stopped** — P0 · S · open
  - Evidence: queueJog chains every 500 ms heartbeat onto jogCommandChain whether or not the previous one finished (useRigHardware.ts:133-145,173-175). stopJog, including red СТОП via stopJog(true), appends api.stopSlider() behind the whole chain (147-154). With slow BLE (each jog up to about 1.8 s with retries) the backlog grows, and every queued jog re-arms the server watchdog. Nothing re-reads the status after the stop.
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md S1; code: frontend/src/hooks/useRigHardware.ts
- **Stop the carriage after a failed jog request or BLE drop mid-jog** — P0 · M · open · needs rig
  - Evidence: The firmware keeps jogging until 0102 arrives (slider/service.py:275 comment; YC_ONION_PROTOCOL.md). _on_disconnect cancels the watchdog and clears _jogging without any stop (747-754). jog() marks _jogging and arms the watchdog only after _command returns (368-380), so a lost ack leaves a moving motor with no watchdog. _command raises the builtin TimeoutError. On Python 3.10 (the venv) that is not a RuntimeError, and /slider/jog catches only (RuntimeError, ValueError) (routers/slider.py:57), so the client gets a 500. In the frontend, queueJog's catch sets activeJog=false (useRigHardware.ts:140-144), and the next pointerup's stopJog() returns early (147), so neither stop nor emergency beacon is sent. The carriage runs at up to 50000 u/s until someone presses red СТОП.
  - After: Send jog STOP ahead of queued heartbeats; one pending heartbeat; confirm stopped
  - Sources: code: services/slider/service.py jog/_on_disconnect; routers/slider.py; useRigHardware.ts
- **Slider stop path: map TimeoutError, fall back to a fresh-link stop** — P0 · S · open · needs rig
  - Evidence: /slider/stop catches only RuntimeError (routers/slider.py:63-66), so STOP_RETRIES exhausted gives a builtin TimeoutError and a 500. The frontend then calls emergency-stop. emergency_stop does `if self.connected: return await self.stop()` (service.py:558-562), so with a dead link that bleak still reports as connected it repeats the same timed-out stop and never tries the scan + connect + 0102 path. No test references emergency_stop.
  - Sources: code: services/web_api/routers/slider.py; services/slider/service.py emergency_stop
- **Latch slider STOP so it also cancels the running scan or auto-setup** — P0 · M · open
  - Evidence: stop() sets _motion_stop_requested only while _motion_active (slider/service.py:386-387), and every move_to resets it (438). A СТОП pressed between auto-setup passes (camera re-arm) or between move-to-A and the pass (arming plus pre-roll) is lost, and the next move runs. Jog, go-to and set_point are allowed in those gaps, because _ensure_no_automated_motion checks only _motion_active. No stage ownership exists for the acquisition job, unlike the camera lease.
  - **Decide:** Should a slider СТОП cancel the whole scan or auto-setup job, or only pause it pending a decision?
  - Sources: code: services/slider/service.py stop/move_to; services/acquisition/auto_setup.py; orchestrator.py
- **Motion and lifecycle tests for the untested paths** — P1 · L · partly done
  - Evidence: Covered: move_to stop, cancel and retry, the jog watchdog, orchestrator stage loss, the stage_unavailable decision, the camera lease, the restart marking jobs interrupted, the 409 name check, and the restored flag. A grep finds no tests for emergency_stop, BLE drop at the service level, the connect() initial 0102, slider router error mapping, AcquisitionService.shutdown with a live setup, request_close during scan or auto-setup, ENOSPC, the useRigHardware heartbeat and stop chain, restored-point gating or the stage_mode refresh. Each motion fix should land with its test.
  - After: Stop the carriage after a failed jog request or BLE drop mid-jog; Slider stop path: map TimeoutError, fall back to a fresh-link stop; Send jog STOP ahead of queued heartbeats; one pending heartbeat; confirm stopped
  - Sources: code-risks reader; tests/

### Phase 2 — Rig dry run without the lamp

- **Pick the code, venv and data dir for the rig run** — P0 · S · open
  - Evidence: DATA_DIR = HSI_DATA_DIR or PROJECT_ROOT/data (shared/paths.py:7). The worktree data/ has no settings/ or sessions/. The main checkout's data has settings/hardware.json (A/B from 12-15) and the newer stage profile. The worktree has no .venv, and scripts/run_web.sh requires ./.venv. The main checkout is on another branch (f/auto-calibration), so running from it would run different code. Whether restored A/B and the 181.77 units/line profile apply depends on how the server is launched.
  - **Decide:** For rig runs, run the worktree with the main .venv and HSI_DATA_DIR pointing at the main checkout's data (keeps the stage profile and the 12-15 A/B), or start from a clean data dir? Also, should hardware.json's stale A/B be removed before the first run?
  - Sources: code-risks reader; shared/paths.py; scripts/run_web.sh
- **Rig dry-run of every motion path without the lamp** — P0 · M · open · needs rig
  - Evidence: REVIEW_NOTES_UI_pass.md: hardware commands were refused, so nothing was checked on the rig. Motion is tested only against SimulatedSlider/fake stages (tests/test_slider_motion.py, test_scan_orchestrator.py). Unverified: jog/STOP, go-to, restored A/B, scan-wide Stop during move to A, auto-setup sweep and cancel, stage_unavailable recovery, BLE drop during jog and go-to, reload and app close mid-motion, reconnect sending 0102, 409 name check before motion, and the session dark with the cap on. None of these needs the lamp: a capped-lens 'Скан без отражения' pass is enough.
  - After: Make UI, auto-setup and scan use the live slider for the motion mode; Block motion toward restored, unverified A/B and add a no-motion confirm; Show slider errors and unconfirmed stop where the operator jogs, and globally; Send jog STOP ahead of queued heartbeats; one pending heartbeat; confirm stopped; Stop the carriage after a failed jog request or BLE drop mid-jog; Slider stop path: map TimeoutError, fall back to a fresh-link stop; Latch slider STOP so it also cancels the running scan or auto-setup; Pick the code, venv and data dir for the rig run
  - Sources: docs/claude/m5-da0e3f9/06-implementation.md Supervised rig row; docs/REVIEW_NOTES_UI_pass.md; docs/REVIEW_NOTES_M2_session.md; docs/REVIEW_NOTES_M4_ui.md
- **Jog speed defaults vs the documented 964 safety default** — P2 · S · open · needs rig
  - Evidence: JOG_SPEEDS are 3000/15000/50000 with 'normal' (15000) as the default (useRigHardware.ts:7-11,127). YC_ONION_PROTOCOL.md:180 says the point-setup jog defaults to 964. Coast distance and runaway after a BLE drop scale with speed.
  - **Decide:** Lower the default jog speed to 'fine', or update the doc to match the current speeds?
  - Sources: code-risks reader; docs/YC_ONION_PROTOCOL.md

### Phase 3 — Workflow robustness (no rig)

- **Persist stage_unavailable via _replace_scan and let the UI find and resolve it** — P1 · S · open
  - Evidence: start_scan writes self._scans[...] directly for STAGE_UNAVAILABLE, without publishing or syncing the session (acquisition/service.py:409-419), so SessionScan stays 'pending'. stop_scan returns unchanged when there is no task (479-484). _has_active_scan counts it as active (774-779), so _busy_reason refuses every later scan, dark and auto-setup with «Идёт скан» until the server restarts. No route lists scans, and ScanPage hides Stop for this state (canStop, ScanPage.tsx:79). It is not a motion hazard, but one BLE drop can block a whole rig session.
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md S1 Recovery; 05-evidence.md S1 Pending decision
- **Global Stop and reload recovery for scans and auto-setup (operation snapshot)** — P1 · L · open
  - Evidence: Done in 335401d: Stop covers the whole scan, including the move to A. Open: Stop is a ShellSlot rendered only by ScanPage (118-122). The active scan is in in-memory useSessionState (useScanWorkflow.ts:218), and auto-setup is component useState (AutoSetupPanel.tsx:82). autoSetupRunning is useState (useScanWorkflow.ts:317). There is no GET to list active scans or setups (routers/acquisition.py has only per-id GETs), though record.scans already carries non-terminal states. During a sweep the header shows only a chip, and «Остановить замер» sits in a display:none box (ScanPage.tsx:132). Ranked P1 rather than P0 because the slider СТОП in step 3 and the Connection page still reaches /slider/stop. That depends on 'Latch slider STOP so it also cancels the running scan or auto-setup'.
  - After: Persist stage_unavailable via _replace_scan and let the UI find and resolve it; Latch slider STOP so it also cancels the running scan or auto-setup
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md S1; 02-design-system.md OperationBar; 01-operator-experience.md landing rule 1
- **Read-only preflight shared by UI and dispatch; drop the API start_scan shortcut** — P1 · L · open
  - Evidence: routers/acquisition.py has no preflight route. start_scan and start_auto_setup run no revision check and take no request ID. AutoSetupRequest.start_scan (shared/schemas/acquisition.py:340) is still honoured (service.py:646-652) and documented in API.md:302. The UI sends false, so only other clients are exposed. There is no pre-scan check that the PTFE strip crosses the slit. This is the structural fix behind the motion-mode and restored-A/B items. The P0 parts of those can land first without it.
  - After: Make UI, auto-setup and scan use the live slider for the motion mode; Block motion toward restored, unverified A/B and add a no-motion confirm
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md S1; docs/ROADMAP.md Оркестрация stage
- **Scan speed/duration fall back to 964 u/s when settings are edited; scans end before B** — P1 · S · open
  - Evidence: When source is not 'auto' ('manual', 'dark' or 'default'), startScan sends stage_speed null and expected_duration = settings.maxDurationS (useScanWorkflow.ts:252-254). settingsFromPlan had copied the plan's duration into maxDurationS. planning.py then uses DEFAULT_UNCALIBRATED_SPEED_COMMAND=964 with a camera limit of 2×duration+pre+post+5 s (planning.py:47-62). Editing only the exposure after auto-setup keeps the short plan duration but drops the speed to 964, so the camera stops before B and the scan fails. With default settings (20 s) the pass is capped at about 44k units. Pixels are no longer square when the speed changes. The inspector text (AcquisitionInspector.tsx:127) is wrong for automated scans.
  - After: Inspector number fields: local draft, decimal comma, apply/cancel
  - **Decide:** Should a manual edit keep the plan's stage speed (square pixels at the old line rate) or recompute speed from the stage profile and the new frame rate?
  - Sources: code-risks reader; useScanWorkflow.ts; planning.py
- **Inspector number fields: local draft, decimal comma, apply/cancel** — P1 · M · open
  - Evidence: AcquisitionInspector.tsx:67-99 calls editSettings({...Number(value)}) on every keystroke. editSettings sets source 'manual' (useScanWorkflow.ts:190-193), which drops the plan speed and line count (see the 964 u/s item). Number('1,5') is NaN. AutoSetupPanel and CalibrationPage numeric fields use the same pattern.
  - Sources: docs/claude/m5-da0e3f9/02-design-system.md MeasurementField
- **Finish session scoping: reset AutoSetupPanel on new session, full planKey, no stale ROI** — P1 · S · partly done
  - Evidence: Done in fecfa1b: settings, source, appliedPlan, outputName and activeScan are keyed by session id. Open: AutoSetupPanel holds setup in useState and stays mounted (ScanPage.tsx:132), so the old «Готово» plan survives «Новая сессия». planKey (useScanWorkflow.ts:48-50) omits ROI and binning. `roi: planned.roi ?? previous.roi` (line 65) keeps an old crop when the plan is full-frame. The backend dark is recorded with the plan's roi=null, so the scan's fingerprint (roi crop) no longer matches the dark and reflectance is refused. Scene and focus checks are memory-only.
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md S2 item 4; 05-evidence.md S2 new-session
- **Desktop close/quit and shutdown cover auto-setup, dark and slider moves** — P1 · M · open
  - Evidence: request_close (desktop/main.py:51-76) checks build_active, recording_active and dark_current_active only. An auto-setup sweep or a scan moving to A closes without a prompt. AcquisitionService.shutdown cancels setup and dark tasks without awaiting them (service.py:671-679), then lifespan disconnects the camera while a cancelled setup may still hold the lease. tests/test_desktop.py fakes request_close inputs only.
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md Desktop integration; code: desktop/main.py, services/acquisition/service.py shutdown
- **Stop the recording when a scan is cancelled while the camera is arming** — P1 · S · open
  - Evidence: orchestrator.py:129 `recording = await self._capture.start_recording(...)`. CaptureService.start_recording awaits to_thread/_run (capture/service.py:282-294), so a cancel during that await leaves `recording` None, and _safe_shutdown(None) returns without stopping the recorder (orchestrator.py:321-322). With expected_duration null the recording has no max duration. The lease is released and later jobs fail.
  - Sources: code-risks reader; services/acquisition/orchestrator.py; services/capture/service.py
- **Steps 8-9: scan picker, repeat pass, automatic quicklook** — P1 · M · open
  - Evidence: buildScan = last completed scan (useScanWorkflow.ts:301), and failed or cancelled attempts are not listed. After a failed pass, steps 8-9 silently show and export the previous completed scan, which risks building the wrong pass. There is no «Повторить с теми же параметрами». Quicklook starts only on click (SessionBuildPanel.tsx:177-185).
  - Sources: docs/claude/m5-da0e3f9/01-operator-experience.md §4; README U1
- **Bind dark to camera identity; session resume per camera** — P1 · M · open
  - Evidence: CaptureFingerprint (shared/schemas/acquisition.py:98-130) has no serial, and SessionDark has no camera field. resume_or_create_session resumes the latest session whatever camera is attached (service.py:120-130). The frontend key includes the serial, but the backend returns the same session. Ranked P1, not P0: the rig has one camera, so this matters when the app is handed to others or a sensor is swapped.
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md S2 item 1; 05-evidence.md S2 Sensor swap
- **Validate pinned dark at build admission; pin plan identity to SessionScan** — P2 · S · partly done
  - Evidence: _scan_dark_path (service.py:336-345) returns scan.dark_path with no existence or compatibility check. A missing file fails later in the builder (loud, not silently wrong). ScanStatus already carries the full plan. Only SessionScan lacks a plan id. Downgraded from P0: no wrong result is produced.
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md S2 item 3
- **Mark the auto-setup plan stale when A/B change** — P2 · S · open
  - Evidence: deriveSteps never compares plan.distance_units with rangeUnits, and startScan sends no stage_start or stage_end, so the backend uses the current points (planning.py:40-44). Correction to the reader: the plan speed still gives square pixels, because aspect depends on speed and line period, not on distance. The real effects are a wrong expected_lines/ETA and a safety limit of 2×old duration. If the new range is more than twice as long, the camera stops before B. Also, light was probed along the old range.
  - Sources: code-risks reader; scanSteps.ts; planning.py
- **Check free disk space before scan, build and export** — P2 · M · open
  - Evidence: The only shutil.disk_usage call is in dark_current/acquisition.py:261. A 199 mm pass is about 1 GB raw plus the cube. On ENOSPC the orchestrator stops the slider (handled), but SessionStore.save raising inside on_state and _write_frame_times swallowing OSError lose state and frame times. Not tested.
  - Sources: code-risks reader
- **Cap-removed confirmation before the first scan after a new dark** — P2 · S · partly done
  - Evidence: Done in 335401d: one message per state, and no auto-start. Open: only the text at CaptureSteps.tsx:109 and a generic «Дальше». ScanRunStep has no «Крышка снята» confirmation. A scan with the cap on fails visibly (black quicklook), so P2.
  - Sources: docs/claude/m5-da0e3f9/01-operator-experience.md §3
- **Live scan copy: stop requested vs acknowledged, last confirmed state, pre-probe ETA** — P2 · S · partly done
  - Evidence: Done: state labels and remaining time. Open: only «Останавливаю…» while stopping. There is no last-confirmed state after a disconnect and no «N строк · около X мин» before the probe. Decimal separators are mixed.
  - Sources: docs/claude/m5-da0e3f9/01-operator-experience.md §3-4
- **Reserve the output name before motion and release it on cancel** — P3 · S · partly done
  - Evidence: Done in fecfa1b: check_output_name runs before the slider moves (service.py:381-384). Open: it is a check, not a reservation. A second client can race it, and the recorder re-checks it anyway (capture/service.py:291). This only matters with several clients.
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md S2

### Phase 4 — New lamp and a full lit run

- **Choose the replacement lamp: blue output for 400-430 nm and mounting** — P1 · S · open · needs rig + lamp
  - Evidence: The lamp must be replaced anyway, which makes this the cheapest moment to decide. Halogen gave paper 1.12 at 420 nm (purple tint, REVIEW_NOTES_M3_rgb.md). The lamp is static while the camera moves, and the illumination-field fit (0.76 to 1.03 along the pass) needs PTFE along the whole pass (AUTOMATED_STAGE.md). Nothing in code changes until the lamp is chosen.
  - **Decide:** Which replacement: halogen again, halogen + blue/LED supplement, or a broadband source with 400-430 nm output? Fixed on the carriage, diffuse, or static as now? Or drop the 400-430 nm channels?
  - Sources: docs/REVIEW_NOTES_M3_rgb.md; docs/SCANNER_PIPELINE_RU.md; docs/AUTOMATED_STAGE.md «Что осталось»
- **Rig run with the new lamp: auto-setup, dark, scan, quicklook, reflectance, review** — P0 · M · open · needs rig + lamp
  - Evidence: The M4 screen, the M5 review/export and the UI pass were checked only in a browser on copied data. The auto-setup light probe verdicts, the square-pixel plan (181.77 units/line), PTFE rows, the pinned session dark on a real scan, the sensor/clipping block on a fresh cube, report.json and the focus meter on a real slit image are all unverified. Blocked: the halogen lamp failed after the 2026-12-15 test.
  - After: Rig dry-run of every motion path without the lamp; Choose the replacement lamp: blue output for 400-430 nm and mounting
  - Sources: docs/claude/m5-da0e3f9/06-implementation.md; docs/REVIEW_NOTES_M4_ui.md; docs/REVIEW_NOTES_M5_review_export.md; docs/SCANNER_PIPELINE_RU.md
- **Refocus by the card edge, then repeat the square-pixel calibration** — P1 · M · partly done · needs rig + lamp
  - Evidence: Step 4 has a relative sharpness meter (utils/focusMetric.ts) but no edge-width monitor. The lens was about 3 mm out of focus, so 181.8 units/line and 0.068 mm/px were measured out of focus. Every 'square pixel' plan and mm figure depends on them.
  - After: Choose the replacement lamp: blue output for 400-430 nm and mounting
  - Sources: docs/ROADMAP.md Оркестрация stage; docs/AUTOMATED_STAGE.md
- **Decide and version QC thresholds and the clipping population** — P2 · M · open · needs rig + lamp
  - Evidence: Constants in review.py:29-48: PTFE ±3/±6 %, clip 0.1 %, dark 12 h, MAX_STEADY_VELOCITY_CV 0.15. Step 7 uses 0.10 (CaptureSteps.tsx:225). None carries a policy version or has been validated on labelled repeat passes. raw_clipping counts all recorded lines, pre/post-roll included, with no motion-only or white-row split.
  - After: Rig run with the new lamp: auto-setup, dark, scan, quicklook, reflectance, review
  - **Decide:** Threshold values (especially velocity CV 0.10 vs 0.15), and which line population clipping is counted on.
  - Sources: docs/REVIEW_NOTES_M5_review_export.md Q1, Q3; 06-implementation.md Thresholds, Population
- **Re-confirm scene/focus after optics or ROI change; focus metric naming and axes** — P3 · S · partly done · needs rig + lamp
  - Evidence: 335401d added 'past' (scanSteps.ts:80-86). Nothing asks for re-checks after an ROI, binning or aperture change. The focus reset is manual (useFocusMetric). focusMetric.ts uses horizontal differences only.
  - **Decide:** When must scene and focus be re-confirmed (ROI, binning or optics change)? Focus metric on one axis or both, for a tilted slit?
  - Sources: docs/REVIEW_NOTES_M4_ui.md Q1, Q3; 01-operator-experience.md §3

### Phase 5 — Honest checks, review and export (no rig)

- **Count clipping on native detector samples with the real bit depth** — P1 · M · open
  - Evidence: raw_clipping(hsi.data) runs after _load/build_cube (services/hsi/service.py:673,792), where recorded rows may already be interpolated. The packet's RAW fixture had a 65535 sample reported as peak 55,000 with 0 clipped. quality.py:43 full_scale = iinfo(dtype).max. That is right for this rig's left-aligned Mono16, but a right-aligned 12-bit camera would never trip. No effective bit depth or packing is persisted. This is a false-OK on quantitative data. Auto-setup's own saturation probe is a partial guard, so ranked P1.
  - **Decide:** Full scale from dtype max or from the capture's effective bit depth and alignment (persist it in the recording sidecar)?
  - Sources: docs/claude/m5-da0e3f9/06-implementation.md Clipping; 05-evidence.md Q1 Detector saturation; docs/REVIEW_NOTES_M5_review_export.md Q2
- **Report preview clipping as unknown/measured without a dark** — P1 · S · open
  - Evidence: services/capture/preview.py:90-94 sets raw_near_clipped_pixels only `if corrected is not None` (dark subtracted). SetupSteps.tsx:87 uses `?? 0`, so the «Пересвет» warning never shows in the focus step before a dark exists, which is exactly when the operator sets exposure.
  - Sources: docs/claude/m5-da0e3f9/05-evidence.md Q1 Preview; 01-operator-experience.md §3
- **PTFE auto-detection on absolute dark-corrected levels** — P1 · M · open
  - Evidence: _scene_ratio normalizes per sample by the 95th percentile, then each line by its own 90th percentile (services/hsi/service.py:350-362). An evenly lit dim line therefore scores about 1 and passes as white in scene_white_lines (365-375). The suggestion is preselected (SessionBuildPanel.tsx:84), and the range turns success-green on count alone (110,199). A wrong white reference gives silently wrong reflectance.
  - Sources: docs/claude/m5-da0e3f9/03-review-and-export.md Q1; 05-evidence.md Q1 Uniform object
- **R2: revision-keyed review/export queries, same-stem ambiguity, folder-switch invalidation** — P1 · M · partly done
  - Evidence: Done in fecfa1b: cube_revision on HsiInfo and spectra, revision-keyed spectra, points and band, and a revision-keyed server cache. Open: the review query is keyed by modified_at (ViewerPage.tsx:42) or build_job_id (ResultSteps.tsx:28), not by revision. resolve_hsi_path prefers .tiff over .dat (viewer.py:46-57). ['export-plan', hsiId] (ExportPanel.tsx:32) and the zip URL carry no revision. The folder switch invalidates only recording-name, recordings, recording-files, hsi-files and hsi-info (Layout.tsx:113), not hsi-review, export-plan, hsi-spectrum or recording-next-name. There is no «Куб пересобран» notice.
  - Sources: docs/claude/m5-da0e3f9/03-review-and-export.md R2; 04-architecture.md R2/X1
- **Export RAW recordings with .raw.json/.raw.frames companions** — P1 · S · open
  - Evidence: services/hsi/export.py recording_files (57-79) adds the data file or frames folder plus the build-metadata and _frame_times sidecars only. Native RAW sidecars are omitted, so rebuilding from the ZIP fails with «RAW metadata sidecar is missing».
  - Sources: docs/claude/m5-da0e3f9/05-evidence.md X1 Native RAW; 03-review-and-export.md X1
- **Export contents: accurate README units, portable report, honest format labels** — P1 · M · open
  - Evidence: _readme always writes «uint16 = R × 10 000» (export.py:187), even for counts cubes. ExportPanel describes TIFF as one file, though TIFF+HDR is emitted. report.json embeds the full session with absolute paths and other scans. These mislead a recipient of the data. Presets (Результат / Для повторной сборки) are polish inside this item.
  - Sources: docs/claude/m5-da0e3f9/03-review-and-export.md X1; docs/REVIEW_NOTES_M5_review_export.md Q7
- **Bound the viewer cube cache by bytes; serialise loads per revision** — P1 · S · partly done
  - Evidence: Done in fecfa1b: the key includes the revision. Open: viewer.py:20 `_cache` is a plain dict, one entry per path, with no eviction (about 374 MB per rig cube) and no per-revision load lock. Browsing ten cubes on the lab laptop holds several GB in the same process that drives the slider. Raised to P1 for that reason, with an S-sized LRU fix.
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md R2/X1 bullet 3
- **Step 7 and review: one lost-frame number, one velocity threshold, readable QC flags** — P2 · S · partly done
  - Evidence: Done in fecfa1b: review.lost_frames counts once. Open: Step 7 shows telemetry.frame_number_gaps as «Пропущено кадров» (CaptureSteps.tsx:226), a different figure. It warns at velocity_cv > 0.1 (225) against the review's 0.15, and prints raw qc_flags enums (228).
  - After: Decide and version QC thresholds and the clipping population
  - Sources: docs/claude/m5-da0e3f9/06-implementation.md Gaps
- **Withhold the PTFE evenness verdict when 450-950 nm is missing** — P2 · S · open
  - Evidence: quality.py:109 `window = np.ones(...)` falls back to all bands, and review.py still grades ok/warn/bad against ±3/±6 %.
  - Sources: docs/claude/m5-da0e3f9/06-implementation.md Thresholds
- **Derive spectral coverage from the output wavelength axis** — P2 · S · open
  - Evidence: review.py:414 reads geometry coverage_nm from the recording, not info.wavelengths_nm. A cropped build (650-875 nm) still shows 400-1000 nm as ok.
  - Sources: docs/claude/m5-da0e3f9/06-implementation.md Coverage; 05-evidence.md Q1 Coverage
- **Dark review check: ROI, camera, profile settings, real capture time** — P2 · S · open
  - Evidence: _settings_mismatch (review.py:303-315) compares exposure, gain, binning and format only. _dark_section returns ok for any profile (327-328). The recorded time falls back to sidecar st_mtime (348). Session scans use the pinned session dark, so the profile branch mainly affects manual builds. Hence P2.
  - After: Bind dark to camera identity; session resume per camera
  - Sources: docs/claude/m5-da0e3f9/06-implementation.md Dark
- **Export images only when natural colour is renderable; quicklook tied to the build** — P2 · S · open
  - Evidence: export_plan marks images available=True unconditionally (export.py:134). render_rgb natural runs mid-stream, so a cube without visible bands breaks the ZIP after the headers are sent. _quicklook_job matches source_path only. This rig covers 400-1000 nm, so it is rare here: P2.
  - Sources: docs/claude/m5-da0e3f9/05-evidence.md X1 Natural PNG
- **Export transfer: review only when report chosen, revision in URL, cleanup tests** — P2 · M · open
  - Evidence: hsi_export_zip always runs _review, the zip URL has no revision, and cleanup relies on the generator closing. There is no test for client disconnect or Windows file handles.
  - After: R2: revision-keyed review/export queries, same-stem ambiguity, folder-switch invalidation
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md R2/X1
- **Stable artifact ID and immutable build revision (no overwrite on rebuild)** — P2 · L · open
  - Evidence: start_session_build defaults output_name to the scan stem, so a rebuild overwrites the same path. There is no manifest or staging.
  - After: R2: revision-keyed review/export queries, same-stem ambiguity, folder-switch invalidation
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md R2/X1

### Phase 6 — Packaging, docs and upstream

- **macOS app: Bluetooth usage key, version bump, build from this branch** — P1 · S · open
  - Evidence: packaging/macos.spec info_plist has NSCameraUsageDescription (line 48) but no NSBluetoothAlwaysUsageDescription. Only scripts/run_web.sh and setup_macos_bluetooth.sh handle it, for the venv Python. Without the key, the packaged app crashes on the first BLE call. The version is unchanged, and MACOS_APP.md and WINDOWS_APP.md never mention the slider.
  - Sources: code-risks reader; packaging/macos.spec; scripts/run_web.sh
- **Verify packaged macOS/Windows apps and the IC4 frame-time hook** — P1 · L · open · needs rig
  - Evidence: No packaged-app run is recorded after fecfa1b or 335401d (browser only). The IC4 QueueSink frame-time hook has never run on hardware. The slider workflow has run only on macOS/Aravis. Desktop scaling, 960×640 and keyboard-only use in Cocoa/WebView2 are untested.
  - After: macOS app: Bluetooth usage key, version bump, build from this branch
  - Sources: docs/claude/m5-da0e3f9/06-implementation.md Verification; docs/ROADMAP.md acceptance #8; docs/MERGE_NOTES_slider_workflow.md
- **Update operator docs: SCANNER_PIPELINE_RU, API start_scan, ROADMAP, AUTOMATED_STAGE** — P2 · S · partly done
  - Evidence: API.md was updated in fecfa1b but line 302 still documents start_scan:true. SCANNER_PIPELINE_RU.md was last changed in da0e3f9. AUTOMATED_STAGE still lists the dark as a todo, and the ROADMAP phases carry no status.
  - After: Read-only preflight shared by UI and dispatch; drop the API start_scan shortcut
  - Sources: docs/claude/m5-da0e3f9/06-implementation.md intro; docs/ROADMAP.md; docs/AUTOMATED_STAGE.md
- **Decide: upstream PR to origin main** — P2 · S · open
  - Evidence: The branch is 18 commits ahead of origin/main (per the reader, not re-fetched). It changes main's calibration default (resolve_profile_id) and still tracks data/.desktop-port and .desktop.lock. No upstream PR is noted.
  - After: Untrack data/.desktop-port and data/.desktop.lock
  - **Decide:** Propose upstream now, after the motion P0s and the rig dry-run, or keep the fork?
  - Sources: git rev-list; docs/MERGE_NOTES_slider_workflow.md
- **Untrack data/.desktop-port and data/.desktop.lock** — P3 · S · open
  - Evidence: git ls-files data lists both, though they are in .gitignore.
  - Sources: docs/MERGE_NOTES_slider_workflow.md
- **Decide: commit or ignore docs/claude review packet** — P3 · S · open
  - Evidence: docs/claude/ is untracked, 6.3 MB, and not ignored (git check-ignore returns nothing).
  - **Decide:** Commit the packet (it includes PNGs and HTML), add it to .gitignore, or move it out of the repo?
  - Sources: git status

### Phase 7 — Polish and later

- **Calibration in one place and an actionable footer status** — P2 · M · open
  - Evidence: SpectralCalibrationCard and StageCalibrationCard sit on BuildPage.tsx:276-277, while /calibration is the reference-object tool. StatusBar.tsx:72-73 shows hint text «Установка → Калибровка», with no link and no sensor or ROI coverage check.
  - Sources: docs/claude/m5-da0e3f9/01-operator-experience.md §2
- **Desktop Save As for the export ZIP** — P2 · M · open
  - Evidence: ExportPanel.tsx:121 uses a plain <a download>. desktop/api.py exposes only a folder dialog: no progress, cancel or reveal. Known gap. The anchor works, so P2.
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md Desktop integration
- **Browser-level regression tests (probe request, step flows)** — P2 · M · partly done
  - Evidence: tests/frontend/review_fixes.cjs checks pickPixel in a Node vm only. frontend/package.json has no Playwright, Puppeteer or Vitest, so nothing asserts the outgoing /spectrum?x=&y= request or the step flows.
  - Sources: docs/claude/m5-da0e3f9/03-review-and-export.md R1; docs/ROADMAP.md Фаза 6
- **Visual and contrast tests across the size/theme matrix** — P2 · L · open
  - Evidence: appearance.cjs checks primary.main and warning.main against paper only. There are no screenshot or layout tests at 960×640 through 1920, DPR 2 or long Cyrillic IDs. The UI pass was checked by hand.
  - After: Browser-level regression tests (probe request, step flows)
  - Sources: docs/claude/m5-da0e3f9/02-design-system.md; 06-implementation.md Verification
- **Keyboard/numeric probe entry and a value table (mean, σ, N)** — P2 · M · open
  - Evidence: Points are added only by img onClick (CubeImage.tsx). The std and pixels fields of HsiSpectrum are fetched but never shown. Points live in in-memory state. Known gap.
  - Sources: docs/claude/m5-da0e3f9/03-review-and-export.md; docs/REVIEW_NOTES_M5_review_export.md Q6
- **A/B orientation copy, direction arrow, confirm 'new A resets B'** — P2 · S · partly done
  - Evidence: Done in 335401d: the pass rail. Open: SliderPointsPanel.tsx:158 says «A слева, B справа» whatever the coordinate direction. There is no direction arrow or mm length on the rail. «Новая точка A сбрасывает B» is a caption (171,174), not a confirmation.
  - Sources: docs/claude/m5-da0e3f9/01-operator-experience.md §1
- **Keyboard jog, live regions, Escape behaviour** — P2 · M · open
  - Evidence: Jog buttons have pointer handlers only (SliderPointsPanel.tsx:138-144). Scan, auto-setup and dark progress have no aria-live or role=status. Focus on the step heading is done.
  - Sources: docs/claude/m5-da0e3f9/02-design-system.md Keyboard
- **PTFE range edges on the quicklook, kept per scan** — P2 · M · partly done
  - Evidence: Done in 335401d: inclusive labels and buttons beside the image. Open: the range is useState (SessionBuildPanel.tsx:64) and resets on remount. The edges are a separate slider, and the valueLabel shows the exclusive end.
  - After: PTFE auto-detection on absolute dark-corrected levels
  - Sources: docs/claude/m5-da0e3f9/03-review-and-export.md Q1
- **RGB view: fall back on a failed preset, scale indicator, save current view** — P2 · M · open
  - Evidence: RgbComposer shows an error but keeps the old image under the new preset label. There is no retry, no band-support filter and no current-view PNG.
  - Sources: docs/claude/m5-da0e3f9/03-review-and-export.md
- **Finish U2 layout: measured image stage, Fit/1:1/pan, compact nav** — P3 · M · partly done
  - Evidence: Done in 335401d: measured CubeReview workspace, chart at CSS width. Open: image height is calc(100vh - 250px). There is no 1:1 or pan, and the sidebar is 264 px at 960. The quicklook uses window.innerHeight, and IDs are clipped.
  - Sources: docs/claude/m5-da0e3f9/02-design-system.md Sizing
- **Semantic theme tokens instead of inline colours** — P3 · M · open
  - Evidence: Inline hex colours remain in Layout, StatusBar TONES, CubeImage, ScanPage and the CubeReview palettes. theme.ts has no action, stop or series roles.
  - Sources: docs/claude/m5-da0e3f9/02-design-system.md Tokens
- **Lazy-load rig tools to shrink the 865 kB bundle** — P3 · S · open
  - Evidence: No React.lazy in App.tsx. A local desktop app makes this low value.
  - Sources: docs/claude/m5-da0e3f9/05-evidence.md
- **Export format decisions: NPY/MAT/GeoTIFF, AVI with frames, PNG preset** — P3 · S · open
  - Evidence: formats.py saves TIFF and ENVI only (ROADMAP acceptance #7 mentions NPY). prefer_frames_folder never archives the AVI. render_rgb in the export is always natural.
  - **Decide:** Add NPY (or amend acceptance #7)? Include the AVI when PNG frames exist? Archive the operator's current RGB preset as well as natural colour?
  - Sources: docs/ROADMAP.md acceptance #7; docs/REVIEW_NOTES_M5_review_export.md Q4, Q5
- **Decide: Docker compose and structlog** — P3 · S · open
  - Evidence: Neither exists in the repo. A desktop rig app does not need them.
  - **Decide:** Drop them from the roadmap?
  - Sources: docs/ROADMAP.md Фаза 6
- **Warn and cap fps on a USB2 link** — P3 · S · partly done · needs rig
  - Evidence: usb_speed is displayed (StatusBar.tsx:44), with no warning or fps cap.
  - Sources: docs/ROADMAP.md Риски
- **Two cubes side by side and live waterfall** — P3 · L · open
  - Evidence: Explicitly deferred.
  - Sources: docs/SCANNER_PIPELINE_RU.md; docs/REVIEW_NOTES_M5_review_export.md
- **Second laser line to pin the spectral model** — P3 · M · open · needs rig
  - Evidence: λ(d) is fitted from 532 nm orders only and extrapolates outside them.
  - Sources: docs/AUTOMATED_STAGE.md

### Already done or not a problem (for the record)

- **Decide: apply the session dark's settings silently when there is no plan** — P3 · S · not a problem
  - Evidence: useScanWorkflow.ts:171-187 applies them only when there is no plan, source is 'default' and a usable dark exists, and labels source 'dark' in the inspector. That is the safe default, because it keeps the scan matching the dark. It does inherit the 964 u/s fallback (see the scan speed item).
  - After: Scan speed/duration fall back to 964 u/s when settings are edited; scans end before B
  - **Decide:** Keep silent (recommended) or ask?
  - Sources: docs/REVIEW_NOTES_M4_ui.md Q2
- **Probe samples the painted pixel (R1)** — P3 · S · done
  - Evidence: fecfa1b: CubeImage hit-tests the img rect, utils/cubeGeometry.ts pickPixel rejects out-of-range hits, tests/frontend/review_fixes.cjs covers (445,386) -> 508,728, and Step 9 and Viewer share CubeReview. The remaining browser test is a separate item.
  - Sources: docs/claude/m5-da0e3f9/03-review-and-export.md R1
- **Keep last good dark through a failed retake; pin each scan's dark** — P3 · S · done
  - Evidence: fecfa1b: SessionDark.previous plus usable_dark (sessions.py), scans[].dark_path pinned at start_scan (service.py:402-403), _refresh_dark_matches keeps existing pins (352-366), with tests in test_scan_session.py. Validation at build admission is a separate item.
  - Sources: docs/claude/m5-da0e3f9/04-architecture.md S2 items 2-3