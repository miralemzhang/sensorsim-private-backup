"""S4 -- WIMUSimPPDAEngine: generate IMU from PPDA-D + our sampled B/P/H/E.

Motion (D) is taken verbatim from a PPDA recording (sliced to a labelled,
native-rate window). Body (B), Placement (P), Hardware (H) and Environment (E)
are sampled by our pipeline (:mod:`sampler`) so one real motion clip yields many
domain-randomized IMU streams.

Per-dataset topology
--------------------
* realdisp -- use SensorSim's own 9-IMU ``B_DEFAULT`` / ``P_DEFAULT``
  (RLA,RUA,BACK,LUA,LLA,RC,RT,LT,LC). PPDA realdisp D provides the full 12-joint
  trajectory that these 9 IMUs attach to (PPDA's own P only had 2 wrist IMUs, so
  we deliberately prefer SensorSim's richer 9-IMU placement here).
* realworld / mmfit -- use the B/P shipped inside the PPDA pickle (7 and 2 IMUs
  respectively); there is no SensorSim-native placement for them.

All datasets run with ``dataset_name=None`` (generic path): the sampling rate is
read from D (25 Hz realdisp, 30 Hz realworld/mmfit) and P joints are validated
against the H3.6M joint→link dict, which is a superset covering all three.

Dtype note: D tensors are cast to float32 while B/P are built from float64
numpy -- this reproduces the exact dtype mix the registered ``wimusim`` engine
runs under (proven-good), so quaternion math stays consistent.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

import numpy as np

from engines.base import SimulationResult

from .index import Segment
from .loader import PPDAParams, install_import_guards, load
from .sampler import DRConfig, sample_params


class WIMUSimPPDAEngine:
    """Generate IMU signals from PPDA Dynamics with domain-randomized B/P/H/E."""

    name = "wimusim_ppda"
    version = "0.1.0"
    modality = "imu"
    description = (
        "WIMUSim IMU generation using PPDA fitted Dynamics (realdisp/realworld/"
        "mmfit) as the motion source, with B/P/H/E sampled by our pipeline."
    )

    def __init__(self, device: str = "cpu"):
        install_import_guards()
        import torch

        if device == "cuda" and not torch.cuda.is_available():
            device = "cpu"
        self.device = device

    # ------------------------------------------------------------------
    # B / P / H / D / E builders
    # ------------------------------------------------------------------
    def _build_B(self, pp: PPDAParams, params: dict):
        from wimusim.wimusim import WIMUSim

        scale = float(params.get("body_scale") or 1.0)
        overrides = params.get("custom_B_overrides") or {}

        if pp.dataset == "realdisp":
            from dataset_configs.realdisp import consts as realdisp
            rp = {k: np.asarray(v, dtype=np.float64) * scale
                  for k, v in realdisp.B_DEFAULT["rp"].items()}
            # custom_B_overrides (REALDISP-only): 'PARENT__CHILD' -> [x,y,z].
            # These replace the segment verbatim (agent nullifies body_scale when
            # present, so the non-overridden segments stay at their default 1.0x).
            if isinstance(overrides, dict) and overrides:
                for skey, vec in overrides.items():
                    parts = skey.split("__")
                    if len(parts) != 2:
                        continue
                    tkey = (parts[0], parts[1])
                    if tkey in rp:
                        rp[tkey] = np.asarray(vec, dtype=np.float64)
        else:
            rp = {k: v.detach().cpu().numpy().astype(np.float64) * scale
                  for k, v in pp.B.rp.items()}
        return WIMUSim.Body(rp=rp, device=self.device, requires_grad=False)

    def _build_P(self, pp: PPDAParams, params: dict, rng: np.random.Generator):
        from wimusim.wimusim import WIMUSim

        if pp.dataset == "realdisp":
            from dataset_configs.realdisp import consts as realdisp
            rp = {k: np.asarray(v, dtype=np.float64)
                  for k, v in deepcopy(realdisp.P_DEFAULT["rp"]).items()}
            ro = {k: np.asarray(v, dtype=np.float64)
                  for k, v in deepcopy(realdisp.P_DEFAULT["ro"]).items()}
        else:
            rp = {k: v.detach().cpu().numpy().astype(np.float64)
                  for k, v in pp.P.rp.items()}
            ro = {k: v.detach().cpu().numpy().astype(np.float64)
                  for k, v in pp.P.ro.items()}

        sigma_m = float(params.get("placement_perturbation_m", 0.0))
        sigma_deg = float(params.get("placement_perturbation_deg", 0.0))
        if sigma_m > 0:
            for k in list(rp.keys()):
                rp[k] = rp[k] + rng.normal(0.0, sigma_m, size=3)
        if sigma_deg > 0:
            for k in list(ro.keys()):
                ro[k] = ro[k] + np.deg2rad(rng.normal(0.0, sigma_deg, size=3))

        # loose_strap (REALDISP-only): +3 cm shift + 45 deg rotation on the RUA
        # IMU, per PARAMETERS.json semantics for the registered wimusim engine.
        if params.get("loose_strap") and pp.dataset == "realdisp":
            rua = ("R_SHOULDER", "RUA")
            if rua in rp:
                rp[rua] = rp[rua] + np.array([0.03, 0.0, 0.0])
            if rua in ro:
                ro[rua] = ro[rua] + np.deg2rad(np.array([0.0, 0.0, 45.0]))

        return WIMUSim.Placement(rp=rp, ro=ro, device=self.device, requires_grad=False)

    def _build_H(self, imu_names: list[str], params: dict):
        from wimusim.wimusim import WIMUSim

        a_s = float(params.get("acc_sigma", 0.05))
        g_s = float(params.get("gyro_sigma", 0.05))
        a_b = float(params.get("acc_bias", 0.0))
        g_b = float(params.get("gyro_bias", 0.0))
        ba = {n: np.array([a_b, a_b, a_b]) for n in imu_names}
        bg = {n: np.array([g_b, g_b, g_b]) for n in imu_names}
        sa = {n: np.array([a_s, a_s, a_s]) for n in imu_names}
        sg = {n: np.array([g_s, g_s, g_s]) for n in imu_names}
        return WIMUSim.Hardware(
            ba=ba, bg=bg, sa=sa, sg=sg, device=self.device, requires_grad=False
        )

    def _build_D(self, pp: PPDAParams, seg: Segment):
        import torch
        from wimusim.wimusim import WIMUSim

        s, e = seg.start, seg.end
        # detach first: PPDA optimizer-fitted D tensors carry requires_grad, and
        # a sliced/cast view of them is non-leaf, which Dynamics' requires_grad_
        # call rejects. detach() gives a clean leaf tensor.
        orientation = {
            j: q[s:e].detach().to(self.device).float()
            for j, q in pp.D.orientation.items()
        }
        trans_src = pp.D.translation.get("XYZ")
        translation = trans_src[s:e].detach().to(self.device).float()
        return WIMUSim.Dynamics(
            orientation=orientation,
            translation={"XYZ": translation},
            sample_rate=pp.sample_rate,
            data_type="tensor",
            device=self.device,
            requires_grad=False,
        )

    def _build_E(self, params: dict):
        import torch
        from wimusim.wimusim import WIMUSim

        g = torch.tensor([
            float(params.get("gravity_x", 0.0)),
            float(params.get("gravity_y", 0.0)),
            float(params.get("gravity_z", -9.81)),
        ], dtype=torch.float32)
        return WIMUSim.Environment(g=g, device=self.device, requires_grad=False)

    def _imu_names(self, pp: PPDAParams) -> list[str]:
        if pp.dataset == "realdisp":
            from dataset_configs.realdisp import consts as realdisp
            return list(realdisp.IMU_NAMES)
        return list(pp.imu_names)

    # ------------------------------------------------------------------
    # Output flattening
    # ------------------------------------------------------------------
    @staticmethod
    def _flatten(out: dict, sr: float, n: int):
        signals: dict[str, np.ndarray] = {}
        for imu, (acc_t, gyro_t) in out.items():
            acc = acc_t.detach().cpu().numpy()
            gyro = gyro_t.detach().cpu().numpy()
            for i, ax in enumerate("xyz"):
                signals[f"{imu}_acc_{ax}"] = acc[:, i].astype(np.float64)
                signals[f"{imu}_gyro_{ax}"] = gyro[:, i].astype(np.float64)
            signals[f"{imu}_acc_mag"] = np.sqrt((acc ** 2).sum(1)).astype(np.float64)
            signals[f"{imu}_gyro_mag"] = np.sqrt((gyro ** 2).sum(1)).astype(np.float64)
        time_arr = np.arange(n) / sr
        return signals, time_arr

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def generate(self, pp: PPDAParams, seg: Segment, seed: int,
                 dr_cfg: DRConfig | None = None,
                 params: dict | None = None) -> SimulationResult:
        """Generate one IMU stream for ``seg``.

        ``params`` — when supplied, an external B/P/H/E parameter dict (e.g. one
        produced by the SensorSim simulator agent and mapped through
        :func:`adapter.agent_params_to_generator`) is used verbatim. When
        ``None`` the built-in domain-randomization :func:`sampler.sample_params`
        draws from ``seed`` (original behaviour, unchanged).
        """
        import torch
        from wimusim.wimusim import WIMUSim

        torch.manual_seed(seed)
        np.random.seed(seed)
        rng = np.random.default_rng(seed)

        if params is None:
            params = sample_params(seed, dr_cfg)
        imu_names = self._imu_names(pp)

        B = self._build_B(pp, params)
        P = self._build_P(pp, params, rng)
        H = self._build_H(imu_names, params)
        D = self._build_D(pp, seg)
        E = self._build_E(params)

        sim = WIMUSim(B=B, D=D, P=P, H=H, E=E, device=self.device,
                      dataset_name=None, verbose=False)
        out = sim.simulate(mode="generate")

        n = seg.n_frames
        signals, time_arr = self._flatten(out, seg.sample_rate, n)

        return SimulationResult(
            signals=signals,
            time=time_arr,
            metadata={
                "dataset": seg.dataset,
                "label": seg.label,
                "activity_id": seg.activity_id,
                "clip_id": seg.clip_id,
                "member": seg.member,
                "imu_names": list(out.keys()),
                "joint_imu_pairs": [list(p) for p in P.joint_imu_pairs],
                "motion_source": "PPDA-D",
            },
            simulation_config={
                "sample_rate_hz": seg.sample_rate,
                "n_frames": n,
                "duration_s": seg.duration_s,
                "start": seg.start,
                "end": seg.end,
            },
            parameters_used=params,
            engine_name=self.name,
            engine_version=self.version,
        )

    def generate_draws(self, seg: Segment, n_draws: int = 3, base_seed: int = 0,
                       dr_cfg: DRConfig | None = None,
                       pp: PPDAParams | None = None) -> list[SimulationResult]:
        """Generate ``n_draws`` domain-randomized streams for one segment.

        The PPDA pickle is loaded once (or reused if ``pp`` is passed) and shared
        across draws; only B/P/H/E differ per draw.
        """
        if pp is None:
            pp = load(seg.member)
        return [self.generate(pp, seg, base_seed + i, dr_cfg) for i in range(n_draws)]


if __name__ == "__main__":
    # Self-check S4: generate one draw per dataset and report shapes/stats.
    from .index import build_segments
    from .loader import list_members

    eng = WIMUSimPPDAEngine(device="cpu")
    for ds in ("realdisp", "realworld", "mmfit"):
        m = list_members(ds)[0]
        pp = load(m)
        seg = build_segments(pp)[0]
        # keep runtime small: cap window at ~6 s
        cap = int(round(6 * seg.sample_rate))
        if seg.n_frames > cap:
            seg = Segment(seg.dataset, seg.member, seg.clip_id, seg.activity_id,
                          seg.label, seg.start, seg.start + cap, seg.sample_rate)
        res = eng.generate(pp, seg, seed=0)
        n_imu = len(res.metadata["imu_names"])
        first = res.metadata["imu_names"][0]
        acc = np.stack([res.signals[f"{first}_acc_{a}"] for a in "xyz"], 1)
        print(f"\n=== {ds} [{seg.label}] {seg.n_frames}f @ {seg.sample_rate}Hz ===")
        print(f"  IMUs({n_imu})={res.metadata['imu_names']}")
        print(f"  {first} acc mean={acc.mean(0).round(3)} "
              f"|a|~{np.linalg.norm(acc,axis=1).mean():.2f} m/s^2  "
              f"(expect ~9.8 at rest)")
        assert np.isfinite(acc).all(), "non-finite acc!"
    print("\nOK: all three datasets generated finite IMU signals")
