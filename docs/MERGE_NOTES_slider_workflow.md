# Merge notes: `origin/main` (e64ac91) into `f/slider-workflow`

`f/slider-workflow` starts at `f/auto-calibration` (999a341). Merge base: d446e7e.
Main brought the native HSI engine, dark-current profiles, the reference-spectrum
calibration solver, the Zifon head, MKV/RAW recording, recording diagnostics and
desktop/Raspberry Pi packaging. This branch brought the YC Onion slider,
orchestrated A→B scans, auto-setup, laser spectral calibration, square-pixel
calibration and the reflectance pipeline. 23 files conflicted.

Read this before reviewing; each item says which side won and why.

## Camera drivers (`tis_camera/`)

- `record_scan` (Aravis and IC4) takes both `on_frame_captured` (branch: host
  time + frame id per frame, used to map slider motion to frames) and
  `on_diagnostics` / `camera_serial` (main). `measure_light` (branch) is kept.
- Aravis frame loop: main's loop (payload budget, queue overflow = failure,
  `max_frames`) plus the branch's `on_frame_captured` call after
  `diagnostics.delivered`.
- IC4: main replaced polling with a `QueueSink` listener. The frame-time hook
  moved into `frames_queued`; it only appends to a list, so it is safe inside
  the SDK callback. **Not verified on Windows hardware.**
- Frame rate: main's version (exposure set first, bounds re-read, then fps).
- `scan_output.py` / `build_metadata.py`: both sides' fields
  (`sensor_offset_y`, `spectral_geometry`, `recording_format`, `diagnostics`,
  `spectral_sampling_rows`, `focus_distance`).

## Capture services

- `preview.py` `_run_aravis`: rewritten from both. Branch: never sleep, skip to
  the newest frame, encode JPEG at most 30 fps, drop the old stream before
  opening a new one (a second Aravis stream never gets frames). Main: raw
  sampling for native averaging (`encode_jpeg=False`, never throttled), dark
  overlay, statistics, reopen after 5 missed frames, error logging. Main's
  `interval_s` sleep is gone (it starved the buffer pool: about 6 fps at 60 fps).
- `recording.py`: both sides' fields. One end clock: main's `finished_at` (the
  branch's `ended_at` is removed). Main's `finally` sets the final status; the
  branch's extra-metadata write runs before it.
- `service.py`: hardware memory (remembered camera) + main's camera-operation
  guard. The light probe now also takes `_camera_operation()`, so it excludes
  main's dark-current and exposure-scan jobs.

## Calibration profile resolution (behaviour change vs main)

Main's `RecordingConfig.calibration_profile = "auto"` resolves to
`default_1x1` / `default_2x2`. Those built-in profiles describe another rig
(full frame, 400–1000 nm at rows 1039–1286). On this rig those rows cover the
zero order, and `validate_capture_geometry` would reject a 2048×272 ROI.

`resolve_profile_id` (`services/calibration/device_import.py`) now returns
`"default"` when `data/calibration/default/spectral_calibration.json` exists
**and** its `camera_serial` matches the connected camera, or has no serial.
Otherwise it falls back to main's built-in profiles. It is used by recording
start and by auto-setup's metering window. The laser endpoint now stores the
serial (from the recording sidecar, else the connected camera). This rig's
tracked calibration file gained `"camera_serial": "47221067"`, so other rigs
fall back to main's behaviour.

## HSI build (`services/hsi/service.py`)

Main's native engine plus the branch's corrections. The order is documented in
the module docstring:

1. sidecar or saved profile (main);
2. ROI override + band relabel from `spectral_geometry` (branch);
3. `build_cube`;
4. dark level from a recording or a dark profile;
5. stray light;
6. motion trim;
7. white reference / reflectance, or dark subtraction;
8. band flip;
9. save.

- Reference recordings (dark and PTFE) are decoded with main's rules
  (`_reference_build_params`): their own storage layout, the scan's detector
  mapping, no scan time window, and a bit-depth check before decoding.
  `_apply_dark_current` keeps main's signature and tests.
- Stray light also works with a dark *profile* (guard rows taken from the
  profile's native mean frame). It is disabled for saved reference-spectrum
  profiles, because the laser geometry no longer describes the kept rows.
- The band flip stays in the service (`_apply_band_order`). Main's builder
  deliberately ignores `flip_wavelengths`; main's built-in profiles all have
  `false`.
- Reflectance scale: `cube.metadata["reflectance_scale_factor"]` is written by
  `formats._header` as the ENVI field `reflectance scale factor`. This replaces
  the branch's ad-hoc header patching.
- Profile listing: main's `list_profiles` plus `spectral` for profiles that
  have a laser calibration.

## No scipy at runtime

Main forbids scipy imports (`test_native_runtime_does_not_import_external_processing_packages`).
`shared/morphology.py` re-implements, with OpenCV, the calls the branch used:
erosion, dilation, opening, hole filling, labelling and `uniform_filter1d`.
They use the same structuring elements and border rules.
`tests/test_morphology.py` checks each one against scipy when scipy is
installed. Used by `services/hsi/service.py` and `services/acquisition/pixel_aspect.py`.

## Frontend

- `CapturePage` = main's page (manual recording, Zifon, dark profiles,
  diagnostics). The branch's slider workflow moved unchanged to
  `pages/ScanPage.tsx`, route `/scan`, menu item «Скан слайдером». Only the
  preview hook's return shape was adapted. The planned scan wizard replaces both.
- `constants/capture.ts`: main's `BINNING_OPTIONS` (1×1, 2×2) and `mono8`
  default for main's pages; the slider page uses `SCAN_BINNING_OPTIONS` (adds
  1×2) and `SCAN_DEFAULT_PIXEL_FORMAT = 'mono16'`.
- `BuildPage`: main's dark mode (none/profile/file) + the branch's PTFE white
  reference and motion trim. A `dark_*` recording is preselected until the user
  picks a mode. The branch's manual Y-ROI inputs were dropped in favour of
  main's profile/rows controls.
- `ConnectionPage`: the branch's page (camera + slider) with main's changes
  (dark-current guard, responsive layout, `ZifonConnection`).
- `tests/frontend/dark_current.cjs`: the harness stubs
  `SpectralCalibrationCard` and its fake React gained `useCallback`.
- Bank-card (square-pixel) calibration moved out of `AutoSetupPanel` into
  `components/StageCalibrationCard.tsx`, shown under the laser card on the
  build page. Both are rig calibrations, not per-scan steps. Auto-setup keeps a
  one-line status. Backend: `AcquisitionService._stage_device_id` falls back to
  the remembered slider (`hardware.json`), so after a server restart the stage
  profile is found, and a new card calibration is saved for the right slider,
  before the slider reconnects. Before this fix it read and wrote `unknown.json`.

## Other

- `requirements-macos.txt` / `requirements-windows.txt`: `bleak==3.0.2`. The
  Windows file did not include the slider dependency.
- `.gitignore`: main's rules + `data/settings/`, `data/exposure_scans/*`,
  `data/.desktop-port`, `data/.desktop.lock`. Main tracks the last three
  (runtime files); untracking them is left for a separate cleanup commit.

## Verification

- `pytest tests`: 1390 passed, 1 skipped. One flaky run of
  `test_exposure_scan.py::test_insufficient_angular_coverage_still_fails_and_keeps_failed_measurement`
  (main's timing-sensitive Zifon test; passes when re-run).
- New: `tests/test_reflectance_build_native.py` (end-to-end synthetic
  reflectance build), `tests/test_profile_resolution.py`, `tests/test_morphology.py`.
- `frontend`: `tsc -b`, `vite build`, `oxlint` clean.
- **Not verified on hardware:** preview loop, slider A→B scan after the
  merge, IC4 frame-time hook (Windows).

## Known, not addressed here

- RGB «упрощённый» mode (`services/hsi/color.py`) maps 500/550/650 nm to
  R/G/B: red and blue are swapped, and there is no white balance. Fix planned
  in the RGB milestone.
