# IMU Realism Skill

> **Status (rev 3)**: thin stub. Expand during/after Phase 4 soak.

## Scope

Realism refinement for **body-worn IMU** signals produced by the `wimusim`
engine, following the RealDisp sensor layout. Channels use the
`{imu}_acc_{x|y|z}`, `{imu}_gyro_{x|y|z}`, `{imu}_acc_mag`, `{imu}_gyro_mag`
naming with `{imu}` ∈ {RUA, RLA, LUA, LLA, BACK, …}.

## Reference ranges

See `REFERENCE_RANGES["imu_accel"]` and `REFERENCE_RANGES["imu_gyro"]` in
`agents/post_processor/agent/tools/signal_analysis.py` (added in Phase 2).

- **Rest acceleration magnitude**: ~9.5–10.1 m/s² (≈ 1 g with wearable noise).
- **Activity acceleration magnitude**: 0–30 m/s² depending on activity.
- **Walking step frequency**: 1.4–2.4 Hz.
- **Running step frequency**: 2.5–3.5 Hz.
- **Rest angular rate**: ≤0.1 rad/s.
- **Activity angular rate**: 0–10 rad/s typical.

## Common deficiencies

- Unrealistically clean signals (no sensor noise, no bias drift).
- Gravity vector perfectly axis-aligned (missing mount-orientation jitter).
- Missing heel-strike / step transients in accelerometer magnitude.
- Gyro drift unaccounted for over long recordings.

## Modifier cues

- `add_sensor_noise` — MEMS IMU typical: white Gaussian ~0.01–0.05 m/s² for
  accel; bias stability ~0.005 rad/s for gyro.
- `add_signal_drift` — slow bias drift over minutes, especially for gyros.
- `add_motion_artifact` — attachment movement / clothing friction.
- `modify_signal_dynamics` — HRV-style variability rarely applies; step-rate
  jitter can.

## Literature

- RealDisp Activity Recognition dataset (Banos et al., 2012).
- HAR literature for typical magnitude ranges across activity classes.
