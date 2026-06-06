"""Deterministic CGM post-processing pipeline for py-mgipsim output.

py-mgipsim emits a clean, noise-free ``blood_glucose`` trace (mg/dL) on a
5-minute grid (288 samples/day) plus internal ``state_*`` channels (left
untouched). Real CGM data never looks like that — it carries sensor
transduction effects and slower physiological structure the ODE model does
not produce. This pipeline applies, in a fixed and reproducible order, the
CGM-applicable methods from the LLM post-processor:

Ordered to follow the physical acquisition chain (true glucose → what the
sensor reports):

  A. Glucose physiology missing from the deterministic ODE solution
     1. add_baseline_drift   — slow OU baseline wander (DISABLED by default:
                               a single OU path shifts the trace level, not
                               just its shape)
     2. add_dawn_phenomenon  — pre-waking cortisol/GH glucose rise
     3. add_circadian        — smooth 24-h rhythm overlay

  B. Sensor transduction chain (interstitial sensor sees & reports glucose)
     4. sensor_lag           — interstitial-vs-plasma diffusion delay (tau=3.78 min)
     5. calibration_drift_cgm— Libre-H gain/offset bias
     6. ar_cgm               — Vettoretti AR(2) sensor noise
     7. quantization         — ADC display step (1 mg/dL)

Steps that overlap a more CGM-specific method are included in the catalog
but **disabled by default** (gaussian, sensitivity_drift, gain_offset,
adjust_response_time); flip ``enabled=True`` to use them, e.g. enable
``sensitivity_drift`` for multi-day traces where lifetime gain decay matters.

Determinism: every stochastic step (baseline drift, dawn, calibration draw,
AR(2) noise) draws a seed derived from ``(master_seed, step, channel)``.
``add_dawn_phenomenon`` uses ``prevalence_per_day=1.0`` so the rise is always
present rather than a per-day coin flip.
"""

from __future__ import annotations

from agents.post_processor.fixed_pipeline.core.base import FixedPipeline, Step


class MgipsimCGMPipeline(FixedPipeline):
    engine = "mgipsim"
    description = "Deterministic CGM realism pipeline for py-mgipsim blood_glucose traces."
    target_signal_types = ("cgm",)

    def build_steps(self) -> list[Step]:
        return [
            # ── A. physiology not produced by the deterministic ODE solve ──
            # add_baseline_drift is intentionally DISABLED by default: a single
            # OU realization shifts the trace level (~10 mg/dL), not just its
            # shape. Kept in the catalog so it can be re-enabled if desired.
            Step(
                name="add_baseline_drift",
                signal_type="cgm",
                params={"amplitude_mgdl": 15.0, "time_scale_hours": 3.0, "floor_mgdl": 35.0},
                stochastic=True,
                enabled=False,
                label="baseline_drift (OU wander)",
            ),
            Step(
                name="add_dawn_phenomenon",
                signal_type="cgm",
                params={
                    "magnitude_range_mgdl": [20.0, 50.0],
                    "start_hour": 3.0, "peak_hour": 7.0, "end_hour": 9.0,
                    # Always fire so the fixed recipe is deterministic in intent.
                    "prevalence_per_day": 1.0,
                },
                stochastic=True,
                label="dawn_phenomenon",
            ),
            Step(
                name="add_circadian",
                signal_type="cgm",
                # ~10 mg/dL smooth diurnal swing (the tool's 0.35 default is
                # for temperature in degC and is negligible on glucose).
                params={"amplitude": 10.0, "acrophase_hour": 18.0},
                stochastic=False,  # cosinor is deterministic
                label="circadian (cosinor)",
            ),
            # ── B. sensor transduction chain ──────────────────────────────
            Step(
                name="sensor_lag",
                signal_type="cgm",
                params={"tau_min": 3.78},
                stochastic=False,  # first-order filter, deterministic
                label="sensor_lag (interstitial delay)",
            ),
            Step(
                name="calibration_drift_cgm",
                signal_type="cgm",
                params={},  # a0/b0 sampled from Libre-H priors with the seeded RNG
                stochastic=True,
                label="calibration_drift (Libre-H gain/offset)",
            ),
            Step(
                name="ar_cgm",
                signal_type="cgm",
                params={},  # Vettoretti medians; pass snr_db to rescale
                stochastic=True,
                label="ar_cgm (Vettoretti AR(2) noise)",
            ),
            Step(
                name="quantization",
                signal_type="cgm",
                params={"step": 1.0},  # 1 mg/dL display resolution
                stochastic=False,  # rounding is deterministic
                label="quantization (1 mg/dL ADC)",
            ),
            # ── Available but off by default (overlap more specific steps) ──
            Step(
                name="gaussian", signal_type="cgm", enabled=False,
                params={"snr_db": 30.0}, label="gaussian (redundant with ar_cgm)",
            ),
            Step(
                name="sensitivity_drift", signal_type="cgm", enabled=False,
                stochastic=False, params={"initial_gain": 1.0, "final_gain": 0.95},
                label="sensitivity_drift (enable for multi-day)",
            ),
            Step(
                name="gain_offset", signal_type="cgm", enabled=False,
                stochastic=False, params={"gain": 1.0, "offset": 0.0},
                label="gain_offset (generic affine)",
            ),
            Step(
                name="adjust_response_time", signal_type="cgm", enabled=False,
                stochastic=False, params={"tau_seconds": 60.0},
                label="adjust_response_time (generic low-pass)",
            ),
        ]
