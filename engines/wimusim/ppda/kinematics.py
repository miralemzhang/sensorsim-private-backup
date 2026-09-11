"""Ground-truth kinematics from PPDA Dynamics (D) — the exact quantities that
back the caption's L2 (per-region structural) and L4 (relative / relational)
layers.

Everything is computed from ``D.orientation`` (per-joint LOCAL rotation
quaternions, wxyz — verified: ``q_child_world = q_parent_world * rel_q_child``,
so ``D.orientation[j]`` is joint j's rotation relative to its parent, i.e. the
anatomical joint angle) directly, so the values are EXACT for the synthetic clip
(no signal, no noise, no event detection).

L2 per-region STRUCTURAL scalars (each a different physical dimension):
  * angular-SPEED magnitude (deg/s RMS)   — how fast the joint turns
  * range of motion  ROM     (deg)        — how far it swings (principal axis)
  * rhythm / dominant frequency (Hz)      — how periodic, and how fast the cycle
  * trunk tilt from gravity  (deg)        — upright vs leaning posture

L4 RELATIONAL scalars (dimensionless / pattern — cross-region):
  * left/right coordination (alternating vs synchronised)  — sign-free, from the
    angular-speed envelopes (the signed principal-axis phase is NOT used: per-
    joint PCA axis signs are arbitrary and corrupt L/R phase — verified).

Two empirically-validated invariants this module relies on (see _investigate_l2):
  1. Features MUST be computed on the ACTIVITY SLICE, not the whole recording:
     realdisp packs ~24 activities into one file; the un-sliced knee "ROM" was
     190 deg (all activities) vs ~80 deg on the Walking slice. Callers pass the
     already-sliced quaternion series.
  2. The root joint (BASE) carries GLOBAL heading (yaw wraps 360 deg) — it is a
     world pose, not a joint angle, so it is excluded from ROM/rhythm and used
     only (its tilt) for trunk posture.

NOT computed (not grounded on the 12-link skeleton): cadence / stride /
gait-speed (no foot-contact events; fitted root translation carries no forward
displacement — verified), absolute VO2-style intensity (needs calibrated
wrist/hip cut-points).
"""
from __future__ import annotations

import numpy as np
import torch
import pytorch3d.transforms.rotation_conversions as rc

RAD2DEG = 180.0 / np.pi

# a joint whose RMS angular speed is below this (deg/s) is treated as inactive /
# not fitted (e.g. leaf ANKLE/WRIST/HEAD whose D is a constant) and is excluded
# from ROM / rhythm aggregation so it does not dilute a region.
INACTIVE_DEG_S = 1.0


def _as_tensor(q) -> torch.Tensor:
    if isinstance(q, torch.Tensor):
        return q.detach().to(torch.float64).cpu()
    return torch.as_tensor(np.asarray(q), dtype=torch.float64)


def _unit_continuous(q: torch.Tensor) -> torch.Tensor:
    """Unit quaternions with the double-cover resolved by CONTINUITY: flip each
    frame so consecutive quaternions lie in the same hemisphere. This removes the
    spurious sign jumps that otherwise corrupt the mean pose and ROM (verified:
    fixes L_KNEE, which had 61 raw sign flips)."""
    q = q / q.norm(dim=-1, keepdim=True).clamp_min(1e-12)
    if q.shape[0] < 2:
        return q
    dots = (q[1:] * q[:-1]).sum(dim=-1)
    step = torch.where(dots < 0, torch.tensor(-1.0, dtype=q.dtype), torch.tensor(1.0, dtype=q.dtype))
    sign = torch.ones(q.shape[0], dtype=q.dtype)
    sign[1:] = torch.cumprod(step, dim=0)
    return q * sign.unsqueeze(-1)


def angular_speed(q) -> np.ndarray:
    """Per-frame angular-speed magnitude (rad/frame) from a quaternion series
    (T,4). Central difference of the relative-rotation angle: for
    dq = q_{t+1} q_{t-1}^{-1}, angle = 2*atan2(|vec|,|w|). Frame- and
    convention-agnostic for the MAGNITUDE (all an activity scalar needs)."""
    q = _as_tensor(q)
    q = rc.standardize_quaternion(q / q.norm(dim=-1, keepdim=True).clamp_min(1e-12))
    q_inv = rc.quaternion_invert(q)
    dq = rc.quaternion_multiply(q[2:], q_inv[:-2])          # (T-2,4)
    w = dq[:, 0].abs().clamp(max=1.0)
    vec = dq[:, 1:].norm(dim=-1)
    angle = 2.0 * torch.atan2(vec, w)                        # rad over 2 frames
    omega = angle / 2.0                                      # rad / frame
    omega = torch.cat([omega[:1], omega, omega[-1:]])        # pad to T
    return omega.numpy()


def _rel_rotvec(q) -> np.ndarray:
    """(T,3) axis-angle (rad) of each frame RELATIVE to the clip-mean orientation.

    Working relative to the mean pose keeps the excursion well inside +/-180 deg,
    so it is free of the wrap-around / gimbal artefacts that corrupt raw Euler
    ranges. Double-cover is resolved by continuity first (robust mean)."""
    qa = _unit_continuous(_as_tensor(q))
    qref = qa.mean(dim=0)
    qref = qref / qref.norm().clamp_min(1e-12)
    q_rel = rc.quaternion_multiply(qa, rc.quaternion_invert(qref))
    rotvec = rc.quaternion_to_axis_angle(rc.standardize_quaternion(q_rel))
    return rotvec.numpy()


def _principal_axis(rotvec: np.ndarray) -> np.ndarray:
    """Unit axis of largest angular variance (first PCA component of rotvec)."""
    x = rotvec - rotvec.mean(axis=0)
    _, _, vh = np.linalg.svd(x, full_matrices=False)
    return vh[0]


def _primary_signal(q) -> np.ndarray:
    """1-D signed flexion signal (rad) about the joint's principal axis
    (wrap-safe, mean-removed)."""
    rv = _rel_rotvec(q)
    u = _principal_axis(rv)
    s = rv @ u
    return s - s.mean()


# ---------------------------------------------------------------------------
# L2 per-joint scalars
# ---------------------------------------------------------------------------
def joint_activity(D_or_dict, fs: float) -> dict[str, float]:
    """RMS angular speed per joint, in deg/s (exact activity scalar).

    Accepts either a Dynamics object (uses ``.orientation``) or a plain
    ``{joint: quaternion_series}`` dict (so callers can pass an activity slice)."""
    orient = getattr(D_or_dict, "orientation", D_or_dict)
    out: dict[str, float] = {}
    for j, q in orient.items():
        omega = angular_speed(q) * fs                        # rad/s
        out[j] = float(np.sqrt(np.mean(omega ** 2)) * RAD2DEG)
    return out


def joint_rom(orient: dict) -> dict[str, float]:
    """Range of motion per joint (deg): robust peak-to-peak (2.5-97.5 pct) of the
    signed rotation about the joint's principal axis, relative to the mean pose.

    Percentiles (not raw max-min) reject rare single-frame fitted-D spikes;
    the axis-angle basis is wrap/gimbal-safe. Validated on the Walking slice:
    knee ~80 deg, hip ~45 deg (vs a broken 190 deg over the un-sliced file)."""
    out: dict[str, float] = {}
    for j, q in orient.items():
        rv = _rel_rotvec(q)
        u = _principal_axis(rv)
        s = (rv @ u) * RAD2DEG
        lo, hi = np.percentile(s, [2.5, 97.5])
        out[j] = float(hi - lo)
    return out


def joint_rhythm(orient: dict, fs: float,
                 band: tuple[float, float] = (0.3, 3.0)) -> dict[str, dict]:
    """Dominant frequency (Hz) and spectral concentration of each joint's flexion
    signal. ``concentration`` = peak-bin power / total power in [0,1]; a value
    >~0.10 means the motion is genuinely periodic (rhythmic) at ``freq_hz``,
    while ~0 means aperiodic/irregular. Validated: Walking knee 0.66 Hz
    conc 0.4 (rhythmic); mmfit mixed-workout conc 0.001 (aperiodic)."""
    out: dict[str, dict] = {}
    for j, q in orient.items():
        sig = _primary_signal(q)
        n = len(sig)
        if n < 8 or np.std(sig) < 1e-9:
            out[j] = {"freq_hz": None, "concentration": 0.0}
            continue
        x = (sig - sig.mean()) * np.hanning(n)
        p = np.abs(np.fft.rfft(x)) ** 2
        f = np.fft.rfftfreq(n, d=1.0 / fs)
        m = (f >= band[0]) & (f <= band[1])
        if not m.any():
            out[j] = {"freq_hz": None, "concentration": 0.0}
            continue
        k = int(np.argmax(p[m]))
        out[j] = {"freq_hz": float(f[m][k]),
                  "concentration": float(p[m][k] / (p.sum() + 1e-12))}
    return out


def trunk_tilt(q_root) -> dict[str, float]:
    """Trunk posture: angle (deg) between the body's long axis (root body-z) and
    world-up ([0,0,1]). Yaw-invariant (rotation about world-up does not change
    it), so it is well-defined even though the root's heading wraps. Returns
    mean / std / p95. Validated: Walking 1 deg (upright), stairs 11 deg (slight
    lean), mixed workout 18+/-20 deg (dynamic bending)."""
    q = _unit_continuous(_as_tensor(q_root))
    R = rc.quaternion_to_matrix(rc.standardize_quaternion(q))    # (T,3,3)
    body_up = R[:, :, 2]                                          # body-z in world
    world_up = torch.tensor([0.0, 0.0, 1.0], dtype=torch.float64)
    cos = (body_up @ world_up).clamp(-1.0, 1.0)
    tilt = torch.acos(cos) * RAD2DEG
    return {"mean": float(tilt.mean()), "std": float(tilt.std()),
            "p95": float(np.percentile(tilt.numpy(), 95))}


# ---------------------------------------------------------------------------
# L4 relational scalar: left/right coordination (sign-free)
# ---------------------------------------------------------------------------
def _dominant_period_frames(q, fs: float,
                            band: tuple[float, float] = (0.3, 3.0)) -> int:
    sig = _primary_signal(q)
    n = len(sig)
    if n < 8 or np.std(sig) < 1e-9:
        return max(int(round(fs)), 2)
    x = (sig - sig.mean()) * np.hanning(n)
    p = np.abs(np.fft.rfft(x)) ** 2
    f = np.fft.rfftfreq(n, d=1.0 / fs)
    m = (f >= band[0]) & (f <= band[1])
    if not m.any():
        return max(int(round(fs)), 2)
    f0 = f[m][int(np.argmax(p[m]))]
    return max(int(round(fs / f0)), 2)


def coordination(q_a, q_b, fs: float) -> dict:
    """Left/right coordination from the (sign-free) angular-speed envelopes.

    corr0  = zero-lag correlation of the two speed envelopes.
    corrH  = correlation with one shifted by half a movement cycle.
    A homologous L/R pair that moves TOGETHER (squats, jumping) peaks at lag 0
    (corr0 high); a pair that ALTERNATES (walking, stairs) is out of step at
    lag 0 but aligns at half a cycle (corrH > corr0). This uses only speed
    MAGNITUDE, so it is immune to the per-joint PCA sign ambiguity that made the
    signed-phase estimate say "in phase" for walking legs (verified)."""
    sa = angular_speed(q_a) * fs
    sb = angular_speed(q_b) * fs
    sa = (sa - sa.mean()) / (sa.std() + 1e-12)
    sb = (sb - sb.mean()) / (sb.std() + 1e-12)
    n = len(sa)
    corr0 = float(np.dot(sa, sb) / n)
    period = _dominant_period_frames(q_a, fs)
    half = period // 2
    corrH = (float(np.dot(sa[:n - half], sb[half:]) / (n - half))
             if 0 < half < n else float("nan"))

    # require a reasonably strong envelope correlation before asserting a pattern;
    # weak / non-rhythmic limbs (e.g. barely-swinging arms) stay "loosely coupled"
    # rather than being force-labelled (verified: avoids a spurious "synchronised"
    # for the near-still walking arms, corr0 0.25).
    strongest = max(corr0, corrH if not np.isnan(corrH) else -1.0)
    if strongest < 0.35:
        word = "loosely / independently coupled"
    elif np.isnan(corrH) or corr0 >= corrH:
        word = "synchronised (the two sides move together)"
    else:
        word = "alternating (the two sides move out of step)"
    return {"corr0": corr0, "corr_half": corrH, "word": word}
