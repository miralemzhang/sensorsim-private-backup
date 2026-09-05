"""Deterministic modality → engine resolver.

Runs pre-LLM, so sub-agents never need to decide engine routing — they
read ``BatchBlackboard.engine_name``.
"""

from __future__ import annotations


_MODALITY_TO_ENGINE: dict[str, str] = {
    # mgipsim
    "cgm": "mgipsim",
    "glucose": "mgipsim",
    "diabetes": "mgipsim",
    "insulin": "mgipsim",
    # neuromotion
    "emg": "neuromotion",
    "electromyography": "neuromotion",
    "muscle": "neuromotion",
    "forearm": "neuromotion",
    "grip": "neuromotion",
    # pulse
    "ecg_vitals": "pulse",
    "ecg": "pulse",
    "vitals": "pulse",
    "heart": "pulse",
    "cardiac": "pulse",
    # wimusim
    "imu": "wimusim",
    "accelerometer": "wimusim",
    "gyroscope": "wimusim",
    "wearable": "wimusim",
    "gait": "wimusim",
    "har": "wimusim",
    # wimusim_auto (auto-discovery workflow-4 reproduction of WIMUSim)
    "wearable_imu": "wimusim_auto",
    # wimusim_auto_addendum (same reproduction harness, with-addendum arm)
    "wearable_imu_addendum": "wimusim_auto_addendum",
    # virtualhome
    "household_activity": "virtualhome",
    "smart_home": "virtualhome",
    "ambient": "virtualhome",
    "adl": "virtualhome",
    "pir": "virtualhome",
}


def resolve_engine(modality: str) -> str:
    """Resolve a modality keyword to a concrete engine name."""
    modality_lower = modality.lower().replace("-", "_").replace(" ", "_")
    engine = _MODALITY_TO_ENGINE.get(modality_lower)
    if engine is None:
        raise ValueError(
            f"Unknown modality '{modality}'. "
            f"Supported: {sorted(set(_MODALITY_TO_ENGINE.values()))}"
        )
    return engine
