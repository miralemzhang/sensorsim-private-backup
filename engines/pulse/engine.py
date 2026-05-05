"""PulseSimEngine -- BaseEngine wrapper for Pulse Physiology Engine."""

import os
import sys
import warnings
from typing import Any
from pathlib import Path

import numpy as np

from engines.base import BaseEngine, SimulationResult
from engines.registry import EngineRegistry


def _ensure_pulse_env():
    """Ensure Pulse Python bindings are importable."""
    pulse_paths = [
        os.path.expanduser("~/physiology/src/python"),
        os.path.expanduser("~/physiology/builds/Innerbuild/src/python"),
        os.path.expanduser("~/physiology/builds/install/bin"),
    ]
    for p in pulse_paths:
        if p not in sys.path and os.path.isdir(p):
            sys.path.insert(0, p)


# Channel name -> SignalChannel enum mapping
CHANNEL_MAP = {
    "ecg_lead3": "ECG_LEAD3",
    "heart_rate": "HEART_RATE",
    "systolic_bp": "SYSTOLIC_BP",
    "diastolic_bp": "DIASTOLIC_BP",
    "spo2": "SPO2",
    "respiration_rate": "RESPIRATION_RATE",
    "tidal_volume": "TIDAL_VOLUME",
    "core_temperature": "CORE_TEMPERATURE",
}

# Condition type -> class name mapping
CONDITION_MAP = {
    "ChronicAnemia": "ChronicAnemia",
    "COPD": "ChronicObstructivePulmonaryDisease",
    "ChronicPericardialEffusion": "ChronicPericardialEffusion",
    "ChronicRenalStenosis": "ChronicRenalStenosis",
    "ChronicVentricularSystolicDysfunction": "ChronicVentricularSystolicDysfunction",
    "Dehydration": "Dehydration",
    "ImpairedAlveolarExchange": "ImpairedAlveolarExchange",
    "Pneumonia": "Pneumonia",
    "PulmonaryFibrosis": "PulmonaryFibrosis",
    "PulmonaryShunt": "PulmonaryShunt",
    "Sepsis": "Sepsis",
}

# Action type -> class name mapping
ACTION_MAP = {
    "Hemorrhage": "Hemorrhage",
    "Arrhythmia": "Arrhythmia",
    "Exercise": "Exercise",
    "AirwayObstruction": "AirwayObstruction",
    "Bronchoconstriction": "Bronchoconstriction",
    "TensionPneumothorax": "TensionPneumothorax",
    "AcuteStress": "AcuteStress",
    "SubstanceBolus": "SubstanceBolus",
    "SubstanceInfusion": "SubstanceInfusion",
    "AsthmaAttack": "AsthmaAttack",
    "BrainInjury": "BrainInjury",
    "NeedleDecompression": "NeedleDecompression",
    "Intubation": "Intubation",
    "PericardialEffusion": "PericardialEffusion",
    "ChestCompression": "ChestCompression",
    "SubstanceCompoundInfusion": "SubstanceCompoundInfusion",
}


def _translate_condition_kwargs(cls_name: str, kwargs: dict) -> dict:
    """Translate generic schema fields (e.g. 'severity') to actual dataclass fields.

    The PARAMETERS.json schema exposes a generic 'severity' field for all conditions,
    but many condition dataclasses use different parameter names. This function maps
    the generic field to the correct constructor argument(s) per condition type.
    """
    if "severity" not in kwargs:
        return kwargs

    severity = kwargs.pop("severity")
    remaining = dict(kwargs)

    if cls_name == "ChronicAnemia":
        remaining.setdefault("reduction_factor", severity)
    elif cls_name == "ChronicObstructivePulmonaryDisease":
        remaining.setdefault("bronchitis_severity", severity)
        remaining.setdefault("left_lung_emphysema_severity", severity)
        remaining.setdefault("right_lung_emphysema_severity", severity)
    elif cls_name == "ChronicPericardialEffusion":
        # severity 0-1 -> 0-1000 mL accumulated volume
        remaining.setdefault("accumulated_volume_mL", severity * 1000)
    elif cls_name == "ChronicRenalStenosis":
        remaining.setdefault("left_kidney_severity", severity)
        remaining.setdefault("right_kidney_severity", severity)
    elif cls_name == "ChronicVentricularSystolicDysfunction":
        pass  # no severity parameter on this condition
    elif cls_name == "Pneumonia":
        remaining.setdefault("left_lung_severity", severity)
        remaining.setdefault("right_lung_severity", severity)
    else:
        # Dehydration, ImpairedAlveolarExchange, PulmonaryFibrosis,
        # PulmonaryShunt, Sepsis -- all accept 'severity' directly
        remaining["severity"] = severity

    return remaining


def _build_condition(cond_dict: dict):
    """Build a condition object from a parameter dict."""
    from .pulse_conditions_actions import (
        ChronicAnemia, ChronicObstructivePulmonaryDisease,
        ChronicPericardialEffusion, ChronicRenalStenosis,
        ChronicVentricularSystolicDysfunction, Dehydration,
        ImpairedAlveolarExchange, Pneumonia, PulmonaryFibrosis,
        PulmonaryShunt, Sepsis,
    )
    cond_type = cond_dict.get("type", "")
    cls_name = CONDITION_MAP.get(cond_type)
    if not cls_name:
        raise ValueError(f"Unknown condition type: {cond_type}")

    classes = {
        "ChronicAnemia": ChronicAnemia,
        "ChronicObstructivePulmonaryDisease": ChronicObstructivePulmonaryDisease,
        "ChronicPericardialEffusion": ChronicPericardialEffusion,
        "ChronicRenalStenosis": ChronicRenalStenosis,
        "ChronicVentricularSystolicDysfunction": ChronicVentricularSystolicDysfunction,
        "Dehydration": Dehydration,
        "ImpairedAlveolarExchange": ImpairedAlveolarExchange,
        "Pneumonia": Pneumonia,
        "PulmonaryFibrosis": PulmonaryFibrosis,
        "PulmonaryShunt": PulmonaryShunt,
        "Sepsis": Sepsis,
    }

    cls = classes[cls_name]
    kwargs = {k: v for k, v in cond_dict.items() if k != "type"}
    kwargs = _translate_condition_kwargs(cls_name, kwargs)
    return cls(**kwargs)


def _build_action(action_dict: dict):
    """Build an action object from a parameter dict."""
    from .pulse_conditions_actions import (
        Hemorrhage, Arrhythmia, Exercise, AirwayObstruction,
        Bronchoconstriction, TensionPneumothorax, AcuteStress,
        SubstanceBolus, SubstanceInfusion, SubstanceCompoundInfusion,
        AsthmaAttack, BrainInjury,
        NeedleDecompression, Intubation, PericardialEffusion,
        ChestCompression,
    )
    action_type = action_dict.get("type", "")
    cls_name = ACTION_MAP.get(action_type)
    if not cls_name:
        raise ValueError(f"Unknown action type: {action_type}")

    classes = {
        "Hemorrhage": Hemorrhage,
        "Arrhythmia": Arrhythmia,
        "Exercise": Exercise,
        "AirwayObstruction": AirwayObstruction,
        "Bronchoconstriction": Bronchoconstriction,
        "TensionPneumothorax": TensionPneumothorax,
        "AcuteStress": AcuteStress,
        "SubstanceBolus": SubstanceBolus,
        "SubstanceInfusion": SubstanceInfusion,
        "AsthmaAttack": AsthmaAttack,
        "BrainInjury": BrainInjury,
        "NeedleDecompression": NeedleDecompression,
        "Intubation": Intubation,
        "PericardialEffusion": PericardialEffusion,
        "ChestCompression": ChestCompression,
        "SubstanceCompoundInfusion": SubstanceCompoundInfusion,
    }

    cls = classes[cls_name]
    kwargs = {k: v for k, v in action_dict.items() if k not in ("type", "time_s")}

    # Convert string values to enums for fields that require them
    from .pulse_conditions_actions import (
        HemorrhageCompartment, HemorrhageType, HeartRhythm,
        Side, BrainInjuryType,
        SubstanceAdminRoute, IntubationType, PneumothoraxType,
    )
    _ENUM_FIELDS = {
        "compartment": HemorrhageCompartment,
        "hemorrhage_type": HemorrhageType,
        "rhythm": HeartRhythm,
        "side": Side,
        "injury_type": BrainInjuryType,
        "admin_route": SubstanceAdminRoute,
        "intubation_type": IntubationType,
        "pneumothorax_type": PneumothoraxType,
    }
    for field, enum_cls in _ENUM_FIELDS.items():
        if field in kwargs and isinstance(kwargs[field], str):
            kwargs[field] = enum_cls(kwargs[field])

    return cls(**kwargs)


@EngineRegistry.register
class PulseSimEngine(BaseEngine):
    """Pulse Physiology Engine wrapper for multi-channel vital signs simulation."""

    @property
    def name(self) -> str:
        return "pulse"

    @property
    def version(self) -> str:
        return "0.2.0"

    @property
    def modality(self) -> str:
        return "ecg_vitals"

    @property
    def description(self) -> str:
        return "Pulse Physiology Engine -- physiologically accurate multi-channel vital signs"

    def simulate(self, params: dict[str, Any]) -> SimulationResult:
        """Run Pulse simulation with given parameters."""
        _ensure_pulse_env()

        from .pulse_physiology_simulator import (
            PulsePhysiologySimulator,
            PhysiologySimConfig,
            SignalChannel,
        )
        from .pulse_ecg_simulator import PulsePatientConfig, Sex, check_pulse_available
        from .pulse_conditions_actions import TimedAction

        # If Pulse C++ engine is not available, fall back to NeuroKit2
        if not check_pulse_available():
            return self._simulate_fallback(params)

        # Build channel list
        channel_names = params.get("channels", [ch.value for ch in SignalChannel])
        enabled_channels = []
        for ch_name in channel_names:
            enum_name = CHANNEL_MAP.get(ch_name, ch_name.upper())
            try:
                enabled_channels.append(SignalChannel[enum_name])
            except KeyError:
                warnings.warn(f"Unknown channel: {ch_name}, skipping")

        # Build patient config
        patient = PulsePatientConfig()
        if params.get("use_custom_patient", False):
            sex_str = params.get("sex", "Male")
            patient.sex = Sex.MALE if sex_str == "Male" else Sex.FEMALE
            if "name" in params:
                patient.name = params["name"]
            if "age" in params:
                patient.age_yr = params["age"]
            if "height_cm" in params:
                patient.height_cm = params["height_cm"]
            if "weight_kg" in params:
                patient.weight_kg = params["weight_kg"]
            if "body_fat_fraction" in params:
                patient.body_fat_fraction = params["body_fat_fraction"]
            if "heart_rate_bpm" in params:
                patient.heart_rate_bpm = params["heart_rate_bpm"]
            if "systolic_pressure_mmhg" in params:
                patient.systolic_pressure_mmhg = params["systolic_pressure_mmhg"]
            if "diastolic_pressure_mmhg" in params:
                patient.diastolic_pressure_mmhg = params["diastolic_pressure_mmhg"]
            if "respiration_rate" in params:
                patient.respiration_rate_bpm = params["respiration_rate"]
            if "blood_type" in params:
                patient.blood_type = params["blood_type"]
            # Advanced physiology params
            if "blood_volume_mL" in params:
                patient.blood_volume_mL = params["blood_volume_mL"]
            if "tidal_volume_mL" in params:
                patient.tidal_volume_mL = params["tidal_volume_mL"]
            if "total_lung_capacity_mL" in params:
                patient.total_lung_capacity_mL = params["total_lung_capacity_mL"]
            if "functional_residual_capacity_mL" in params:
                patient.functional_residual_capacity_mL = params["functional_residual_capacity_mL"]
            if "residual_volume_mL" in params:
                patient.residual_volume_mL = params["residual_volume_mL"]
            if "vital_capacity_mL" in params:
                patient.vital_capacity_mL = params["vital_capacity_mL"]
            if "alveoli_surface_area_m2" in params:
                patient.alveoli_surface_area_m2 = params["alveoli_surface_area_m2"]
            if "right_lung_ratio" in params:
                patient.right_lung_ratio = params["right_lung_ratio"]

        # Build conditions
        conditions = []
        for cond_dict in params.get("conditions", []):
            conditions.append(_build_condition(cond_dict))

        # Build timed actions
        timed_actions = []
        for action_dict in params.get("timed_actions", []):
            action_obj = _build_action(action_dict)
            timed_actions.append(TimedAction(
                time_s=action_dict.get("time_s", 0.0),
                action=action_obj,
            ))

        # Build config
        config = PhysiologySimConfig(
            patient=patient,
            duration_s=params.get("duration_s", 10.0),
            output_sampling_rate_hz=params.get("sampling_rate_hz", 50.0),
            enabled_channels=enabled_channels,
            state_file=params.get("state_file") if not params.get("use_custom_patient") else None,
            stabilization_time_s=params.get("stabilization_time_s", 120.0),
            conditions=conditions,
            timed_actions=timed_actions,
        )

        # Run simulation
        simulator = PulsePhysiologySimulator(config)
        try:
            result = simulator.simulate()
        finally:
            simulator.close()

        # Convert to SimulationResult
        return SimulationResult(
            signals=result.signals,
            time=result.time_s,
            metadata={
                "state_file": params.get("state_file"),
                "num_channels": len(enabled_channels),
            },
            patient_config=result.patient_config.to_dict() if hasattr(result.patient_config, 'to_dict') else {},
            simulation_config={
                "duration_s": params.get("duration_s", 10.0),
                "sampling_rate_hz": params.get("sampling_rate_hz", 50.0),
                "num_channels": len(enabled_channels),
                "channels": channel_names,
            },
            parameters_used=params,
            engine_name=self.name,
            engine_version=self.version,
        )

    def _simulate_fallback(self, params: dict[str, Any]) -> SimulationResult:
        """Fallback to NeuroKit2 ECG simulator when Pulse C++ is unavailable."""
        warnings.warn(
            "Pulse C++ engine not available. Using NeuroKit2 fallback "
            "(ECG only, no multi-channel physiology)."
        )
        from .ecg_simulator import ECGSimulator, ECGSimulatorConfig, PatientConfig, Sex

        duration_s = params.get("duration_s", 10.0)
        sampling_rate = params.get("sampling_rate_hz", 50.0)
        heart_rate = params.get("heart_rate_bpm", 72.0)
        sex_raw = str(params.get("sex", "Male")).strip().lower()
        sex = Sex.FEMALE if sex_raw.startswith("f") else Sex.MALE
        age = float(params.get("age_yr", params.get("age", 44.0)))
        bmi = float(params.get("body_mass_index", params.get("bmi", 22.0)))

        patient = PatientConfig(
            sex=sex,
            age_yr=age,
            body_mass_index=bmi,
            heart_rate_bpm=float(heart_rate),
        )
        config = ECGSimulatorConfig(
            duration_s=duration_s,
            sampling_rate_hz=float(sampling_rate),
            patient=patient,
        )
        ecg_sim = ECGSimulator(config)
        ecg_result = ecg_sim.simulate()

        signals = {"ecg_lead3": np.array(ecg_result.ecg_mv)}
        time_arr = np.array(ecg_result.time_s)

        return SimulationResult(
            signals=signals,
            time=time_arr,
            metadata={"fallback": True, "engine_backend": "neurokit2"},
            simulation_config={
                "duration_s": duration_s,
                "sampling_rate_hz": sampling_rate,
                "channels": ["ecg_lead3"],
                "fallback_mode": True,
            },
            parameters_used=params,
            engine_name=self.name,
            engine_version=self.version,
        )
