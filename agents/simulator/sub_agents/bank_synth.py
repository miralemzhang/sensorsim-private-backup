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
        (
            "duration_s",
            "Scenario duration in seconds, query-sensitive. Each entry is a "
            "single float. Short episode (arrhythmia, injection): 30-90. "
            "Resting scan: 60-180. Exercise test (e.g. 6MWT): 300-420. "
            "Bedside monitoring: 600-3600. Infer the bucket from the query; "
            "if the query states a specific window like '90 seconds' or "
            "'3 minutes', bias heavily toward that value (±20%).",
        ),
        (
            "age",
            "Patient age in years, query-sensitive. Each entry is a single "
            "float. Map natural-language cues: 'young adult' → 20-30, "
            "'middle-aged' → 40-55, 'elderly/senior' → 65-85, 'child' → 5-14. "
            "If the query gives a specific age ('65-year-old'), use values "
            "close to that (±3 years). Pulse's validated range is 18-65; "
            "prefer values inside this range unless the query demands otherwise.",
        ),
        (
            "sex",
            "Patient sex, query-sensitive. Each entry is a single string "
            "from {'Male', 'Female'}. If the query specifies 'male' / "
            "'female' / 'man' / 'woman', keep the entire pool consistent. "
            "Otherwise split roughly evenly.",
        ),
        (
            "sampling_rate_hz",
            "Output sampling rate in Hz. Each entry is a single float. Most "
            "vitals scenarios use 50 Hz (default). Use 250-500 Hz only when "
            "the query mentions detailed ECG morphology. Do NOT emit values "
            "below 50 — they are too sparse for vital-sign signals.",
        ),
    ],
    "virtualhome": [
        (
            "script",
            "Household activity as a list of '[VERB] <object> (1)' lines. "
            "Must follow the WALK-then-ACT pattern: always WALK to a target "
            "object before any OPEN/GRAB/SWITCHON on it. See engine schema.",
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
            "use 1-2 mostly; 'a week of monitoring' → 5-7; 'monthly CGM trend' "
            "→ 20-30. Pool of integers in [1, 365]. Bias toward the user's "
            "stated timeframe.",
        ),
        (
            "running_speed",
            "Running speed profile as [min_m_s, max_m_s]. Each entry is a "
            "2-float list. Walking 0.8-1.5 m/s; jogging 2-3.5 m/s; running "
            "3.5-6 m/s; sprint 6-8 m/s. For 'light exercise' / 'morning walk' "
            "use entries fully inside walking range (e.g. [0.9, 1.4]). For "
            "'no exercise' use [0.0, 0.0].",
        ),
        (
            "cycling_power",
            "Cycling power range as [min_W, max_W]. Each entry is a 2-float "
            "list. Recreational 50-150 W; trained 150-300 W. If the query has "
            "no cycling, use [0.0, 0.0]. For 'light exercise' with morning "
            "walk only (no cycling), use [0.0, 0.0].",
        ),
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
            "running_start_time",
            "Running start time range as [start_HHMM, end_HHMM] strings. "
            "Morning walk: ['06:00', '09:00']. Afternoon: ['14:00', '18:00'].",
        ),
        (
            "cycling_start_time",
            "Cycling start time range as [start_HHMM, end_HHMM] strings. "
            "Default evening ['16:00', '18:00']. Use ['00:00', '00:00'] if no "
            "cycling.",
        ),
        (
            "breakfast_carb_range",
            "Breakfast carbohydrate range as [min_g, max_g]. Each bank entry "
            "is a 2-float list. Light breakfast 30-50 g; standard 45-75 g; "
            "heavy 70-120 g. Entry example: [40.0, 60.0]. Stay within realistic "
            "ADA guidance (30-120 g).",
        ),
        (
            "lunch_carb_range",
            "Lunch carbohydrate range [min_g, max_g]. Light 40-60 g; "
            "standard 50-85 g; heavy 80-120 g. 2-float list per entry.",
        ),
        (
            "dinner_carb_range",
            "Dinner carbohydrate range [min_g, max_g]. Light 40-70 g; "
            "standard 60-100 g; heavy 90-140 g. 2-float list per entry.",
        ),
        (
            "breakfast_time_range",
            "Breakfast timing window as [start_min_from_midnight, end_min]. "
            "Typical 360-540 (06:00-09:00). Entry example: [420, 480] = "
            "07:00-08:00. 2-float list per entry.",
        ),
        (
            "lunch_time_range",
            "Lunch timing [start_min, end_min]. Typical 690-840 (11:30-14:00). "
            "Entry: 2-float list.",
        ),
        (
            "dinner_time_range",
            "Dinner timing [start_min, end_min]. Typical 1050-1200 (17:30-20:00). "
            "Entry: 2-float list.",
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
