"""S4 -- WIMUSimPPDAEngine: generate IMU from PPDA-D + our sampled B/P/H/E.

Motion (D) is taken verbatim from a PPDA recording (sliced to a labelled,
native-rate window). Body (B), Placement (P), Hardware (H) and Environment (E)
are sampled by our pipeline (:mod:`sampler`) so one real motion clip yields many
domain-randomized IMU streams.

One unified 19-link skeleton (all datasets)
-------------------------------------------
Every dataset (realdisp / realworld / mmfit) is rendered on the SAME canonical
19-link skeleton (realworld's 20-joint tree minus NOSE): realdisp's verified
``B_DEFAULT`` (segment lengths / topology: BASE→PELVIS→BELLY→{NECK→HEAD;
R/L_CLAVICLE→SHOULDER→ELBOW→WRIST}, BASE→{R/L_HIP→KNEE→ANKLE}) + realdisp's
``P_DEFAULT`` (rp/ro for the 19 sensors). PPDA contributes ONLY the motion D:

* realworld / mmfit -- D is the full 20-joint fit and already covers all 19
  nodes (incl. wrist/ankle/head and the right side PPDA infers even when only
  left/2 sensors are worn), so it drives all 19 directly.
* realdisp -- D covers only the 12 nodes it instrumented; the remaining 7
  (BELLY/NECK/HEAD/R+L_WRIST/R+L_ANKLE) are identity-filled in ``_build_D`` so
  forward kinematics still carries the parent's motion to those nodes and their
  sensors (lever-arm) — exactly right for joints realdisp never observed.

Result: one skeleton + one placement shared across datasets, each driven purely
by its own real motion, with WIMUSim filling any sensor the dataset lacks. All
datasets run with ``dataset_name=None`` (generic path): the sampling rate is read
from D and the 19 P joints are validated against the H3.6M joint→link dict (a
superset that now also carries the HEAD/wrist/ankle keys).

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

        from dataset_configs.realdisp import consts as realdisp

        scale = float(params.get("body_scale") or 1.0)
        overrides = params.get("custom_B_overrides") or {}

        # Unified skeleton: ALL datasets use realdisp's canonical 19-node
        # B_DEFAULT (one skeleton + one placement). Each dataset supplies ONLY
        # its own D (motion); realworld/mmfit cover all 19 nodes directly, while
        # realdisp's 7 unobserved nodes are identity-filled in _build_D. The tree
        # (BASE→PELVIS→BELLY→NECK→HEAD / →CLAVICLE→SHOULDER→ELBOW→WRIST, BASE→HIP
        # →KNEE→ANKLE) matches realworld's fit exactly, so no retargeting is
        # needed.
        rp = {k: np.asarray(v, dtype=np.float64) * scale
              for k, v in realdisp.B_DEFAULT["rp"].items()}
        # custom_B_overrides: 'PARENT__CHILD' -> [x,y,z], replaces the segment
        # verbatim (agent nullifies body_scale when present, so non-overridden
        # segments stay at their default 1.0x).
        if isinstance(overrides, dict) and overrides:
            for skey, vec in overrides.items():
                seg_parts = skey.split("__")
                if len(seg_parts) != 2:
                    continue
                tkey = (seg_parts[0], seg_parts[1])
                if tkey in rp:
                    rp[tkey] = np.asarray(vec, dtype=np.float64)
        return WIMUSim.Body(rp=rp, device=self.device, requires_grad=False)

    def _build_P(self, pp: PPDAParams, params: dict, rng: np.random.Generator):
        from wimusim.wimusim import WIMUSim

        # Unified placement: ALL datasets use realdisp's canonical 19-sensor
        # P_DEFAULT (rp/ro). realworld/mmfit thus render the same 19 link nodes
        # as realdisp (their fitted <=7 / 2-sensor P is intentionally NOT used);
        # only D (motion) remains per-dataset.
        from dataset_configs.realdisp import consts as realdisp
        rp = {k: np.asarray(v, dtype=np.float64)
              for k, v in deepcopy(realdisp.P_DEFAULT["rp"]).items()}
        ro = {k: np.asarray(v, dtype=np.float64)
              for k, v in deepcopy(realdisp.P_DEFAULT["ro"]).items()}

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

        from dataset_configs.realdisp import consts as realdisp

        s, e = seg.start, seg.end
        # detach first: PPDA optimizer-fitted D tensors carry requires_grad, and
        # a sliced/cast view of them is non-leaf, which Dynamics' requires_grad_
        # call rejects. detach() gives a clean leaf tensor.
        orientation = {
            j: q[s:e].detach().to(self.device).float()
            for j, q in pp.D.orientation.items()
        }
        # Unified 19-link skeleton fill: WIMUSim's FK walks B.child_parent_pairs
        # (19 nodes) and indexes D.orientation[child] for EVERY node. A dataset
        # whose fit lacks some of these nodes (realdisp's D has only the 12 it
        # instrumented; it has no BELLY/NECK/HEAD/WRIST/ANKLE) would KeyError.
        # We fill each missing node with the identity quaternion [w,x,y,z]=[1,0,0,0]
        # (pytorch3d convention): the segment is rigidly attached to its parent
        # (no independent joint rotation), so FK still carries the parent's motion
        # to that node and its sensor (lever-arm), which is exactly right for a
        # joint that dataset never observed. realworld/mmfit already provide all
        # 19, so this only affects realdisp's 7 unobserved nodes.
        n = e - s
        required = {"BASE"} | {child for child, _ in realdisp.JOINT_CHILD_PARENT_PAIRS}
        for j in required:
            if j not in orientation:
                ident = torch.zeros((n, 4), dtype=torch.float32, device=self.device)
                ident[:, 0] = 1.0
                orientation[j] = ident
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
        # Unified 19-sensor set for ALL datasets (matches the shared P_DEFAULT in
        # _build_P). IMU_NAMES_GEN = the 9 real realdisp IMUs + 10 synthetic IMUs
        # (ROOT/RCL/LCL/BLY/NCK/HED/RWR/LWR/RAN/LAN), so Hardware is built for all
        # 19 link nodes.
        from dataset_configs.realdisp import consts as realdisp
        return list(getattr(realdisp, "IMU_NAMES_GEN", realdisp.IMU_NAMES))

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
