# Ambient Sensor Realism Skill

> **Status (rev 3)**: read-only / pass-through in this revision. Modifier
> support is deferred to Future Work per the refactor plan §15.

## Scope

Binary ambient-sensor traces produced by the `virtualhome` engine:

| Prefix | SignalType       | Sensor type                                |
|--------|------------------|--------------------------------------------|
| `M_`   | `ambient_motion` | PIR motion sensor (per room).              |
| `D_`   | `ambient_contact`| Door/cupboard magnetic contact switch.     |
| `A_`   | `ambient_power`  | Appliance power/on-state.                  |

Signals are already resampled to a regular grid as `np.uint8` (0/1) — they
are **not** sparse events.

## Reference ranges

See `REFERENCE_RANGES_BINARY` in `agents/post_processor/agent/tools/signal_analysis.py`
(added in Phase 2).

- **PIR duty cycle** (`ambient_motion`): 2–15% for occupied home.
- **PIR events/hour**: 0–60.
- **PIR minimum active duration**: ≥2 s (cooldown default).
- **Contact events/hour**: 0–50 (door/cupboard daily use).
- **Contact mean active duration**: 2–600 s (door-open duration).
- **Appliance power duty cycle**: 0–100% (device-dependent).
- **Appliance mean on-duration**: 60–7200 s.

## Rev 3 policy — read-only pass-through

- `Diagnostician` MAY emit `Deficiency(category="report_only")` rows for
  obviously anomalous ambient channels (e.g. 0% duty cycle for a sensor
  that should have triggered, or events/hour an order of magnitude out of
  range).
- `Diagnostician` MUST NOT emit `dynamics` / `drift` / `noise` / `artifact`
  categories for ambient channels — `Modifier` would reject them at commit
  time (see `commit_modification` validator).
- `Validator` produces a pass-through GOOD verdict when no modifications
  were attempted (`build_user_prompt` branches on `mods == []`).

## Future work

Modifier-side support (planned):
- `add_pir_missed_detection` — drop a fraction of rising edges.
- `add_contact_debounce` — merge adjacent transitions within N samples.
- `add_appliance_state_mislabel` — flip isolated samples.
- `add_sensor_cooldown_jitter` — delay rising edges by a PIR-like refractory.

## Literature

- CASAS smart-home dataset (Cook, Schmitter-Edgecombe) for typical
  occupied-home activity rates.
- PIR sensor datasheets (cooldown timing).
