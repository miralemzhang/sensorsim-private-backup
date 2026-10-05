"""22-link WIMUSim engine: same generation as the 19-link
:class:`ppda.generator.WIMUSimPPDAEngine`, but rendering on the SMPL 22-node
skeleton (``dataset_configs.realdisp.consts_22lk``).

The ONLY structural differences vs the 19-link engine:
  * B / P / imu_names come from ``consts_22lk`` (22 bones, 22 sensors).
  * ``_build_D`` requires the 22 SMPL nodes and identity-fills any the (already
    22lk-relabelled) input D lacks — for every dataset that includes the 3 pure
    filler nodes SPINE2 / L_FOOT / R_FOOT, plus realdisp's original unobserved
    nodes (now SPINE3/NECK/HEAD/wrists/ankles).

IMPORTANT: the input ``pp.D.orientation`` is expected to ALREADY use 22lk SMPL
node names (the build step relabels via ``consts_22lk.REMAP_19_TO_22`` once, so
BOTH caption and render see one consistent namespace). This engine therefore
does NOT remap names; it only identity-fills missing nodes. Root = PELVIS.
"""
from __future__ import annotations

import contextlib

import numpy as np

from .generator import WIMUSimPPDAEngine
from .loader import PPDAParams


class WIMUSimPPDA22Engine(WIMUSimPPDAEngine):
    """22-link (SMPL) variant of :class:`WIMUSimPPDAEngine`."""

    name = "wimusim_ppda_22lk"
    version = "0.1.0"

    def _sk(self):
        from dataset_configs.realdisp import consts_22lk as sk
        return sk

    # ------------------------------------------------------------------
    @contextlib.contextmanager
    def _link_dict_guard(self):
        """Temporarily register the 22 SMPL joint names in the H3.6M
        ``JOINT_WIMUSIM_LINK_DICT`` that WIMUSim(dataset_name=None) validates P/B
        against. Restored on exit so no shared 19-link config is mutated. The
        ``mode='generate'`` math path (wimusim.simulate) never READS this dict —
        it uses B.child_parent_pairs / rp / D.orientation / P only — so the value
        is irrelevant; this only satisfies the __init__ validation guard."""
        from dataset_configs.h36m import consts as h36m_consts
        sk = self._sk()
        d = h36m_consts.JOINT_WIMUSIM_LINK_DICT
        added = [j for j in sk.JOINT_ORDER if j not in d]
        for j in added:
            d[j] = j  # placeholder link (unused in the generate path)
        try:
            yield
        finally:
            for j in added:
                d.pop(j, None)

    def generate(self, *args, **kwargs):
        with self._link_dict_guard():
            return super().generate(*args, **kwargs)

    # ------------------------------------------------------------------
    def _build_B(self, pp: PPDAParams, params: dict):
        from wimusim.wimusim import WIMUSim
        sk = self._sk()

        scale = float(params.get("body_scale") or 1.0)
        overrides = params.get("custom_B_overrides") or {}
        rp = {k: np.asarray(v, dtype=np.float64) * scale
              for k, v in sk.B_DEFAULT["rp"].items()}
        if isinstance(overrides, dict) and overrides:
            for skey, vec in overrides.items():
                seg_parts = skey.split("__")
                if len(seg_parts) != 2:
                    continue
                tkey = (seg_parts[0], seg_parts[1])
                if tkey in rp:
                    rp[tkey] = np.asarray(vec, dtype=np.float64)
        return WIMUSim.Body(rp=rp, device=self.device, requires_grad=False)

    # ------------------------------------------------------------------
    def _build_P(self, pp: PPDAParams, params: dict, rng):
        from copy import deepcopy

        from wimusim.wimusim import WIMUSim
        sk = self._sk()

        rp = {k: np.asarray(v, dtype=np.float64)
              for k, v in deepcopy(sk.P_DEFAULT["rp"]).items()}
        ro = {k: np.asarray(v, dtype=np.float64)
              for k, v in deepcopy(sk.P_DEFAULT["ro"]).items()}

        sigma_m = float(params.get("placement_perturbation_m", 0.0))
        sigma_deg = float(params.get("placement_perturbation_deg", 0.0))
        if sigma_m > 0:
            for k in list(rp.keys()):
                rp[k] = rp[k] + rng.normal(0.0, sigma_m, size=3)
        if sigma_deg > 0:
            for k in list(ro.keys()):
                ro[k] = ro[k] + np.deg2rad(rng.normal(0.0, sigma_deg, size=3))

        # loose_strap (REALDISP-only): +3 cm shift + 45 deg on RUA (R_SHOULDER).
        if params.get("loose_strap") and pp.dataset == "realdisp":
            rua = ("R_SHOULDER", "RUA")
            if rua in rp:
                rp[rua] = rp[rua] + np.array([0.03, 0.0, 0.0])
            if rua in ro:
                ro[rua] = ro[rua] + np.deg2rad(np.array([0.0, 0.0, 45.0]))

        return WIMUSim.Placement(rp=rp, ro=ro, device=self.device,
                                 requires_grad=False)

    # ------------------------------------------------------------------
    def _build_D(self, pp: PPDAParams, seg):
        import torch

        from wimusim.wimusim import WIMUSim
        sk = self._sk()

        s, e = seg.start, seg.end
        orientation = {
            j: q[s:e].detach().to(self.device).float()
            for j, q in pp.D.orientation.items()
        }
        n = e - s
        # All 22 SMPL nodes are required (root + every child). Any node the input
        # D lacks (the 3 fillers SPINE2/L_FOOT/R_FOOT, plus realdisp's original
        # unobserved) is identity-filled: it rigidly follows its parent (no
        # independent joint rotation), which FK carries correctly to the sensor.
        required = {sk.ROOT_JOINT} | {
            child for child, _ in sk.JOINT_CHILD_PARENT_PAIRS}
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

    # ------------------------------------------------------------------
    def _imu_names(self, pp: PPDAParams) -> list[str]:
        sk = self._sk()
        return list(sk.IMU_NAMES_GEN)
