"""MGIPSimEngine -- BaseEngine wrapper for py-mgipsim glucose-insulin simulator."""

import os
import sys
import argparse
import uuid
import warnings
from datetime import datetime
from typing import Any
from pathlib import Path

import numpy as np

from engines.base import BaseEngine, SimulationResult
from engines.registry import EngineRegistry

ENGINE_DIR = Path(__file__).resolve().parent

# Real CGM sensors report "LO" below ~40 mg/dL and never emit negative values.
# The unclamped T1DM.ExtHovorka ODE can integrate below zero under aggressive
# insulin dosing; clamping the reported blood glucose to this floor matches
# sensor behavior and keeps severe-hypoglycemia episodes physiological (pinned
# at the LO floor) instead of diverging negative.
CGM_MEASUREMENT_FLOOR_MGDL = 40.0

# JSON-only parameters that must be injected directly into the scenario object
# rather than through argparse. Maps param name -> (scenario attribute path, default).
_SCENARIO_INPUT_GEN_PARAMS = {
    "meal_duration": [30, 60],
    "snack_duration": [5, 15],
    "breakfast_time_range": [360, 480],
    "lunch_time_range": [720, 840],
    "dinner_time_range": [1080, 1200],
    "am_snack_time_range": [540, 660],
    "pm_snack_time_range": [900, 1020],
    "total_carb_range": [260, 400],
    "sglt2i_dose_time_range": [360, 540],
}

# PARAMETERS.json param name -> scenario.patient.demographic_info attribute name.
# Applied after upstream generate_virtual_subjects_main populates demographic_info.
_DEMOGRAPHIC_OVERRIDE_FIELDS = {
    "body_weight": "body_weight",
    "basal_rate": "basal",
    "height": "height",
    "total_daily_basal": "total_daily_basal",
    "carb_insulin_ratio": "carb_insulin_ratio",
    "resting_heart_rate": "resting_heart_rate",
    "correction_bolus": "correction_bolus",
    "HbA1c": "HbA1c",
    "waist_size": "waist_size",
    "baseline_daily_energy_intake": "baseline_daily_energy_intake",
    "baseline_daily_energy_expenditure": "baseline_daily_energy_expenditure",
    "baseline_daily_urinary_glucose_excretion": "baseline_daily_urinary_glucose_excretion",
}


def _ensure_mgipsim_imports():
    """Ensure pymgipsim is importable from its engine location."""
    mgipsim_dir = str(ENGINE_DIR)
    if mgipsim_dir not in sys.path:
        sys.path.insert(0, mgipsim_dir)


def _create_unique_results_folder(results_directory: str) -> str:
    """Create ``SimulationResults/Simulation <ts>_<uuid8>/`` with the figures/
    subfolder and return its absolute path. Race-free: ``exist_ok=False`` makes
    the rare uuid collision fail loudly rather than corrupt a peer's run.
    """
    ts = datetime.now().strftime("%m_%d_%Y_%H_%M_%S")
    folder_name = f"Simulation {ts}_{uuid.uuid4().hex[:8]}"
    folder_path = os.path.join(results_directory, folder_name)
    os.makedirs(folder_path, exist_ok=False)
    os.makedirs(os.path.join(folder_path, "figures"), exist_ok=False)
    return folder_path


def _build_args_namespace(params: dict[str, Any]) -> argparse.Namespace:
    """Build an argparse.Namespace matching what run_simulator_cli expects."""
    days = params.get("days", 1)
    end_time = days * 1440  # convert days to minutes

    bw = params.get("body_weight")
    patient_names = params.get("patient_names")
    if bw is None and not patient_names:
        raise ValueError(
            "mgipsim: 'body_weight' is required when 'patient_names' is null. "
            "Set body_weight (kg) or use the preset-patient path via patient_names."
        )
    # Collapse upstream's uniform(low, high) sampling to a point mass at body_weight.
    # On the preset-patient path body_weight may be None; upstream stores this on
    # the scenario but does not consume it (the random-sampling branch in
    # VirtualPatient.generate_demographic_info is bypassed when patient files load).
    body_weight_range = [bw, bw] if bw is not None else None

    args = argparse.Namespace(
        # Settings
        number_of_days=days,
        sampling_time=params.get("sampling_time", 1),
        profile=False,
        random_seed=params.get("random_seed", 402),
        multi_scale=params.get("multi_scale", False),
        no_progress_bar=True,
        no_print=True,

        # Cohort / Virtual subjects
        model_name=params.get("model_name", "T1DM.ExtHovorka"),
        patient_names=patient_names,
        renal_function_category=params.get("renal_function", 1),
        body_weight_range=body_weight_range,
        number_of_subjects=1,

        # Carbs
        breakfast_carb_range=params.get("breakfast_carb_range", [80, 120]),
        am_snack_carb_range=params.get("am_snack_carb_range", [10, 20]),
        lunch_carb_range=params.get("lunch_carb_range", [80, 120]),
        pm_snack_carb_range=params.get("pm_snack_carb_range", [10, 20]),
        dinner_carb_range=params.get("dinner_carb_range", [80, 120]),

        # Multiscale carbs
        fraction_cho_intake=params.get("fraction_cho_intake", [0.4, 0.6]),
        fraction_cho_as_snack=params.get("fraction_cho_as_snack", [0.1, 0.2]),
        net_calorie_balance=params.get("net_calorie_balance", [0]),

        # Insulin
        bolus_multiplier=params.get("bolus_multiplier", 1.0),
        basal_multiplier=params.get("basal_multiplier", 1.0),

        # Activity
        running_start_time=params.get("running_start_time", ["16:00", "18:00"]),
        running_duration=params.get("running_duration", [20.0, 90.0]),
        running_incline=params.get("running_incline", [0.0, 6.0]),
        running_speed=params.get("running_speed", [1.7, 7.0]),
        cycling_start_time=params.get("cycling_start_time", ["16:00", "18:00"]),
        cycling_duration=params.get("cycling_duration", [20.0, 90.0]),
        cycling_power=params.get("cycling_power", [0.0]),

        # Drug
        sglt2i_dose_magnitude=params.get("sglt2i_dose_magnitude", [0]),

        # Controller
        controller_name=params.get("controller_name", "OpenLoop"),
        controller_parameters=params.get("controller_parameters", []),

        # Plotting (disabled for engine use)
        plot_blood_glucose=False,
        plot_all_states=False,
        plot_input_signals=False,
        plot_patient=None,
        plot_all=False,
        plot_body_weight=False,
        figsize=[12, 6],
        color="blue",

        # Results
        to_excel=False,

        # Loading
        scenario_name=None,
    )
    return args


def _apply_scenario_overrides(scenario_instance, params: dict[str, Any]):
    """Inject JSON-only parameters directly into the scenario object.

    These parameters are not exposed via argparse but live in the scenario JSON.
    They must be set on the scenario object after loading and before generation.
    """
    # input_generation attributes (meal timing, durations, etc.)
    for param_name, default in _SCENARIO_INPUT_GEN_PARAMS.items():
        if param_name in params:
            setattr(scenario_instance.input_generation, param_name, params[param_name])

    # solver_name lives on settings
    if "solver_name" in params:
        scenario_instance.settings.solver_name = params["solver_name"]


def _apply_demographic_overrides(scenario_instance, params: dict[str, Any]) -> None:
    """Override per-subject demographic_info fields after upstream generates them.

    Every field in demographic_info is a list of length = number_of_subjects.
    This engine hardcodes n_subjects=1, so we wrap scalar overrides into a
    single-element list before assignment.

    Skipped entirely when patient_names is set — upstream already loaded
    the full demographic from the Patient_*.json file, and we respect that.
    """
    # Respect the preset-patient path: a non-empty patient_names means the
    # user chose preset demographics, so all overrides (including body_weight)
    # must be ignored.
    if params.get("patient_names"):
        return

    dem = scenario_instance.patient.demographic_info
    for param_name, attr_name in _DEMOGRAPHIC_OVERRIDE_FIELDS.items():
        value = params.get(param_name)
        if value is None:
            continue
        setattr(dem, attr_name, [float(value)])


@EngineRegistry.register
class MGIPSimEngine(BaseEngine):
    """MGIPSim glucose-insulin metabolism simulation engine."""

    # Pure-Python ODE loop: threads are GIL-serial, processes scale.
    execute_in_process_pool = True

    @property
    def name(self) -> str:
        return "mgipsim"

    @property
    def version(self) -> str:
        return "1.0.0"

    @property
    def modality(self) -> str:
        return "cgm"

    @property
    def description(self) -> str:
        return "py-mgipsim -- Type 1 Diabetes glucose-insulin metabolism simulator"

    def simulate(self, params: dict[str, Any]) -> SimulationResult:
        """Run MGIPSim simulation with given parameters."""
        _ensure_mgipsim_imports()

        # Run initialization (creates default scenario if missing)
        _run_initialization()

        from pymgipsim.Utilities.paths import default_settings_path, results_path
        from pymgipsim.Utilities.Scenario import load_scenario
        from pymgipsim.Utilities import simulation_folder
        from pymgipsim.InputGeneration.activity_settings import activity_args_to_scenario
        from pymgipsim.generate_settings import generate_simulation_settings_main
        from pymgipsim.generate_inputs import generate_inputs_main
        from pymgipsim.generate_subjects import generate_virtual_subjects_main
        from pymgipsim.generate_results import generate_results_main

        # Build argparse namespace
        args = _build_args_namespace(params)

        # Create a per-run results folder under the hardcoded SimulationResults/
        # path with a uuid suffix to keep the name unique across concurrent runs.
        # Upstream's create_simulation_results_folder uses second-granular
        # timestamps and a non-atomic "exists -> rmtree -> mkdir" sequence which
        # races and corrupts peer outputs when two simulate() calls land in the
        # same wall-clock second. The fallback in generate_virtual_subjects_main
        # also kicks in only when results_folder_path is empty, so passing this
        # unique path through cleanly isolates each run.
        results_folder_path = _create_unique_results_folder(results_path)

        # Load settings
        settings_file = simulation_folder.load_settings_file(args, results_folder_path)

        # Apply JSON-only parameter overrides to the scenario object
        _apply_scenario_overrides(settings_file, params)

        # Generate simulation
        settings_file = generate_simulation_settings_main(
            scenario_instance=settings_file, args=args, results_folder_path=results_folder_path
        )
        settings_file = generate_virtual_subjects_main(
            scenario_instance=settings_file, args=args, results_folder_path=results_folder_path
        )

        # Apply per-subject demographic overrides. Must run after upstream fills
        # demographic_info (in generate_virtual_subjects_main) and before
        # generate_inputs_main consumes basal / carb_insulin_ratio to build the
        # insulin event streams.
        _apply_demographic_overrides(settings_file, params)

        activity_args_to_scenario(settings_file, args)
        settings_file = generate_inputs_main(
            scenario_instance=settings_file, args=args, results_folder_path=results_folder_path
        )

        # Run simulation
        cohort, _ = generate_results_main(
            scenario_instance=settings_file, args=vars(args), results_folder_path=results_folder_path
        )

        # Extract results from the model
        model = cohort.model_solver.model if hasattr(cohort, 'model_solver') else cohort.singlescale_model

        # Extract state data: [subjects x states x timepoints]
        state_array = model.states.as_array
        state_names = model.states.state_names
        n_subjects = state_array.shape[0]
        n_timepoints = state_array.shape[2]

        # Build time array
        days = params.get("days", 1)
        sampling_time_min = params.get("sampling_time", 1)
        total_minutes = days * 1440
        time_minutes = np.arange(0, total_minutes, sampling_time_min)
        # Truncate to actual data length
        time_minutes = time_minutes[:n_timepoints]
        time_seconds = time_minutes * 60.0

        # Extract key signals
        signals: dict[str, np.ndarray] = {}

        # Blood glucose: convert raw state to mg/dL using the same logic as
        # upstream pymgipsim (generate_results.py / generate_plots.py).
        if hasattr(model, "glucose_state") and model.glucose_state is not None:
            raw_q = state_array[0, model.glucose_state, :n_timepoints]
            if model.name == "T1DM.ExtHovorka" and hasattr(model, "parameters") and hasattr(model.parameters, "VG"):
                # Q1 is glucose mass (mmol); convert: Q1/VG → mmol/L → ×18 → mg/dL
                vg = model.parameters.VG[0]
                bg = (raw_q / vg) * 18.0
            else:
                # IVP and other models store glucose in output-ready units
                bg = raw_q
            # CGM measurement floor. The unclamped ExtHovorka ODE can integrate to
            # non-physiological values (down to negative mg/dL) under aggressive
            # insulin dosing; real CGM hardware never reports below ~40 mg/dL (it
            # displays "LO"). Clamp to that floor so the output matches sensor
            # behavior: a severe-hypoglycemia episode is preserved (it sits at the
            # LO floor) instead of diverging negative. Only touches values < 40, so
            # euglycemic/hyperglycemic traces are unchanged.
            signals["blood_glucose"] = np.maximum(bg, CGM_MEASUREMENT_FLOOR_MGDL)

        # Store all states compactly
        for i, sname in enumerate(state_names):
            clean_name = sname.lower().replace(" ", "_").replace("(", "").replace(")", "")
            signals[f"state_{clean_name}"] = state_array[0, i, :n_timepoints]

        # Try to extract input signals (insulin, carbs) if available
        try:
            if hasattr(model, 'inputs') and hasattr(model.inputs, 'as_array'):
                input_array = model.inputs.as_array
                input_names = model.inputs.input_names if hasattr(model.inputs, 'input_names') else []
                for i, iname in enumerate(input_names):
                    clean_name = iname.lower().replace(" ", "_").replace("(", "").replace(")", "")
                    signals[f"input_{clean_name}"] = input_array[0, i, :n_timepoints]
        except Exception:
            pass  # Input extraction is best-effort

        result = SimulationResult(
            signals=signals,
            time=time_seconds,
            metadata={
                "n_timepoints": n_timepoints,
                "state_names": state_names,
                "model_name": params.get("model_name", "T1DM.ExtHovorka"),
            },
            simulation_config={
                "days": days,
                "sampling_time_min": sampling_time_min,
                "sampling_rate_hz": 1.0 / (sampling_time_min * 60),
                "model_name": params.get("model_name", "T1DM.ExtHovorka"),
                "controller_name": params.get("controller_name", "OpenLoop"),
            },
            parameters_used=params,
            engine_name=self.name,
            engine_version=self.version,
        )

        # Clean up the per-run results folder so SimulationResults/ does not
        # accumulate stale output. The parent SimulationResults/ is kept because
        # upstream expects it to exist.
        import shutil
        shutil.rmtree(results_folder_path, ignore_errors=True)

        return result


def _run_initialization():
    """Run the mgipsim initialization to set up default scenarios."""
    init_script = ENGINE_DIR / "initialization.py"
    scenarios_default_script = ENGINE_DIR / "scenarios_default.py"
    default_settings_dir = ENGINE_DIR / "pymgipsim" / "Settings" / "DefaultSettings"
    default_scenario = default_settings_dir / "scenario_default.json"

    # Only run scenarios_default.py if needed
    if not default_scenario.exists():
        original_dir = os.getcwd()
        os.chdir(str(ENGINE_DIR))
        try:
            import subprocess
            subprocess.run([sys.executable, str(scenarios_default_script)], check=True)
        finally:
            os.chdir(original_dir)

    # Ensure SimulationResults dir exists
    sim_results = ENGINE_DIR / "SimulationResults"
    sim_results.mkdir(exist_ok=True)
