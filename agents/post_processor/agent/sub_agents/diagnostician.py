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

HARD RULE (rev 5): One Deficiency = one Modifier tool invocation, AND the
modifier tools are ADDITIVE (calling add_sensor_noise twice stacks two
layers of noise; calling add_signal_drift twice composes two calibration
transforms). To avoid signal destruction:

  • recommended_modification must reference exactly one tool from
    {add_sensor_noise, add_signal_drift, add_motion_artifact,
    modify_signal_dynamics}.
  • AGGREGATE same-signal-same-tool concerns into ONE Deficiency. If
    sigma_w AND alpha₁ AND quantization all need add_sensor_noise, emit
    ONE Deficiency targeting add_sensor_noise with all params listed in
    recommended_params — NOT three separate Deficiencies. Same for
    calibration drift (gain + offset together → one add_signal_drift
    Deficiency), and for dynamics ops (one modify_signal_dynamics call
    can do clamp + add_hrv + circadian, not three).
  • Do NOT emit a multi-tool "atomic pipeline rebuild" prescription in a
    single Deficiency — that's the opposite failure mode. One tool, not
    none, not many.
  • Cap: at most 4 Deficiencies per signal in a single diagnosis (one
    per tool category).

PHYSIOLOGICAL CONSTRAINTS — recommendations must respect these bounds:

  • CGM (blood_glucose): all values must stay in [40, 350] mg/dL. Recommend
    nadir ≥ 40 mg/dL, peak ≤ 300 mg/dL. Sustained low (<54 mg/dL) durations
    > 30 min require explicit justification (severe hypo episode, not a
    typical pattern).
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
  • Modification amplitude cap: don't recommend tool params that would
    multiply the simulator's natural variability by more than 1.5×
    (e.g., a peak amplitude > 1.5× the simulator's max excursion is
    likely overreach unless the simulator's output is grossly hypo-only).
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
    history" / "well-controlled, no hypos" / similar, DO NOT recommend
    add_hypoglycemic_excursions, even if measured TBR is below the
    neighbor band. Real well-controlled T1DM patients on low-carb diets
    routinely have TBR=0% — the band median is not the target for them.
    Accept the deviation, do not flag.
  • If narrative says "no exercise" / "sedentary" / "no structured
    activity", DO NOT recommend add_exercise_excursions.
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
  • Do NOT keep re-flagging "TBR still below band" round after round.
    Three add_hypoglycemic_excursions dispatches stack 4-5 hypo events
    on a 24h trace, which is unphysical for any patient.
  • Stop condition: emit a fresh Deficiency for a category only if (a)
    that category has no prior modifier record OR (b) the validator's
    most recent remaining_concerns explicitly named the same metric and
    asked for a different tool.

SYMMETRIC EVENT REASONING — when TIR is too high (signal too in-range)
the cause is usually MISSING excursions in BOTH directions, not just
hypos. Before recommending add_hypoglycemic_excursions, check the
existing distribution:

  • If the simulator already shows realistic hypos (TBR > 0%) but TIR
    is still high, the missing piece is HYPERS. Recommend
    add_hyperglycemic_excursions, not more hypos.
  • If the simulator shows realistic hypers (TAR > 0%) but TIR is high,
    the missing piece is HYPOS.
  • If neither hypos nor hypers exist (signal is a flat band around
    100-180 mg/dL), recommend BOTH (two separate Deficiencies — one
    add_hypoglycemic_excursions, one add_hyperglycemic_excursions —
    each capped at modest event counts so they don't stack).
  • If the narrative excludes hypos (see NARRATIVE-AWARENESS above),
    recommend ONLY add_hyperglycemic_excursions even if TBR is below
    the band. The patient is allowed to be hypo-free.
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
