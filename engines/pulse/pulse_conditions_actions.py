#!/usr/bin/env python3
"""
Pulse Engine Conditions and Actions Support

This module provides Python dataclasses for configuring patient conditions
(pre-existing diseases) and actions (dynamic interventions) in Pulse Engine simulations.

Conditions are applied at initialization and affect the baseline physiology.
Actions are applied during simulation and dynamically modify physiology.

Author: SensorSim Project
"""

import os
import sys
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any, Union
from enum import Enum
from abc import ABC, abstractmethod

# Setup Pulse Engine paths
PULSE_SRC_PYTHON = os.path.expanduser("~/physiology/src/python")
PULSE_BUILD_PYTHON = os.path.expanduser("~/physiology/builds/Innerbuild/src/python")
PULSE_INSTALL_BIN = os.path.expanduser("~/physiology/builds/install/bin")

for p in [PULSE_SRC_PYTHON, PULSE_BUILD_PYTHON, PULSE_INSTALL_BIN]:
    if p not in sys.path:
        sys.path.insert(0, p)


# ============================================================================
# Enumerations
# ============================================================================

class HeartRhythm(Enum):
    """Heart rhythm types for arrhythmia action"""
    NORMAL_SINUS = "NormalSinus"
    SINUS_BRADYCARDIA = "SinusBradycardia"
    SINUS_TACHYCARDIA = "SinusTachycardia"
    SINUS_PULSELESS_ELECTRICAL_ACTIVITY = "SinusPulselessElectricalActivity"
    ASYSTOLE = "Asystole"
    COARSE_VENTRICULAR_FIBRILLATION = "CoarseVentricularFibrillation"
    FINE_VENTRICULAR_FIBRILLATION = "FineVentricularFibrillation"
    PULSELESS_VENTRICULAR_TACHYCARDIA = "PulselessVentricularTachycardia"
    STABLE_VENTRICULAR_TACHYCARDIA = "StableVentricularTachycardia"
    UNSTABLE_VENTRICULAR_TACHYCARDIA = "UnstableVentricularTachycardia"


class HemorrhageCompartment(Enum):
    """Body compartments for hemorrhage (matches eHemorrhage_Compartment)"""
    AORTA = "Aorta"
    BRAIN = "Brain"
    MUSCLE = "Muscle"
    LARGE_INTESTINE = "LargeIntestine"
    LEFT_ARM = "LeftArm"
    LEFT_KIDNEY = "LeftKidney"
    LEFT_LEG = "LeftLeg"
    LIVER = "Liver"
    RIGHT_ARM = "RightArm"
    RIGHT_KIDNEY = "RightKidney"
    RIGHT_LEG = "RightLeg"
    SKIN = "Skin"
    SMALL_INTESTINE = "SmallIntestine"
    SPLANCHNIC = "Splanchnic"
    SPLEEN = "Spleen"
    VENA_CAVA = "VenaCava"


class HemorrhageType(Enum):
    """Type of hemorrhage"""
    EXTERNAL = "External"
    INTERNAL = "Internal"


class Side(Enum):
    """Left or right side"""
    LEFT = "Left"
    RIGHT = "Right"


class PneumothoraxType(Enum):
    """Type of pneumothorax"""
    OPEN = "Open"
    CLOSED = "Closed"


class IntubationType(Enum):
    """Type of intubation"""
    TRACHEAL = "Tracheal"
    ESOPHAGEAL = "Esophageal"
    RIGHT_MAINSTEM = "RightMainstem"
    LEFT_MAINSTEM = "LeftMainstem"


class BrainInjuryType(Enum):
    """Type of brain injury"""
    DIFFUSE = "Diffuse"
    LEFT_FOCAL = "LeftFocal"
    RIGHT_FOCAL = "RightFocal"


class SubstanceAdminRoute(Enum):
    """Route of substance administration (matches eSubstance_Administration)"""
    INTRAVENOUS = "Intravenous"
    EPIDURAL = "Epidural"
    INTRAOSSEOUS = "Intraosseous"
    INTRAARTERIAL = "Intraarterial"
    INTRACARDIAC = "Intracardiac"
    INTRACEREBRAL = "Intracerebral"
    INTRACEREBROVENTRICULAR = "Intracerebroventricular"
    INTRADERMAL = "Intradermal"
    INTRAMUSCULAR = "Intramuscular"
    SUBCUTANEOUS = "Subcutaneous"


class LungCompartment(Enum):
    """Lung compartments for conditions affecting specific lung areas"""
    LEFT_LUNG = "LeftLung"
    RIGHT_LUNG = "RightLung"


# ============================================================================
# Base Classes
# ============================================================================

@dataclass
class BaseCondition(ABC):
    """Base class for all patient conditions"""
    comment: Optional[str] = None

    @abstractmethod
    def to_pulse(self, condition_manager):
        """Apply this condition to a Pulse SEConditionManager"""
        pass


@dataclass
class BaseAction(ABC):
    """Base class for all patient actions"""
    comment: Optional[str] = None

    @abstractmethod
    def to_pulse(self):
        """Convert to Pulse SE action object"""
        pass


# ============================================================================
# PATIENT CONDITIONS (Pre-existing diseases applied at initialization)
# ============================================================================

@dataclass
class ChronicAnemia(BaseCondition):
    """
    Chronic anemia condition.
    Reduces the oxygen-carrying capacity of blood.

    Args:
        reduction_factor: Hemoglobin reduction (0.0-1.0), e.g., 0.3 = 30% reduction
    """
    reduction_factor: float = 0.3  # 0.0-1.0

    def to_pulse(self, condition_manager):
        anemia = condition_manager.get_chronic_anemia()
        anemia.get_reduction_factor().set_value(self.reduction_factor)
        if self.comment:
            anemia.set_comment(self.comment)


@dataclass
class ChronicObstructivePulmonaryDisease(BaseCondition):
    """
    COPD condition with bronchitis and emphysema components.

    Args:
        bronchitis_severity: Severity of bronchitis (0.0-1.0)
        left_lung_emphysema_severity: Emphysema severity in left lung (0.0-1.0)
        right_lung_emphysema_severity: Emphysema severity in right lung (0.0-1.0)
    """
    bronchitis_severity: float = 0.5
    left_lung_emphysema_severity: float = 0.5
    right_lung_emphysema_severity: float = 0.5

    def to_pulse(self, condition_manager):
        from pulse.cdm.physiology import eLungCompartment
        copd = condition_manager.get_chronic_obstructive_pulmonary_disease()
        copd.get_bronchitis_severity().set_value(self.bronchitis_severity)
        copd.get_emphysema_severity(eLungCompartment.LeftLung).set_value(self.left_lung_emphysema_severity)
        copd.get_emphysema_severity(eLungCompartment.RightLung).set_value(self.right_lung_emphysema_severity)
        if self.comment:
            copd.set_comment(self.comment)


@dataclass
class ChronicPericardialEffusion(BaseCondition):
    """
    Chronic pericardial effusion (fluid around the heart).

    Args:
        accumulated_volume_mL: Volume of fluid accumulated (mL)
    """
    accumulated_volume_mL: float = 500.0

    def to_pulse(self, condition_manager):
        from pulse.cdm.scalars import VolumeUnit
        effusion = condition_manager.get_chronic_pericardial_effusion()
        effusion.get_accumulated_volume().set_value(self.accumulated_volume_mL, VolumeUnit.mL)
        if self.comment:
            effusion.set_comment(self.comment)


@dataclass
class ChronicRenalStenosis(BaseCondition):
    """
    Chronic renal artery stenosis.

    Args:
        left_kidney_severity: Stenosis severity in left kidney (0.0-1.0)
        right_kidney_severity: Stenosis severity in right kidney (0.0-1.0)
    """
    left_kidney_severity: float = 0.5
    right_kidney_severity: float = 0.5

    def to_pulse(self, condition_manager):
        stenosis = condition_manager.get_chronic_renal_stenosis()
        stenosis.get_left_kidney_severity().set_value(self.left_kidney_severity)
        stenosis.get_right_kidney_severity().set_value(self.right_kidney_severity)
        if self.comment:
            stenosis.set_comment(self.comment)


@dataclass
class ChronicVentricularSystolicDysfunction(BaseCondition):
    """
    Chronic ventricular systolic dysfunction (heart failure).
    No additional parameters required.
    """

    def to_pulse(self, condition_manager):
        cvsd = condition_manager.get_chronic_ventricular_systolic_dysfunction()
        if self.comment:
            cvsd.set_comment(self.comment)


@dataclass
class Dehydration(BaseCondition):
    """
    Dehydration condition.

    Args:
        severity: Dehydration severity (0.0-1.0)
    """
    severity: float = 0.5

    def to_pulse(self, condition_manager):
        dehydration = condition_manager.get_dehydration()
        dehydration.get_severity().set_value(self.severity)
        if self.comment:
            dehydration.set_comment(self.comment)


@dataclass
class ImpairedAlveolarExchange(BaseCondition):
    """
    Impaired alveolar gas exchange.

    Args:
        severity: Overall severity (0.0-1.0). Routed to ``impaired_fraction``
            inside ``to_pulse`` to avoid a Pulse SDK serializer bug — see note.
        impaired_fraction: Fraction of alveoli impaired (0.0-1.0). Takes
            precedence over ``severity`` when both are provided.
    """
    severity: Optional[float] = 0.5
    impaired_fraction: Optional[float] = None

    def to_pulse(self, condition_manager):
        iae = condition_manager.get_impaired_alveolar_exchange()
        # Pulse SDK bug: pulse/cdm/io/patient_conditions.py:118 calls
        # serialize_scalar_area_to_bind(get_severity(), dst.Severity), but
        # Severity is Scalar0To1 (not ScalarArea), causing
        # ``AttributeError: ScalarArea`` at engine init. SEImpairedAlveolarExchange
        # treats severity / impaired_fraction interchangeably (is_valid() = OR
        # of all three fields), so route severity → impaired_fraction whenever
        # impaired_fraction is unset.
        fraction = self.impaired_fraction
        if fraction is None and self.severity is not None:
            fraction = self.severity
        if fraction is not None:
            iae.get_impaired_fraction().set_value(fraction)
        if self.comment:
            iae.set_comment(self.comment)


@dataclass
class Pneumonia(BaseCondition):
    """
    Pneumonia affecting specific lung compartments.

    Args:
        left_lung_severity: Severity in left lung (0.0-1.0)
        right_lung_severity: Severity in right lung (0.0-1.0)
    """
    left_lung_severity: float = 0.5
    right_lung_severity: float = 0.5

    def to_pulse(self, condition_manager):
        from pulse.cdm.physiology import eLungCompartment
        pneumonia = condition_manager.get_pneumonia()
        pneumonia.get_severity(eLungCompartment.LeftLung).set_value(self.left_lung_severity)
        pneumonia.get_severity(eLungCompartment.RightLung).set_value(self.right_lung_severity)
        if self.comment:
            pneumonia.set_comment(self.comment)


@dataclass
class PulmonaryFibrosis(BaseCondition):
    """
    Pulmonary fibrosis condition.

    Args:
        severity: Fibrosis severity (0.0-1.0)
    """
    severity: float = 0.5

    def to_pulse(self, condition_manager):
        fibrosis = condition_manager.get_pulmonary_fibrosis()
        fibrosis.get_severity().set_value(self.severity)
        if self.comment:
            fibrosis.set_comment(self.comment)


@dataclass
class PulmonaryShunt(BaseCondition):
    """
    Pulmonary shunt (blood bypassing alveoli).

    Args:
        severity: Shunt severity (0.0-1.0)
    """
    severity: float = 0.5

    def to_pulse(self, condition_manager):
        shunt = condition_manager.get_pulmonary_shunt()
        shunt.get_severity().set_value(self.severity)
        if self.comment:
            shunt.set_comment(self.comment)


@dataclass
class Sepsis(BaseCondition):
    """
    Sepsis condition.

    Args:
        severity: Sepsis severity (0.0-1.0)
    """
    severity: float = 0.5

    def to_pulse(self, condition_manager):
        sepsis = condition_manager.get_sepsis()
        sepsis.get_severity().set_value(self.severity)
        if self.comment:
            sepsis.set_comment(self.comment)


# ============================================================================
# PATIENT ACTIONS (Dynamic interventions during simulation)
# ============================================================================

@dataclass
class Arrhythmia(BaseAction):
    """
    Change heart rhythm.

    Args:
        rhythm: Target heart rhythm
    """
    rhythm: HeartRhythm = HeartRhythm.NORMAL_SINUS

    def to_pulse(self):
        from pulse.cdm.patient_actions import SEArrhythmia, eHeartRhythm
        action = SEArrhythmia()
        rhythm_map = {
            HeartRhythm.NORMAL_SINUS: eHeartRhythm.NormalSinus,
            HeartRhythm.SINUS_BRADYCARDIA: eHeartRhythm.SinusBradycardia,
            HeartRhythm.SINUS_TACHYCARDIA: eHeartRhythm.SinusTachycardia,
            HeartRhythm.SINUS_PULSELESS_ELECTRICAL_ACTIVITY: eHeartRhythm.SinusPulselessElectricalActivity,
            HeartRhythm.ASYSTOLE: eHeartRhythm.Asystole,
            HeartRhythm.COARSE_VENTRICULAR_FIBRILLATION: eHeartRhythm.CoarseVentricularFibrillation,
            HeartRhythm.FINE_VENTRICULAR_FIBRILLATION: eHeartRhythm.FineVentricularFibrillation,
            HeartRhythm.PULSELESS_VENTRICULAR_TACHYCARDIA: eHeartRhythm.PulselessVentricularTachycardia,
            HeartRhythm.STABLE_VENTRICULAR_TACHYCARDIA: eHeartRhythm.StableVentricularTachycardia,
            HeartRhythm.UNSTABLE_VENTRICULAR_TACHYCARDIA: eHeartRhythm.UnstableVentricularTachycardia,
        }
        action.set_rhythm(rhythm_map[self.rhythm])
        if self.comment:
            action.set_comment(self.comment)
        return action


@dataclass
class Hemorrhage(BaseAction):
    """
    Hemorrhage (bleeding) action.

    Args:
        compartment: Body compartment where bleeding occurs
        severity: Bleeding severity (0.0-1.0), OR
        flow_rate_mL_per_min: Explicit flow rate in mL/min
        hemorrhage_type: External or internal bleeding
    """
    compartment: HemorrhageCompartment = HemorrhageCompartment.RIGHT_LEG
    severity: Optional[float] = 0.5
    flow_rate_mL_per_min: Optional[float] = None
    hemorrhage_type: HemorrhageType = HemorrhageType.EXTERNAL

    def to_pulse(self):
        from pulse.cdm.patient_actions import SEHemorrhage, eHemorrhage_Compartment, eHemorrhage_Type
        from pulse.cdm.scalars import VolumePerTimeUnit
        action = SEHemorrhage()

        # Map compartment (matches eHemorrhage_Compartment)
        compartment_map = {
            HemorrhageCompartment.AORTA: eHemorrhage_Compartment.Aorta,
            HemorrhageCompartment.BRAIN: eHemorrhage_Compartment.Brain,
            HemorrhageCompartment.MUSCLE: eHemorrhage_Compartment.Muscle,
            HemorrhageCompartment.LARGE_INTESTINE: eHemorrhage_Compartment.LargeIntestine,
            HemorrhageCompartment.LEFT_ARM: eHemorrhage_Compartment.LeftArm,
            HemorrhageCompartment.LEFT_KIDNEY: eHemorrhage_Compartment.LeftKidney,
            HemorrhageCompartment.LEFT_LEG: eHemorrhage_Compartment.LeftLeg,
            HemorrhageCompartment.LIVER: eHemorrhage_Compartment.Liver,
            HemorrhageCompartment.RIGHT_ARM: eHemorrhage_Compartment.RightArm,
            HemorrhageCompartment.RIGHT_KIDNEY: eHemorrhage_Compartment.RightKidney,
            HemorrhageCompartment.RIGHT_LEG: eHemorrhage_Compartment.RightLeg,
            HemorrhageCompartment.SKIN: eHemorrhage_Compartment.Skin,
            HemorrhageCompartment.SMALL_INTESTINE: eHemorrhage_Compartment.SmallIntestine,
            HemorrhageCompartment.SPLANCHNIC: eHemorrhage_Compartment.Splanchnic,
            HemorrhageCompartment.SPLEEN: eHemorrhage_Compartment.Spleen,
            HemorrhageCompartment.VENA_CAVA: eHemorrhage_Compartment.VenaCava,
        }
        action.set_compartment(compartment_map[self.compartment])

        # Map type
        type_map = {
            HemorrhageType.EXTERNAL: eHemorrhage_Type.External,
            HemorrhageType.INTERNAL: eHemorrhage_Type.Internal,
        }
        action.set_type(type_map[self.hemorrhage_type])

        if self.flow_rate_mL_per_min is not None:
            action.get_flow_rate().set_value(self.flow_rate_mL_per_min, VolumePerTimeUnit.mL_Per_min)
        elif self.severity is not None:
            action.get_severity().set_value(self.severity)

        if self.comment:
            action.set_comment(self.comment)
        return action


@dataclass
class AirwayObstruction(BaseAction):
    """
    Airway obstruction action.

    Args:
        severity: Obstruction severity (0.0-1.0)
    """
    severity: float = 0.5

    def to_pulse(self):
        from pulse.cdm.patient_actions import SEAirwayObstruction
        action = SEAirwayObstruction()
        action.get_severity().set_value(self.severity)
        if self.comment:
            action.set_comment(self.comment)
        return action


@dataclass
class Bronchoconstriction(BaseAction):
    """
    Bronchoconstriction action.

    Args:
        severity: Constriction severity (0.0-1.0)
    """
    severity: float = 0.5

    def to_pulse(self):
        from pulse.cdm.patient_actions import SEBronchoconstriction
        action = SEBronchoconstriction()
        action.get_severity().set_value(self.severity)
        if self.comment:
            action.set_comment(self.comment)
        return action


@dataclass
class TensionPneumothorax(BaseAction):
    """
    Tension pneumothorax action.

    Args:
        side: Left or right side
        pneumothorax_type: Open or closed
        severity: Severity (0.0-1.0)
    """
    side: Side = Side.LEFT
    pneumothorax_type: PneumothoraxType = PneumothoraxType.CLOSED
    severity: float = 0.5

    def to_pulse(self):
        from pulse.cdm.patient_actions import SETensionPneumothorax
        from pulse.cdm.engine import eSide
        action = SETensionPneumothorax()
        side_map = {Side.LEFT: eSide.Left, Side.RIGHT: eSide.Right}
        action.set_side(side_map[self.side])
        # Note: type mapping would need eGate or similar
        action.get_severity().set_value(self.severity)
        if self.comment:
            action.set_comment(self.comment)
        return action


@dataclass
class NeedleDecompression(BaseAction):
    """
    Needle decompression for pneumothorax treatment.

    Args:
        side: Left or right side
        state: On (active) or Off
    """
    side: Side = Side.LEFT
    state_on: bool = True

    def to_pulse(self):
        from pulse.cdm.patient_actions import SENeedleDecompression
        from pulse.cdm.engine import eSide, eSwitch
        action = SENeedleDecompression()
        side_map = {Side.LEFT: eSide.Left, Side.RIGHT: eSide.Right}
        action.set_side(side_map[self.side])
        action.set_state(eSwitch.On if self.state_on else eSwitch.Off)
        if self.comment:
            action.set_comment(self.comment)
        return action


@dataclass
class Intubation(BaseAction):
    """
    Intubation action.

    Args:
        intubation_type: Type of intubation
    """
    intubation_type: IntubationType = IntubationType.TRACHEAL

    def to_pulse(self):
        from pulse.cdm.patient_actions import SEIntubation, eIntubationType
        action = SEIntubation()
        type_map = {
            IntubationType.TRACHEAL: eIntubationType.Tracheal,
            IntubationType.ESOPHAGEAL: eIntubationType.Esophageal,
            IntubationType.RIGHT_MAINSTEM: eIntubationType.RightMainstem,
            IntubationType.LEFT_MAINSTEM: eIntubationType.LeftMainstem,
        }
        action.set_type(type_map[self.intubation_type])
        if self.comment:
            action.set_comment(self.comment)
        return action


@dataclass
class AsthmaAttack(BaseAction):
    """
    Asthma attack action.

    Args:
        severity: Attack severity (0.0-1.0)
    """
    severity: float = 0.5

    def to_pulse(self):
        from pulse.cdm.patient_actions import SEAsthmaAttack
        action = SEAsthmaAttack()
        action.get_severity().set_value(self.severity)
        if self.comment:
            action.set_comment(self.comment)
        return action


@dataclass
class BrainInjury(BaseAction):
    """
    Brain injury action.

    Args:
        severity: Injury severity (0.0-1.0)
        injury_type: Type of brain injury
    """
    severity: float = 0.5
    injury_type: BrainInjuryType = BrainInjuryType.DIFFUSE

    def to_pulse(self):
        from pulse.cdm.patient_actions import SEBrainInjury, eBrainInjuryType
        action = SEBrainInjury()
        action.get_severity().set_value(self.severity)
        type_map = {
            BrainInjuryType.DIFFUSE: eBrainInjuryType.Diffuse,
            BrainInjuryType.LEFT_FOCAL: eBrainInjuryType.LeftFocal,
            BrainInjuryType.RIGHT_FOCAL: eBrainInjuryType.RightFocal,
        }
        action.set_injury_type(type_map[self.injury_type])
        if self.comment:
            action.set_comment(self.comment)
        return action


@dataclass
class AcuteStress(BaseAction):
    """
    Acute stress response action.

    Args:
        severity: Stress severity (0.0-1.0)
    """
    severity: float = 0.5

    def to_pulse(self):
        from pulse.cdm.patient_actions import SEAcuteStress
        action = SEAcuteStress()
        action.get_severity().set_value(self.severity)
        if self.comment:
            action.set_comment(self.comment)
        return action


@dataclass
class Exercise(BaseAction):
    """
    Exercise action.

    Args:
        intensity: Exercise intensity (0.0-1.0)
    """
    intensity: float = 0.5

    def to_pulse(self):
        from pulse.cdm.patient_actions import SEExercise
        action = SEExercise()
        action.get_intensity().set_value(self.intensity)
        if self.comment:
            action.set_comment(self.comment)
        return action


@dataclass
class SubstanceBolus(BaseAction):
    """
    Substance bolus (single dose) administration.

    Args:
        substance: Drug name (e.g., "Epinephrine", "Morphine")
        dose_mL: Dose volume in mL
        concentration_mg_per_mL: Drug concentration in mg/mL
        admin_route: Administration route
    """
    substance: str = "Epinephrine"
    dose_mL: float = 1.0
    concentration_mg_per_mL: float = 1.0
    admin_route: SubstanceAdminRoute = SubstanceAdminRoute.INTRAVENOUS

    def to_pulse(self):
        from pulse.cdm.patient_actions import SESubstanceBolus, eSubstance_Administration
        from pulse.cdm.scalars import VolumeUnit, MassPerVolumeUnit
        _check_substance_installed(self.substance)
        action = SESubstanceBolus()
        action.set_substance(self.substance)
        action.get_dose().set_value(self.dose_mL, VolumeUnit.mL)
        action.get_concentration().set_value(self.concentration_mg_per_mL, MassPerVolumeUnit.mg_Per_mL)
        route_map = {
            SubstanceAdminRoute.INTRAVENOUS: eSubstance_Administration.Intravenous,
            SubstanceAdminRoute.EPIDURAL: eSubstance_Administration.Epidural,
            SubstanceAdminRoute.INTRAOSSEOUS: eSubstance_Administration.Intraosseous,
            SubstanceAdminRoute.INTRAARTERIAL: eSubstance_Administration.Intraarterial,
            SubstanceAdminRoute.INTRACARDIAC: eSubstance_Administration.Intracardiac,
            SubstanceAdminRoute.INTRACEREBRAL: eSubstance_Administration.Intracerebral,
            SubstanceAdminRoute.INTRACEREBROVENTRICULAR: eSubstance_Administration.Intracerebroventricular,
            SubstanceAdminRoute.INTRADERMAL: eSubstance_Administration.Intradermal,
            SubstanceAdminRoute.INTRAMUSCULAR: eSubstance_Administration.Intramuscular,
            SubstanceAdminRoute.SUBCUTANEOUS: eSubstance_Administration.Subcutaneous,
        }
        chosen = route_map[self.admin_route]
        # Pulse SDK bug: eSubstance_Administration.Intravenous is declared
        # `Intravenous = 0,` (trailing comma), so its .value is the tuple (0,)
        # and the protobuf serializer at pulse/cdm/io/patient_actions.py:455
        # crashes. Substitute a shim exposing .value = 0 (int).
        if self.admin_route == SubstanceAdminRoute.INTRAVENOUS:
            class _IntravenousRouteShim:
                value = 0
                name = "Intravenous"
            chosen = _IntravenousRouteShim()
        action.set_admin_route(chosen)
        if self.comment:
            action.set_comment(self.comment)
        return action


@dataclass
class SubstanceInfusion(BaseAction):
    """
    Continuous substance infusion.

    Args:
        substance: Drug name
        concentration_mg_per_mL: Drug concentration
        rate_mL_per_min: Infusion rate
    """
    substance: str = "Saline"
    concentration_mg_per_mL: float = 0.0
    rate_mL_per_min: float = 100.0

    def to_pulse(self):
        from pulse.cdm.patient_actions import SESubstanceInfusion
        from pulse.cdm.scalars import VolumePerTimeUnit, MassPerVolumeUnit
        _check_substance_installed(self.substance)
        action = SESubstanceInfusion()
        action.set_substance(self.substance)
        action.get_concentration().set_value(self.concentration_mg_per_mL, MassPerVolumeUnit.mg_Per_mL)
        action.get_rate().set_value(self.rate_mL_per_min, VolumePerTimeUnit.mL_Per_min)
        if self.comment:
            action.set_comment(self.comment)
        return action


@dataclass
class SubstanceCompoundInfusion(BaseAction):
    """
    Compound substance infusion (e.g., blood, saline, Ringer's).

    Args:
        compound: Compound name ("Saline", "Blood", "RingersLactate")
        bag_volume_mL: Total bag volume
        rate_mL_per_min: Infusion rate
    """
    compound: str = "Saline"
    bag_volume_mL: float = 500.0
    rate_mL_per_min: float = 100.0

    def to_pulse(self):
        from pulse.cdm.patient_actions import SESubstanceCompoundInfusion
        from pulse.cdm.scalars import VolumeUnit, VolumePerTimeUnit
        _check_compound_installed(self.compound)
        action = SESubstanceCompoundInfusion()
        action.set_compound(self.compound)
        action.get_bag_volume().set_value(self.bag_volume_mL, VolumeUnit.mL)
        action.get_rate().set_value(self.rate_mL_per_min, VolumePerTimeUnit.mL_Per_min)
        if self.comment:
            action.set_comment(self.comment)
        return action


@dataclass
class PericardialEffusion(BaseAction):
    """
    Pericardial effusion action (fluid accumulation around heart).

    Args:
        effusion_rate_mL_per_min: Rate of fluid accumulation
    """
    effusion_rate_mL_per_min: float = 10.0

    def to_pulse(self):
        from pulse.cdm.patient_actions import SEPericardialEffusion
        from pulse.cdm.scalars import VolumePerTimeUnit
        action = SEPericardialEffusion()
        action.get_effusion_rate().set_value(self.effusion_rate_mL_per_min, VolumePerTimeUnit.mL_Per_min)
        if self.comment:
            action.set_comment(self.comment)
        return action


@dataclass
class ChestCompression(BaseAction):
    """
    CPR chest compression action.

    Args:
        depth_cm: Compression depth in cm
        compression_period_s: Time for one compression cycle in seconds
    """
    depth_cm: float = 5.0
    compression_period_s: float = 0.5

    def to_pulse(self):
        from pulse.cdm.patient_actions import SEChestCompression
        from pulse.cdm.scalars import LengthUnit, TimeUnit
        action = SEChestCompression()
        action.get_depth().set_value(self.depth_cm, LengthUnit.cm)
        action.get_compression_period().set_value(self.compression_period_s, TimeUnit.s)
        if self.comment:
            action.set_comment(self.comment)
        return action


# ============================================================================
# Timed Action (for scheduling actions during simulation)
# ============================================================================

@dataclass
class TimedAction:
    """
    Action scheduled to occur at a specific time during simulation.

    Args:
        time_s: Time in seconds when action should be applied
        action: The action to apply
        duration_s: Optional duration for the action (if applicable)
    """
    time_s: float
    action: BaseAction
    duration_s: Optional[float] = None


# ============================================================================
# Helper functions
# ============================================================================

def apply_conditions(patient_config, conditions: List[BaseCondition]):
    """
    Apply a list of conditions to a patient configuration.

    Args:
        patient_config: SEPatientConfiguration object
        conditions: List of condition objects
    """
    condition_manager = patient_config.get_conditions()
    for condition in conditions:
        condition.to_pulse(condition_manager)


def process_action(engine, action: BaseAction):
    """
    Process an action on the Pulse Engine.

    Args:
        engine: PulseEngine instance
        action: Action object to process
    """
    pulse_action = action.to_pulse()
    engine.process_action(pulse_action)


# ============================================================================
# Available substances list — MUST match install/bin/substances/ on disk.
# Pulse C++ SIGSEGVs (after printing "Unknown substance X") when given a name
# that isn't installed; do not add unverified entries.
# ============================================================================

AVAILABLE_SUBSTANCES = [
    "Albuterol",
    "Epinephrine",
    "Fentanyl",
    "Furosemide",
    "Ketamine",
    "Midazolam",
    "Morphine",
    "Naloxone",
    "Norepinephrine",
    "Phenylephrine",
    "Pralidoxime",
    "Prednisone",
    "Propofol",
    "Rocuronium",
    "Succinylcholine",
]

# install/bin/substances/compounds/ on disk: Blood, PackedRBC, Saline, Sweat.
# Sweat is not a clinical infusion compound; PackedRBC is a transfusion product.
# Keep only the two infusion-relevant ones.
AVAILABLE_COMPOUNDS = [
    "Blood",
    "Saline",
]


def _check_substance_installed(name: str) -> None:
    """Raise ValueError if ``name`` isn't an installed Pulse substance.

    Pulse C++ segfaults when given an unknown substance/compound (after
    printing "Unknown substance X"), so we must reject in Python before
    crossing the boundary. Cheap path-existence check; fail-open if the
    install dir is unexpectedly absent (rare, environment-specific).
    """
    if name in AVAILABLE_SUBSTANCES:
        return
    sub_dir = os.path.join(PULSE_INSTALL_BIN, "substances")
    if not os.path.isdir(sub_dir):
        return
    path = os.path.join(sub_dir, f"{name}.json")
    if not os.path.isfile(path):
        raise ValueError(
            f"Unknown Pulse substance {name!r}: not in AVAILABLE_SUBSTANCES "
            f"and {path} does not exist. Pulse C++ would segfault on this; "
            f"available: {sorted(AVAILABLE_SUBSTANCES)}"
        )


def _check_compound_installed(name: str) -> None:
    """Raise ValueError if ``name`` isn't an installed Pulse compound."""
    if name in AVAILABLE_COMPOUNDS:
        return
    comp_dir = os.path.join(PULSE_INSTALL_BIN, "substances", "compounds")
    if not os.path.isdir(comp_dir):
        return
    path = os.path.join(comp_dir, f"{name}.json")
    if not os.path.isfile(path):
        raise ValueError(
            f"Unknown Pulse compound {name!r}: not in AVAILABLE_COMPOUNDS "
            f"and {path} does not exist. Pulse C++ would segfault on this; "
            f"available: {sorted(AVAILABLE_COMPOUNDS)}"
        )
