---
description: EMG narrative generation guidance — SENIAM guidelines, muscle selection, MVC norms, contraction types
nanobot:
  always: false
---

# EMG Narrative Generation Skill

## Available Muscles in NeuroMotion (Forearm)
| Muscle | Abbreviation | Primary Action |
|--------|-------------|----------------|
| Extensor Carpi Radialis Brevis | ECRB | Wrist extension, radial deviation |
| Extensor Carpi Radialis Longus | ECRL | Wrist extension, radial deviation |
| Palmaris Longus | PL | Wrist flexion (weak), palmar tensioning |
| Flexor Carpi Ulnaris | FCU | Wrist flexion, ulnar deviation |
| FCU ulnar head | FCU_u | Wrist flexion (ulnar component) |
| FCU humeral head | FCU_h | Wrist flexion (humeral component) |
| Extensor Carpi Ulnaris | ECU | Wrist extension, ulnar deviation |
| Extensor Digitorum Communis Index | EDCI | Index finger extension |
| Flexor Digitorum Superficialis Index | FDSI | Index finger flexion |

## Muscle Selection by Task
- Power grip: FCU, FDSI, ECRB (co-contraction for wrist stabilization)
- Precision pinch: FDSI, EDCI
- Wrist flexion: FCU, PL
- Wrist extension: ECRB, ECRL, ECU
- Typing/keyboard: EDCI, FDSI (low-force repetitive)
- Tool manipulation: FDSI (primary), FCU (stabilization)

## Available Poses (NeuroMotion)
- `default`: neutral hand position
- `open`: fingers extended and spread
- `grasp`: power grip / cylindrical grasp
- `flex`: wrist flexion
- `ext`: wrist extension
- `rdev`: radial deviation
- `udev`: ulnar deviation
- Compound poses: combine with `+` (e.g., `default+flex`, `grasp+udev`)

## Excitation Profile Guidelines
- Format: [start_fraction, peak_fraction, end_fraction] of MVC
- Ramp contraction: [0.0, 0.5, 0.0] — gradual increase then decrease
- Sustained contraction: [0.3, 0.3, 0.3] — constant force
- Ballistic contraction: [0.0, 0.8, 0.0] with short duration
- Fatiguing protocol: [0.0, 0.6, 0.3] — force decreases as fatigue sets in
- Typical MVC fractions:
  - Light task (typing): 5–15% MVC
  - Moderate task (tool use): 20–40% MVC
  - Heavy grip: 50–80% MVC
  - Maximum effort: 90–100% MVC

## sEMG Amplitude Norms
- Rest: 1–5 μV RMS
- Light contraction (10% MVC): 20–50 μV RMS
- Moderate contraction (30% MVC): 50–200 μV RMS
- Strong contraction (60% MVC): 200–500 μV RMS
- Maximum contraction: 500–5000 μV RMS (muscle-dependent)

## Duration Norms
- Single contraction: 1–5 s
- Repeated contractions: 2–10 repetitions, 1–3 s each with 1–3 s rest
- Fatiguing protocol: 30–120 s sustained
- Full session recording: up to 300 s

## Sampling Rate
- Standard HD-sEMG: 2048 Hz (default)
- Minimum for decomposition: 1024 Hz
- High-resolution: 4096 Hz
