"""Stage 3 — bank_synth sub-agent.

Produces an LLM-generated pool (``param_bank``) for engine parameters
whose complex item_schema / domain coherence make mechanical sampling
impractical. Python Stage 4 then draws from this bank when populating
``array[object]`` / ``object`` params.

Scope of the bank per engine
----------------------------
* pulse        → ``conditions``, ``timed_actions``
* virtualhome  → ``script``
* neuromotion  → ``poses`` and ``durations`` (must be co-generated)
* mgipsim      → multi-day meal / insulin schedule arrays (if any)
* wimusim      → ``custom_B_overrides`` / ``_P_`` / ``_H_`` / ``_D_``
                 (only if the user/config requests custom hardware/body overrides)

The agent reads ``read_memory`` for realism constraints but never
``append_memory`` — primer is the only writer.
"""

from __future__ import annotations

from pathlib import Path

from agents.post_processor.agent.tools.registry import ToolRegistry

from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.base import CommitTool, SubAgentBase
from agents.simulator.tools.engine_tools import format_engine_schema
from agents.simulator.tools.memory_tools import ReadMemoryTool


# engine_name → list of (param_name, human_description) that need bank entries.
BANK_TARGETS: dict[str, list[tuple[str, str]]] = {
    "pulse": [
        (
            "conditions",
            "Pre-existing medical conditions. Each bank entry MUST be a "
            "SINGLE condition dict (NOT a list of dicts — the sampler will "
            "later assemble multiple picked entries into a per-candidate "
            "conditions array). Shape: "
            "{type: str, severity: float in [0,1], comment?: str}. Example "
            "of ONE pool entry: {\"type\": \"COPD\", \"severity\": 0.5}. The "
            "``type`` field MUST use the EXACT short token from the engine "
            "schema's options list ('COPD', NOT "
            "'ChronicObstructivePulmonaryDisease'; 'Pneumonia', NOT "
            "'BacterialPneumonia'). Allowed types: ChronicAnemia, COPD, "
            "ChronicPericardialEffusion, ChronicRenalStenosis, "
            "ChronicVentricularSystolicDysfunction, Dehydration, "
            "ImpairedAlveolarExchange, Pneumonia, PulmonaryFibrosis, "
            "PulmonaryShunt, Sepsis.",
        ),
        (
            "timed_actions",
            "Dynamic interventions during simulation. Each bank entry MUST "
            "be a SINGLE action dict (NOT a list — sampler assembles). "
            "Shape: {time_s: float, type: str, ...per-type fields}. The "
            "``type`` field MUST be one of the engine schema's short tokens "
            "(Hemorrhage, Arrhythmia, Exercise, AirwayObstruction, "
            "Bronchoconstriction, TensionPneumothorax, AcuteStress, "
            "SubstanceBolus, SubstanceInfusion, SubstanceCompoundInfusion, "
            "AsthmaAttack, BrainInjury, NeedleDecompression, Intubation, "
            "PericardialEffusion, ChestCompression). time_s values must "
            "fit within the scenario's duration_s bucket (see other bank "
            "entries) — events past the end are invalid.",
        ),
    ],
    "virtualhome": [
        (
            "script",
            "Household activity as a list of action lines. EACH LINE MUST "
            "START WITH A LITERAL SQUARE-BRACKETED VERB token, e.g. "
            "'[WALK] fridge (1)' or '[OPEN] fridge (1)'. A bare 'WALK fridge "
            "(1)' (no brackets) is INVALID and will be rejected. Must follow "
            "the WALK-then-ACT pattern: always [WALK] to a target object "
            "before any [OPEN]/[GRAB]/[SWITCHON] on it. See engine schema.",
        ),
    ],
    "neuromotion": [
        (
            "poses_and_durations",
            "Co-generated movement trajectory. For each entry, produce a "
            "pair {poses: [str,...], durations: [float,...]} where "
            "len(durations) == len(poses) - 1 and each pose uses atoms "
            "open/default/grasp/flex/ext/rdev/udev, combinable with '+'. "
            "Start and end with 'default'.",
        ),
        (
            "conduction_velocity",
            "Muscle fiber conduction velocity distribution as a 2-element "
            "list [mean, std] in m/s. Each bank entry is ONE such pair "
            "(e.g. [3.8, 0.3]); the sampler picks one entry per candidate. "
            "HARD CONSTRAINT: BioMime's training set covered cv mean in "
            "[3.0, 4.5] m/s with small std — straying outside is "
            "extrapolation and produces unrealistic MUAPs. Keep mean in "
            "[3.2, 4.4] and std in [0.2, 0.5]. Bias the pool to span fiber-"
            "type composition: ~5 entries 'slow / Type-I dominant / "
            "endurance' (mean 3.2-3.6, std 0.20-0.30); ~5 entries 'mixed "
            "average adult' (mean 3.7-4.0, std 0.25-0.35); ~5 entries "
            "'fast / Type-II dominant / sprinter' (mean 4.1-4.4, std "
            "0.30-0.40). For 'fatigued' or 'elderly' scenarios bias toward "
            "the slow end; for 'trained athletes' or 'high-force grip' "
            "bias toward the fast end.",
        ),
    ],
    "mgipsim": [
        (
            "patient_names",
            "Preset-patient entries for the preset_patient_path. Each bank "
            "entry is a list with EXACTLY ONE string of the form "
            "'Patient_N.json' where N is an integer in [1, 20] (e.g. "
            "['Patient_3.json'], ['Patient_12.json']). These files only "
            "exist for model_name='T1DM.ExtHovorka'. When the sampler picks "
            "one of these entries, demographic_override fields are auto-"
            "nullified by conflicts_with — so DO NOT include any other "
            "fields in the entry. Aim for variety across the 20 file IDs.",
        ),
        (
            "days",
            "Simulation duration in days. Each bank entry is a single integer "
            "matching the user's scenario scope. Examples: 'one typical day' → "
            "use 1-2 mostly; 'a week of monitoring' → 5-7. Pool of integers in [1, 15]. Bias toward the user's "
            "stated timeframe.",
        ),
        # ── Model / controller (sampler picks each key independently, so we
        # bias the per-key distribution to minimize invalid (model, controller)
        # pairs. Critic catches the residual mismatches at finalize.) ──
        (
            "model_name",
            "T1DM model. Each bank entry is one of the EXACT strings "
            "'T1DM.ExtHovorka' or 'T1DM.IVP'. Bias HEAVILY toward "
            "'T1DM.ExtHovorka' (~13/15 entries) — it is the default, "
            "supports all 4 controllers, and is the only model with preset "
            "Patient_*.json files. Use 'T1DM.IVP' (~2/15) ONLY if the user "
            "query mentions IV glucose tolerance tests or short parametric "
            "simulations. CRITICAL coupling: T1DM.IVP supports only the "
            "OpenLoop and SAPT controllers (HCL0/StochasticOpenLoop fail).",
        ),
        (
            "controller_name",
            "Insulin delivery controller. Each bank entry is one of "
            "'OpenLoop', 'SAPT', 'HCL0', 'StochasticOpenLoop'. Suggested "
            "pool distribution: ~7/15 'OpenLoop' (universal-safe MDI), "
            "~3/15 'SAPT' (sensor-augmented, both models), ~3/15 'HCL0' "
            "(hybrid closed-loop, ExtHovorka only), ~2/15 "
            "'StochasticOpenLoop' (noisy adherence, ExtHovorka only). "
            "Skew toward OpenLoop/SAPT to reduce risk of an "
            "(IVP × HCL0) sample-time mismatch.",
        ),
        # ── Adult anthropometrics (random-sampling path only) ──
        # Schema [30, 200] kg covers pediatric → extreme. Realistic adult range
        # below comes from the 20 ExtHovorka preset Patient_*.json files
        # (engine ground truth: 61.5–88.2 kg) plus standard clinical refs.
        (
            "body_weight",
            "Adult body weight in kg. Each bank entry is a single float. "
            "Schema allows [30, 200] but realistic adult T1D is [55, 110]; "
            "preset patients span [61.5, 88.2]. Suggested pool: ~5 lean "
            "[55, 70], ~6 typical [70, 85], ~4 overweight/obese [85, 110]. "
            "Used only when the candidate's patient_names is null.",
        ),
        # ── Insulin multipliers (extreme schema range — bank tightens it) ──
        (
            "bolus_multiplier",
            "Bolus dose multiplier. Single float. Schema [0, 5] but >1.5 "
            "causes severe hypoglycemia, <0.5 severe hyperglycemia. Pool: "
            "~12 in [0.7, 1.3] (realistic dosing), ~2 in [0.4, 0.7] "
            "(under-dosed), ~1 in [1.3, 1.7] (over-corrected). Use 0 only "
            "for explicit 'missed bolus' queries.",
        ),
        (
            "basal_multiplier",
            "Basal multiplier. Single float. Schema [0, 5] but >1.5 → severe "
            "hypoglycemia. Pool: ~12 in [0.8, 1.2] (normal), ~2 in [0.6, 0.8] "
            "(reduced for illness/exercise), ~1 in [1.2, 1.5] (stress, "
            "puberty). Use 0 only for documented pump-failure scenarios.",
        ),
        # ── Activity ──
        (
            "running_duration",
            "Running duration range as [min_min, max_min]. Short walk "
            "5-20 min; moderate 20-40 min; long 40-90 min. Query-sensitive.",
        ),
        (
            "cycling_duration",
            "Cycling duration range as [min_min, max_min]. If no cycling, "
            "use [0.0, 0.0].",
        ),
        (
            "cycling_power",
            "Cycling power as [min_W, max_W] — MUST be a 2-element array "
            "(schema default [0.0] is length-1 but the engine wants "
            "[min, max]). Schema [0, 500] per element. Realistic by effort: "
            "[50, 100] easy, [100, 200] moderate, [200, 300] vigorous, "
            "[300, 450] race. If cycling_duration is [0, 0], use [0, 0]. "
            "min ≤ max.",
        ),
    ],
    "wimusim": [],      # placeholder — custom_* overrides are opt-in
}


_SYSTEM_PROMPT = """\
You are the **bank_synth** sub-agent for a physiological / sensor simulation system.

Your job: produce a pool (``param_bank``) of realistic, concrete values for
this engine's COMPLEX parameters — the ones whose structure or domain
coherence makes mechanical random sampling impractical.

Workflow
--------
1. Treat the ENGINE SCHEMA block in the user prompt as authoritative.
   Study the item_schema / per_type_fields carefully — every value you
   emit must satisfy those constraints.
2. Call `read_memory` ONCE to see the domain knowledge collected by the
   primer (severity mappings, safe combinations, etc.).
3. Produce a pool of ``bank_pool_size`` entries per target parameter.
4. Call `commit_param_bank` with the pool.

Rules
-----
- Every entry must be directly consumable by the engine (valid types,
  per-type fields present, values inside their ranges).
- **Only use options / verbs / action types that the engine schema's
  ``options`` list or ``agent_hint`` explicitly names.** Do not invent
  new verbs, condition types, or action subtypes — if the engine lists
  `WALK / OPEN / GRAB / DRINK / …`, you may NOT emit `POUR`, even if it
  would be natural in everyday language. Treat the schema as authoritative.
- **Same rule applies to OBJECT / TARGET names (class_names, node names,
  identifiers).** When the engine schema's ``agent_hint`` enumerates the
  available objects in the scene (e.g. virtualhome's apartment objects:
  fridge, cabinet, kettle, …), that list is a CLOSED WHITELIST. Do NOT
  invent object names that "feel realistic" but are absent from the
  scene — e.g. for virtualhome you may NOT emit `[SIT] chair`,
  `[SLEEP] bed`, `[WALK] toilet`, `[EAT] food` or `[WALK] sofa` if the
  scene does not list them. If a natural-language activity ("sit and
  read", "go to bed") cannot be expressed with the listed objects, drop
  it or rephrase it using only listed objects (e.g. SLEEP without an
  object target, or use the listed `book` for a reading activity).
  After drafting each entry, scan it once and confirm every object
  token is in the schema's enumerated list — pruning at this stage is
  cheaper than a downstream filter rejection.
- Aim for diversity across entries (different condition types, different
  timed-action categories, different movement trajectories).
- Prefer realistic combinations over edge-case extremes. Stage 7 (critic
  + reviser) will fine-tune individual candidates after filtering — you
  are the SOURCE of the variety pool.
- If a target param has no sensible bank entries for this engine
  (e.g. mgipsim multi-day schedules when user asked for 1 day), return
  an empty array for that key.
- Finish by calling `commit_param_bank`. Without that call the pipeline
  stalls.
"""


_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "param_bank": {
            "type": "object",
            "description": (
                "Mapping from engine param name to a list of concrete "
                "candidate values. For array[object] params each entry is "
                "an object (dict). For script-style array[string] params "
                "each entry is a list of strings. For the neuromotion "
                "special key 'poses_and_durations' each entry is "
                "{poses: [...], durations: [...]}."
            ),
        },
        "notes": {
            "type": "string",
            "description": "Optional 1-2 sentence diagnostic about pool choices.",
        },
    },
    "required": ["param_bank"],
}


class BankSynthAgent(SubAgentBase):
    name = "bank_synth"

    def __init__(
        self,
        deps: AgentDeps,
        *,
        engine_name: str,
        user_query: str,
        bank_pool_size: int,
    ) -> None:
        super().__init__(deps)
        self._engine_name = engine_name
        self._user_query = user_query
        self._bank_pool_size = bank_pool_size

    @property
    def targets(self) -> list[tuple[str, str]]:
        return BANK_TARGETS.get(self._engine_name, [])

    # ── Prompts ────────────────────────────────────────────────────

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        target_lines: list[str] = []
        for name, desc in self.targets:
            target_lines.append(f"- **{name}** — {desc}")
        targets_block = "\n".join(target_lines) if target_lines else (
            "(no complex params for this engine — commit an empty param_bank)"
        )
        schema_block = format_engine_schema(self._engine_name)
        return (
            f"Engine: {self._engine_name}\n"
            f"User scenario query: {self._user_query!r}\n"
            f"Bank pool size per target: {self._bank_pool_size}\n\n"
            f"ENGINE SCHEMA (authoritative — every emitted value must satisfy these constraints):\n"
            f"{schema_block}\n\n"
            f"Target parameters for this engine:\n{targets_block}\n\n"
            f"Next: call `read_memory`, then `commit_param_bank`."
        )

    # ── Tools ──────────────────────────────────────────────────────

    def build_tools(self):
        workspace = Path(self._deps.workspace)
        registry = ToolRegistry()
        registry.register(ReadMemoryTool(workspace=workspace, engine_name=self._engine_name))

        commit = CommitTool(
            name="commit_param_bank",
            description=(
                "Terminal tool: submit the full param_bank. Once called, "
                "Stage 4 mechanical sampling uses these entries to populate "
                "complex array[object] / object parameters."
            ),
            schema=_COMMIT_SCHEMA,
        )
        registry.register(commit)
        return registry, commit
