"""
ECG Simulator using Pulse Physiology Engine

This module provides ECG signal simulation capabilities.
It supports two modes:
1. Real Pulse Engine (requires compiled PyPulse module)
2. Synthetic mode using NeuroKit2 (fallback when Pulse is not available)

Author: SensorSim Project
"""

import os
import sys
import numpy as np
from dataclasses import dataclass, field
from typing import Optional, Dict, List, Tuple, Any, Union
from enum import Enum
import warnings
import json
from pathlib import Path


# Setup Pulse Engine paths
def _setup_pulse_paths():
    """Setup PYTHONPATH for Pulse Engine"""
    paths_to_add = [
        os.path.expanduser("~/physiology/src/src/python"),
        os.path.expanduser("~/physiology/builds/Innerbuild/src/python"),
        os.path.expanduser("~/physiology/builds/install/bin"),
    ]
    for p in paths_to_add:
        if os.path.exists(p) and p not in sys.path:
            sys.path.insert(0, p)

# Setup Pulse paths on module import
_setup_pulse_paths()


class SimulationMode(Enum):
    """Simulation mode enumeration"""
    PULSE_ENGINE = "pulse_engine"
    SYNTHETIC = "synthetic"


class HeartRhythm(Enum):
    """Available heart rhythm types"""
    NORMAL_SINUS = "NormalSinus"
    SINUS_TACHYCARDIA = "SinusTachycardia"
    SINUS_BRADYCARDIA = "SinusBradycardia"
    ASYSTOLE = "Asystole"
    COARSE_VENTRICULAR_FIBRILLATION = "CoarseVentricularFibrillation"
    FINE_VENTRICULAR_FIBRILLATION = "FineVentricularFibrillation"
    PULSELESS_ELECTRICAL_ACTIVITY = "PulselessElectricalActivity"
    PULSELESS_VENTRICULAR_TACHYCARDIA = "PulselessVentricularTachycardia"


class Sex(Enum):
    """Patient sex"""
    MALE = "Male"
    FEMALE = "Female"


@dataclass
class PatientConfig:
    """Patient configuration parameters"""
    # Required
    sex: Sex = Sex.MALE

    # Demographics (optional with defaults)
    name: str = "StandardPatient"
    age_yr: float = 44.0  # Range: 18-65
    height_cm: float = 177.0  # Male: 163-190, Female: 151-175.5
    weight_kg: Optional[float] = None  # Calculated from BMI if not provided
    body_mass_index: float = 22.0  # Range: 16-30
    body_fat_fraction: Optional[float] = None  # Male: 0.02-0.25, Female: 0.10-0.32

    # Cardiovascular baseline
    heart_rate_bpm: float = 72.0  # Range: 50-110
    systolic_pressure_mmhg: float = 114.0  # Range: 90-120
    diastolic_pressure_mmhg: float = 73.5  # Range: 60-80

    # Respiratory baseline
    respiration_rate_bpm: float = 12.0  # Range: 8-20

    def __post_init__(self):
        """Validate and set derived values"""
        # Calculate weight from BMI if not provided
        if self.weight_kg is None:
            height_m = self.height_cm / 100.0
            self.weight_kg = self.body_mass_index * (height_m ** 2)

        # Set default body fat fraction based on sex
        if self.body_fat_fraction is None:
            self.body_fat_fraction = 0.21 if self.sex == Sex.MALE else 0.28

    def validate(self) -> List[str]:
        """Validate parameters and return list of warnings"""
        warnings_list = []

        if not 18 <= self.age_yr <= 65:
            warnings_list.append(f"Age {self.age_yr} outside supported range (18-65)")

        if not 16 <= self.body_mass_index <= 30:
            warnings_list.append(f"BMI {self.body_mass_index} outside supported range (16-30)")

        if not 50 <= self.heart_rate_bpm <= 110:
            warnings_list.append(f"Heart rate {self.heart_rate_bpm} outside supported range (50-110)")

        if not 90 <= self.systolic_pressure_mmhg <= 120:
            warnings_list.append(f"Systolic pressure {self.systolic_pressure_mmhg} outside supported range (90-120)")

        if not 60 <= self.diastolic_pressure_mmhg <= 80:
            warnings_list.append(f"Diastolic pressure {self.diastolic_pressure_mmhg} outside supported range (60-80)")

        return warnings_list

    def to_pulse_config(self) -> Dict[str, Any]:
        """Convert to Pulse Engine patient configuration format"""
        return {
            "Name": self.name,
            "Sex": self.sex.value,
            "Age": {"Value": self.age_yr, "Unit": "yr"},
            "Height": {"Value": self.height_cm, "Unit": "cm"},
            "Weight": {"Value": self.weight_kg, "Unit": "kg"},
            "BodyFatFraction": {"Value": self.body_fat_fraction, "Unit": ""},
            "HeartRateBaseline": {"Value": self.heart_rate_bpm, "Unit": "1/min"},
            "SystolicArterialPressureBaseline": {"Value": self.systolic_pressure_mmhg, "Unit": "mmHg"},
            "DiastolicArterialPressureBaseline": {"Value": self.diastolic_pressure_mmhg, "Unit": "mmHg"},
            "RespirationRateBaseline": {"Value": self.respiration_rate_bpm, "Unit": "1/min"}
        }


@dataclass
class ECGSimulatorConfig:
    """ECG Simulator configuration"""
    # Patient configuration
    patient: PatientConfig = field(default_factory=PatientConfig)

    # Simulation parameters
    duration_s: float = 10.0  # Simulation duration in seconds
    sampling_rate_hz: float = 500.0  # Output sampling rate (will be interpolated from 50Hz)

    # Pulse Engine specific
    state_file: Optional[str] = None  # Path to pre-generated state file
    log_file: str = "./pulse_ecg_log.txt"

    # Heart rhythm
    rhythm: HeartRhythm = HeartRhythm.NORMAL_SINUS

    # Noise parameters (for synthetic mode)
    add_noise: bool = True
    noise_amplitude_mv: float = 0.05  # Noise amplitude in mV

    # Mode selection
    mode: SimulationMode = SimulationMode.SYNTHETIC  # Default to synthetic for easier testing


@dataclass
class ECGResult:
    """ECG simulation result"""
    time_s: np.ndarray  # Time array in seconds
    ecg_mv: np.ndarray  # ECG signal in millivolts (Lead 3)
    sampling_rate_hz: float
    heart_rate_bpm: float
    patient_config: PatientConfig
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization"""
        return {
            "time_s": self.time_s.tolist(),
            "ecg_mv": self.ecg_mv.tolist(),
            "sampling_rate_hz": self.sampling_rate_hz,
            "heart_rate_bpm": self.heart_rate_bpm,
            "metadata": self.metadata
        }

    def save(self, filepath: Union[str, Path]) -> None:
        """Save result to JSON file"""
        filepath = Path(filepath)
        with open(filepath, 'w') as f:
            json.dump(self.to_dict(), f, indent=2)

    @classmethod
    def load(cls, filepath: Union[str, Path], patient_config: Optional[PatientConfig] = None) -> "ECGResult":
        """Load result from JSON file"""
        filepath = Path(filepath)
        with open(filepath, 'r') as f:
            data = json.load(f)

        return cls(
            time_s=np.array(data["time_s"]),
            ecg_mv=np.array(data["ecg_mv"]),
            sampling_rate_hz=data["sampling_rate_hz"],
            heart_rate_bpm=data["heart_rate_bpm"],
            patient_config=patient_config or PatientConfig(),
            metadata=data.get("metadata", {})
        )


class ECGSimulator:
    """
    ECG Signal Simulator

    This class provides ECG signal simulation using either:
    1. Pulse Physiology Engine (if available)
    2. NeuroKit2 synthetic ECG (fallback)

    Example usage:
        >>> config = ECGSimulatorConfig(
        ...     duration_s=10.0,
        ...     patient=PatientConfig(heart_rate_bpm=75)
        ... )
        >>> simulator = ECGSimulator(config)
        >>> result = simulator.simulate()
        >>> print(f"Generated {len(result.ecg_mv)} samples")
    """

    def __init__(self, config: Optional[ECGSimulatorConfig] = None):
        """
        Initialize ECG simulator

        Args:
            config: Simulator configuration. If None, uses defaults.
        """
        self.config = config or ECGSimulatorConfig()
        self._pulse_available = self._check_pulse_available()
        self._neurokit_available = self._check_neurokit_available()

        # Validate patient configuration
        validation_warnings = self.config.patient.validate()
        for warning in validation_warnings:
            warnings.warn(warning)

        # Determine actual mode
        if self.config.mode == SimulationMode.PULSE_ENGINE and not self._pulse_available:
            warnings.warn(
                "Pulse Engine not available, falling back to synthetic mode. "
                "To use Pulse Engine, please compile and install PyPulse from source."
            )
            self._actual_mode = SimulationMode.SYNTHETIC
        else:
            self._actual_mode = self.config.mode

        if self._actual_mode == SimulationMode.SYNTHETIC and not self._neurokit_available:
            raise ImportError(
                "Neither Pulse Engine nor NeuroKit2 is available. "
                "Please install neurokit2: pip install neurokit2"
            )

    def _check_pulse_available(self) -> bool:
        """Check if Pulse Engine is available"""
        try:
            from pulse.engine.PulseEngine import PulseEngine
            return True
        except ImportError:
            return False

    def _check_neurokit_available(self) -> bool:
        """Check if NeuroKit2 is available"""
        try:
            import neurokit2
            return True
        except ImportError:
            return False

    @property
    def mode(self) -> SimulationMode:
        """Get actual simulation mode"""
        return self._actual_mode

    def simulate(self) -> ECGResult:
        """
        Run ECG simulation

        Returns:
            ECGResult containing time array and ECG signal
        """
        if self._actual_mode == SimulationMode.PULSE_ENGINE:
            return self._simulate_pulse()
        else:
            return self._simulate_synthetic()

    def _simulate_pulse(self) -> ECGResult:
        """Simulate ECG using Pulse Physiology Engine"""
        import os

        # Import Pulse modules
        from pulse.engine.PulseEngine import PulseEngine
        from pulse.cdm.engine import SEDataRequestManager, SEDataRequest
        from pulse.cdm.scalars import ElectricPotentialUnit, FrequencyUnit

        # Pulse install directory (where states/ folder is located)
        pulse_install_bin = os.path.expanduser("~/physiology/builds/install/bin")

        # Save current directory and change to Pulse install/bin
        original_dir = os.getcwd()
        os.chdir(pulse_install_bin)

        try:
            # Setup data requests
            data_requests = [
                SEDataRequest.create_physiology_request("HeartRate", unit=FrequencyUnit.Per_min),
                SEDataRequest.create_ecg_request("Lead3ElectricPotential", unit=ElectricPotentialUnit.mV),
            ]
            data_req_mgr = SEDataRequestManager(data_requests)

            # Create engine instance
            engine = PulseEngine()

            if self.config.log_file:
                engine.set_log_filename(self.config.log_file)

            # Initialize from state file or create new patient
            if self.config.state_file:
                state_path = self.config.state_file
                if not os.path.isabs(state_path):
                    state_path = f"./states/{state_path}"

                success = engine.serialize_from_file(state_path, data_req_mgr)
                if not success:
                    raise RuntimeError(f"Failed to load state file: {state_path}")
            else:
                # Initialize new patient (this takes several minutes)
                warnings.warn(
                    "Initializing from patient configuration takes several minutes. "
                    "Consider using a pre-generated state file."
                )
                # Note: to_pulse_config needs to be implemented properly for Pulse API
                raise NotImplementedError(
                    "Custom patient initialization not yet implemented. "
                    "Please use a state_file parameter."
                )

            # Calculate number of time steps
            pulse_dt = 0.02  # Pulse Engine time step (50 Hz)
            num_steps = int(self.config.duration_s / pulse_dt)

            # Collect ECG data
            ecg_data = []
            time_data = []
            hr_data = []

            for i in range(num_steps):
                # Advance simulation
                engine.advance_time()
                results = engine.pull_data()

                # results[0] = simulation time
                # results[1] = HeartRate
                # results[2] = Lead3ElectricPotential
                time_data.append(results[0])
                hr_data.append(results[1])
                ecg_data.append(results[2])

            # Convert to numpy arrays
            time_pulse = np.array(time_data)
            ecg_pulse = np.array(ecg_data)
            hr_pulse = np.array(hr_data)

            # Interpolate to desired sampling rate if needed
            if self.config.sampling_rate_hz != 50.0:
                num_output_samples = int(self.config.duration_s * self.config.sampling_rate_hz)
                time_output = np.linspace(0, self.config.duration_s, num_output_samples)
                ecg_output = np.interp(time_output, time_pulse, ecg_pulse)
            else:
                time_output = time_pulse
                ecg_output = ecg_pulse

            # Get average heart rate
            heart_rate = float(np.mean(hr_pulse))

            # Clean up engine
            engine.clear()

            return ECGResult(
                time_s=time_output,
                ecg_mv=ecg_output,
                sampling_rate_hz=self.config.sampling_rate_hz,
                heart_rate_bpm=heart_rate,
                patient_config=self.config.patient,
                metadata={
                    "mode": "pulse_engine",
                    "rhythm": self.config.rhythm.value,
                    "state_file": self.config.state_file
                }
            )

        finally:
            os.chdir(original_dir)

    def _simulate_synthetic(self) -> ECGResult:
        """Simulate ECG using NeuroKit2 synthetic generation"""
        import neurokit2 as nk

        # Generate synthetic ECG
        heart_rate = int(self.config.patient.heart_rate_bpm)
        duration = int(self.config.duration_s)
        sampling_rate = int(self.config.sampling_rate_hz)

        # Determine method based on rhythm
        if self.config.rhythm == HeartRhythm.NORMAL_SINUS:
            method = "ecgsyn"
        elif self.config.rhythm in [HeartRhythm.SINUS_TACHYCARDIA, HeartRhythm.SINUS_BRADYCARDIA]:
            method = "ecgsyn"
        else:
            # For arrhythmias, use simple method and modify
            method = "simple"

        # Generate base ECG signal
        ecg_signal = nk.ecg_simulate(
            duration=duration,
            sampling_rate=sampling_rate,
            heart_rate=heart_rate,
            method=method,
            random_state=42  # For reproducibility
        )

        # Handle special rhythms
        is_asystole = False
        if self.config.rhythm == HeartRhythm.ASYSTOLE:
            # Flat line for asystole
            ecg_signal = np.zeros_like(ecg_signal)
            is_asystole = True

        elif self.config.rhythm in [HeartRhythm.COARSE_VENTRICULAR_FIBRILLATION,
                                     HeartRhythm.FINE_VENTRICULAR_FIBRILLATION]:
            # Generate chaotic signal for fibrillation
            amplitude = 0.5 if self.config.rhythm == HeartRhythm.COARSE_VENTRICULAR_FIBRILLATION else 0.2
            t = np.arange(len(ecg_signal)) / sampling_rate
            # Multiple frequency components for chaotic appearance
            ecg_signal = amplitude * (
                np.sin(2 * np.pi * 5 * t + np.random.randn(len(t)) * 0.5) +
                0.5 * np.sin(2 * np.pi * 8 * t + np.random.randn(len(t)) * 0.3) +
                0.3 * np.sin(2 * np.pi * 12 * t + np.random.randn(len(t)) * 0.2)
            )

        # Add noise if requested (but not for asystole - should remain flat)
        if self.config.add_noise and not is_asystole:
            noise = np.random.randn(len(ecg_signal)) * self.config.noise_amplitude_mv
            ecg_signal = ecg_signal + noise

        # Create time array
        time_array = np.arange(len(ecg_signal)) / sampling_rate

        return ECGResult(
            time_s=time_array,
            ecg_mv=ecg_signal,
            sampling_rate_hz=float(sampling_rate),
            heart_rate_bpm=heart_rate,
            patient_config=self.config.patient,
            metadata={
                "mode": "synthetic",
                "method": method,
                "rhythm": self.config.rhythm.value,
                "noise_added": self.config.add_noise,
                "noise_amplitude_mv": self.config.noise_amplitude_mv if self.config.add_noise else 0
            }
        )

    def simulate_with_events(
        self,
        events: List[Dict[str, Any]]
    ) -> Tuple[ECGResult, List[Dict[str, Any]]]:
        """
        Simulate ECG with time-based events (actions)

        Args:
            events: List of events with format:
                [
                    {"time_s": 5.0, "action": "Hemorrhage", "params": {...}},
                    {"time_s": 10.0, "action": "SubstanceBolus", "params": {...}}
                ]

        Returns:
            Tuple of (ECGResult, processed_events)

        Note: Event simulation is only supported in Pulse Engine mode.
              In synthetic mode, events are ignored.
        """
        if self._actual_mode == SimulationMode.SYNTHETIC:
            warnings.warn(
                "Event simulation not supported in synthetic mode. "
                "Events will be ignored."
            )
            result = self.simulate()
            return result, []

        # Pulse Engine mode with events
        from pulse.engine.PulseEngine import PulseEngine

        engine = PulseEngine(self.config.log_file)

        if self.config.state_file:
            engine.serialize_from_file(self.config.state_file, None)
        else:
            engine.initialize_engine(self.config.patient.to_pulse_config(), None, None)

        pulse_dt = 0.02
        num_steps = int(self.config.duration_s / pulse_dt)

        ecg_data = []
        time_data = []
        processed_events = []

        # Sort events by time
        sorted_events = sorted(events, key=lambda e: e.get("time_s", 0))
        event_index = 0

        for i in range(num_steps):
            current_time = i * pulse_dt

            # Process events at this time
            while (event_index < len(sorted_events) and
                   sorted_events[event_index].get("time_s", 0) <= current_time):
                event = sorted_events[event_index]
                action_config = {event["action"]: event.get("params", {})}
                success = engine.process_action(action_config)
                processed_events.append({
                    **event,
                    "processed_at": current_time,
                    "success": success
                })
                event_index += 1

            # Advance simulation
            engine.advance_time_s(pulse_dt)

            # Collect data
            ecg_system = engine.get_electrocardiogram()
            ecg_data.append(ecg_system.get_lead3_electric_potential_m_v())
            time_data.append(current_time)

        # Interpolate to desired sampling rate
        time_pulse = np.array(time_data)
        ecg_pulse = np.array(ecg_data)

        if self.config.sampling_rate_hz != 50.0:
            time_output = np.arange(0, self.config.duration_s, 1.0 / self.config.sampling_rate_hz)
            ecg_output = np.interp(time_output, time_pulse, ecg_pulse)
        else:
            time_output = time_pulse
            ecg_output = ecg_pulse

        cv_system = engine.get_cardiovascular_system()
        heart_rate = cv_system.get_heart_rate_per_min()

        result = ECGResult(
            time_s=time_output,
            ecg_mv=ecg_output,
            sampling_rate_hz=self.config.sampling_rate_hz,
            heart_rate_bpm=heart_rate,
            patient_config=self.config.patient,
            metadata={
                "mode": "pulse_engine",
                "rhythm": self.config.rhythm.value,
                "events_processed": len(processed_events)
            }
        )

        return result, processed_events


def plot_ecg(result: ECGResult, title: Optional[str] = None, save_path: Optional[str] = None) -> None:
    """
    Plot ECG result

    Args:
        result: ECG simulation result
        title: Optional plot title
        save_path: Optional path to save the figure
    """
    try:
        import matplotlib.pyplot as plt
    except ImportError:
        raise ImportError("matplotlib is required for plotting. Install with: pip install matplotlib")

    fig, ax = plt.subplots(figsize=(12, 4))

    ax.plot(result.time_s, result.ecg_mv, 'b-', linewidth=0.5)
    ax.set_xlabel('Time (s)')
    ax.set_ylabel('Voltage (mV)')
    ax.set_title(title or f'ECG Signal (Lead III) - HR: {result.heart_rate_bpm:.1f} bpm')
    ax.grid(True, alpha=0.3)
    ax.set_xlim([result.time_s[0], result.time_s[-1]])

    # Add minor gridlines for ECG paper effect
    ax.minorticks_on()
    ax.grid(True, which='minor', alpha=0.1)

    plt.tight_layout()

    if save_path:
        plt.savefig(save_path, dpi=150, bbox_inches='tight')
        print(f"Figure saved to: {save_path}")

    plt.show()


# Convenience function for quick simulation
def simulate_ecg(
    duration_s: float = 10.0,
    heart_rate_bpm: float = 72.0,
    sampling_rate_hz: float = 500.0,
    rhythm: HeartRhythm = HeartRhythm.NORMAL_SINUS,
    add_noise: bool = True
) -> ECGResult:
    """
    Quick ECG simulation with default parameters

    Args:
        duration_s: Duration in seconds
        heart_rate_bpm: Heart rate in beats per minute
        sampling_rate_hz: Output sampling rate
        rhythm: Heart rhythm type
        add_noise: Whether to add realistic noise

    Returns:
        ECGResult with simulated signal
    """
    config = ECGSimulatorConfig(
        duration_s=duration_s,
        sampling_rate_hz=sampling_rate_hz,
        rhythm=rhythm,
        add_noise=add_noise,
        patient=PatientConfig(heart_rate_bpm=heart_rate_bpm)
    )

    simulator = ECGSimulator(config)
    return simulator.simulate()


if __name__ == "__main__":
    # Quick test
    print("ECG Simulator Module")
    print("=" * 50)

    # Test configuration
    config = ECGSimulatorConfig(
        duration_s=5.0,
        sampling_rate_hz=500.0,
        patient=PatientConfig(
            sex=Sex.MALE,
            age_yr=35,
            heart_rate_bpm=75
        )
    )

    print(f"Configuration:")
    print(f"  Duration: {config.duration_s}s")
    print(f"  Sampling Rate: {config.sampling_rate_hz} Hz")
    print(f"  Heart Rate: {config.patient.heart_rate_bpm} bpm")

    # Create simulator
    simulator = ECGSimulator(config)
    print(f"\nSimulation Mode: {simulator.mode.value}")

    # Run simulation
    print("\nRunning simulation...")
    result = simulator.simulate()

    print(f"\nResult:")
    print(f"  Samples: {len(result.ecg_mv)}")
    print(f"  Duration: {result.time_s[-1]:.2f}s")
    print(f"  ECG range: [{result.ecg_mv.min():.3f}, {result.ecg_mv.max():.3f}] mV")
    print(f"  Metadata: {result.metadata}")
