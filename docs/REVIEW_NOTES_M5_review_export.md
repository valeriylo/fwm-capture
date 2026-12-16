# Review notes: milestone 5 — cube review and export

Branch `f/slider-workflow`. Backend and frontend. User description (Russian):
[SCANNER_PIPELINE_RU.md](SCANNER_PIPELINE_RU.md) «Просмотр и проверка куба»,
«Выгрузка»; API: [API.md](API.md) §6.

Code map:

| Area | Files |
|------|-------|
| Measurements on a cube (pure NumPy) | `services/hsi/quality.py`: `raw_clipping`, `line_runs`, `ptfe_profile`, `point_spectrum` |
| Build record | `services/hsi/service.py`: clipping in `build()` / `quicklook()`, `metadata["processing"]`, `HsiBuildService.latest_job_record` |
| Checks | `services/hsi/review.py`: `build_review` → six sections |
| Archive | `services/hsi/export.py`: `export_sources`, `export_plan`, `stream_zip` |
| API | `services/web_api/routers/hsi.py`: `GET /{id}/review`, `/{id}/spectrum`, `/{id}/export`, `/{id}/export.zip`; `routers/files.py`: `modified_at` |
| Schemas | `shared/schemas/hsi.py`: `RawClipping`, `ReviewSection`, `HsiReview`, `HsiSpectrum`, `ExportPart`, `ExportPlan` |
| Screens | `pages/ViewerPage.tsx` (rewritten), `pages/ExportPage.tsx` (new, `/viewer/export`), scan step 9 in `components/scan/ResultSteps.tsx` |
| Components | `components/review/` (`CubeImage`, `SpectraChart`, `ReviewSections`, `CubeReview`, `ExportPanel`); `RgbComposer` got an optional `renderImage` |
| Shell | `components/Layout.tsx`: the sidebar slot sits under whichever section is open (was `/scan` only); `/viewer` is full-bleed |

## Problems fixed

- Clipping disappeared from view once a cube was built: after dark
  subtraction and division by PTFE, a saturated pixel looks like an ordinary
  (too low) reflectance. Nothing recorded it.
- The viewer showed bands and colour only. There was no spectrum at a point,
  no way to see the PTFE rows used, and no record of which dark, which
  calibration, or how even the panel was.
- Downloads were per file (`.dat`, `.hdr`) from the viewer. The recording,
  dark and parameters needed to rebuild a cube had to be collected by hand
  from `data/`.
- `docs/API.md` described `GET /hsi/{id}/spectrum` and `POST /hsi/{id}/export`,
  which did not exist. Both sections are replaced by the real routes.

## Decisions

- **Clipping is measured on the raw frames, at build time**, right after
  `_load` and before the stray-light correction and dark subtraction. Rule
  as in the preview: a sample is clipped at ≥ ceil(0.99 × dtype max). It
  is counted over all recorded lines, not only the lines in motion, because
  the PTFE band can sit in the acceleration zone. Work is done in blocks of
  128 lines to keep memory flat. The result goes to `HsiInfo.raw_clipping`,
  `QuicklookInfo.raw_clipping` and the `.hdr` (`processing.raw_clipping`).
- **The `.hdr` now records how the cube was made** (`processing`: source,
  calibration profile, dark path/profile, PTFE runs and panel reflectance,
  stray-light floor, illumination fit, motion frames, clipping). The review
  reads this first. For cubes built before M5 it falls back to the newest
  completed job file in `data/jobs/` that wrote the same path
  (`latest_job_record`); what neither has is shown as «нет данных».
- **One section per pipeline stage, its check next to its facts.** Sections:
  cube (no state), scan, sensor (clipping), dark, white (PTFE), spectral.
  `state` is `ok | warn | bad | unknown`; `unknown` is "nothing to check
  with", never "fine". Each fact label appears once across all sections
  (a test enforces this). Thresholds are module constants at the top of
  `review.py`:
  - scan: speed CV > 0.15 → warn (same value as the orchestrator's
    `MAX_STEADY_VELOCITY_CV`, copied rather than imported to keep
    `services/hsi` free of acquisition imports); dropped frames, frame
    number gaps or the serious QC flags → bad.
  - sensor: clipped share ≤ 0.1 % → warn ("glints"), more → bad.
  - dark: exposure ±1 %, gain ±0.05 dB, binning and bit depth must match
    the scan's `capture_settings` (else bad); recorded > 12 h from the
    scan → warn. The time comes from the session dark's `created_at`,
    else the sidecar mtime.
  - white: panel reflectance across the slit, p5–p95 of the mean over
    450–950 nm, within ±3 % of the panel value → ok, ±6 % → warn, else bad.
- **PTFE evenness uses 450–950 nm.** Below ~450 nm the halogen lamp gives
  little light and the reflectance there is noisy (known issue, see
  «Что ещё не сделано»). The chart shades that range and leaves it out of
  the y-scale; values above the axis are drawn at the top and the hover
  readout gives them exactly.
- **Point spectra are a 3 × 3 mean** (`radius=1`), with the std returned
  too. Up to 6 points per cube, kept in session state (lost on reload).
  Colours avoid relying on red/green alone.
- **Export is one streamed ZIP.** Entries are `ZIP_STORED` (the data hardly
  compresses), ZIP64 is allowed, and data is written in 1 MiB chunks to a
  non-seekable sink, so memory does not grow with the archive. A cube in
  the non-native format is converted with `save_cube` into a temporary
  folder under the existing `data/exports/` (same disk as the data) and
  removed when the stream ends or the generator is closed after a cancelled
  download (`TemporaryDirectory(ignore_cleanup_errors=True)` for Windows
  file locks). Files in `data/` are never modified.
- **Mono16 recordings export the PNG frames folder, not the AVI**, because
  the build reads that folder (`prefer_frames_folder`). Sidecars
  `*_build_params.json` and `*_frame_times.json` go with it, so the cube
  can be rebuilt from the archive.
- **The archive's RGB is natural colour only.** Other presets are a
  viewing choice; the report has everything needed to recompute them.
- **Export is its own screen** (`/viewer/export?hsi=<id>`), as in the
  mockup: parts grouped as «Сырые данные» / «Результаты», cube format
  TIFF / ENVI / both, total size and one download button. The link is a
  plain `<a href download>`, so the browser handles the long download.

## Not changed on purpose

- `GET /files/download` stays for other screens; the viewer no longer links
  to single files.
- No comparison of two cubes side by side, no keyboard point picking, no
  live view during the scan: later milestones.
- Existing cubes are not rewritten to add `processing`; rebuilding adds it.

## Tests

`tests/test_hsi_review_export.py` (9 tests, synthetic frames with a glint
at line 60, sample 20):

- `raw_clipping` counts positions and the wavelength range;
- `line_runs` and `point_spectrum` (including out of bounds);
- `ptfe_profile` spread across and along;
- build and quicklook record clipping and `processing`;
- the review has one section per part and no repeated fact label;
- a dark with other settings is bad;
- an older cube (no `processing`) uses the job file and reports unknowns;
- the export stream: both formats, the TIFF equals the data, the temp dir
  is cleaned;
- the API through `TestClient`.

Full suite: 1425 passed, 1 skipped. `npx tsc -b`, `npm run lint`,
`npm run build` clean.

## Checked by hand (no hardware)

On the real cube `rigtest_scan_001` (1461 × 1024 × 125, reflectance, ENVI):

- Review in 0.14 s after a 0.06 s load. Scan ok (speed ±5.3 %), sensor
  unknown (built before M5), dark ok (same settings, 1 min before the
  scan), white ok (0.99–1.00 across the slit), spectral ok (403–996 nm).
- Rebuilt into a scratch folder: sensor ok, peak 58 800 of 65 535 (90 %),
  0 clipped samples.
- `/viewer`: two probe points, fruit (0.24 at 637 nm, red edge near 700 nm,
  ~0.8 in NIR) and paper (flat ~0.98). Chart stays in view while scrolling.
- `/viewer/export`: plan 573 MB with ENVI, 930 MB with both formats. The
  full archive (raw + dark + both cube formats + images + report) downloaded
  through the API: 979 MB in 3.2 s, `testzip` clean, 1516 entries.
- A converting download cut off after 1 s (`curl --limit-rate 20M
  --max-time 1`): the temporary `data/exports/export_*` folder existed during
  the download and was gone within 4 s.
- Scan step 9 shows the session cube with its sections and the two buttons.

## Questions for review

1. Thresholds: are ±3 % / ±6 % PTFE evenness, 0.1 % clipped share and 12 h
   dark age sensible for this rig?
2. Clipping uses the dtype maximum. That assumes Mono16 data is
   left-aligned (12-bit values shifted to the top). If a camera delivers
   right-aligned 12-bit in uint16, clipping at 4095 would never be found.
   Should the full scale come from `capture_settings.bit_depth` instead?
3. Clipping is counted over all recorded lines, including lines outside the
   motion range. Is that the right population, or should it match the lines
   used for the cube?
4. The AVI is not exported when a frames folder exists. Is anyone relying
   on the AVI as the raw record?
5. The archive contains only the natural-colour PNG. Should the preset the
   user last chose be added?
6. Probe points cannot be picked from the keyboard; the image is mouse-only.
   Acceptable for now?
7. Cleanup after a cancelled download relies on Starlette dropping the sync
   generator, which CPython then closes. That worked here (below); is an
   explicit close needed for other servers?
