# Review notes: milestone 3 — colour images from cubes

Branch `f/slider-workflow`. Code: `services/hsi/rgb.py` (new),
`services/hsi/viewer.py`, `shared/schemas/hsi.py` (`RgbSynthesisRequest`,
`RgbPresetInfo`), `routers/hsi.py` (`GET /hsi/rgb-presets`),
`frontend/src/components/RgbComposer.tsx`. User description (Russian):
[SCANNER_PIPELINE_RU.md](SCANNER_PIPELINE_RU.md) «Цветосинтез»; API:
[API.md](API.md) §6.

## Problems fixed

- The old "bands" mode stretched each channel by its own min/max. Colour
  depended on the brightest pixel (often a clipped one), and scans could not
  be compared with each other.
- The single-band view used min/max too, so one 65535 pixel turned a band
  almost black.
- There was no true-colour mode. The legacy "simplified" preview puts 500 /
  550 / 650 nm into R / G / B (red and blue swapped) under one global
  min/max.

## Decisions

- **"simplified" is unchanged.** `tests/test_hsi_color.py` pins it to the CSBS
  `hs` output, deliberately including the channel order. It stays as a
  labelled legacy option; the UI defaults to natural colour.
- **One pipeline for every new mode:** `rgb = spectrum @ weights` (bands × 3),
  then scale, then the sRGB transfer curve. Natural colour, wavelength
  composites and index picks differ only in `weights`.
- **Natural colour:** CIE 1931 2° CMFs from the Wyman–Sloan–Shirley
  multi-lobe Gaussian fit (JCGT 2013). This avoids shipping a table and
  `colour-science` (heavy processing packages are banned at runtime,
  `test_native_runtime_does_not_import_external_processing_packages`). The
  fit is within 0.012 of the CIE table at the tested points.
  - Band widths from `np.gradient(λ)`, so uneven grids integrate correctly.
  - Equal-energy illuminant, then per-channel scaling in linear sRGB so a
    perfect reflector maps to (1, 1, 1). This is von Kries in sRGB rather
    than Bradford in cone space: simpler, and for a white-referenced
    reflectance cube the white point is what matters.
- **Scale:**
  - Reflectance cubes (header `reflectance scale factor`) use a fixed scale:
    R = 1 is white.
  - Raw cubes use a per-channel 99.5th percentile, computed on every 4th
    line and sample. This is a white-patch balance: it also removes the
    halogen lamp's colour cast.
  - `brightness` multiplies the scaled values.
- **Memory:** the projection runs 64 lines at a time and reads only bands
  with non-zero weight (~35 MB of float32 workspace instead of 1.5 GB for
  the rig's 375 MB uint16 cube).
- **Presets live in the backend** (`PRESETS`) and the UI lists them, so a new
  preset is one entry. Each preset is tested to fit the rig's 400–1000 nm
  grid.

## Verification

- `tests/test_hsi_rgb.py` (13):
  - CMF fit against the CIE table.
  - White and 18 % grey (sRGB 118); uneven grid.
  - Red, green and blue light land in the right channel.
  - Window averaging, nearest-band fallback, out-of-range error.
  - Fixed reflectance scale (0.5 → 188, 0.25 → 137) and brightness.
  - Raw white patch removes a reddish lamp cast.
  - Chunked projection equals one matrix product.
  - Index mode and index checks.
  - Hot-pixel band view.
  - `info` reports the scale.
  - Preset list.
- The legacy tests in `tests/test_hsi_color.py` still pass.
- On the real reflectance cube `rigtest_scan_001_m2` (1461 × 1024 × 125):
  - Natural colour 0.8 s, wavelength presets 0.5–0.6 s.
  - White paper renders white.
  - The fruit's spectrum (R ≈ 0.16 at 550 nm, 0.20 at 600–640 nm, chlorophyll
    dip at 680 nm, 0.7–0.8 in NIR) renders olive-brown in natural colour and
    in 640/550/460, and red in the IR preset.
- Browser:
  - Presets switch and re-render.
  - Custom sliders appear for «Свои длины волн».
  - PNG download link works.
  - No console errors.

## Known

- Blue edge: the rig's reflectance at ≈400–430 nm is biased high under the
  halogen lamp (paper 1.12 at 420 nm), giving natural colour a slight purple
  tint. This is a data issue, not the colour code. Revisit after the lamp is
  replaced.
- `bands` mode output changed: per-channel min/max became the fixed or
  white-patch scale. The UI no longer offers index picks (wavelengths in nm
  replace them); the API mode remains.
