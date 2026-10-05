"""WIMUSimEngine -- BaseEngine wrapper for WIMUSim wearable-IMU simulation.

This engine sources its Dynamics (per-joint quaternion trajectories) from the
REALDISP motion clip library at ``engines/wimusim/clips/manifest.json``. Use
``scripts/download_realdisp.py`` and ``scripts/build_clip_library.py`` to
populate the library before running the engine.

The agent picks a ``motion_activity_id`` (REALDISP 1-33) per candidate; the
engine uses ``random_seed`` to deterministically pick one concrete clip from
all clips matching that activity_id, slice/tile to ``duration_s`` length, and
feed it through the WIMUSim B/D/P/H/E pipeline.
"""

from __future__ import annotations

import functools
import json
import os
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import numpy as np

from engines.base import BaseEngine, SimulationResult
from engines.registry import EngineRegistry

ENGINE_DIR = Path(__file__).resolve().parent
MANIFEST_PATH = ENGINE_DIR / "clips" / "manifest.json"


# ---------------------------------------------------------------------------
# 22-link (SMPL-topology) schema patch — applied to the in-memory PARAMETERS.json
# only when PPDA_SKELETON=22lk. This keeps the on-disk PARAMETERS.json as the
# single 19-link source of truth (no duplicate JSON to drift) while letting the
# 22-link pipeline (UniMTS_22lk / ppda.*_22lk) present the LLM a 22-link body
# schema. Mirrors dataset_configs/realdisp/consts_22lk.B_DEFAULT (20 override
# keys; zero-length BASE__SPINE1 excluded; two new foot bones added).
# ---------------------------------------------------------------------------
_BODY_SCALE_DESC_22LK = (
    "Uniform scale factor applied to the unified 22-link SMPL-topology default "
    "skeleton. 1.0 is ~1.7 m adult. Mutually exclusive with custom_B_overrides — "
    "if non-empty custom_B_overrides is provided, the sampler nullifies "
    "body_scale and the engine uses the override skeleton verbatim."
)
_CUSTOM_B_DESC_22LK = (
    "Manual non-uniform skeleton override. Maps 'PARENT__CHILD' (double-"
    "underscore) string keys to [x,y,z] meter arrays for individual 22-link "
    "SMPL body segments. Mutually exclusive with body_scale: when this dict is "
    "non-empty, the sampler nullifies body_scale and the engine uses these "
    "segment vectors directly (without any further scaling). Empty dict "
    "(default) means fall back to the body_scale path."
)
_CUSTOM_B_AGENT_HINT_22LK = (
    "Use this ONLY when the user query invokes anthropometric diversity that "
    "uniform body_scale cannot express (e.g. 'children and tall adults in one "
    "cohort', 'long-limbed athletes vs petite frames', 'broad-shouldered'). "
    "Unified 22-link SMPL-topology skeleton (realdisp/realworld/mmfit share it). "
    "The 20 valid keys + B_DEFAULT [x,y,z] (meters) are: "
    "SPINE1__SPINE2 [0.0,0.0,0.17]; SPINE2__SPINE3 [0.0,0.0,0.17]; "
    "SPINE3__NECK [0.0,0.0,0.31]; NECK__HEAD [0.0,0.0,0.25]; "
    "SPINE3__R_COLLAR [0.0,0.0,0.29]; R_COLLAR__R_SHOULDER [0.20,-0.01,0.0]; "
    "R_SHOULDER__R_ELBOW [0.30,0.0,0.0]; R_ELBOW__R_WRIST [0.25,0.0,0.0]; "
    "SPINE3__L_COLLAR [0.0,0.0,0.29]; L_COLLAR__L_SHOULDER [-0.20,-0.01,0.0]; "
    "L_SHOULDER__L_ELBOW [-0.30,0.0,0.0]; L_ELBOW__L_WRIST [-0.25,0.0,0.0]; "
    "BASE__R_HIP [0.13,0.0,0.0]; R_HIP__R_KNEE [0.0,0.0,-0.44]; "
    "R_KNEE__R_ANKLE [0.0,0.0,-0.36]; R_ANKLE__R_FOOT [0.0,0.12,-0.04]; "
    "BASE__L_HIP [-0.13,0.0,0.0]; L_HIP__L_KNEE [0.0,0.0,-0.44]; "
    "L_KNEE__L_ANKLE [0.0,0.0,-0.36]; L_ANKLE__L_FOOT [0.0,0.12,-0.04]. "
    "The zero-length BASE__SPINE1 is NOT overridable. Each non-zero component "
    "must stay within [0.6x, 1.5x] of its default (matching body_scale's allowed "
    "[0.6, 1.5] range). Components that are 0.0 in B_DEFAULT MUST stay exactly "
    "0.0 (the two foot bones keep non-zero y and z but x=0.0). Keep L/R "
    "symmetric: every right-side key needs its mirrored left-side key "
    "(R_ANKLE__R_FOOT ↔ L_ANKLE__L_FOOT included)."
)


def _patch_schema_22lk(schema: dict) -> dict:
    """In-place swap the two body-morphology fields to the 22-link schema."""
    params = schema.get("parameters", {})
    bs = params.get("body_scale")
    if isinstance(bs, dict):
        bs["description"] = _BODY_SCALE_DESC_22LK
    cb = params.get("custom_B_overrides")
    if isinstance(cb, dict):
        cb["description"] = _CUSTOM_B_DESC_22LK
        cb["agent_hint"] = _CUSTOM_B_AGENT_HINT_22LK
    return schema


def _ensure_wimusim_imports():
    """Expose the vendored wimusim / dataset_configs / pytorch3d packages.

    We use sys.path.insert(0, ...) so the vendored pure-python pytorch3d shim
    wins over any PyPI install a future user might add.
    """
    p = str(ENGINE_DIR)
    if p not in sys.path:
        sys.path.insert(0, p)


@functools.lru_cache(maxsize=1)
def _load_manifest() -> dict[int, list[dict]]:
    """Load the clip manifest once, group by activity_id.

    Returns ``{activity_id: [clip_entry, ...]}``.
    """
    if not MANIFEST_PATH.exists():
        raise FileNotFoundError(
            f"Clip manifest not found at {MANIFEST_PATH}. "
            "Run engines/wimusim/scripts/build_clip_library.py first."
        )
    raw = json.loads(MANIFEST_PATH.read_text())
    by_act: dict[int, list[dict]] = {}
    for entry in raw["clips"]:
        by_act.setdefault(int(entry["activity_id"]), []).append(entry)
    return by_act


def _pick_clip_for_activity(activity_id: int, seed: int) -> dict:
    """Deterministically pick one clip whose activity_id matches.

    Same (activity_id, seed) always returns the same clip — reproducibility.
    """
    by_act = _load_manifest()
    if activity_id not in by_act:
        available = sorted(by_act.keys())
        raise ValueError(
            f"No clips for activity_id={activity_id}. Available: {available}"
        )
    entries = by_act[activity_id]
    rng = np.random.default_rng(seed)
    idx = int(rng.integers(0, len(entries)))
    return entries[idx]


@EngineRegistry.register
class WIMUSimEngine(BaseEngine):
    """Wrap the WIMUSim B/D/P/H/E simulator as a SensorSim engine."""

    @property
    def name(self) -> str:
        return "wimusim"

    @property
    def version(self) -> str:
        return "0.2.0"

    @property
    def modality(self) -> str:
        return "imu"

    @property
    def description(self) -> str:
        return "WIMUSim -- IMU simulation from REALDISP motion clip library (B/D/P/H/E)"

    def get_parameters_schema(self) -> dict:
        """Load PARAMETERS.json; apply the 22-link body schema when requested.

        The on-disk PARAMETERS.json stays the 19-link source of truth. Under
        ``PPDA_SKELETON=22lk`` we patch the in-memory copy so the LLM sampler
        (bank_synth / filter / finalize) sees the 22-link body-override schema.
        """
        schema = super().get_parameters_schema()
        if os.environ.get("PPDA_SKELETON") == "22lk":
            _patch_schema_22lk(schema)
        return schema

    # ------------------------------------------------------------------
    # Parameter -> (B, D, P, H, E) builders
    # ------------------------------------------------------------------
    def _build_B(self, params, realdisp, torch_mod, device):
        from wimusim.wimusim import WIMUSim

        overrides = params.get("custom_B_overrides") or {}
        scale = float(params.get("body_scale", 1.0))
        if overrides and scale != 1.0:
            raise ValueError(
                "body_scale and custom_B_overrides are mutually exclusive — "
                "set body_scale=1.0 (default) when providing custom_B_overrides."
            )
        rp = {k: v * scale for k, v in realdisp.B_DEFAULT["rp"].items()}

        for key_str, xyz in overrides.items():
            rp[tuple(key_str.split("__"))] = np.asarray(xyz, dtype=np.float64)

        return WIMUSim.Body(rp=rp, device=device, requires_grad=False)

    def _build_P(self, params, realdisp, torch_mod, device, rng):
        from wimusim.wimusim import WIMUSim

        rp = deepcopy(realdisp.P_DEFAULT["rp"])
        ro = deepcopy(realdisp.P_DEFAULT["ro"])

        if params.get("loose_strap"):
            rp[("R_SHOULDER", "RUA")] = rp[("R_SHOULDER", "RUA")] + np.array([0.03, 0.0, 0.02])
            ro[("R_SHOULDER", "RUA")] = ro[("R_SHOULDER", "RUA")] + np.deg2rad(
                np.array([0.0, 0.0, 45.0])
            )

        sigma_m = float(params.get("placement_perturbation_m", 0.0))
        sigma_deg = float(params.get("placement_perturbation_deg", 0.0))
        if sigma_m > 0:
            for k in list(rp.keys()):
                rp[k] = rp[k] + rng.normal(0.0, sigma_m, size=3)
        if sigma_deg > 0:
            for k in list(ro.keys()):
                ro[k] = ro[k] + np.deg2rad(rng.normal(0.0, sigma_deg, size=3))

        for key_str, spec in params.get("custom_P_overrides", {}).items():
            k = tuple(key_str.split("__"))
            if "rp" in spec:
                rp[k] = np.asarray(spec["rp"], dtype=np.float64)
            if "ro" in spec:
                ro[k] = np.asarray(spec["ro"], dtype=np.float64)

        return WIMUSim.Placement(rp=rp, ro=ro, device=device, requires_grad=False)

    def _build_H(self, params, imu_names, torch_mod, device):
        from wimusim.wimusim import WIMUSim

        acc_sigma = float(params.get("acc_sigma", 0.05))
        gyro_sigma = float(params.get("gyro_sigma", 0.05))
        acc_bias = float(params.get("acc_bias", 0.0))
        gyro_bias = float(params.get("gyro_bias", 0.0))

        ba = {n: np.array([acc_bias, acc_bias, acc_bias]) for n in imu_names}
        bg = {n: np.array([gyro_bias, gyro_bias, gyro_bias]) for n in imu_names}
        sa = {n: np.array([acc_sigma, acc_sigma, acc_sigma]) for n in imu_names}
        sg = {n: np.array([gyro_sigma, gyro_sigma, gyro_sigma]) for n in imu_names}

        for imu, spec in params.get("custom_H_overrides", {}).items():
            if imu not in imu_names:
                continue
            if "ba" in spec:
                ba[imu] = np.asarray(spec["ba"], dtype=np.float64)
            if "bg" in spec:
                bg[imu] = np.asarray(spec["bg"], dtype=np.float64)
            if "sa" in spec:
                sa[imu] = np.asarray(spec["sa"], dtype=np.float64)
            if "sg" in spec:
                sg[imu] = np.asarray(spec["sg"], dtype=np.float64)

        return WIMUSim.Hardware(
            ba=ba, bg=bg, sa=sa, sg=sg, device=device, requires_grad=False
        )

    def _slice_or_tile_clip(
        self, clip: dict, n_target: int, seed: int
    ) -> dict:
        """Slice a random window of length n_target out of the clip, or tile.

        - clip["n_frames"] > n_target: random start (rng seeded) → slice.
        - clip["n_frames"] == n_target: identity.
        - clip["n_frames"] < n_target: repeat-tile to >= n_target then slice [:n_target].
        """
        T = int(clip["n_frames"])
        if T == n_target:
            return clip

        out: dict = {"sample_rate_hz": clip["sample_rate_hz"]}

        if T > n_target:
            # Use a fresh RNG seeded with seed + 1 so the window pick differs from
            # the clip-pick draw upstream.
            rng = np.random.default_rng(seed + 1)
            start = int(rng.integers(0, T - n_target + 1))
            end = start + n_target
            out["orientation"] = {
                joint: q[start:end] for joint, q in clip["orientation"].items()
            }
            out["translation"] = clip["translation"][start:end]
        else:
            # Tile end-to-end. REALDISP activities are mostly periodic so the
            # discontinuity at clip boundary is acceptable for v1.
            import torch
            n_repeats = (n_target + T - 1) // T  # ceil div
            out["orientation"] = {
                joint: torch.cat([q] * n_repeats, dim=0)[:n_target]
                for joint, q in clip["orientation"].items()
            }
            out["translation"] = torch.cat([clip["translation"]] * n_repeats, dim=0)[
                :n_target
            ]
        out["n_frames"] = n_target
        return out

    def _build_D(self, params, realdisp, torch_mod, device, *, clip_entry: dict):
        """Build Dynamics from a REALDISP motion clip."""
        import torch
        from wimusim.wimusim import WIMUSim

        duration_s = float(params["duration_s"])
        sample_rate = float(params["sample_rate"])
        if abs(sample_rate - 50.0) > 1e-6:
            raise ValueError(
                f"sample_rate must be 50.0 Hz (REALDISP native); got {sample_rate}. "
                "Resampling is not supported in v1."
            )
        n_target = int(round(duration_s * 50.0))
        seed = int(params.get("random_seed", 0))

        clip = torch.load(clip_entry["path"], map_location=device, weights_only=False)
        clip = self._slice_or_tile_clip(clip, n_target, seed)

        # Move tensors to device if not already
        orientation = {
            joint: q.to(device) if hasattr(q, "to") else torch_mod.tensor(q, device=device)
            for joint, q in clip["orientation"].items()
        }
        translation = clip["translation"]
        if hasattr(translation, "to"):
            translation = translation.to(device)
        else:
            translation = torch_mod.tensor(translation, device=device)

        return WIMUSim.Dynamics(
            orientation=orientation,
            translation={"XYZ": translation},
            sample_rate=50.0,
            data_type="tensor",
            device=device,
            requires_grad=False,
        )

    # ------------------------------------------------------------------
    # Output flattening
    # ------------------------------------------------------------------
    @staticmethod
    def _flatten_imu_output(out, params, n_samples):
        subset = params.get("imu_subset")
        signals: dict[str, np.ndarray] = {}
        axes = ("x", "y", "z")
        for imu, (acc_t, gyro_t) in out.items():
            if subset and imu not in subset:
                continue
            acc = acc_t.detach().cpu().numpy()
            gyro = gyro_t.detach().cpu().numpy()
            for i, ax in enumerate(axes):
                signals[f"{imu}_acc_{ax}"] = acc[:, i].astype(np.float64)
                signals[f"{imu}_gyro_{ax}"] = gyro[:, i].astype(np.float64)
            signals[f"{imu}_acc_mag"] = np.sqrt(np.sum(acc ** 2, axis=1)).astype(np.float64)
            signals[f"{imu}_gyro_mag"] = np.sqrt(np.sum(gyro ** 2, axis=1)).astype(np.float64)

        duration_s = float(params["duration_s"])
        time_arr = np.linspace(0.0, duration_s, n_samples)
        return signals, time_arr

    # ------------------------------------------------------------------
    # Main entry point
    # ------------------------------------------------------------------
    def simulate(self, params: dict[str, Any]) -> SimulationResult:
        _ensure_wimusim_imports()

        import pytorch3d.transforms.rotation_conversions as rc
        assert str(ENGINE_DIR) in rc.__file__, (
            f"pytorch3d shim override failed, got {rc.__file__}. "
            "Something added site-packages pytorch3d before our sys.path entry."
        )

        import torch
        from wimusim.wimusim import WIMUSim
        from dataset_configs.realdisp import consts as realdisp

        seed = int(params.get("random_seed", 0))
        torch.manual_seed(seed)
        np.random.seed(seed)
        rng = np.random.default_rng(seed)

        device = params.get("device", "cpu")
        if device == "cuda" and not torch.cuda.is_available():
            device = "cpu"

        imu_names = realdisp.IMU_NAMES
        duration_s = float(params["duration_s"])
        sample_rate = float(params["sample_rate"])
        n_samples = int(round(duration_s * sample_rate))

        activity_id = int(params["motion_activity_id"])
        clip_entry = _pick_clip_for_activity(activity_id, seed)

        B = self._build_B(params, realdisp, torch, device)
        D = self._build_D(params, realdisp, torch, device, clip_entry=clip_entry)
        P = self._build_P(params, realdisp, torch, device, rng)
        H = self._build_H(params, imu_names, torch, device)
        E = WIMUSim.Environment(
            g=torch.tensor([
                float(params.get("gravity_x", 0.0)),
                float(params.get("gravity_y", 0.0)),
                float(params.get("gravity_z", -9.8)),
            ]),
            device=device,
            requires_grad=False,
        )

        sim = WIMUSim(
            B=B, D=D, P=P, H=H, E=E,
            device=device,
            dataset_name=params.get("dataset_name"),
            verbose=False,
        )
        out = sim.simulate(mode=params.get("sim_mode", "generate"))

        signals, time_arr = self._flatten_imu_output(out, params, n_samples)

        subset = params.get("imu_subset")
        used_imus = list(subset) if subset else list(out.keys())

        signal_description = {
            "{imu}_acc_{xyz}": "per-IMU accelerometer axis, m/s^2",
            "{imu}_gyro_{xyz}": "per-IMU gyroscope axis, rad/s",
            "{imu}_acc_mag": "sqrt(ax^2+ay^2+az^2), m/s^2",
            "{imu}_gyro_mag": "sqrt(gx^2+gy^2+gz^2), rad/s",
        }

        return SimulationResult(
            signals=signals,
            time=time_arr,
            metadata={
                "imu_names": used_imus,
                "dataset_name": params.get("dataset_name"),
                "sim_mode": params.get("sim_mode", "generate"),
                "activity_id": activity_id,
                "activity_name": clip_entry["activity_name"],
                "clip_id": clip_entry["clip_id"],
                "subject": clip_entry["subject"],
                "scenario": clip_entry["scenario"],
                "signal_description": signal_description,
            },
            simulation_config={
                "duration_s": duration_s,
                "sample_rate_hz": sample_rate,
                "activity_id": activity_id,
                "activity_name": clip_entry["activity_name"],
                "clip_id": clip_entry["clip_id"],
            },
            parameters_used=params,
            engine_name=self.name,
            engine_version=self.version,
        )
