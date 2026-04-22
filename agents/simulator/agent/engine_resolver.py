"""Deterministic modality/channel → engine resolver.

Promoted out of ``loop.py`` so the Orchestrator can run it *before* any LLM
dispatch (pre-LLM phase). Sub-agents never re-resolve the engine — they read
``bb.request["engine_name"]``.

Includes the wimusim / virtualhome channel routing called out in the rev 2
plan (fix for bug noted in AGENTS.md line 20).
"""

from __future__ import annotations

# Modality keyword → engine.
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
    # wimusim (rev 2 fix: IMU / wearable / gait / HAR route here)
    "imu": "wimusim",
    "accelerometer": "wimusim",
    "gyroscope": "wimusim",
    "wearable": "wimusim",
    "gait": "wimusim",
    "har": "wimusim",
    # virtualhome
    "household_activity": "virtualhome",
    "smart_home": "virtualhome",
    "ambient": "virtualhome",
    "adl": "virtualhome",
    "pir": "virtualhome",
}


# Channel name → engine.
_CHANNEL_TO_ENGINE: dict[str, str] = {
    # pulse channels
    "ecg_lead3": "pulse",
    "heart_rate": "pulse",
    "systolic_bp": "pulse",
    "diastolic_bp": "pulse",
    "spo2": "pulse",
    "respiration_rate": "pulse",
    "tidal_volume": "pulse",
    "core_temperature": "pulse",
    # mgipsim channel
    "blood_glucose": "mgipsim",
    # neuromotion channels
    "emg_rms": "neuromotion",
    "emg_center": "neuromotion",
    "emg_center_sd": "neuromotion",
}


def _classify_unknown(channel: str) -> str | None:
    """Return an engine for pattern-based channel names (acc_* / gyro_* / imu_* /
    M_/D_/A_ room sensors / state_* / input_* / emg_sd_row*).
    """
    ch = channel.lower()
    if ch.startswith(("acc_", "gyro_", "imu_")):
        return "wimusim"
    if ch.startswith(("m_", "d_", "a_")):
        return "virtualhome"
    if ch.startswith(("state_", "input_")):
        return "mgipsim"
    if ch.startswith("emg_sd_row") or ch.startswith("emg_"):
        return "neuromotion"
    return None


def resolve_engine(modality: str, channels: list[str] | None) -> str:
    """Resolve modality + channels to a concrete engine name.

    Raises ``ValueError`` for unrecognised modality or multi-engine channel sets.
    """
    # Channel-based resolution first (more specific).
    if channels:
        engines: set[str] = set()
        unknowns: list[str] = []
        for ch in channels:
            engine = _CHANNEL_TO_ENGINE.get(ch) or _classify_unknown(ch)
            if engine is None:
                unknowns.append(ch)
            else:
                engines.add(engine)

        if len(engines) == 1:
            return engines.pop()
        if len(engines) > 1:
            raise ValueError(
                f"Channels map to multiple engines: {sorted(engines)}. "
                f"Use a single modality per simulate() call."
            )
        if unknowns and not engines:
            raise ValueError(
                f"Unrecognized channels: {unknowns}. "
                f"Known channels: {sorted(_CHANNEL_TO_ENGINE.keys())} "
                f"(plus pattern-matched: acc_* / gyro_* / imu_* / "
                f"M_* / D_* / A_* / state_* / input_*)"
            )
        # channels empty of signal but provided — fall through to modality

    modality_lower = modality.lower().replace("-", "_").replace(" ", "_")
    engine = _MODALITY_TO_ENGINE.get(modality_lower)
    if engine is None:
        raise ValueError(
            f"Unknown modality '{modality}'. "
            f"Supported: {sorted(set(_MODALITY_TO_ENGINE.values()))}"
        )
    return engine
