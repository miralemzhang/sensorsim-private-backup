"""WIMUSimEngine -- BaseEngine wrapper for WIMUSim wearable-IMU simulation."""

from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import numpy as np

from engines.base import BaseEngine, SimulationResult
from engines.registry import EngineRegistry

ENGINE_DIR = Path(__file__).resolve().parent


def _ensure_wimusim_imports():
    """Expose the vendored wimusim / dataset_configs / pytorch3d packages.

    We use sys.path.insert(0, ...) so the vendored pure-python pytorch3d shim
    wins over any PyPI install a future user might add.
    """
    p = str(ENGINE_DIR)
    if p not in sys.path:
        sys.path.insert(0, p)


def _quat_axis_angle(axis: str, angle):
    import torch
    half = angle / 2
    c, s = torch.cos(half), torch.sin(half)
    zeros = torch.zeros_like(angle)
    if axis == "x":
        return torch.stack([c, s, zeros, zeros], dim=-1)
    if axis == "y":
        return torch.stack([c, zeros, s, zeros], dim=-1)
    if axis == "z":
        return torch.stack([c, zeros, zeros, s], dim=-1)
    raise ValueError(f"bad axis {axis}")


@EngineRegistry.register
class WIMUSimEngine(BaseEngine):
    """Wrap the WIMUSim B/D/P/H/E simulator as a SensorSim engine."""

    @property
    def name(self) -> str:
        return "wimusim"

    @property
    def version(self) -> str:
        return "0.1.0"

    @property
    def modality(self) -> str:
        return "imu"

    @property
    def description(self) -> str:
        return "WIMUSim -- wearable IMU simulation via B/D/P/H/E parameterization"

    # ------------------------------------------------------------------
    # Parameter -> (B, D, P, H, E) builders
    # ------------------------------------------------------------------
    def _build_B(self, params, realdisp, torch_mod, device):
        from wimusim.wimusim import WIMUSim

        scale = float(params.get("body_scale", 1.0))
        rp = {k: v * scale for k, v in realdisp.B_DEFAULT["rp"].items()}

        for key_str, xyz in params.get("custom_B_overrides", {}).items():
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

    def _build_D(self, params, realdisp, torch_mod, device):
        from wimusim.wimusim import WIMUSim

        duration_s = float(params["duration_s"])
        sample_rate = float(params["sample_rate"])
        n = int(round(duration_s * sample_rate))
        t = torch_mod.linspace(0.0, n / sample_rate, n)
        identity = torch_mod.tensor([1.0, 0.0, 0.0, 0.0]).expand(n, 4).clone()

        joints = ["BASE", "PELVIS", "R_CLAVICLE", "L_CLAVICLE",
                  "R_SHOULDER", "L_SHOULDER", "R_ELBOW", "L_ELBOW",
                  "R_HIP", "L_HIP", "R_KNEE", "L_KNEE"]

        preset = params.get("motion_preset", "walk")

        if preset == "walk":
            stride_hz = float(params.get("stride_hz", 1.0))
            swing_rad = np.deg2rad(float(params.get("swing_deg", 25.0)))
            fwd = float(params.get("forward_speed_mps", 1.0))

            translation = torch_mod.stack(
                [fwd * t,
                 torch_mod.zeros_like(t),
                 0.03 * torch_mod.sin(2 * np.pi * 2.0 * t)],
                dim=-1,
            )
            stride_w = 2 * np.pi * stride_hz
            R_shoulder_angle = swing_rad * torch_mod.sin(stride_w * t)
            L_shoulder_angle = -R_shoulder_angle
            R_hip_angle = -R_shoulder_angle
            L_hip_angle = R_shoulder_angle
            elbow_angle = 0.3 * torch_mod.abs(R_shoulder_angle)
            knee_angle = 0.5 * (torch_mod.sin(stride_w * t) - 0.5).clamp(min=0) * np.deg2rad(30)

            orientation = {
                "BASE":        identity,
                "PELVIS":      identity,
                "R_CLAVICLE":  identity,
                "L_CLAVICLE":  identity,
                "R_SHOULDER":  _quat_axis_angle("y", R_shoulder_angle),
                "L_SHOULDER":  _quat_axis_angle("y", L_shoulder_angle),
                "R_ELBOW":     _quat_axis_angle("z", elbow_angle),
                "L_ELBOW":     _quat_axis_angle("z", -elbow_angle),
                "R_HIP":       _quat_axis_angle("y", R_hip_angle),
                "L_HIP":       _quat_axis_angle("y", L_hip_angle),
                "R_KNEE":      _quat_axis_angle("y", -knee_angle),
                "L_KNEE":      _quat_axis_angle("y", -knee_angle),
            }

        elif preset == "idle":
            translation = torch_mod.zeros((n, 3))
            micro = np.deg2rad(0.5) * torch_mod.sin(2 * np.pi * 0.3 * t)
            orientation = {j: identity.clone() for j in joints}
            orientation["PELVIS"] = _quat_axis_angle("y", micro)

        elif preset == "arm_swing":
            stride_hz = float(params.get("stride_hz", 1.0))
            swing_rad = np.deg2rad(float(params.get("swing_deg", 25.0)))
            stride_w = 2 * np.pi * stride_hz
            R_shoulder_angle = swing_rad * torch_mod.sin(stride_w * t)
            L_shoulder_angle = -R_shoulder_angle
            elbow_angle = 0.3 * torch_mod.abs(R_shoulder_angle)
            translation = torch_mod.zeros((n, 3))
            orientation = {j: identity.clone() for j in joints}
            orientation["R_SHOULDER"] = _quat_axis_angle("y", R_shoulder_angle)
            orientation["L_SHOULDER"] = _quat_axis_angle("y", L_shoulder_angle)
            orientation["R_ELBOW"] = _quat_axis_angle("z", elbow_angle)
            orientation["L_ELBOW"] = _quat_axis_angle("z", -elbow_angle)

        elif preset == "custom":
            overrides = params.get("custom_D_overrides", {})
            if not overrides or "orientation" not in overrides:
                raise ValueError(
                    "motion_preset='custom' requires custom_D_overrides with "
                    "{'orientation': {...}, 'translation': [[x,y,z], ...]}"
                )
            t_raw = overrides.get("translation")
            if t_raw is None:
                translation = torch_mod.zeros((n, 3))
            else:
                translation = torch_mod.tensor(np.asarray(t_raw, dtype=np.float32))
                if translation.shape != (n, 3):
                    raise ValueError(
                        f"custom translation shape {tuple(translation.shape)} != ({n}, 3)"
                    )
            orientation = {}
            for joint, quats in overrides["orientation"].items():
                q = torch_mod.tensor(np.asarray(quats, dtype=np.float32))
                if q.shape != (n, 4):
                    raise ValueError(
                        f"custom orientation[{joint}] shape {tuple(q.shape)} != ({n}, 4)"
                    )
                norms = q.norm(dim=-1)
                if not torch_mod.allclose(norms, torch_mod.ones_like(norms), atol=1e-4):
                    raise ValueError(f"custom orientation[{joint}] has non-unit quaternions")
                orientation[joint] = q
            for j in joints:
                orientation.setdefault(j, identity.clone())
        else:
            raise ValueError(f"Unknown motion_preset: {preset}")

        return WIMUSim.Dynamics(
            orientation=orientation,
            sample_rate=sample_rate,
            translation={"XYZ": translation},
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

        B = self._build_B(params, realdisp, torch, device)
        D = self._build_D(params, realdisp, torch, device)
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
                "motion_preset": params.get("motion_preset", "walk"),
                "signal_description": signal_description,
            },
            simulation_config={
                "duration_s": duration_s,
                "sample_rate_hz": sample_rate,
                "motion_preset": params.get("motion_preset", "walk"),
            },
            parameters_used=params,
            engine_name=self.name,
            engine_version=self.version,
        )
