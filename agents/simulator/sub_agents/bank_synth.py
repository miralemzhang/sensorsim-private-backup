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

import os
from pathlib import Path

from agents.post_processor.agent.tools.registry import ToolRegistry

from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.base import CommitTool, SubAgentBase
from agents.simulator.sub_agents.critic import memory_system_block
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
            "'[Find] <fridge> (1)' or '[Open] <fridge> (1)'. A bare 'Find fridge "
            "(1)' (no brackets) is INVALID and will be rejected.\n\n"
            "REQUIRED PATTERN: Find-then-ACT. Before any manipulation verb "
            "([Grab], [Open], [Close], [SwitchOn], [SwitchOff], [PutIn], [PutBack], "
            "[Sit], [Drink], [Eat], [Read], [LookAt], [Touch]) on an object X, "
            "you MUST have a preceding [Find] <X> (id) on that same object id "
            "(no need to repeat the Find if X was just acted on). [Walk] to a "
            "room is OPTIONAL but should come before interacting with objects "
            "in that room.\n\n"
            "Example correct sequence:\n"
            "  [Walk] <KITCHEN> (1)\n"
            "  [Find] <fridge> (1)\n"
            "  [Open] <fridge> (1)\n"
            "  [Find] <milk> (1)\n"
            "  [Grab] <milk> (1)\n\n"
            "Skipping the [Find] prereq will cause engine.simulate() to fail at "
            "execution time and the candidate will be rejected. See engine schema "
            "for the full verb list and the apartment scene's allowed objects.",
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
            "OpenLoop and SAPT controllers (StochasticOpenLoop fails).",
        ),
        (
            "controller_name",
            "Insulin delivery controller. Each bank entry MUST be one of the "
            "schema's `controller_name` options EXACTLY as listed there (no "
            "other controller exists in this build). Suggested pool "
            "distribution: ~8/15 'OpenLoop' (universal-safe MDI), ~4/15 'SAPT' "
            "(sensor-augmented, both models), ~3/15 "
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
    "wimusim": [
        (
            "motion_activity_id",
            "REALDISP activity ID (1-33). **Most queries should leave this "
            "bank EMPTY** — the sampler's path-split already gives uniform "
            "coverage of all 33 activities, which is the desired default for "
            "diverse synthetic data. Only populate this bank when the user "
            "query EXPLICITLY narrows to a specific activity or small group: "
            "e.g. 'walking gait analysis' → [1, 1, 1, ...] (all 1=Walking) "
            "to override the path-split; 'lower-body exercises' → mix of "
            "[26, 27, 28, 29, 30] (knee/leg activities); 'arm motion' → mix "
            "of [19, 20, 21, 22, 23, 24, 25]. When in doubt, return an empty "
            "list. Activity ID map: 1=Walking, 2=Jogging, 3=Running, "
            "4=Jump Up, 5=Jump Front&Back, 6=Jump Sideways, 7=Jump Open/"
            "Closed, 8=Jump Rope, 9-10=Trunk Twist, 11-13=Waist Bends, "
            "14=Reach Heels, 15-16=Lateral Bend, 17=Forward Stretching, "
            "18=Twist Combined, 19-25=Arm exercises, 26-30=Leg/Knee "
            "exercises, 31=Rowing, 32=Elliptic Bike, 33=Cycling. Each bank "
            "entry is a BARE INTEGER (e.g. 1, not [1] or {'id': 1})."
        ),
        (
            "loose_strap",
            "RUA (right upper arm) velcro slip flag. Each bank entry is a "
            "bare boolean (true / false). Real-world deployments overwhelmingly "
            "use properly fitted straps, so the pool MUST be skewed: ~12/15 "
            "false (well-fitted, baseline) and ~3/15 true (loose strap, +3 cm "
            "and +45° on RUA). Do NOT split 50/50 — that would over-represent "
            "a degenerate placement case. If the user query explicitly asks "
            "for 'placement noise' or 'strap robustness', shift toward 6/15 "
            "true, 9/15 false. If the query says 'clean' or 'lab-grade', "
            "leave the bank empty so all candidates fall back to false."
        ),
        (
            "placement_perturbation_pair",
            "**Compound key — pipeline/sample.py post-processes each entry "
            "into separate `placement_perturbation_m` and "
            "`placement_perturbation_deg` candidate fields.** Each bank entry "
            "is a dict {m: float, deg: float} where m is in meters [0, 0.1] "
            "and deg is in degrees [0, 30]. The two values MUST be physically "
            "coupled — the same fitting event (snug/realistic/loose strap) "
            "causes both translational drift (m) and angular drift (deg), so "
            "their magnitudes must match by tier. NEVER emit pairs like "
            "{m: 0.0, deg: 25} or {m: 0.09, deg: 0} — those are non-physical. "
            "Suggested skewed pool of 15 entries (real-world distribution): "
            "  • 6 'ideal/lab' entries: {m: 0.0, deg: 0.0} (perfectly placed); "
            "  • 5 'realistic' entries: m in [0.005, 0.025], deg in [2, 8] "
            "(small drift, well-fitted); "
            "  • 3 'moderate' entries: m in [0.03, 0.05], deg in [10, 18] "
            "(noticeable misplacement); "
            "  • 1 'loose/extreme' entry: m in [0.06, 0.09], deg in [20, 28] "
            "(severe — used sparingly). "
            "If user query says 'clean / lab-grade / controlled', collapse "
            "the pool to mostly the 'ideal' tier. If query says 'placement "
            "robustness / cross-session / strap noise', shift mass to "
            "'realistic' + 'moderate' tiers. If query says nothing about "
            "placement, use the suggested skewed pool above."
        ),
        (
            "custom_B_overrides",
            "Manual non-uniform skeleton override. **Most queries should "
            "leave this bank EMPTY** — when empty, every candidate falls back "
            "to the `body_scale` (uniform isotropic) path which already covers "
            "child→tall adult via a single scalar. ONLY populate this bank "
            "when the user query EXPLICITLY invokes anthropometric diversity "
            "that uniform scaling cannot express, e.g. 'diverse body types', "
            "'children and tall adults in one cohort', 'long-limbed athletes "
            "vs petite frames', 'broad-shouldered', 'pediatric vs adult'. "
            "When you do populate it, every entry MUST be non-empty (an empty "
            "dict in the pool is wasted — empty pool == empty bank entry "
            "behavior). `body_scale` is mutually exclusive with this field "
            "via `conflicts_with` — when a candidate gets a non-empty "
            "override here, the sampler force-nullifies body_scale "
            "automatically (you do NOT need to set body_scale=null in the "
            "entry). "
            "ENTRY SHAPE: each bank entry is a dict mapping the EXACT "
            "'PARENT__CHILD' string keys (double underscore) to [x, y, z] "
            "meter arrays. The 17 valid keys with their B_DEFAULT [x,y,z] "
            "(unified 19-link skeleton — realdisp/realworld/mmfit all share it): "
            "  PELVIS__BELLY [0.0, 0.0, 0.34]; "
            "  BELLY__NECK [0.0, 0.0, 0.31]; "
            "  NECK__HEAD [0.0, 0.0, 0.25]; "
            "  BELLY__R_CLAVICLE [0.0, 0.0, 0.29]; "
            "  R_CLAVICLE__R_SHOULDER [0.20, -0.01, 0.0]; "
            "  R_SHOULDER__R_ELBOW [0.30, 0.0, 0.0]; "
            "  R_ELBOW__R_WRIST [0.25, 0.0, 0.0]; "
            "  BELLY__L_CLAVICLE [0.0, 0.0, 0.29]; "
            "  L_CLAVICLE__L_SHOULDER [-0.20, -0.01, 0.0]; "
            "  L_SHOULDER__L_ELBOW [-0.30, 0.0, 0.0]; "
            "  L_ELBOW__L_WRIST [-0.25, 0.0, 0.0]; "
            "  BASE__R_HIP [0.13, 0.0, 0.0]; "
            "  R_HIP__R_KNEE [0.0, 0.0, -0.44]; "
            "  R_KNEE__R_ANKLE [0.0, 0.0, -0.36]; "
            "  BASE__L_HIP [-0.13, 0.0, 0.0]; "
            "  L_HIP__L_KNEE [0.0, 0.0, -0.44]; "
            "  L_KNEE__L_ANKLE [0.0, 0.0, -0.36]. "
            "RANGE CONSTRAINT (HARD): each non-zero component must stay "
            "within [0.6x, 1.5x] of its default (matching body_scale's "
            "allowed [0.6, 1.5] range). Components that are zero in "
            "B_DEFAULT (most x/y axes for vertical-dominant segments) MUST "
            "remain exactly 0.0 — they encode anatomical orthogonality and "
            "perturbing them produces non-physiological skeletons. "
            "L/R SYMMETRY (HARD): for every right-side key in an entry there "
            "must be a matching left-side key with mirrored values: "
            "  BELLY__R_CLAVICLE ↔ BELLY__L_CLAVICLE (z equal); "
            "  R_CLAVICLE__R_SHOULDER ↔ L_CLAVICLE__L_SHOULDER (x flips sign, y/z equal); "
            "  R_SHOULDER__R_ELBOW ↔ L_SHOULDER__L_ELBOW (x flips sign); "
            "  R_ELBOW__R_WRIST ↔ L_ELBOW__L_WRIST (x flips sign); "
            "  BASE__R_HIP ↔ BASE__L_HIP (x flips sign); "
            "  R_HIP__R_KNEE ↔ L_HIP__L_KNEE (z equal — both legs same length); "
            "  R_KNEE__R_ANKLE ↔ L_KNEE__L_ANKLE (z equal). "
            "  Midline keys (PELVIS__BELLY, BELLY__NECK, NECK__HEAD) have no "
            "  mirror — they scale their z component alone. "
            "  An entry with only one side of a mirrored pair is INVALID and will be rejected. "
            "PHENOTYPE-CLUSTERED POOL (suggested 15 entries when bank fires): "
            "  • ~3 'child / petite' — every segment scaled 0.65-0.8x of default, "
            "    keeping zero components zero (e.g. R_SHOULDER__R_ELBOW = "
            "    [0.21, 0.0, 0.0], L_SHOULDER__L_ELBOW = [-0.21, 0.0, 0.0], "
            "    R_HIP__R_KNEE = [0.0, 0.0, -0.31], etc.); "
            "  • ~3 'tall slim' — limbs 1.25-1.4x, torso 1.15-1.25x, hip-width "
            "    near baseline (1.0-1.05x); "
            "  • ~3 'broad-shouldered athlete' — clavicle/shoulder x 1.20-1.35x, "
            "    limbs 1.05-1.15x, torso z 1.0-1.1x; "
            "  • ~3 'long-limbed' — arms (R_SHOULDER__R_ELBOW etc.) 1.30-1.45x "
            "    AND legs (R_HIP__R_KNEE) 1.25-1.40x, but torso/clavicle 1.0x; "
            "  • ~3 'stocky / short' — torso 0.9-1.0x, limbs 0.70-0.85x, "
            "    hip-width 1.05-1.15x. "
            "HARD NON-UNIFORM CONSTRAINT (≥60% of pool): an entry is "
            "considered 'uniform' when its three segment groups — "
            "UPPER-BODY (BELLY__*_CLAVICLE z, *_CLAVICLE__*_SHOULDER x, "
            "*_SHOULDER__*_ELBOW x, *_ELBOW__*_WRIST x), TRUNK (PELVIS__BELLY z, "
            "BELLY__NECK z), HIP-WIDTH (BASE__*_HIP x), and "
            "LOWER-BODY (*_HIP__*_KNEE z, *_KNEE__*_ANKLE z) — all use ratios within ±0.05 of "
            "each other vs B_DEFAULT (e.g. all three groups at 1.25× ±0.05 "
            "is uniform; arms 1.25× + legs 1.0× is non-uniform). At LEAST "
            "60% of the pool entries (≥9 of 15) MUST be non-uniform — i.e. "
            "at least one group's ratio differs from another group's ratio "
            "by ≥0.10. Uniform-scaled entries are wasteful here: they "
            "duplicate what `body_scale` alone already covers. The five "
            "phenotypes above already enforce this: 'broad-shouldered' "
            "diverges torso/shoulder from limbs; 'long-limbed' diverges "
            "limbs from torso; 'stocky' diverges torso from limbs. The "
            "'child' and 'tall slim' phenotypes are the uniform-leaning "
            "tier — keep them to ≤6 entries combined. "
            "HARD REJECTIONS: do NOT emit entries that (a) include only one "
            "side of a mirrored pair, (b) push any component outside [0.6x, "
            "1.5x] of its default, (c) make a zero-default component nonzero, "
            "(d) leave the entry empty {} (use empty pool instead), (e) make "
            "the pool more than 40% uniform (every group at the same ratio). "
            "QUERY ROUTING: 'standard adult / typical / lab-grade / single "
            "subject' → leave pool EMPTY. 'diverse cohort / different body "
            "types / inter-subject variability' → use the full 15-entry "
            "phenotype pool above. 'children only' / 'tall athletes only' → "
            "skew the pool to 12-15 entries from that single phenotype "
            "cluster (vary ±5% around the cluster centroid)."
        ),
    ],
}


# ---------------------------------------------------------------------------
# 22-link (SMPL-topology) custom_B_overrides schema — gated by PPDA_SKELETON=22lk.
#
# The default BANK_TARGETS above encodes the unified 19-link skeleton. When the
# 22-link pipeline (UniMTS_22lk / ppda.*_22lk) drives bank_synth, we swap ONLY
# the ``custom_B_overrides`` field hint to the 22-link 20-key schema (mirrors
# consts_22lk.B_DEFAULT; the zero-length BASE__SPINE1 is NOT overridable, and the
# two new foot bones are added). Nothing else in the sampling machinery is
# skeleton-specific — validate_params / adapter / samplers forward keys verbatim.
# 19-link runs (no env var) keep the original text untouched.
# ---------------------------------------------------------------------------
_CUSTOM_B_22LK = (
    "Manual non-uniform skeleton override. **Most queries should "
    "leave this bank EMPTY** — when empty, every candidate falls back "
    "to the `body_scale` (uniform isotropic) path which already covers "
    "child→tall adult via a single scalar. ONLY populate this bank "
    "when the user query EXPLICITLY invokes anthropometric diversity "
    "that uniform scaling cannot express, e.g. 'diverse body types', "
    "'children and tall adults in one cohort', 'long-limbed athletes "
    "vs petite frames', 'broad-shouldered', 'pediatric vs adult'. "
    "When you do populate it, every entry MUST be non-empty (an empty "
    "dict in the pool is wasted — empty pool == empty bank entry "
    "behavior). `body_scale` is mutually exclusive with this field "
    "via `conflicts_with` — when a candidate gets a non-empty "
    "override here, the sampler force-nullifies body_scale "
    "automatically (you do NOT need to set body_scale=null in the "
    "entry). "
    "ENTRY SHAPE: each bank entry is a dict mapping the EXACT "
    "'PARENT__CHILD' string keys (double underscore) to [x, y, z] "
    "meter arrays. The 20 valid keys with their B_DEFAULT [x,y,z] "
    "(unified 22-link SMPL-topology skeleton — realdisp/realworld/mmfit "
    "all share it; the zero-length BASE__SPINE1 is NOT overridable): "
    "  SPINE1__SPINE2 [0.0, 0.0, 0.17]; "
    "  SPINE2__SPINE3 [0.0, 0.0, 0.17]; "
    "  SPINE3__NECK [0.0, 0.0, 0.31]; "
    "  NECK__HEAD [0.0, 0.0, 0.25]; "
    "  SPINE3__R_COLLAR [0.0, 0.0, 0.29]; "
    "  R_COLLAR__R_SHOULDER [0.20, -0.01, 0.0]; "
    "  R_SHOULDER__R_ELBOW [0.30, 0.0, 0.0]; "
    "  R_ELBOW__R_WRIST [0.25, 0.0, 0.0]; "
    "  SPINE3__L_COLLAR [0.0, 0.0, 0.29]; "
    "  L_COLLAR__L_SHOULDER [-0.20, -0.01, 0.0]; "
    "  L_SHOULDER__L_ELBOW [-0.30, 0.0, 0.0]; "
    "  L_ELBOW__L_WRIST [-0.25, 0.0, 0.0]; "
    "  BASE__R_HIP [0.13, 0.0, 0.0]; "
    "  R_HIP__R_KNEE [0.0, 0.0, -0.44]; "
    "  R_KNEE__R_ANKLE [0.0, 0.0, -0.36]; "
    "  R_ANKLE__R_FOOT [0.0, 0.12, -0.04]; "
    "  BASE__L_HIP [-0.13, 0.0, 0.0]; "
    "  L_HIP__L_KNEE [0.0, 0.0, -0.44]; "
    "  L_KNEE__L_ANKLE [0.0, 0.0, -0.36]; "
    "  L_ANKLE__L_FOOT [0.0, 0.12, -0.04]. "
    "RANGE CONSTRAINT (HARD): each non-zero component must stay "
    "within [0.6x, 1.5x] of its default (matching body_scale's "
    "allowed [0.6, 1.5] range). Components that are zero in "
    "B_DEFAULT (most x/y axes for vertical-dominant segments) MUST "
    "remain exactly 0.0 — they encode anatomical orthogonality and "
    "perturbing them produces non-physiological skeletons. NOTE the "
    "two foot bones (R_ANKLE__R_FOOT, L_ANKLE__L_FOOT) have BOTH a "
    "non-zero y (0.12, forward) and z (-0.04, down) — scale each "
    "within [0.6x, 1.5x] and keep x at exactly 0.0. "
    "L/R SYMMETRY (HARD): for every right-side key in an entry there "
    "must be a matching left-side key with mirrored values: "
    "  SPINE3__R_COLLAR ↔ SPINE3__L_COLLAR (z equal); "
    "  R_COLLAR__R_SHOULDER ↔ L_COLLAR__L_SHOULDER (x flips sign, y/z equal); "
    "  R_SHOULDER__R_ELBOW ↔ L_SHOULDER__L_ELBOW (x flips sign); "
    "  R_ELBOW__R_WRIST ↔ L_ELBOW__L_WRIST (x flips sign); "
    "  BASE__R_HIP ↔ BASE__L_HIP (x flips sign); "
    "  R_HIP__R_KNEE ↔ L_HIP__L_KNEE (z equal — both legs same length); "
    "  R_KNEE__R_ANKLE ↔ L_KNEE__L_ANKLE (z equal); "
    "  R_ANKLE__R_FOOT ↔ L_ANKLE__L_FOOT (y/z equal — feet identical, no x). "
    "  Midline keys (SPINE1__SPINE2, SPINE2__SPINE3, SPINE3__NECK, "
    "  NECK__HEAD) have no mirror — they scale their z component alone. "
    "  An entry with only one side of a mirrored pair is INVALID and will be rejected. "
    "PHENOTYPE-CLUSTERED POOL (suggested 15 entries when bank fires): "
    "  • ~3 'child / petite' — every segment scaled 0.65-0.8x of default, "
    "    keeping zero components zero (e.g. R_SHOULDER__R_ELBOW = "
    "    [0.21, 0.0, 0.0], L_SHOULDER__L_ELBOW = [-0.21, 0.0, 0.0], "
    "    R_HIP__R_KNEE = [0.0, 0.0, -0.31], etc.); "
    "  • ~3 'tall slim' — limbs 1.25-1.4x, torso 1.15-1.25x, hip-width "
    "    near baseline (1.0-1.05x); "
    "  • ~3 'broad-shouldered athlete' — collar/shoulder x 1.20-1.35x, "
    "    limbs 1.05-1.15x, torso z 1.0-1.1x; "
    "  • ~3 'long-limbed' — arms (R_SHOULDER__R_ELBOW etc.) 1.30-1.45x "
    "    AND legs (R_HIP__R_KNEE) 1.25-1.40x, but torso/collar 1.0x; "
    "  • ~3 'stocky / short' — torso 0.9-1.0x, limbs 0.70-0.85x, "
    "    hip-width 1.05-1.15x. "
    "HARD NON-UNIFORM CONSTRAINT (≥60% of pool): an entry is "
    "considered 'uniform' when its four segment groups — "
    "UPPER-BODY (SPINE3__*_COLLAR z, *_COLLAR__*_SHOULDER x, "
    "*_SHOULDER__*_ELBOW x, *_ELBOW__*_WRIST x), TRUNK (SPINE1__SPINE2 z, "
    "SPINE2__SPINE3 z, SPINE3__NECK z), HIP-WIDTH (BASE__*_HIP x), and "
    "LOWER-BODY (*_HIP__*_KNEE z, *_KNEE__*_ANKLE z) — all use ratios within ±0.05 of "
    "each other vs B_DEFAULT (e.g. all four groups at 1.25× ±0.05 "
    "is uniform; arms 1.25× + legs 1.0× is non-uniform). The foot "
    "bones (R/L_ANKLE__*_FOOT) follow their LOWER-BODY leg group and "
    "are exempt from the uniform test. At LEAST "
    "60% of the pool entries (≥9 of 15) MUST be non-uniform — i.e. "
    "at least one group's ratio differs from another group's ratio "
    "by ≥0.10. Uniform-scaled entries are wasteful here: they "
    "duplicate what `body_scale` alone already covers. The five "
    "phenotypes above already enforce this: 'broad-shouldered' "
    "diverges torso/shoulder from limbs; 'long-limbed' diverges "
    "limbs from torso; 'stocky' diverges torso from limbs. The "
    "'child' and 'tall slim' phenotypes are the uniform-leaning "
    "tier — keep them to ≤6 entries combined. "
    "HARD REJECTIONS: do NOT emit entries that (a) include only one "
    "side of a mirrored pair, (b) push any component outside [0.6x, "
    "1.5x] of its default, (c) make a zero-default component nonzero, "
    "(d) leave the entry empty {} (use empty pool instead), (e) make "
    "the pool more than 40% uniform (every group at the same ratio). "
    "QUERY ROUTING: 'standard adult / typical / lab-grade / single "
    "subject' → leave pool EMPTY. 'diverse cohort / different body "
    "types / inter-subject variability' → use the full 15-entry "
    "phenotype pool above. 'children only' / 'tall athletes only' → "
    "skew the pool to 12-15 entries from that single phenotype "
    "cluster (vary ±5% around the cluster centroid)."
)

if os.environ.get("PPDA_SKELETON") == "22lk":
    BANK_TARGETS["wimusim"] = [
        (name, _CUSTOM_B_22LK if name == "custom_B_overrides" else desc)
        for (name, desc) in BANK_TARGETS["wimusim"]
    ]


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
2. The DOMAIN MEMORY block (knowledge collected by the primer: severity
   mappings, safe combinations, constraints) is in this system prompt.
   Only when it is absent and a `read_memory` tool is offered, call it
   ONCE.
3. Produce a pool of ``bank_pool_size`` entries per target parameter —
   ONLY for the targets the user prompt assigns to you (other targets'
   pools are produced by parallel calls; keys outside your assignment
   are discarded).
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
- CONSTRAINTS: the user prompt may list executable constraints for this
  batch (sourced physiology and the scenario's own requirements). Python
  enforces the HARD ones on every candidate AFTER sampling and discards
  violators, so a pool that ignores them wastes the batch. (a) Every
  entry of a pool must satisfy each HARD constraint that involves only
  that parameter. (b) Python draws each parameter's pool INDEPENDENTLY,
  so a constraint tying two or more target parameters cannot be met by
  separate pools: emit ONE JOINT POOL instead, under the key
  "<p1>+<p2>" (exact parameter names joined by "+"), each entry a dict
  {"<p1>": value, "<p2>": value} that satisfies the constraint, and do
  NOT also emit separate pools for those parameters. (c) SOFT
  constraints are norms: keep most entries inside them, a few outside
  for diversity.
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
                "{poses: [...], durations: [...]}. A JOINT pool for "
                "parameters tied by a constraint uses the key "
                "'<p1>+<p2>' and entries {'<p1>': value, '<p2>': value}."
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
        constraints_text: str = "",
        memory_text: str | None = None,
        targets_subset: list[str] | None = None,
    ) -> None:
        super().__init__(deps)
        self._engine_name = engine_name
        self._user_query = user_query
        self._bank_pool_size = bank_pool_size
        self._constraints_text = constraints_text
        # Memory injected as a cached system block (no read_memory round
        # trip). None = legacy behaviour: offer the read_memory tool.
        self._memory_text = memory_text
        # Targets this call must produce (parallel per-group generation);
        # None = all targets of the engine.
        self._targets_subset = list(targets_subset) if targets_subset else None

    @property
    def targets(self) -> list[tuple[str, str]]:
        return BANK_TARGETS.get(self._engine_name, [])

    # ── Prompts ────────────────────────────────────────────────────

    def _context_block(self) -> str:
        """Engine schema + every target's description + the batch's
        constraints: identical for every call of a batch (and across the
        batches of a job), so it lives in a cached system block."""
        target_lines: list[str] = []
        for name, desc in self.targets:
            target_lines.append(f"- **{name}** — {desc}")
        targets_block = "\n".join(target_lines) if target_lines else (
            "(no complex params for this engine — commit an empty param_bank)"
        )
        return (
            f"ENGINE SCHEMA (authoritative — every emitted value must satisfy these constraints):\n"
            f"{format_engine_schema(self._engine_name)}\n\n"
            f"Target parameters for this engine (all of them, for context; the user prompt says "
            f"which ones THIS call produces):\n{targets_block}\n\n"
            + (f"CONSTRAINTS ON THIS BATCH (HARD = Python discards violating candidates after "
               f"sampling; SOFT = advisory norm). A constraint tying two or more target "
               f"parameters needs a JOINT pool ('<p1>+<p2>'):\n{self._constraints_text}\n"
               if self._constraints_text.strip() else "")
        )

    def build_system_prompt(self) -> list[str]:
        blocks = [_SYSTEM_PROMPT, self._context_block()]
        if self._memory_text is not None:
            blocks.append(memory_system_block(self._memory_text))
        return blocks

    def build_user_prompt(self) -> str:
        names = self._targets_subset or [n for n, _ in self.targets]
        assignment = (
            f"Produce pools ONLY for these targets: {', '.join(names)}\n"
            if names else "No targets: commit an empty param_bank.\n"
        )
        return (
            f"Engine: {self._engine_name}\n"
            f"User scenario query: {self._user_query!r}\n"
            f"Bank pool size per target: {self._bank_pool_size}\n"
            f"{assignment}"
            + ("Next: call `read_memory`, then `commit_param_bank`." if self._memory_text is None
               else "Call `commit_param_bank` now.")
        )

    # ── Tools ──────────────────────────────────────────────────────

    def build_tools(self):
        workspace = Path(self._deps.workspace)
        registry = ToolRegistry()
        if self._memory_text is None:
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
