"""S3 -- lightweight domain-randomization sampler for B/P/H/E scalars.

The motion source (D) comes from PPDA; everything else is sampled by *our*
pipeline. To stay faithful to SensorSim's parameter space we draw only the
scalars that the registered ``wimusim`` engine already understands
(``body_scale``, ``placement_perturbation_m/deg``, ``acc_sigma``, ``gyro_sigma``,
``acc_bias``, ``gyro_bias``, gravity) and every draw is clamped to the
``PARAMETERS.json`` range so downstream ``validate_params`` would accept it.

We sample inside *sensible sub-bands* of each schema range (kept physically
plausible so the generated IMU stays realistic) rather than the full extreme
range. The generator turns these scalars into the actual B/P/H/E tensor objects
against whatever topology the dataset provides.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

ENGINE_DIR = Path(__file__).resolve().parents[1]
PARAMETERS_PATH = ENGINE_DIR / "PARAMETERS.json"


@dataclass
class DRConfig:
    """Domain-randomization sub-bands ``(low, high)`` for uniform sampling.

    Each band is a subset of the corresponding PARAMETERS.json range and is
    clamped to it at draw time, so tightening/loosening here can never produce
    an out-of-schema value.
    """

    body_scale: tuple[float, float] = (0.85, 1.20)
    placement_perturbation_m: tuple[float, float] = (0.0, 0.03)
    placement_perturbation_deg: tuple[float, float] = (0.0, 10.0)
    acc_sigma: tuple[float, float] = (0.01, 0.15)
    gyro_sigma: tuple[float, float] = (0.01, 0.15)
    acc_bias: tuple[float, float] = (-0.10, 0.10)
    gyro_bias: tuple[float, float] = (-0.05, 0.05)
    gravity_tilt: tuple[float, float] = (-0.30, 0.30)   # gx, gy small tilt
    gravity_z_nominal: float = -9.81
    _schema: dict = field(default_factory=dict, repr=False)


def _load_ranges() -> dict[str, tuple[float, float]]:
    schema = json.loads(PARAMETERS_PATH.read_text())["parameters"]
    return {
        k: tuple(v["range"]) for k, v in schema.items() if "range" in v
    }


_SCHEMA_RANGES = _load_ranges()


def _clamp(name: str, value: float) -> float:
    lo, hi = _SCHEMA_RANGES.get(name, (-np.inf, np.inf))
    return float(min(max(value, lo), hi))


def sample_params(seed: int, cfg: DRConfig | None = None) -> dict[str, float]:
    """Draw one B/P/H/E scalar parameter set. Reproducible for a given seed."""
    cfg = cfg or DRConfig()
    rng = np.random.default_rng(seed)

    def u(band: tuple[float, float]) -> float:
        return float(rng.uniform(band[0], band[1]))

    params = {
        "random_seed": int(seed),
        "body_scale": _clamp("body_scale", u(cfg.body_scale)),
        "placement_perturbation_m": _clamp(
            "placement_perturbation_m", u(cfg.placement_perturbation_m)
        ),
        "placement_perturbation_deg": _clamp(
            "placement_perturbation_deg", u(cfg.placement_perturbation_deg)
        ),
        "acc_sigma": _clamp("acc_sigma", u(cfg.acc_sigma)),
        "gyro_sigma": _clamp("gyro_sigma", u(cfg.gyro_sigma)),
        "acc_bias": _clamp("acc_bias", u(cfg.acc_bias)),
        "gyro_bias": _clamp("gyro_bias", u(cfg.gyro_bias)),
        "gravity_x": _clamp("gravity_x", u(cfg.gravity_tilt)),
        "gravity_y": _clamp("gravity_y", u(cfg.gravity_tilt)),
        "gravity_z": _clamp("gravity_z", cfg.gravity_z_nominal),
    }
    return params


if __name__ == "__main__":
    # Self-check S3: draws are reproducible, distinct across seeds, in-range.
    a0 = sample_params(0)
    a0b = sample_params(0)
    a1 = sample_params(1)
    assert a0 == a0b, "same seed must reproduce"
    assert a0 != a1, "different seed must differ"
    for name in ("body_scale", "acc_sigma", "gyro_sigma"):
        lo, hi = _SCHEMA_RANGES[name]
        assert lo <= a0[name] <= hi, name
    import pprint
    print("seed=0:")
    pprint.pprint(a0)
    print("seed=1:")
    pprint.pprint(a1)
    print("OK: reproducible, distinct, in-range")
