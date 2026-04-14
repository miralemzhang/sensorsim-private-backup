#!/usr/bin/env python3
"""
Pulse Engine ECG Simulator

This module provides ECG signal simulation using the real Pulse Physiology Engine.
It requires the Pulse Engine to be compiled with Python support.

Features:
    - Full custom patient configuration with all Pulse parameters
    - Support for pre-generated state files (fast initialization)
    - Support for custom patient initialization with stabilization
    - Save stabilized patient states for reuse

Environment Setup:
    Before using this module, ensure PYTHONPATH includes:
    - $HOME/physiology/src/src/python
    - $HOME/physiology/builds/Innerbuild/src/python
    - $HOME/physiology/builds/install/bin

    And run from the install/bin directory or set working directory appropriately.

Author: SensorSim Project
"""

import os
import sys
import warnings
import time
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional, Dict, List, Any, Union
from enum import Enum
import json

import numpy as np

# Setup Pulse Engine paths
PULSE_SRC_PYTHON = os.path.expanduser("~/physiology/src/src/python")
PULSE_BUILD_PYTHON = os.path.expanduser("~/physiology/builds/Innerbuild/src/python")
PULSE_INSTALL_BIN = os.path.expanduser("~/physiology/builds/install/bin")


def setup_pulse_environment():
    """Setup PYTHONPATH for Pulse Engine"""
    paths_to_add = [PULSE_SRC_PYTHON, PULSE_BUILD_PYTHON, PULSE_INSTALL_BIN]
    for p in paths_to_add:
        if p not in sys.path:
            sys.path.insert(0, p)


# Setup environment on import
setup_pulse_environment()


def check_pulse_available() -> bool:
    """Check if Pulse Engine is available"""
    try:
        from pulse.engine.PulseEngine import PulseEngine
        return True
    except ImportError:
        return False


class Sex(Enum):
    """Patient sex enumeration"""
    MALE = "Male"
    FEMALE = "Female"


@dataclass
class PulsePatientConfig:
    """
    Full patient configuration for Pulse Engine simulation.

    This class supports ALL patient parameters available in Pulse Engine.
    Parameters set to None will use Pulse Engine's calculated defaults.

    Parameter Ranges (based on Pulse Engine validation):
    - Age: 18-65 years (validated), extended range 1-100 (computed)
    - Height: Male 163-190 cm, Female 151-175.5 cm (standard range)
    - Weight: Computed from BMI if not provided
    - Heart Rate: 50-110 bpm baseline (normal range)
    - Blood Pressure: Systolic 90-120, Diastolic 60-80 mmHg (normal)
    - Respiration Rate: 8-20 breaths/min (normal range)
    - Body Fat Fraction: 0.02-0.50 (2%-50%)
    - Right Lung Ratio: ~0.525 (standard anatomical)
    """
    # === Required Parameters ===
    name: str = "CustomPatient"
    sex: Sex = Sex.MALE

    # === Demographics ===
    age_yr: Optional[float] = 44.0  # Range: 18-65 (validated), 1-100 (computed)
    height_cm: Optional[float] = 177.0  # Male: 163-190, Female: 151-175.5
    weight_kg: Optional[float] = 77.0  # Computed from BMI if not provided

    # === Body Composition ===
    body_fat_fraction: Optional[float] = None  # Range: 0.02-0.50 (computed if not set)
    body_density_kg_per_L: Optional[float] = None  # Typically ~1.0 kg/L (computed)
    lean_body_mass_kg: Optional[float] = None  # Computed from weight and body fat
    ideal_body_weight_kg: Optional[float] = None  # Computed from height

    # === Cardiovascular Baseline ===
    heart_rate_bpm: Optional[float] = 72.0  # Range: 50-110 (baseline)
    heart_rate_max_bpm: Optional[float] = None  # Max HR (computed from age)
    heart_rate_min_bpm: Optional[float] = None  # Min HR
    systolic_pressure_mmhg: Optional[float] = 114.0  # Range: 90-120
    diastolic_pressure_mmhg: Optional[float] = 73.5  # Range: 60-80
    mean_arterial_pressure_mmhg: Optional[float] = None  # Computed: DBP + 1/3*(SBP-DBP)
    pulse_pressure_mmhg: Optional[float] = None  # Computed: SBP - DBP
    blood_volume_mL: Optional[float] = None  # ~5000 mL for adult male (computed)

    # === Respiratory Baseline ===
    respiration_rate_bpm: Optional[float] = 12.0  # Range: 8-20 breaths/min
    tidal_volume_mL: Optional[float] = None  # ~500 mL (computed)

    # === Lung Volumes (typically computed) ===
    total_lung_capacity_mL: Optional[float] = None  # ~6000 mL
    vital_capacity_mL: Optional[float] = None  # ~4800 mL
    functional_residual_capacity_mL: Optional[float] = None  # ~2400 mL
    residual_volume_mL: Optional[float] = None  # ~1200 mL
    inspiratory_capacity_mL: Optional[float] = None  # ~3600 mL
    inspiratory_reserve_volume_mL: Optional[float] = None  # ~3100 mL
    expiratory_reserve_volume_mL: Optional[float] = None  # ~1200 mL

    # === Anatomical Parameters ===
    right_lung_ratio: Optional[float] = None  # ~0.525 (right lung slightly larger)
    alveoli_surface_area_m2: Optional[float] = None  # ~70 m² (computed)
    skin_surface_area_m2: Optional[float] = None  # ~1.9 m² (computed from height/weight)

    # === Metabolic ===
    basal_metabolic_rate_W: Optional[float] = None  # ~80 W (computed)

    def to_pulse_config(self) -> "SEPatientConfiguration":
        """
        Convert to Pulse Engine SEPatientConfiguration.

        Returns:
            SEPatientConfiguration object ready for engine initialization
        """
        from pulse.cdm.patient import SEPatientConfiguration, eSex
        from pulse.cdm.scalars import (
            FrequencyUnit, LengthUnit, MassUnit, PressureUnit, TimeUnit,
            VolumeUnit, AreaUnit, MassPerVolumeUnit, PowerUnit
        )

        pc = SEPatientConfiguration()
        p = pc.get_patient()

        # Required parameters
        p.set_sex(eSex.Male if self.sex == Sex.MALE else eSex.Female)
        p.set_name(self.name)

        # Demographics
        if self.age_yr is not None:
            p.get_age().set_value(self.age_yr, TimeUnit.yr)
        if self.height_cm is not None:
            p.get_height().set_value(self.height_cm, LengthUnit.cm)
        if self.weight_kg is not None:
            p.get_weight().set_value(self.weight_kg, MassUnit.kg)

        # Body Composition
        if self.body_fat_fraction is not None:
            p.get_body_fat_fraction().set_value(self.body_fat_fraction)
        if self.body_density_kg_per_L is not None:
            p.get_body_density().set_value(self.body_density_kg_per_L, MassPerVolumeUnit.kg_Per_L)
        if self.lean_body_mass_kg is not None:
            p.get_lean_body_mass().set_value(self.lean_body_mass_kg, MassUnit.kg)
        if self.ideal_body_weight_kg is not None:
            p.get_ideal_body_weight().set_value(self.ideal_body_weight_kg, MassUnit.kg)

        # Cardiovascular Baseline
        if self.heart_rate_bpm is not None:
            p.get_heart_rate_baseline().set_value(self.heart_rate_bpm, FrequencyUnit.Per_min)
        if self.heart_rate_max_bpm is not None:
            p.get_heart_rate_maximum().set_value(self.heart_rate_max_bpm, FrequencyUnit.Per_min)
        if self.heart_rate_min_bpm is not None:
            p.get_heart_rate_minimum().set_value(self.heart_rate_min_bpm, FrequencyUnit.Per_min)
        if self.systolic_pressure_mmhg is not None:
            p.get_systolic_arterial_pressure_baseline().set_value(
                self.systolic_pressure_mmhg, PressureUnit.mmHg)
        if self.diastolic_pressure_mmhg is not None:
            p.get_diastolic_arterial_pressure_baseline().set_value(
                self.diastolic_pressure_mmhg, PressureUnit.mmHg)
        if self.mean_arterial_pressure_mmhg is not None:
            p.get_mean_arterial_pressure_baseline().set_value(
                self.mean_arterial_pressure_mmhg, PressureUnit.mmHg)
        if self.pulse_pressure_mmhg is not None:
            p.get_pulse_pressure_baseline().set_value(self.pulse_pressure_mmhg, PressureUnit.mmHg)
        if self.blood_volume_mL is not None:
            p.get_blood_volume_baseline().set_value(self.blood_volume_mL, VolumeUnit.mL)

        # Respiratory Baseline
        if self.respiration_rate_bpm is not None:
            p.get_respiration_rate_baseline().set_value(self.respiration_rate_bpm, FrequencyUnit.Per_min)
        if self.tidal_volume_mL is not None:
            p.get_tidal_volume_baseline().set_value(self.tidal_volume_mL, VolumeUnit.mL)

        # Lung Volumes
        if self.total_lung_capacity_mL is not None:
            p.get_total_lung_capacity().set_value(self.total_lung_capacity_mL, VolumeUnit.mL)
        if self.vital_capacity_mL is not None:
            p.get_vital_capacity().set_value(self.vital_capacity_mL, VolumeUnit.mL)
        if self.functional_residual_capacity_mL is not None:
            p.get_functional_residual_capacity().set_value(
                self.functional_residual_capacity_mL, VolumeUnit.mL)
        if self.residual_volume_mL is not None:
            p.get_residual_volume().set_value(self.residual_volume_mL, VolumeUnit.mL)
        if self.inspiratory_capacity_mL is not None:
            p.get_inspiratory_capacity().set_value(self.inspiratory_capacity_mL, VolumeUnit.mL)
        if self.inspiratory_reserve_volume_mL is not None:
            p.get_inspiratory_reserve_volume().set_value(
                self.inspiratory_reserve_volume_mL, VolumeUnit.mL)
        if self.expiratory_reserve_volume_mL is not None:
            p.get_expiratory_reserve_volume().set_value(
                self.expiratory_reserve_volume_mL, VolumeUnit.mL)

        # Anatomical Parameters
        if self.right_lung_ratio is not None:
            p.get_right_lung_ratio().set_value(self.right_lung_ratio)
        if self.alveoli_surface_area_m2 is not None:
            p.get_alveoli_surface_area().set_value(self.alveoli_surface_area_m2, AreaUnit.m2)
        if self.skin_surface_area_m2 is not None:
            p.get_skin_surface_area().set_value(self.skin_surface_area_m2, AreaUnit.m2)

        # Metabolic
        if self.basal_metabolic_rate_W is not None:
            p.get_basal_metabolic_rate().set_value(self.basal_metabolic_rate_W, PowerUnit.W)

        return pc

    def to_dict(self) -> Dict[str, Any]:
        """Convert configuration to dictionary for serialization"""
        return {
            "name": self.name,
            "sex": self.sex.value,
            "age_yr": self.age_yr,
            "height_cm": self.height_cm,
            "weight_kg": self.weight_kg,
            "body_fat_fraction": self.body_fat_fraction,
            "body_density_kg_per_L": self.body_density_kg_per_L,
            "lean_body_mass_kg": self.lean_body_mass_kg,
            "ideal_body_weight_kg": self.ideal_body_weight_kg,
            "heart_rate_bpm": self.heart_rate_bpm,
            "heart_rate_max_bpm": self.heart_rate_max_bpm,
            "heart_rate_min_bpm": self.heart_rate_min_bpm,
            "systolic_pressure_mmhg": self.systolic_pressure_mmhg,
            "diastolic_pressure_mmhg": self.diastolic_pressure_mmhg,
            "mean_arterial_pressure_mmhg": self.mean_arterial_pressure_mmhg,
            "pulse_pressure_mmhg": self.pulse_pressure_mmhg,
            "blood_volume_mL": self.blood_volume_mL,
            "respiration_rate_bpm": self.respiration_rate_bpm,
            "tidal_volume_mL": self.tidal_volume_mL,
            "total_lung_capacity_mL": self.total_lung_capacity_mL,
            "vital_capacity_mL": self.vital_capacity_mL,
            "functional_residual_capacity_mL": self.functional_residual_capacity_mL,
            "residual_volume_mL": self.residual_volume_mL,
            "inspiratory_capacity_mL": self.inspiratory_capacity_mL,
            "inspiratory_reserve_volume_mL": self.inspiratory_reserve_volume_mL,
            "expiratory_reserve_volume_mL": self.expiratory_reserve_volume_mL,
            "right_lung_ratio": self.right_lung_ratio,
            "alveoli_surface_area_m2": self.alveoli_surface_area_m2,
            "skin_surface_area_m2": self.skin_surface_area_m2,
            "basal_metabolic_rate_W": self.basal_metabolic_rate_W,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PulsePatientConfig":
        """Create configuration from dictionary"""
        sex_str = data.get("sex", "Male")
        sex = Sex.MALE if sex_str == "Male" else Sex.FEMALE
        return cls(
            name=data.get("name", "CustomPatient"),
            sex=sex,
            age_yr=data.get("age_yr"),
            height_cm=data.get("height_cm"),
            weight_kg=data.get("weight_kg"),
            body_fat_fraction=data.get("body_fat_fraction"),
            body_density_kg_per_L=data.get("body_density_kg_per_L"),
            lean_body_mass_kg=data.get("lean_body_mass_kg"),
            ideal_body_weight_kg=data.get("ideal_body_weight_kg"),
            heart_rate_bpm=data.get("heart_rate_bpm"),
            heart_rate_max_bpm=data.get("heart_rate_max_bpm"),
            heart_rate_min_bpm=data.get("heart_rate_min_bpm"),
            systolic_pressure_mmhg=data.get("systolic_pressure_mmhg"),
            diastolic_pressure_mmhg=data.get("diastolic_pressure_mmhg"),
            mean_arterial_pressure_mmhg=data.get("mean_arterial_pressure_mmhg"),
            pulse_pressure_mmhg=data.get("pulse_pressure_mmhg"),
            blood_volume_mL=data.get("blood_volume_mL"),
            respiration_rate_bpm=data.get("respiration_rate_bpm"),
            tidal_volume_mL=data.get("tidal_volume_mL"),
            total_lung_capacity_mL=data.get("total_lung_capacity_mL"),
            vital_capacity_mL=data.get("vital_capacity_mL"),
            functional_residual_capacity_mL=data.get("functional_residual_capacity_mL"),
            residual_volume_mL=data.get("residual_volume_mL"),
            inspiratory_capacity_mL=data.get("inspiratory_capacity_mL"),
            inspiratory_reserve_volume_mL=data.get("inspiratory_reserve_volume_mL"),
            expiratory_reserve_volume_mL=data.get("expiratory_reserve_volume_mL"),
            right_lung_ratio=data.get("right_lung_ratio"),
            alveoli_surface_area_m2=data.get("alveoli_surface_area_m2"),
            skin_surface_area_m2=data.get("skin_surface_area_m2"),
            basal_metabolic_rate_W=data.get("basal_metabolic_rate_W"),
        )

    @classmethod
    def create_standard_male(cls) -> "PulsePatientConfig":
        """Create standard male patient (matches StandardMale@0s.json)"""
        return cls(
            name="StandardMale",
            sex=Sex.MALE,
            age_yr=44.0,
            height_cm=180.34,  # 71 inches
            weight_kg=77.11,   # 170 lbs
            body_fat_fraction=0.21,
            heart_rate_bpm=72.0,
            systolic_pressure_mmhg=114.0,
            diastolic_pressure_mmhg=73.5,
            respiration_rate_bpm=12.0,
        )

    @classmethod
    def create_standard_female(cls) -> "PulsePatientConfig":
        """Create standard female patient (matches StandardFemale@0s.json)"""
        return cls(
            name="StandardFemale",
            sex=Sex.FEMALE,
            age_yr=44.0,
            height_cm=162.56,  # 64 inches
            weight_kg=54.43,   # 120 lbs
            body_fat_fraction=0.28,
            heart_rate_bpm=72.0,
            systolic_pressure_mmhg=114.0,
            diastolic_pressure_mmhg=73.5,
            respiration_rate_bpm=12.0,
        )

    @classmethod
    def create_tachycardic(cls) -> "PulsePatientConfig":
        """Create tachycardic patient (heart rate > 100 bpm)"""
        return cls(
            name="Tachycardic",
            sex=Sex.MALE,
            age_yr=44.0,
            height_cm=180.34,
            weight_kg=77.11,
            heart_rate_bpm=120.0,  # Elevated heart rate
            systolic_pressure_mmhg=114.0,
            diastolic_pressure_mmhg=73.5,
            respiration_rate_bpm=12.0,
        )

    @classmethod
    def create_bradycardic(cls) -> "PulsePatientConfig":
        """Create bradycardic patient (heart rate < 60 bpm)"""
        return cls(
            name="Bradycardic",
            sex=Sex.MALE,
            age_yr=44.0,
            height_cm=180.34,
            weight_kg=77.11,
            heart_rate_bpm=50.0,  # Low heart rate
            systolic_pressure_mmhg=114.0,
            diastolic_pressure_mmhg=73.5,
            respiration_rate_bpm=12.0,
        )

    @classmethod
    def create_hypertensive(cls) -> "PulsePatientConfig":
        """Create hypertensive patient (high blood pressure)"""
        return cls(
            name="Hypertensive",
            sex=Sex.MALE,
            age_yr=55.0,
            height_cm=175.0,
            weight_kg=90.0,
            body_fat_fraction=0.30,
            heart_rate_bpm=78.0,
            systolic_pressure_mmhg=160.0,  # Stage 2 hypertension
            diastolic_pressure_mmhg=100.0,
            respiration_rate_bpm=14.0,
        )


@dataclass
class PulseECGConfig:
    """Configuration for Pulse ECG simulation"""
    # Patient configuration
    patient: PulsePatientConfig = field(default_factory=PulsePatientConfig)

    # Simulation parameters
    duration_s: float = 10.0  # Simulation duration in seconds
    output_sampling_rate_hz: float = 500.0  # Output sampling rate (interpolated from 50Hz)

    # State file (use pre-generated state for faster initialization)
    # If None, will stabilize from patient config (takes several minutes)
    state_file: Optional[str] = None

    # Working directory (must contain states/, patients/, etc.)
    working_dir: str = os.path.expanduser("~/physiology/builds/install/bin")

    # Stabilization settings (only used when initializing from patient config)
    stabilization_time_s: float = 120.0  # Time to stabilize patient (default 2 min)
    save_stabilized_state: bool = False  # Save state after stabilization
    stabilized_state_output_path: Optional[str] = None  # Path to save stabilized state

    # Conditions (pre-existing diseases, applied at initialization)
    # List of condition objects from pulse_conditions_actions module
    conditions: List[Any] = field(default_factory=list)

    # Actions (dynamic interventions during simulation)
    # List of TimedAction objects or (time_s, action) tuples
    timed_actions: List[Any] = field(default_factory=list)

    # Log settings
    log_file: Optional[str] = None
    log_to_console: bool = False


@dataclass
class PulseECGResult:
    """Result from Pulse ECG simulation"""
    time_s: np.ndarray  # Time array in seconds
    ecg_mv: np.ndarray  # ECG signal in millivolts (Lead 3)
    heart_rate_bpm: np.ndarray  # Heart rate over time
    systolic_pressure_mmhg: np.ndarray  # Systolic BP over time
    diastolic_pressure_mmhg: np.ndarray  # Diastolic BP over time
    sampling_rate_hz: float
    patient_config: PulsePatientConfig
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization"""
        return {
            "time_s": self.time_s.tolist(),
            "ecg_mv": self.ecg_mv.tolist(),
            "heart_rate_bpm": self.heart_rate_bpm.tolist(),
            "systolic_pressure_mmhg": self.systolic_pressure_mmhg.tolist(),
            "diastolic_pressure_mmhg": self.diastolic_pressure_mmhg.tolist(),
            "sampling_rate_hz": self.sampling_rate_hz,
            "patient_config": self.patient_config.to_dict(),
            "metadata": self.metadata
        }

    def save(self, filepath: Union[str, Path]) -> None:
        """Save result to JSON file"""
        filepath = Path(filepath)
        with open(filepath, 'w') as f:
            json.dump(self.to_dict(), f, indent=2)

    @classmethod
    def load(cls, filepath: Union[str, Path]) -> "PulseECGResult":
        """Load result from JSON file"""
        filepath = Path(filepath)
        with open(filepath, 'r') as f:
            data = json.load(f)
        return cls(
            time_s=np.array(data["time_s"]),
            ecg_mv=np.array(data["ecg_mv"]),
            heart_rate_bpm=np.array(data["heart_rate_bpm"]),
            systolic_pressure_mmhg=np.array(data["systolic_pressure_mmhg"]),
            diastolic_pressure_mmhg=np.array(data["diastolic_pressure_mmhg"]),
            sampling_rate_hz=data["sampling_rate_hz"],
            patient_config=PulsePatientConfig.from_dict(data.get("patient_config", {})),
            metadata=data.get("metadata", {})
        )


class PulseECGSimulator:
    """
    ECG Simulator using Pulse Physiology Engine.

    This class provides ECG signal simulation using the real Pulse Engine,
    which includes physiologically accurate cardiovascular modeling.

    Example usage with pre-generated state file (fast):
        >>> config = PulseECGConfig(
        ...     duration_s=10.0,
        ...     state_file="StandardMale@0s.json"
        ... )
        >>> simulator = PulseECGSimulator(config)
        >>> result = simulator.simulate()
        >>> print(f"Generated {len(result.ecg_mv)} samples")

    Example usage with custom patient (slow - requires stabilization):
        >>> patient = PulsePatientConfig(
        ...     name="CustomPatient",
        ...     sex=Sex.MALE,
        ...     age_yr=35.0,
        ...     height_cm=185.0,
        ...     weight_kg=80.0,
        ...     heart_rate_bpm=65.0,
        ...     systolic_pressure_mmhg=120.0,
        ...     diastolic_pressure_mmhg=80.0
        ... )
        >>> config = PulseECGConfig(
        ...     patient=patient,
        ...     duration_s=10.0,
        ...     save_stabilized_state=True,
        ...     stabilized_state_output_path="./states/CustomPatient@0s.json"
        ... )
        >>> simulator = PulseECGSimulator(config)
        >>> result = simulator.simulate()
    """

    def __init__(self, config: Optional[PulseECGConfig] = None):
        """
        Initialize Pulse ECG simulator.

        Args:
            config: Simulation configuration. If None, uses defaults.
        """
        if not check_pulse_available():
            raise ImportError(
                "Pulse Engine is not available. Please ensure:\n"
                "1. Pulse Engine is compiled with Python support\n"
                "2. PYTHONPATH includes the required paths\n"
                "3. You are running from the correct working directory"
            )

        self.config = config or PulseECGConfig()
        self._engine = None
        self._is_initialized = False
        self._data_req_mgr = None

    def _create_engine(self):
        """Create and initialize the Pulse Engine"""
        from pulse.engine.PulseEngine import PulseEngine
        from pulse.cdm.engine import SEDataRequestManager, SEDataRequest
        from pulse.cdm.scalars import ElectricPotentialUnit, FrequencyUnit, PressureUnit

        # Change to working directory
        original_dir = os.getcwd()
        os.chdir(self.config.working_dir)

        try:
            # Create engine
            self._engine = PulseEngine()

            # Configure logging
            if self.config.log_file:
                self._engine.set_log_filename(self.config.log_file)
            self._engine.log_to_console(self.config.log_to_console)

            # Setup data requests
            data_requests = [
                SEDataRequest.create_physiology_request("HeartRate", unit=FrequencyUnit.Per_min),
                SEDataRequest.create_physiology_request("SystolicArterialPressure", unit=PressureUnit.mmHg),
                SEDataRequest.create_physiology_request("DiastolicArterialPressure", unit=PressureUnit.mmHg),
                SEDataRequest.create_ecg_request("Lead3ElectricPotential", unit=ElectricPotentialUnit.mV),
            ]
            self._data_req_mgr = SEDataRequestManager(data_requests)

            # Initialize from state file or patient config
            if self.config.state_file:
                state_path = self.config.state_file
                if not os.path.isabs(state_path):
                    state_path = f"./states/{state_path}"

                success = self._engine.serialize_from_file(state_path, self._data_req_mgr)
                if not success:
                    raise RuntimeError(f"Failed to load state file: {state_path}")
            else:
                # Initialize from patient configuration (slow - takes minutes)
                self._initialize_from_patient_config()

            self._is_initialized = True

        finally:
            os.chdir(original_dir)

    def _initialize_from_patient_config(self):
        """Initialize engine from patient configuration with stabilization"""
        print(f"Initializing custom patient '{self.config.patient.name}'...")
        print(f"  This will take approximately {self.config.stabilization_time_s:.0f} seconds for stabilization.")

        start_time = time.time()

        # Create patient configuration
        pc = self.config.patient.to_pulse_config()
        pc.set_data_root_dir("./")

        # Apply conditions (pre-existing diseases)
        if self.config.conditions:
            print(f"  Applying {len(self.config.conditions)} condition(s)...")
            for condition in self.config.conditions:
                condition.to_pulse(pc.get_conditions())
                print(f"    - {condition.__class__.__name__}")

        # Initialize engine
        success = self._engine.initialize_engine(pc, self._data_req_mgr)
        if not success:
            raise RuntimeError("Failed to initialize engine from patient configuration")

        # Run stabilization
        print(f"  Running stabilization...")
        pulse_dt = 0.02  # 50 Hz
        stabilization_steps = int(self.config.stabilization_time_s / pulse_dt)

        for i in range(stabilization_steps):
            self._engine.advance_time()
            if (i + 1) % 500 == 0:  # Progress every 10 seconds
                elapsed = (i + 1) * pulse_dt
                print(f"    Stabilization progress: {elapsed:.0f}s / {self.config.stabilization_time_s:.0f}s")

        elapsed_time = time.time() - start_time
        print(f"  Stabilization complete in {elapsed_time:.1f}s")

        # Save stabilized state if requested
        if self.config.save_stabilized_state:
            output_path = self.config.stabilized_state_output_path
            if output_path is None:
                output_path = f"./states/{self.config.patient.name}@0s.json"

            # Ensure directory exists
            output_dir = os.path.dirname(output_path)
            if output_dir and not os.path.exists(output_dir):
                os.makedirs(output_dir)

            success = self._engine.serialize_to_file(output_path)
            if success:
                print(f"  Saved stabilized state to: {output_path}")
            else:
                warnings.warn(f"Failed to save stabilized state to: {output_path}")

    def simulate(self) -> PulseECGResult:
        """
        Run ECG simulation.

        Returns:
            PulseECGResult containing time array and physiological signals
        """
        if not self._is_initialized:
            self._create_engine()

        # Change to working directory for simulation
        original_dir = os.getcwd()
        os.chdir(self.config.working_dir)

        try:
            # Calculate number of time steps (Pulse runs at 50Hz)
            pulse_dt = 0.02  # 50 Hz
            num_steps = int(self.config.duration_s / pulse_dt)

            # Prepare timed actions (sort by time)
            pending_actions = []
            for timed_action in self.config.timed_actions:
                if hasattr(timed_action, 'time_s'):
                    # TimedAction object
                    pending_actions.append((timed_action.time_s, timed_action.action))
                elif isinstance(timed_action, tuple) and len(timed_action) == 2:
                    # (time_s, action) tuple
                    pending_actions.append(timed_action)
            pending_actions.sort(key=lambda x: x[0])
            action_index = 0

            # Collect data
            time_data = []
            ecg_data = []
            hr_data = []
            sbp_data = []
            dbp_data = []

            for i in range(num_steps):
                current_time = i * pulse_dt

                # Apply any pending actions at this time
                while action_index < len(pending_actions) and pending_actions[action_index][0] <= current_time:
                    action_time, action = pending_actions[action_index]
                    pulse_action = action.to_pulse()
                    self._engine.process_action(pulse_action)
                    print(f"  Applied action at t={action_time:.2f}s: {action.__class__.__name__}")
                    action_index += 1

                self._engine.advance_time()
                results = self._engine.pull_data()

                # results[0] = simulation time
                # results[1] = HeartRate
                # results[2] = SystolicArterialPressure
                # results[3] = DiastolicArterialPressure
                # results[4] = Lead3ElectricPotential
                time_data.append(results[0])
                hr_data.append(results[1])
                sbp_data.append(results[2])
                dbp_data.append(results[3])
                ecg_data.append(results[4])

            # Convert to numpy arrays
            time_pulse = np.array(time_data)
            ecg_pulse = np.array(ecg_data)
            hr_pulse = np.array(hr_data)
            sbp_pulse = np.array(sbp_data)
            dbp_pulse = np.array(dbp_data)

            # Interpolate to desired output sampling rate if needed
            if self.config.output_sampling_rate_hz != 50.0:
                num_output_samples = int(self.config.duration_s * self.config.output_sampling_rate_hz)
                time_output = np.linspace(0, self.config.duration_s, num_output_samples)
                ecg_output = np.interp(time_output, time_pulse, ecg_pulse)
                hr_output = np.interp(time_output, time_pulse, hr_pulse)
                sbp_output = np.interp(time_output, time_pulse, sbp_pulse)
                dbp_output = np.interp(time_output, time_pulse, dbp_pulse)
            else:
                time_output = time_pulse
                ecg_output = ecg_pulse
                hr_output = hr_pulse
                sbp_output = sbp_pulse
                dbp_output = dbp_pulse

            return PulseECGResult(
                time_s=time_output,
                ecg_mv=ecg_output,
                heart_rate_bpm=hr_output,
                systolic_pressure_mmhg=sbp_output,
                diastolic_pressure_mmhg=dbp_output,
                sampling_rate_hz=self.config.output_sampling_rate_hz,
                patient_config=self.config.patient,
                metadata={
                    "engine": "pulse",
                    "version": self._get_version(),
                    "state_file": self.config.state_file,
                    "pulse_sampling_rate_hz": 50.0,
                    "custom_patient": self.config.state_file is None,
                }
            )

        finally:
            os.chdir(original_dir)

    def save_state(self, filepath: str) -> bool:
        """
        Save current engine state to file.

        Args:
            filepath: Path to save state file

        Returns:
            True if successful
        """
        if not self._is_initialized:
            raise RuntimeError("Engine not initialized. Call simulate() first.")

        original_dir = os.getcwd()
        os.chdir(self.config.working_dir)

        try:
            return self._engine.serialize_to_file(filepath)
        finally:
            os.chdir(original_dir)

    def process_action(self, action) -> None:
        """
        Process an action immediately on the engine.

        Args:
            action: Action object from pulse_conditions_actions module
        """
        if not self._is_initialized:
            raise RuntimeError("Engine not initialized. Call simulate() first or initialize engine.")

        original_dir = os.getcwd()
        os.chdir(self.config.working_dir)

        try:
            pulse_action = action.to_pulse()
            self._engine.process_action(pulse_action)
        finally:
            os.chdir(original_dir)

    def _get_version(self) -> str:
        """Get Pulse Engine version"""
        try:
            from pulse.engine.PulseEngine import version, hash
            return f"{version()}-{hash()}"
        except:
            return "unknown"

    def close(self):
        """Release engine resources"""
        if self._engine:
            self._engine.clear()
            self._engine = None
            self._is_initialized = False


def get_available_state_files() -> List[str]:
    """Get list of available pre-generated state files"""
    states_dir = Path(PULSE_INSTALL_BIN) / "states"
    if states_dir.exists():
        return sorted([f.name for f in states_dir.glob("*.json")])
    return []


def get_available_patient_files() -> List[str]:
    """Get list of available patient definition files"""
    patients_dir = Path(PULSE_INSTALL_BIN) / "patients"
    if patients_dir.exists():
        return sorted([f.name for f in patients_dir.glob("*.json")])
    return []


def simulate_ecg_with_pulse(
    duration_s: float = 10.0,
    state_file: str = "StandardMale@0s.json",
    output_sampling_rate_hz: float = 500.0
) -> PulseECGResult:
    """
    Quick ECG simulation with Pulse Engine using pre-generated state file.

    Args:
        duration_s: Duration in seconds
        state_file: Pre-generated state file name
        output_sampling_rate_hz: Output sampling rate

    Returns:
        PulseECGResult with simulated signals
    """
    config = PulseECGConfig(
        duration_s=duration_s,
        state_file=state_file,
        output_sampling_rate_hz=output_sampling_rate_hz
    )

    simulator = PulseECGSimulator(config)
    try:
        return simulator.simulate()
    finally:
        simulator.close()


def simulate_ecg_custom_patient(
    patient: PulsePatientConfig,
    duration_s: float = 10.0,
    output_sampling_rate_hz: float = 500.0,
    stabilization_time_s: float = 120.0,
    save_state: bool = False,
    state_output_path: Optional[str] = None
) -> PulseECGResult:
    """
    ECG simulation with custom patient configuration.

    WARNING: This function takes several minutes due to patient stabilization.
    If you plan to run multiple simulations with the same patient, consider
    saving the stabilized state and using simulate_ecg_with_pulse() instead.

    Args:
        patient: Custom patient configuration
        duration_s: Duration in seconds
        output_sampling_rate_hz: Output sampling rate
        stabilization_time_s: Time to stabilize patient (seconds)
        save_state: Whether to save stabilized state for reuse
        state_output_path: Path to save stabilized state

    Returns:
        PulseECGResult with simulated signals
    """
    config = PulseECGConfig(
        patient=patient,
        duration_s=duration_s,
        output_sampling_rate_hz=output_sampling_rate_hz,
        stabilization_time_s=stabilization_time_s,
        save_stabilized_state=save_state,
        stabilized_state_output_path=state_output_path
    )

    simulator = PulseECGSimulator(config)
    try:
        return simulator.simulate()
    finally:
        simulator.close()


def generate_patient_state(
    patient: PulsePatientConfig,
    output_path: str,
    stabilization_time_s: float = 120.0
) -> str:
    """
    Generate and save a stabilized patient state file.

    This function initializes a patient, runs stabilization, and saves the state.
    The saved state can then be used with simulate_ecg_with_pulse() for fast
    subsequent simulations.

    Args:
        patient: Patient configuration
        output_path: Path to save state file
        stabilization_time_s: Time to stabilize patient (seconds)

    Returns:
        Path to saved state file
    """
    config = PulseECGConfig(
        patient=patient,
        duration_s=1.0,  # Minimal simulation after stabilization
        stabilization_time_s=stabilization_time_s,
        save_stabilized_state=True,
        stabilized_state_output_path=output_path
    )

    simulator = PulseECGSimulator(config)
    try:
        simulator.simulate()
        return output_path
    finally:
        simulator.close()


if __name__ == "__main__":
    print("Pulse ECG Simulator Module")
    print("=" * 60)

    # Check if Pulse is available
    if not check_pulse_available():
        print("ERROR: Pulse Engine is not available!")
        print("Please ensure the engine is compiled and PYTHONPATH is configured.")
        sys.exit(1)

    print("Pulse Engine: Available")

    # List available state files
    state_files = get_available_state_files()
    print(f"\nAvailable state files: {len(state_files)}")
    for sf in state_files[:5]:
        print(f"  - {sf}")
    if len(state_files) > 5:
        print(f"  ... and {len(state_files) - 5} more")

    # List available patient files
    patient_files = get_available_patient_files()
    print(f"\nAvailable patient definition files: {len(patient_files)}")
    for pf in patient_files[:5]:
        print(f"  - {pf}")
    if len(patient_files) > 5:
        print(f"  ... and {len(patient_files) - 5} more")

    # Quick test with pre-generated state
    print("\n" + "=" * 60)
    print("TEST 1: Quick simulation with pre-generated state")
    print("=" * 60)
    config = PulseECGConfig(
        duration_s=2.0,
        state_file="StandardMale@0s.json",
        output_sampling_rate_hz=500.0
    )

    simulator = PulseECGSimulator(config)
    try:
        result = simulator.simulate()
        print(f"\nSimulation Result:")
        print(f"  Duration: {result.time_s[-1]:.2f}s")
        print(f"  Samples: {len(result.ecg_mv)}")
        print(f"  ECG range: [{result.ecg_mv.min():.4f}, {result.ecg_mv.max():.4f}] mV")
        print(f"  Heart Rate: {result.heart_rate_bpm.mean():.1f} bpm")
        print(f"  Blood Pressure: {result.systolic_pressure_mmhg.mean():.1f}/{result.diastolic_pressure_mmhg.mean():.1f} mmHg")
    finally:
        simulator.close()

    # Show example of custom patient configuration
    print("\n" + "=" * 60)
    print("EXAMPLE: Custom Patient Configuration")
    print("=" * 60)
    print("""
# Create a custom patient with specific parameters:
patient = PulsePatientConfig(
    name="MyCustomPatient",
    sex=Sex.MALE,
    age_yr=35.0,
    height_cm=185.0,
    weight_kg=80.0,
    body_fat_fraction=0.18,
    heart_rate_bpm=65.0,
    systolic_pressure_mmhg=120.0,
    diastolic_pressure_mmhg=80.0,
    respiration_rate_bpm=14.0
)

# Simulate with custom patient (takes ~2 minutes for stabilization):
result = simulate_ecg_custom_patient(
    patient=patient,
    duration_s=10.0,
    save_state=True,  # Save for faster subsequent use
    state_output_path="./states/MyCustomPatient@0s.json"
)

# For subsequent simulations, use the saved state (fast):
result = simulate_ecg_with_pulse(
    duration_s=10.0,
    state_file="MyCustomPatient@0s.json"
)
""")

    print("\nModule loaded successfully!")
