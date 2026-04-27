# EMG / neuromotion Narrative Reference

Reference data for describing forearm EMG scenarios. Cite only what matches
the parameter set.

## Forearm Muscles (NeuroMotion)
| Abbreviation | Primary Action                                    |
|--------------|---------------------------------------------------|
| ECRB         | Wrist extension, radial deviation                 |
| ECRL         | Wrist extension, radial deviation                 |
| PL           | Wrist flexion (weak), palmar tensioning           |
| FCU          | Wrist flexion, ulnar deviation                    |
| FCU_u / FCU_h| Ulnar / humeral heads of FCU (MN-pool sub-compartments) |
| ECU          | Wrist extension, ulnar deviation                  |
| FDSI         | Index finger flexion                              |

## Muscle Selection by Task
- Power grip: FCU, FDSI, ECRB (wrist stabilization).
- Precision pinch: FDSI, EDCI.
- Wrist flexion: FCU, PL; extension: ECRB, ECRL, ECU.
- Typing / light repetitive: EDCI, FDSI.

## Pose Atoms
`default, open, grasp, flex, ext, rdev, udev`. Combine with `+`
(e.g. `default+flex`, `grasp+udev`). Start and end sequences with `default`.

## Excitation Profile (% MVC)
- Ramp: `[0.0, 0.5, 0.0]` — gradual up-then-down.
- Sustained: `[0.3, 0.3, 0.3]` — constant force.
- Ballistic: `[0.0, 0.8, 0.0]` with short duration.
- Fatiguing: `[0.0, 0.6, 0.3]` — decreasing peak.
- Light task ~5–15% MVC; moderate 20–40%; heavy 50–80%; maximum 90–100%.

## sEMG Amplitude Norms (RMS, μV)
- Rest 1–5; light (10% MVC) 20–50; moderate (30%) 50–200;
  strong (60%) 200–500; maximum 500–5000 (muscle-dependent).

## Sampling
- Standard HD-sEMG: 2048 Hz (default).
- Minimum for decomposition: 1024 Hz.
- High-resolution: 4096 Hz.

## Duration Norms
- Single contraction: 1–5 s.
- Repeated: 2–10 reps, 1–3 s each with 1–3 s rest.
- Fatiguing protocol: 30–120 s sustained.
- Full session: up to 300 s.
