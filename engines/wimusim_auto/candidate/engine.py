"""WIMUSim forward simulator: virtual 6-axis IMU generation.

This module transcribes, directly from the paper

    Oishi, Birch, Roggen & Lago (2025),
    "WIMUSim: simulating realistic variabilities in wearable IMUs for
     human activity recognition", Front. Comput. Sci. 7:1514933,

the forward model  X_hat_IMU = f(B, D, P, H)  described in Section 3
(Eqs 1-8) and the parameter-identification objective of Section 4
(Eqs 9-15).  Nothing here is copied from, or reconstructed from, any
released implementation; every equation is written from the text and
the worked numeric example of Figure 3.

Coordinate / algebra conventions (all paper-silent choices are switchable
public parameters; the labelled defaults reproduce Figure 3):

* Quaternions are scalar-first ``(w, x, y, z)`` unit quaternions.
* Rotation of a vector by an orientation uses the active Hamilton operator
  ``v' = q v q^{-1}`` (Eqs 1, 3); the sensor-frame projection in Eqs 6, 8
  uses the inverse operator ``q^{-1} v q``.
* World "up" axis is +Z and gravity defaults to ``g = (0, 0, -9.81) m/s^2``.
* Accelerometer output is in m/s^2, gyroscope output in rad/s.

The engine is pure NumPy and deterministic given a fixed seed (or given an
explicitly injected noise driver).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

# --------------------------------------------------------------------------
# Public parameter defaults (single source of truth: PARAMETERS.json)
# --------------------------------------------------------------------------
_PARAM_PATH = Path(__file__).with_name("PARAMETERS.json")


def _load_param_defaults() -> dict[str, Any]:
    schema = json.loads(_PARAM_PATH.read_text(encoding="utf-8"))
    return {name: spec.get("default") for name, spec in schema["parameters"].items()}


_DEFAULTS = _load_param_defaults()


def _resolve(params: dict[str, Any], name: str) -> Any:
    if name in params and params[name] is not None:
        return params[name]
    return _DEFAULTS[name]


# ==========================================================================
# Quaternion algebra (scalar-first)  --  Eqs (2),(4) and the rotation used
# inside Eqs (1),(3),(6),(8).
# ==========================================================================
def quat_mul(a: np.ndarray, b: np.ndarray, product: str = "hamilton") -> np.ndarray:
    """Quaternion product (scalar-first).  Default is the Hamilton product.

    ``product="jpl"`` flips the sign of the vector cross term (the alternate
    left/right handedness catalogued in CL-conv-quatmul)."""
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    aw, ax, ay, az = a[..., 0], a[..., 1], a[..., 2], a[..., 3]
    bw, bx, by, bz = b[..., 0], b[..., 1], b[..., 2], b[..., 3]
    s = -1.0 if product == "jpl" else 1.0
    w = aw * bw - ax * bx - ay * by - az * bz
    x = aw * bx + ax * bw + s * (ay * bz - az * by)
    y = aw * by + ay * bw + s * (az * bx - ax * bz)
    z = aw * bz + az * bw + s * (ax * by - ay * bx)
    return np.stack([w, x, y, z], axis=-1)


def quat_conj(q: np.ndarray) -> np.ndarray:
    q = np.asarray(q, dtype=float)
    out = q.copy()
    out[..., 1:] *= -1.0
    return out


def quat_inv(q: np.ndarray) -> np.ndarray:
    q = np.asarray(q, dtype=float)
    n2 = np.sum(q * q, axis=-1, keepdims=True)
    return quat_conj(q) / n2


def quat_normalize(q: np.ndarray) -> np.ndarray:
    q = np.asarray(q, dtype=float)
    n = np.linalg.norm(q, axis=-1, keepdims=True)
    n = np.where(n == 0.0, 1.0, n)
    return q / n


def quat_rotate(
    q: np.ndarray,
    v: np.ndarray,
    *,
    inverse: bool = False,
    operator: str = "active",
    product: str = "hamilton",
) -> np.ndarray:
    """Rotate 3-vector ``v`` by orientation quaternion ``q``.

    With ``operator="active"`` the forward map is ``q v q^{-1}`` (Eqs 1, 3)
    and ``inverse=True`` gives ``q^{-1} v q`` (the sensor-frame projection in
    Eqs 6, 8).  ``operator="passive"`` swaps the two (CL-conv-quatmul)."""
    q = np.asarray(q, dtype=float)
    v = np.asarray(v, dtype=float)
    zeros = np.zeros(v.shape[:-1] + (1,))
    qv = np.concatenate([zeros, v], axis=-1)
    use_forward = (operator == "active") != bool(inverse)
    left, right = (q, quat_inv(q)) if use_forward else (quat_inv(q), q)
    out = quat_mul(quat_mul(left, qv, product), right, product)
    return out[..., 1:]


# ---- Euler <-> quaternion (Table 2 orientations, Eq (11) quat2euler) ------
def _axis_quat(axis: str, angle_rad: np.ndarray) -> np.ndarray:
    half = angle_rad / 2.0
    c = np.cos(half)
    s = np.sin(half)
    z = np.zeros_like(c)
    if axis == "x":
        return np.stack([c, s, z, z], axis=-1)
    if axis == "y":
        return np.stack([c, z, s, z], axis=-1)
    return np.stack([c, z, z, s], axis=-1)


def quat_from_euler(
    angles_deg: np.ndarray, order: str = "XYZ", product: str = "hamilton"
) -> np.ndarray:
    """Intrinsic Tait-Bryan Euler angles (degrees) -> quaternion.

    ``order`` names the intrinsic rotation sequence, e.g. "XYZ" applies the
    X rotation first (CL-conv-euler)."""
    angles = np.deg2rad(np.asarray(angles_deg, dtype=float))
    seq = order.lower()
    q = None
    for k, axis in enumerate(seq):
        qi = _axis_quat(axis, angles[..., k])
        q = qi if q is None else quat_mul(q, qi, product)  # intrinsic: right-multiply
    return quat_normalize(q)


def _rotmat(q: np.ndarray) -> np.ndarray:
    q = quat_normalize(q)
    w, x, y, z = q[..., 0], q[..., 1], q[..., 2], q[..., 3]
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ]
    )


def quat_to_euler(q: np.ndarray, order: str = "XYZ") -> np.ndarray:
    """Quaternion -> intrinsic Tait-Bryan Euler angles (degrees).

    Supports the two-most-common Tait-Bryan orders "XYZ" and "ZYX" used by
    the ROM regularizer (Eq 11) and Table 2."""
    q = np.atleast_2d(np.asarray(q, dtype=float))
    out = np.empty((q.shape[0], 3))
    for k in range(q.shape[0]):
        R = _rotmat(q[k])
        if order.upper() == "XYZ":
            # R = Rx @ Ry @ Rz  (intrinsic x-y-z)
            sy = R[0, 2]
            sy = max(-1.0, min(1.0, sy))
            ay = np.arcsin(sy)
            if abs(sy) < 1.0 - 1e-9:
                ax = np.arctan2(-R[1, 2], R[2, 2])
                az = np.arctan2(-R[0, 1], R[0, 0])
            else:
                ax = np.arctan2(R[2, 1], R[1, 1])
                az = 0.0
            out[k] = [ax, ay, az]
        else:  # ZYX
            sy = -R[2, 0]
            sy = max(-1.0, min(1.0, sy))
            ay = np.arcsin(sy)
            if abs(sy) < 1.0 - 1e-9:
                az = np.arctan2(R[1, 0], R[0, 0])
                ax = np.arctan2(R[2, 1], R[2, 2])
            else:
                az = np.arctan2(-R[0, 1], R[1, 1])
                ax = 0.0
            out[k] = [ax, ay, az]
    return np.rad2deg(out)


# ==========================================================================
# Kinematics  --  Section 3.1 (Eqs 1,2) and Section 3.2 (Eqs 3,4)
# ==========================================================================
def _toposort(body: dict[str, Any]) -> list[str]:
    joints = body["joints"]
    order: list[str] = []
    seen: set[str] = set()

    def visit(name: str) -> None:
        if name in seen:
            return
        parent = joints[name].get("parent")
        if parent is not None:
            visit(parent)
        seen.add(name)
        order.append(name)

    for name in joints:
        visit(name)
    return order


def forward_kinematics(
    body: dict[str, Any],
    dynamics: dict[str, Any],
    *,
    operator: str = "active",
    product: str = "hamilton",
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    """Animate the skeleton (Eqs 1,2).

    Returns ``(positions, orientations)`` dicts mapping joint name -> arrays of
    shape ``[T,3]`` and ``[T,4]``.  The BASE (root) position is taken directly
    from ``D_BASE_(xyz)`` (paper note under Eq 1); its orientation from the
    BASE dynamics quaternion (identity by default)."""
    joints = body["joints"]
    quats = dynamics["joint_quaternions"]
    base_xyz = np.asarray(dynamics["base_translation"], dtype=float)
    T = base_xyz.shape[0]
    base_ori = dynamics.get("base_orientation")

    positions: dict[str, np.ndarray] = {}
    orientations: dict[str, np.ndarray] = {}

    for name in _toposort(body):
        parent = joints[name].get("parent")
        if parent is None:  # BASE / root
            positions[name] = base_xyz.copy()
            if base_ori is not None:
                orientations[name] = quat_normalize(np.asarray(base_ori, dtype=float))
            else:
                q0 = np.zeros((T, 4))
                q0[:, 0] = 1.0
                orientations[name] = q0
            continue
        qp = orientations[parent]
        pp = positions[parent]
        rel = np.asarray(joints[name]["rel_pos"], dtype=float)
        rel = np.broadcast_to(rel, (T, 3))
        # Eq (1): p_c = p_p + rotate(q_p, B_rp)
        positions[name] = pp + quat_rotate(
            qp, rel, operator=operator, product=product
        )
        # Eq (2): q_c = q_p (x) D_c
        if name in quats:
            dc = quat_normalize(np.asarray(quats[name], dtype=float))
        else:
            dc = np.zeros((T, 4))
            dc[:, 0] = 1.0
        orientations[name] = quat_mul(qp, dc, product)
    return positions, orientations


def place_imu(
    p_parent: np.ndarray,
    q_parent: np.ndarray,
    rel_pos: np.ndarray,
    rel_ori: np.ndarray,
    *,
    operator: str = "active",
    product: str = "hamilton",
) -> tuple[np.ndarray, np.ndarray]:
    """IMU world pose (Eqs 3,4)."""
    rel_pos = np.broadcast_to(np.asarray(rel_pos, float), q_parent.shape[:-1] + (3,))
    p_imu = p_parent + quat_rotate(
        q_parent, rel_pos, operator=operator, product=product
    )  # Eq (3)
    rel_ori = np.broadcast_to(np.asarray(rel_ori, float), q_parent.shape)
    q_imu = quat_mul(q_parent, rel_ori, product)  # Eq (4)
    return p_imu, q_imu


# ==========================================================================
# Differentiation  --  Eq (5) linear acceleration, Eq (7) angular velocity
# ==========================================================================
def world_acceleration(pos: np.ndarray, dt: float, scheme: str = "gradient") -> np.ndarray:
    """Second time-derivative of an IMU world-position sequence (Eq 5)."""
    pos = np.asarray(pos, dtype=float)
    if scheme == "gradient":
        vel = np.gradient(pos, dt, axis=0, edge_order=2)
        return np.gradient(vel, dt, axis=0, edge_order=2)
    if scheme == "diff":
        acc = np.diff(pos, n=2, axis=0) / (dt * dt)
        # length shrinks by 2; pad edges by repeating first/last
        return np.concatenate([acc[:1], acc, acc[-1:]], axis=0)
    if scheme == "forward":
        vel = np.diff(pos, axis=0) / dt
        vel = np.concatenate([vel, vel[-1:]], axis=0)
        acc = np.diff(vel, axis=0) / dt
        return np.concatenate([acc, acc[-1:]], axis=0)
    raise ValueError(f"unknown accel_diff_scheme: {scheme}")


def world_angular_velocity(
    quats: np.ndarray,
    dt: float,
    *,
    extraction: str = "small_angle_2x",
    product: str = "hamilton",
) -> np.ndarray:
    """World-frame angular velocity from an orientation sequence (Eq 7).

    ``extraction`` selects how the 3-vector rate is pulled from the delta
    quaternion ``dq = q_t q_{t-1}^{-1}`` (CL-conv-angvel):

    * ``small_angle_2x`` : ``omega = 2 * vec(dq) / dt`` (default)
    * ``quat_log``       : ``omega = 2 * log(dq) / dt`` (exact axis-angle)
    * ``vec_no_factor``  : ``omega = vec(dq) / dt`` (literal Eq 7, no factor 2)
    """
    quats = quat_normalize(np.asarray(quats, dtype=float))
    T = quats.shape[0]
    omega = np.zeros((T, 3))
    for t in range(1, T):
        dq = quat_mul(quats[t], quat_inv(quats[t - 1]), product)
        if dq[0] < 0:  # canonical hemisphere
            dq = -dq
        if extraction == "small_angle_2x":
            omega[t] = 2.0 * dq[1:] / dt
        elif extraction == "vec_no_factor":
            omega[t] = dq[1:] / dt
        elif extraction == "quat_log":
            vnorm = np.linalg.norm(dq[1:])
            w = np.clip(dq[0], -1.0, 1.0)
            angle = 2.0 * np.arctan2(vnorm, w)
            axis = dq[1:] / vnorm if vnorm > 1e-12 else np.zeros(3)
            omega[t] = axis * angle / dt
        else:
            raise ValueError(f"unknown angvel_extraction: {extraction}")
    if T > 1:
        omega[0] = omega[1]
    return omega


# ==========================================================================
# Sensor models  --  Eq (6) accelerometer, Eq (8) gyroscope
# ==========================================================================
def accelerometer(
    q_imu: np.ndarray,
    a_world: np.ndarray,
    gravity: np.ndarray,
    bias: np.ndarray,
    noise: np.ndarray,
    *,
    operator: str = "active",
    product: str = "hamilton",
) -> np.ndarray:
    """Eq (6): a = q^{-1}(a_world - g)q + b_acc + N(0, sigma^2)."""
    gravity = np.asarray(gravity, dtype=float)
    local = quat_rotate(
        q_imu, a_world - gravity, inverse=True, operator=operator, product=product
    )
    return local + np.asarray(bias, float) + np.asarray(noise, float)


def gyroscope(
    q_imu: np.ndarray,
    omega_world: np.ndarray,
    bias: np.ndarray,
    noise: np.ndarray,
    *,
    operator: str = "active",
    product: str = "hamilton",
) -> np.ndarray:
    """Eq (8): omega = q^{-1} omega_world q + b_gyro + N(0, sigma^2)."""
    local = quat_rotate(
        q_imu, omega_world, inverse=True, operator=operator, product=product
    )
    return local + np.asarray(bias, float) + np.asarray(noise, float)


# ==========================================================================
# Identification objective  --  Section 4 (Eqs 9-15)
# ==========================================================================
def loss_rmse(
    x_acc: np.ndarray,
    xhat_acc: np.ndarray,
    x_gyro: np.ndarray,
    xhat_gyro: np.ndarray,
    alpha: float = 1.0,
    beta: float = 1.0,
) -> float:
    """Eq (10).  Single 1/|T| normalisation under one square root."""
    x_acc = np.asarray(x_acc, float)
    T = x_acc.shape[0]
    s = alpha * np.sum((x_acc - np.asarray(xhat_acc, float)) ** 2)
    s += beta * np.sum((np.asarray(x_gyro, float) - np.asarray(xhat_gyro, float)) ** 2)
    return float(np.sqrt(s / T))


def loss_rom(
    d_quats: dict[str, np.ndarray],
    rom_min: dict[str, np.ndarray],
    rom_max: dict[str, np.ndarray],
    order: str = "XYZ",
) -> float:
    """Eq (11): two-sided hinge on per-joint Euler angles vs ROM limits."""
    total = 0.0
    T = None
    for j, quats in d_quats.items():
        if j not in rom_min:
            continue
        quats = np.asarray(quats, float)
        T = quats.shape[0]
        eul = quat_to_euler(quats, order=order)  # [T,3] degrees
        hi = np.asarray(rom_max[j], float)
        lo = np.asarray(rom_min[j], float)
        total += float(
            np.sum(np.maximum(0.0, eul - hi)) + np.sum(np.maximum(0.0, lo - eul))
        )
    return total / T if T else 0.0


def _hinge_range(vectors: np.ndarray, vmin: np.ndarray, vmax: np.ndarray) -> float:
    vectors = np.asarray(vectors, float)
    vmax = np.asarray(vmax, float)
    vmin = np.asarray(vmin, float)
    return float(
        np.sum(np.maximum(0.0, vectors - vmax)) + np.sum(np.maximum(0.0, vmin - vectors))
    )


def loss_b_range(
    b_vectors: np.ndarray, b_min: np.ndarray, b_max: np.ndarray
) -> float:
    """Eq (12): hinge on each component of the B relative-position vectors."""
    return _hinge_range(b_vectors, b_min, b_max)


# L_P-range and L_H-range share the identical hinge form (Section 4.2).
loss_p_range = _hinge_range
loss_h_range = _hinge_range


def loss_b_sym(
    right_vectors: np.ndarray, left_vectors: np.ndarray, mirror_axis: str = "y"
) -> float:
    """Eq (13): sum of ||B_rp^R - mirror(B_rp^L)|| over left/right pairs.

    ``mirror`` reflects the left-side vector across the sagittal plane by
    flipping the mediolateral axis (default Y)."""
    right = np.asarray(right_vectors, float).reshape(-1, 3)
    left = np.asarray(left_vectors, float).reshape(-1, 3).copy()
    idx = {"x": 0, "y": 1, "z": 2}[mirror_axis]
    left[:, idx] *= -1.0
    return float(np.sum(np.linalg.norm(right - left, axis=-1)))


def loss_d_temp(d_series: dict[str, np.ndarray], n: int = 3) -> float:
    """Eq (14): mean squared n-th order temporal difference of D."""
    total = 0.0
    T = None
    for _, series in d_series.items():
        series = np.asarray(series, float)
        T = series.shape[0]
        diff = np.diff(series, n=n, axis=0)
        total += float(np.sum(diff ** 2))
    return total / T if T else 0.0


def loss_h_dist(noise_by_key: dict[str, np.ndarray]) -> float:
    """Eq (15): zero-mean penalty + coefficient-of-variation of |FFT|.

    ``noise_by_key`` maps (u,s,c) -> a length-T noise vector."""
    total = 0.0
    for _, vec in noise_by_key.items():
        vec = np.asarray(vec, float)
        mu = float(np.mean(vec))
        mag = np.abs(np.fft.rfft(vec))
        mean_mag = float(np.mean(mag))
        cov = float(np.std(mag) / mean_mag) if mean_mag > 0 else 0.0
        total += mu * mu + cov
    return total


def loss_total(terms: dict[str, float], lambdas: dict[str, float]) -> float:
    """Eq (9): L_RMSE + sum_k lambda_k L_k."""
    total = float(terms.get("rmse", 0.0))
    mapping = {
        "lambda1": "d_rom",
        "lambda2": "b_range",
        "lambda3": "p_range",
        "lambda4": "h_range",
        "lambda5": "b_sym",
        "lambda6": "d_temp",
        "lambda7": "h_dist",
    }
    for lam, key in mapping.items():
        total += float(lambdas.get(lam, 0.0)) * float(terms.get(key, 0.0))
    return total


# Per-experiment loss coefficients (Sections 6.1.2 / 6.2.1).
LAMBDA_PRESETS: dict[str, dict[str, float]] = {
    "digit": {
        "lambda1": 1e-3, "lambda2": 1e2, "lambda3": 1e3, "lambda4": 1e0,
        "lambda5": 0.0, "lambda6": 1e2, "lambda7": 1e-2,
    },
    "realdisp": {
        "lambda1": 1e0, "lambda2": 1e2, "lambda3": 1e3, "lambda4": 1e0,
        "lambda5": 1e1, "lambda6": 1e-2, "lambda7": 1e0,
    },
    "realworld": {  # stationary default; lambda6 -> 1e-2 for dynamic activities
        "lambda1": 1e0, "lambda2": 1e0, "lambda3": 1e0, "lambda4": 1e0,
        "lambda5": 1e0, "lambda6": 1e0, "lambda7": 1e0,
    },
    "realworld_dynamic": {
        "lambda1": 1e0, "lambda2": 1e0, "lambda3": 1e0, "lambda4": 1e0,
        "lambda5": 1e0, "lambda6": 1e-2, "lambda7": 1e0,
    },
}

# Sampling rates per experiment (Sections 6.1.1 / 6.2.1).
FS_PRESETS: dict[str, float] = {"digit": 100.0, "realdisp": 25.0, "realworld": 30.0}


def cpm_combinations(n: int) -> int:
    """Comprehensive Parameter Mixing yields n^4 combinations (Section 5.1)."""
    return int(n) ** 4


# Identification optimiser (Section 6.1.2).  The gradient-descent identification
# loop itself needs the authors' concurrently recorded IMU+motion data and a
# reverse-mode autograd engine; it is outside the scope of this forward NumPy
# simulator, so these are recorded as inspectable configuration constants.
OPTIMIZER = "adam"
ADAM_LR = 1e-4


def rotate_placement_orientation(
    rel_ori: np.ndarray, degrees: float, axis: str = "z", product: str = "hamilton"
) -> np.ndarray:
    """Compose an IMU relative orientation P_ro with a rotation of ``degrees``
    about ``axis`` (Fig. 5 'Rotated' / Fig. 7 sim-to-real modification)."""
    dq = _axis_quat(axis, np.array(float(np.deg2rad(degrees))))
    return quat_mul(np.asarray(rel_ori, float), dq, product)


def shift_placement_position(
    rel_pos: np.ndarray, distance: float, direction: np.ndarray
) -> np.ndarray:
    """Translate an IMU relative position P_rp by ``distance`` metres along the
    unit ``direction`` (Fig. 5 'Shifted': 3 cm toward the elbow => -X)."""
    d = np.asarray(direction, float)
    d = d / np.linalg.norm(d)
    return np.asarray(rel_pos, float) + float(distance) * d


# ==========================================================================
# Default digit-drawing scenario (Tables 1-2; Section 6.1)
# ==========================================================================
def default_body() -> dict[str, Any]:
    """Five-joint right-arm skeleton, Table 1 relative positions & ranges.

    ROM angle limits for the movable arm joints are taken from Figure 3."""
    return {
        "joints": {
            "BASE": {"parent": None, "rel_pos": [0.0, 0.0, 0.0]},
            "PELVIS": {
                "parent": "BASE", "rel_pos": [0.0, 0.0, 0.0],
                "pos_min": [-0.03, -0.03, -0.03], "pos_max": [0.03, 0.03, 0.03],
            },
            "R_CLAVICLE": {
                "parent": "PELVIS", "rel_pos": [0.0, 0.0, 0.43],
                "pos_min": [-0.03, -0.03, 0.40], "pos_max": [0.03, 0.03, 0.60],
            },
            "R_SHOULDER": {
                "parent": "R_CLAVICLE", "rel_pos": [0.22, 0.0, 0.0],
                "pos_min": [0.15, -0.10, -0.03], "pos_max": [0.35, 0.0, 0.03],
                "rom_min": [-140.0, -90.0, -30.0], "rom_max": [90.0, 90.0, 135.0],
            },
            "R_ELBOW": {
                "parent": "R_SHOULDER", "rel_pos": [0.27, 0.0, 0.0],
                "pos_min": [0.20, -0.03, -0.03], "pos_max": [0.30, 0.03, 0.03],
                "rom_min": [-90.0, 0.0, -5.0], "rom_max": [90.0, 0.0, 145.0],
            },
        }
    }


def default_placement(euler_order: str = "XYZ", product: str = "hamilton") -> dict[str, Any]:
    """Table 2 placement: TRS, RUA, RWR relative positions & orientations."""
    spec = {
        "TRS": {"parent": "PELVIS", "rel_pos": [0.0, 0.10, 0.24], "euler_deg": [-90.0, 0.0, 0.0],
                "pos_min": [-0.03, -0.05, 0.20], "pos_max": [0.03, 0.10, 0.50]},
        "RUA": {"parent": "R_SHOULDER", "rel_pos": [0.24, 0.0, 0.06], "euler_deg": [0.0, 0.0, 0.0],
                "pos_min": [0.05, -0.03, 0.03], "pos_max": [0.25, 0.03, 0.08]},
        "RWR": {"parent": "R_ELBOW", "rel_pos": [0.23, 0.0, 0.04], "euler_deg": [0.0, 0.0, 0.0],
                "pos_min": [0.10, -0.03, 0.02], "pos_max": [0.30, 0.03, 0.06]},
    }
    imus = {}
    for name, s in spec.items():
        q = quat_from_euler(np.asarray(s["euler_deg"]), order=euler_order, product=product)
        imus[name] = {
            "parent": s["parent"],
            "rel_pos": list(s["rel_pos"]),
            "rel_ori": [float(v) for v in q],
            "pos_min": s["pos_min"],
            "pos_max": s["pos_max"],
        }
    return {"imus": imus}


def default_hardware(noise_std: float = 0.05) -> dict[str, Any]:
    """Digit-drawing H init (Section 6.1.2): zero bias, noise std 0.05/axis."""
    imus = {}
    for name in ("TRS", "RUA", "RWR"):
        imus[name] = {
            "acc_bias": [0.0, 0.0, 0.0],
            "gyro_bias": [0.0, 0.0, 0.0],
            "acc_noise_std": [noise_std, noise_std, noise_std],
            "gyro_noise_std": [noise_std, noise_std, noise_std],
        }
    return {"imus": imus}


def default_dynamics(duration_s: float, fs: float) -> dict[str, Any]:
    """Deterministic smooth synthetic motion used as the default driver.

    This is an *input* to the forward model (analogous to a motion-capture
    D sequence), not part of the physics: the caller can replace it entirely
    by supplying ``params["dynamics"]``.  Each movable joint oscillates
    sinusoidally about a fixed axis; the BASE translates on a small ellipse."""
    T = max(3, int(round(duration_s * fs)))
    t = np.arange(T) / fs

    def osc(axis: str, amp: float, freq: float, phase: float) -> np.ndarray:
        angle = amp * np.sin(2 * np.pi * freq * t + phase)
        return _axis_quat(axis, angle)

    quats = {
        "PELVIS": osc("z", 0.20, 0.30, 0.0),
        "R_SHOULDER": osc("y", 0.40, 0.50, 0.4),
        "R_ELBOW": osc("z", 0.60, 0.70, 0.9),
    }
    base = np.zeros((T, 3))
    base[:, 0] = 0.02 * np.sin(2 * np.pi * 0.20 * t)
    base[:, 1] = 0.02 * np.cos(2 * np.pi * 0.20 * t)
    return {
        "joint_quaternions": {k: v.tolist() for k, v in quats.items()},
        "base_translation": base.tolist(),
    }


# ==========================================================================
# Noise driver (injectable)  --  CL-conv-noise-seed, EL-txt-noisegen
# ==========================================================================
def draw_noise(
    shape: tuple[int, int],
    std: np.ndarray,
    rng: np.random.Generator,
) -> np.ndarray:
    std = np.asarray(std, float)
    return rng.standard_normal(shape) * std


# ==========================================================================
# Top-level forward simulation  --  X_hat_IMU = f(B, D, P, H)
# ==========================================================================
def _quat_reorder(arr: np.ndarray, order: str) -> np.ndarray:
    arr = np.asarray(arr, float)
    if order == "scalar_last":  # (x,y,z,w) -> (w,x,y,z)
        return np.concatenate([arr[..., 3:4], arr[..., 0:3]], axis=-1)
    return arr


def _prepare_dynamics(dyn: dict[str, Any], quat_order: str) -> dict[str, Any]:
    out = {
        "joint_quaternions": {
            j: _quat_reorder(np.asarray(q, float), quat_order)
            for j, q in dyn["joint_quaternions"].items()
        },
        "base_translation": np.asarray(dyn["base_translation"], float),
    }
    if dyn.get("base_orientation") is not None:
        out["base_orientation"] = _quat_reorder(
            np.asarray(dyn["base_orientation"], float), quat_order
        )
    return out


def simulate(params: dict[str, Any]) -> dict[str, Any]:
    """Run WIMUSim forward and return a SensorSim response object.

    With ``params == {}`` the default digit-drawing scenario is simulated.
    Any of ``body``, ``dynamics``, ``placement``, ``hardware``,
    ``gravity`` and ``noise_override`` may be injected to drive the model."""
    if not isinstance(params, dict):
        raise TypeError("params must be a JSON object")

    preset = _resolve(params, "dataset_preset")
    fs = float(_resolve(params, "fs"))
    if "fs" not in params or params.get("fs") is None:
        fs = FS_PRESETS.get(preset, fs)
    if fs <= 0:
        raise ValueError("fs must be positive")
    dt = 1.0 / fs

    duration_s = float(_resolve(params, "duration_s"))
    seed = int(_resolve(params, "seed"))
    operator = _resolve(params, "rotation_operator")
    product = _resolve(params, "quaternion_product")
    quat_order = _resolve(params, "quaternion_order")
    euler_order = _resolve(params, "euler_order")
    accel_scheme = _resolve(params, "accel_diff_scheme")
    angvel = _resolve(params, "angvel_extraction")
    independent_streams = bool(_resolve(params, "noise_independent_streams"))
    gravity = np.asarray(_resolve(params, "gravity"), float)
    if gravity.shape != (3,):
        raise ValueError("gravity must be a length-3 vector")

    noise_std_default = 0.05 if preset == "digit" else 0.0

    # ---- assemble B, D, P, H (defaults or injected) ----
    body = params.get("body") or default_body()
    placement = params.get("placement") or default_placement(euler_order, product)
    hardware = params.get("hardware") or default_hardware(noise_std_default)
    if params.get("dynamics"):
        dyn_raw = params["dynamics"]
    else:
        dyn_raw = default_dynamics(duration_s, fs)
    dynamics = _prepare_dynamics(dyn_raw, quat_order)
    T = dynamics["base_translation"].shape[0]

    # ---- kinematics (Eqs 1,2) ----
    positions, orientations = forward_kinematics(
        body, dynamics, operator=operator, product=product
    )

    # ---- per-IMU sensor synthesis (Eqs 3-8) ----
    rng = np.random.default_rng(seed)
    if independent_streams:
        # separate, independent streams for accelerometer and gyroscope
        acc_rng = np.random.default_rng(seed)
        gyro_rng = np.random.default_rng(seed + 1)
    else:
        # a single shared, seeded RNG draws all noise (labelled default)
        acc_rng = rng
        gyro_rng = rng

    noise_override = params.get("noise_override") or {}

    signals: dict[str, list[float]] = {}
    imu_specs = placement["imus"]
    for name, pspec in imu_specs.items():
        parent = pspec["parent"]
        rel_ori = _quat_reorder(np.asarray(pspec["rel_ori"], float), quat_order)
        p_imu, q_imu = place_imu(
            positions[parent], orientations[parent],
            np.asarray(pspec["rel_pos"], float), rel_ori,
            operator=operator, product=product,
        )
        a_world = world_acceleration(p_imu, dt, scheme=accel_scheme)  # Eq 5
        w_world = world_angular_velocity(
            q_imu, dt, extraction=angvel, product=product
        )  # Eq 7

        hspec = hardware["imus"].get(name, {})
        acc_bias = np.asarray(hspec.get("acc_bias", [0.0, 0.0, 0.0]), float)
        gyro_bias = np.asarray(hspec.get("gyro_bias", [0.0, 0.0, 0.0]), float)
        acc_std = np.asarray(hspec.get("acc_noise_std", [0.0, 0.0, 0.0]), float)
        gyro_std = np.asarray(hspec.get("gyro_noise_std", [0.0, 0.0, 0.0]), float)

        ov = noise_override.get(name, {}) if isinstance(noise_override, dict) else {}
        if "acc" in ov:
            acc_noise = np.asarray(ov["acc"], float)
        else:
            acc_noise = draw_noise((T, 3), acc_std, acc_rng)
        if "gyro" in ov:
            gyro_noise = np.asarray(ov["gyro"], float)
        else:
            gyro_noise = draw_noise((T, 3), gyro_std, gyro_rng)

        acc = accelerometer(
            q_imu, a_world, gravity, acc_bias, acc_noise,
            operator=operator, product=product,
        )  # Eq 6
        gyro = gyroscope(
            q_imu, w_world, gyro_bias, gyro_noise,
            operator=operator, product=product,
        )  # Eq 8

        key = name.lower()
        for i, ax in enumerate("xyz"):
            signals[f"{key}_acc_{ax}"] = acc[:, i].tolist()
            signals[f"{key}_gyro_{ax}"] = gyro[:, i].tolist()

    time = (np.arange(T) / fs).tolist()
    response = {
        "time": time,
        "signals": signals,
        "metadata": {
            "engine": "external.wimusim",
            "imus": sorted(imu_specs),
            "n_timesteps": T,
            "channels_per_imu": 6,
        },
        "simulation_config": {
            "fs_hz": fs,
            "dt_s": dt,
            "duration_s": T / fs,
            "seed": seed,
            "dataset_preset": preset,
            "quaternion_order": quat_order,
            "quaternion_product": product,
            "rotation_operator": operator,
            "euler_order": euler_order,
            "accel_diff_scheme": accel_scheme,
            "angvel_extraction": angvel,
            "gravity": gravity.tolist(),
            "acc_units": "m/s^2",
            "gyro_units": "rad/s",
            "noise_independent_streams": independent_streams,
        },
    }
    return response
