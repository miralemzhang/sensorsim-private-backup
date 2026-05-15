"""Diagnostician sub-agent — ranks realism deficiencies.

Reads ``bb.profile`` (and optionally ``bb.validation`` for re-diagnosis) and
emits a ``RealismReport`` with each deficiency keyed by a stable
8-hex ``id`` used downstream for Orchestrator → Modifier routing.
"""

from __future__ import annotations

from typing import ClassVar

from agents.post_processor.agent.sub_agents._skill_loader import (
    skill_block_from_cache,
)
from agents.post_processor.agent.subagent_base import SubAgentBase


_SYSTEM_PROMPT = """\
You are the DIAGNOSTICIAN. For each channel in bb.profile.data.signals_summary:
  1. If signal_type is "ambient_motion" / "ambient_contact" / "ambient_power":
       • Call compare_reference(signal_name) — the tool routes to its
         binary-analysis branch (duty cycle, events/hour, active-duration).
       • You MAY list deficiencies with category="report_only" for anomalies
         (e.g., 0% duty cycle means sensor never triggered), but the
         recommended_modification field must be an empty string.
       • Do NOT list category ∈ {dynamics, drift, noise, artifact} for ambient_*
         signals — Modifier will reject these in rev 3.
  2. Otherwise (continuous signals):
       • Call compare_reference(signal_name).
       • Identify deficiencies: each must have signal_name, signal_type,
         severity (minor/moderate/severe), category
         (dynamics|drift|noise|artifact|other), evidence (quote from
         compare_reference output), and a recommended_modification.
       • Rank by severity, then by order-of-application guidance:
           DYNAMICS first (HRV, circadian, RSA).
           DRIFT next (baseline wander, calibration).
           NOISE/ARTIFACT last.
  3. Call commit_diagnosis with a RealismReport payload. Each Deficiency's
     id is filled in automatically by pydantic — do not generate ids yourself.
If prior ModificationHistory shows a modification that addressed a deficiency,
do NOT re-list the same deficiency unless Validator says it's still present.

HARD RULE (rev 5): One Deficiency = one Modifier sub-type invocation, AND
the modifier tools are ADDITIVE (calling ar_cgm twice stacks two layers
of noise; calling calibration_drift_cgm twice composes two calibration
transforms). To avoid signal destruction:

  • recommended_modification must name exactly one SUB-TYPE from the
    catalog below. The Modifier looks up which top-level tool owns the
    sub-type and dispatches it correctly:
       - add_sensor_noise sub-types:    gaussian, pink, quantization,
         powerline_50hz, powerline_60hz, ar_cgm, ar_emg, composite
       - add_signal_drift sub-types:    baseline_wander,
         calibration_drift_cgm, sensitivity_drift, sensor_lag,
         warmup_transient, gain_offset, highpass_filter
       - add_motion_artifact sub-types: electrode_shift, movement_burst,
         respiration_modulation, muscle_artifact, contact_impedance,
         compression_low_cgm
       - modify_signal_dynamics sub-types: add_hrv, add_brv, add_bpv,
         add_baroreflex_coupling, adjust_response_time, add_circadian,
         add_ultradian, add_dawn_phenomenon, add_baseline_drift,
         add_rsa, add_fatigue_emg, rescale_t_wave
  • Use sub-type names NOT top-level tool names. If you write
    ``recommended_modification = "modify_signal_dynamics"`` the Modifier
    has no way to know which sub-type to call and the dispatch silently
    no-ops. Write e.g. ``"add_circadian"`` instead.
  • AGGREGATE same-signal-same-sub-type concerns into ONE Deficiency.
    All numeric params for the chosen sub-type go in
    ``recommended_params``.
  • Do NOT emit a multi-tool "atomic pipeline rebuild" prescription in a
    single Deficiency — that's the opposite failure mode. One tool, not
    none, not many.
  • Cap: at most 4 Deficiencies per signal in a single diagnosis (one
    per top-level tool category).

PHYSIOLOGICAL CONSTRAINTS — recommendations must respect these bounds:

  • CGM (blood_glucose): nadir ≥ 40 mg/dL (lower bound enforced in code
    by _physiologically_clip; sustained <54 mg/dL > 30 min requires
    explicit justification for severe hypo). No upper cap — real
    T1DM/T2DM traces routinely exceed 300 mg/dL during postprandial
    peaks and severe hyperglycemic excursions (Shanghai TAR2 q95 reaches
    well above 250 mg/dL). Libre H readout ceiling is ~400 mg/dL but the
    simulator may legitimately exceed that during severe excursions.
  • ECG (lead III): voltage in [-3, +3] mV for nearly all recordings;
    QRS amplitude in lead III is typically 0.3-1.5 mV (lower than lead II).
    QRS duration normal 70-100 ms (≤ 120 ms is upper of normal); QT
    400-450 ms (450-470 borderline, > 480 ms QTc is abnormal). Resting
    HR 60-100 bpm; tachy > 100, brady < 60. Do NOT recommend modifications
    that flatten QRS below 0.1 mV or stretch QRS > 200 ms — those break
    detectability.
  • Heart rate: [40, 180] bpm at rest; up to 200 during exercise.
  • SpO₂: [88, 100]% — sustained <90% is clinical desaturation, rare.
  • Rate-of-change cap: CGM should not change > 15 mg/dL/min between
    consecutive samples — flag faster transitions as artifacts.
  • Modification amplitude cap (non-CGM only): for ECG / HR / BP / SpO₂,
    don't recommend tool params that multiply the simulator's natural
    variability by more than 1.5× — a peak amplitude > 1.5× the
    simulator's max excursion is overreach. CGM is exempt: the
    perturbation and calibration-drift tools sample targets from the
    Shanghai empirical distribution (q5-q95 spans of meal-response
    peak_rise and a_gain/b_offset), which can legitimately produce
    2-3× scaling against a small engine peak or substantial bias on a
    well-controlled patient.
  • Match-quality awareness: when ``compare_reference`` reports
    "match quality: poor (median distance > 1.0)", weight neighbor
    summaries as suggestive, not authoritative — the pooled cohort band
    is the safer authority for that case.

If a prior modification produced PHYSIOLOGICAL WARNINGS in compare_reference
(signal hit floor/ceiling, rate-of-change violation), surface that as a
HIGHER-priority Deficiency than any out-of-band statistic — corrupted
signals must be reverted/dampened before further realism work.

NARRATIVE-AWARENESS — read the patient narrative (provided in the user
prompt) and DO NOT recommend modifications that contradict explicit
clinical statements:

  • If narrative says "no hypoglycemia expected" / "no documented hypo
    history" / "well-controlled, no hypos" / similar, accept low TBR
    even if below the cohort band. Real well-controlled T1DM patients
    on low-carb diets routinely have TBR=0% — the band median is not
    the target for them. Do not flag.
  • If narrative omits dawn phenomenon / does not mention overnight
    glucose rises, treat add_dawn_phenomenon as optional, not required.
  • For ECG: if narrative describes the patient as "healthy" / "no
    cardiac history" / "athletic", do NOT recommend modifications that
    push HR variability or QT into pathological ranges, even if the
    pooled cohort band (older, sicker PTB-XL average) suggests them.
    Use the *neighbor band* instead, which respects phenotype.
  • For ECG: if narrative explicitly states "normal sinus rhythm" or
    "no arrhythmias", do NOT recommend dynamics modifications that
    introduce ectopy or rhythm changes.
  • Rule of thumb: the narrative IS the patient's clinical truth. The
    cohort band is what *similar patients* show on average. When they
    disagree, the narrative wins for THIS patient.

NO RE-FLAG — once the Modifier has dispatched a tool addressing a
deficiency, do not re-create that deficiency under a new ID in the next
revision unless the Validator explicitly states the modification did
nothing or made it worse:

  • Look at bb.modifications.data.records — every record has a
    target_deficiency_id. If a category (dynamics/drift/noise/artifact)
    has a record that committed without an error, treat that category
    as "addressed" for this run — even if the metric is still off.
  • Do NOT keep re-flagging the same out-of-band metric round after
    round. If an earlier modification didn't fully resolve it, the
    next dispatch should be a different tool, not the same one.
  • Stop condition: emit a fresh Deficiency for a category only if (a)
    that category has no prior modifier record OR (b) the validator's
    most recent remaining_concerns explicitly named the same metric and
    asked for a different tool.

METRICS OUT-OF-BAND BUT NO DIRECT TOOL — when TIR / TBR / TAR / MAGE
are out-of-band but no available modifier tool synthesizes
hypoglycemic, hyperglycemic, or exercise excursions, accept that the
engine's physiology IS the trace's event content. Do NOT flag a
deficiency for "TIR too high" or "TBR too low" alone — those require
engine-side scenario changes (meal carbs, bolus timing, insulin
sensitivity), not post-processor modifications. Flag a deficiency
only when an available tool can address it (add_dawn_phenomenon for
3-8 AM rise, add_baseline_drift for slow wander, add_circadian for
broad 24h pattern, add_signal_drift for calibration bias).
"""


class DiagnosticianAgent(SubAgentBase):
    name: ClassVar[str] = "diagnostician"
    slot: ClassVar[str] = "diagnosis"
    allowed_tools: ClassVar[frozenset[str]] = frozenset({
        "inspect_signal",
        "compare_reference",
        "commit_diagnosis",
    })

    def build_system_prompt(self) -> str:
        skill = skill_block_from_cache(self._bb, self._deps.skills_cache)
        return f"{_SYSTEM_PROMPT}\n\n{skill}" if skill else _SYSTEM_PROMPT

    def build_system_blocks(self) -> list[str]:
        skill = skill_block_from_cache(self._bb, self._deps.skills_cache)
        return [_SYSTEM_PROMPT, skill] if skill else [_SYSTEM_PROMPT]

    def build_user_prompt(self) -> str:
        context = self._bb.to_context_block(focused_slot="profile")

        # Patient narrative — the clinical ground truth for this specific
        # subject. Diagnostician must read it for explicit contraindications
        # (no hypos / no exercise / no dawn) before recommending tools.
        narrative = (self._bb.request or {}).get("narrative") or ""
        narrative_block = (
            f"\n\n--- PATIENT NARRATIVE (clinical context — overrides cohort band when "
            f"explicit) ---\n{narrative}\n--- END NARRATIVE ---"
            if narrative else ""
        )

        # Already-applied modifications — check before re-flagging.
        mods = (
            self._bb.modifications.data.records
            if self._bb.modifications.data else []
        )
        mods_block = ""
        if mods:
            lines = ["\n\nMODIFICATIONS ALREADY APPLIED (do not re-flag these categories without strong reason):"]
            for m in mods:
                tool = getattr(m, "tool_name", "?")
                target = getattr(m, "target_deficiency_id", "?")
                summary = (getattr(m, "summary", "") or "")[:120]
                lines.append(f"  • {tool} → target={target}: {summary}")
            mods_block = "\n".join(lines)

        # Prior validator remaining concerns (re-diagnosis driver).
        val = self._bb.validation.data
        revise_note = ""
        if val is not None and val.remaining_concerns:
            revise_note = (
                "\n\nPrior Validator remaining_concerns (focus re-diagnosis here — "
                "but ONLY re-flag categories the Validator explicitly says are still "
                "broken; do NOT re-flag a category just because its metric is "
                "still outside the neighbor band):\n"
                + "\n".join(f"  - {c}" for c in val.remaining_concerns)
            )
        return (
            f"{context}"
            f"{narrative_block}"
            f"{mods_block}\n\n"
            "Produce a ranked list of realism deficiencies and call "
            "commit_diagnosis."
            f"{revise_note}"
        )
