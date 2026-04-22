"""Deterministic channel-name → ``SignalType`` lookup.

Mirrors the shape of ``agents/simulator/agent/engine_resolver.py`` — a
lookup table first, then a pattern match. LLM inference is used only for
genuinely unknown channel names (they fall through to ``"other"``).

``SignalType`` itself lives in ``agent/slot_schemas.py`` (populated in
Phase 1); we import it lazily here to avoid a cyclic Phase 0 dependency.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agents.post_processor.agent.slot_schemas import SignalType


# Per engines/pulse, engines/mgipsim, engines/neuromotion — authoritative
# channel names that map directly to a SignalType.
_CHANNEL_TO_SIGNAL_TYPE: dict[str, str] = {
    # pulse
    "ecg_lead3":         "ecg",
    "heart_rate":        "heart_rate",
    "systolic_bp":       "blood_pressure",
    "diastolic_bp":      "blood_pressure",
    "spo2":              "spo2",
    "respiration_rate":  "respiration",
    "tidal_volume":      "respiration",
    "core_temperature":  "temperature",
    # mgipsim
    "blood_glucose":     "cgm",
    # neuromotion seeds
    "emg_rms":           "emg",
    "emg_center":        "emg",
    "emg_center_sd":     "emg",
}


def classify_signal(channel: str) -> "SignalType":
    """Return a ``SignalType`` for *channel*.

    Deterministic; falls through to ``"other"`` only when the channel name
    doesn't match any known engine-emitted pattern. ``"internal_state"`` is
    checked FIRST so that e.g. ``input_acc_x`` cannot be misclassified as
    an IMU channel by the ``_acc_`` pattern (rev 3 R4).
    """
    # Cast is fine — SignalType is Literal[...] of strings.
    if channel in _CHANNEL_TO_SIGNAL_TYPE:
        return _CHANNEL_TO_SIGNAL_TYPE[channel]  # type: ignore[return-value]

    ch = channel.lower()

    # mgipsim internal state / inputs — checked BEFORE any other pattern so
    # a similarly-named state/input variable cannot hit the imu_accel branch.
    if ch.startswith("state_") or ch.startswith("input_"):
        return "internal_state"  # type: ignore[return-value]

    # wimusim — engines/wimusim/engine.py:_flatten_imu_output
    if "_acc_" in ch or ch.endswith("_acc_mag"):
        return "imu_accel"  # type: ignore[return-value]
    if "_gyro_" in ch or ch.endswith("_gyro_mag"):
        return "imu_gyro"  # type: ignore[return-value]

    # neuromotion emg variants
    if ch.startswith("emg_"):
        return "emg"  # type: ignore[return-value]

    # virtualhome — engines/virtualhome/sensorization.py sensor_id prefixes.
    # Prefix tests use the ORIGINAL (case-sensitive) channel name since the
    # convention is upper-case single-letter prefix + underscore.
    if channel.startswith("M_"):
        return "ambient_motion"  # type: ignore[return-value]
    if channel.startswith("D_"):
        return "ambient_contact"  # type: ignore[return-value]
    if channel.startswith("A_"):
        return "ambient_power"  # type: ignore[return-value]

    return "other"  # type: ignore[return-value]
