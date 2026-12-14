# Dark-current profiles

The **Темновые токи** page collects reusable native dark-frame maps. Close the
lens, let the camera reach a stable operating temperature, enter exposure and
gain ranges, and review the collection plan before starting.

Saved profiles are always visible in a permanent left panel. Sampling settings
are in the center with the profile name and exposure/gain ranges directly below;
launch and progress remain on the right. The normal font and input sizes are
used. Long profile catalogs scroll within their panel.

New collections use **2048×1536**, with **60 FPS** (default) or **120 FPS**
selected beside the profile name. 40 FPS is not offered for new collections.
The choice persists across panel navigation and is sent to planning and acquisition;
the selected mode stays in the profile's compatibility key. Its FPS is a requested
ceiling: after setting each format, binning, ROI and exposure, the camera's current
FPS limits are read again and the supported rate is applied and verified. A limit
reported for the camera's previous configuration does not reject the whole plan.
Lower configured rates produce a warning; each entry saves `frame_rate` from camera
readback separately from the requested mode. This is a configured rate, not a
measurement of USB delivery cadence. Long exposure can further reduce delivery.
The sensor ROI/preparation disclosure is removed; new profiles cover the full
sensor (with the selected binning). A recovered acquisition keeps its original
immutable mode/ROI until it finishes; unsupported legacy modes are shown read-only
while running, and the next run defaults to 60 FPS/full frame. Supported 60/120 FPS
settings are recovered with the job and can be edited again after completion.
Individual configuration details remain under **Текущее измерение** during
acquisition. Progress, cancellation, errors and lens-cover confirmation stay
visible. Expanded details and narrow windows can require vertical scrolling.

Each configuration averages distinct fresh Mono8 or Mono16 frames after
discarding settling frames. The exposure grid is logarithmic and the gain grid
is linear. The default grid has 9 exposure points, 5 gain points, both signal
depths and 1×1 / 2×2 binning: 180 configurations, with 16 averaged frames per
configuration. Narrow the ranges or grid when fewer settings are needed.

The page shows configuration and frame counts, a conservative storage estimate,
and an initial time estimate. During collection, progress and remaining time
are updated from measured configuration durations. Hardware reconfiguration,
long exposures and disk writes affect the estimate. Cancellation waits for the
current camera/file operation to stop; an incomplete profile is not published.
The previous preview and camera settings are restored after collection.

Profiles are stored in `data/dark_current/` (under the desktop application's
user-data directory). Only averaged float32 maps and metadata are saved;
individual captured frames are not retained. Completed profiles can be renamed
or deleted without changing existing HSI cubes.

## Apply a profile

On **Сборка HSI**, select profile correction and choose a saved profile. The
builder reads the recording's actual exposure and gain from its metadata:

- At a measured configuration, it uses the corresponding native mean map.
- Between measured values, it interpolates neighboring maps in exposure and
  gain. This is an estimate within the measured range, not an extrapolation.
- Camera serial number, mode (including its requested FPS), native dimensions,
  signal depth, binning and sensor ROI must match. Different requested FPS or
  ROI configurations require a separately collected profile.
- Missing camera identity, unconfirmed exposure/gain, incompatible geometry,
  missing grid corners, damaged map files and values outside the measured range
  produce an explicit build error.

The dark mean uses the same orientation, spectral ROI, rotation and arbitrary
spectral sampling rows as the recording. Fractional map values are preserved
during interpolation; subtraction clips negative results and preserves the
cube's original integer signal depth. TIFF and ENVI output metadata record the
profile, selected measurements and interpolation weights.

Existing correction from a separate dark RAW/video recording remains available.
File correction and profile correction are mutually exclusive. Older recordings
without camera identity/readback metadata can still use the separate-file path.

## Limits

The collection covers the selected mode, sensor ROI, signal depths and binning
settings. It does not measure every possible camera setting or compensate for
temperature changes. Collect a new profile after substantial temperature or
hardware changes. Dense sampling improves coverage of nonlinear signal changes;
interpolation does not establish an independently measured correction value.

No new Python or frontend dependencies are needed. Acquisition uses the existing
Aravis / IC4 camera preview transport with JPEG encoding disabled for collection.
Camera configuration, recording and spectral calibration cannot run concurrently
with dark-current acquisition. Desktop shutdown cancels and joins acquisition
before releasing the camera.

## Preview in Capture

The Capture page has a “Темновой профиль” selector above Preview. “Не применять”
keeps the original display. A chosen compatible profile is subtracted in native
precision before JPEG conversion; negative display values are clipped to zero.
Preview pixels, ROI intensity statistics and quick-scan Exposure/Gain metering
use the corrected signal. Fractional native values are retained for min/max and
the 85% target; display labels use one decimal place and histogram bins use native
integer codes.
Native samples, calibration measurements and RAW files remain unchanged. The HSI
builder still applies its independently selected correction once.

Quick Scan receives the selected profile explicitly. Its search is restricted to
the matching geometry's measured Exposure/Gain ranges, intersected with camera
limits, the preferred gain range and the 500000 µs exposure ceiling. Each pass
looks up a fresh map from actual readback, with interpolation but no extrapolation.
Missing, corrupt or incompatible maps stop metering and restore camera settings;
a corrected scan never silently switches to raw metering. Reports record the
profile, interpolation provenance, corrected extrema and original clipping counts.

Detector saturation is checked independently on the original spectral ROI: any
sample at or above 99% of full scale (including MSB-aligned Mono16 plateaus)
prevents a safe recommendation, even if subtraction lowers the displayed value.
Preview also shows a warning in this case. Dark subtraction cannot recover a
clipped detector sample. With “Не применять”, metering uses the original signal.

Lookup uses actual Exposure/Gain readback and exact camera, requested mode/FPS,
bit depth, binning and sensor ROI. Interpolation is limited to the measured grid.
The map is cached until settings/profile/store revision changes. Missing or
incompatible profiles produce an explicit warning and raw Preview, not a silent
profile substitution or a stopped stream. Capture retains 40 FPS for existing
profiles; new dark-current collections offer only 60/120 FPS.
