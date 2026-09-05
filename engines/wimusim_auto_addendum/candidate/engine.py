"""WIMUSim forward model: virtual 6-axis wearable-IMU simulator.

This module implements the forward simulation function described in the
paper "WIMUSim: simulating realistic variabilities in wearable IMUs for
human activity recognition" (Oishi et al., 2025), Sections 3.1-3.3,
Equations (1)-(8).  It writes the mathematics directly from the paper and
the evaluation addendum; it does not use, import, or reconstruct any
released implementation.

Model summary
-------------
The simulator maps four parameter sets to virtual IMU data:

    X_hat_IMU = f(B, D, P, H)

* B (Body):      a skeletal directed tree.  Each edge (parent, child) has a
                 relative position vector ``rp`` (metres) at the default
                 posture (Eq. 1, Table 1).
* D (Dynamics):  per movable joint, a time series of orientation quaternions
                 relative to the parent (Eq. 2); plus the BASE joint's
                 translation series ``base_translation`` (D_BASE_(xyz)) and
                 optional BASE orientation series.
* P (Placement): per IMU, a relative position ``rp`` (Eq. 3) and a relative
                 orientation ``ro`` (Eq. 4).  Per addendum AD-WIM-03 ``ro`` is
                 a 3-vector of XYZ Euler angles (radians by default).
* H (Hardware):  per IMU accelerometer/gyroscope bias and Gaussian noise
                 standard deviation (Eqs. 6, 8).

Forward kinematics (Eqs. 1-4) produce, for each IMU, a world-frame position
and orientation series.  Equation (5) differentiates the position twice to
obtain world-frame linear acceleration; Eq. (6) removes gravity and rotates
into the IMU local frame, adding bias and noise.  Equation (7)/AD-WIM-06
turns the orientation series into world-frame angular velocity; Eq. (8)
rotates it into the local frame and adds bias and noise.

Every numerical convention the paper leaves open is a switchable public
parameter with a labelled default (see PARAMETERS.json and DECISIONS.json).
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

# ---------------------------------------------------------------------------
# Labelled defaults (public parameter surface mirrored in PARAMETERS.json).
# ---------------------------------------------------------------------------

DEFAULT_SAMPLING_RATE_HZ = 100.0          # AD-WIM-07 dt = 1 / sampling_rate_hz
DEFAULT_DURATION_S = 1.0
DEFAULT_SEED = 0
DEFAULT_GRAVITY = [0.0, 0.0, -9.8]        # AD-WIM-04 world-frame gravity

DEFAULT_QUATERNION_ORDER = "wxyz"         # AD-WIM-02 scalar-first
DEFAULT_ROTATION_CONVENTION = "hamilton_active"   # AD-WIM-02
DEFAULT_PLACEMENT_ORI_FORMAT = "euler_xyz"        # AD-WIM-03
DEFAULT_PLACEMENT_ORI_UNIT = "rad"                # AD-WIM-03 (radians)
DEFAULT_PLACEMENT_EULER_CONVENTION = "intrinsic_xyz"  # AD-WIM-03 sub-choice
DEFAULT_SECOND_DERIVATIVE = "double_first_difference"   # AD-WIM-05
DEFAULT_ANGULAR_VELOCITY = "centered_euler_xyz"         # AD-WIM-06
DEFAULT_GYRO_UNIT = "rad_s"               # AD-WIM-01
DEFAULT_ACCEL_UNIT = "m_s2"               # AD-WIM-01
DEFAULT_NOISE_SAMPLING = "gaussian_iid"   # Sec. 4.5 / addendum scope note

# Body B: Table 1 initial relative positions (metres).
DEFAULT_BODY: Dict[str, Any] = {
    "root": "BASE",
    "edges": [
        {"parent": "BASE", "child": "PELVIS", "rp": [0.0, 0.0, 0.0]},
        {"parent": "PELVIS", "child": "R_CLAVICLE", "rp": [0.0, 0.0, 0.43]},
        {"parent": "R_CLAVICLE", "child": "R_SHOULDER", "rp": [0.22, 0.0, 0.0]},
        {"parent": "R_SHOULDER", "child": "R_ELBOW", "rp": [0.27, 0.0, 0.0]},
    ],
}

# Placement P: Table 2 initial relative positions (metres) and orientations.
# Orientation is XYZ-Euler radians (AD-WIM-03); TRS is -90 deg about X.
DEFAULT_PLACEMENT: Dict[str, Any] = {
    "imus": [
        {"name": "TRS", "parent": "PELVIS", "rp": [0.0, 0.10, 0.24],
         "ro": [-math.pi / 2.0, 0.0, 0.0]},
        {"name": "RUA", "parent": "R_SHOULDER", "rp": [0.24, 0.0, 0.06],
         "ro": [0.0, 0.0, 0.0]},
        {"name": "RWR", "parent": "R_ELBOW", "rp": [0.23, 0.0, 0.04],
         "ro": [0.0, 0.0, 0.0]},
    ],
}

# Hardware H default per IMU sensor (Sec. 6.1.2): bias 0, noise std 0.05.
DEFAULT_HW_BIAS = [0.0, 0.0, 0.0]
DEFAULT_HW_SIGMA = [0.05, 0.05, 0.05]

IDENTITY_QUAT_WXYZ = (1.0, 0.0, 0.0, 0.0)


# ---------------------------------------------------------------------------
# Quaternion algebra (internally scalar-first w, x, y, z; Hamilton product).
# ---------------------------------------------------------------------------

def _as_float_array(value: Any, name: str) -> np.ndarray:
    arr = np.asarray(value, dtype=np.float64)
    if not np.all(np.isfinite(arr)):
        raise ValueError(f"{name} contains non-finite values")
    return arr


def qmul(q1: np.ndarray, q2: np.ndarray) -> np.ndarray:
    """Hamilton product of scalar-first quaternions (broadcasting on ...,4)."""
    w1, x1, y1, z1 = q1[..., 0], q1[..., 1], q1[..., 2], q1[..., 3]
    w2, x2, y2, z2 = q2[..., 0], q2[..., 1], q2[..., 2], q2[..., 3]
    return np.stack(
        [
            w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2,
            w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
            w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2,
            w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2,
        ],
        axis=-1,
    )


def qconj(q: np.ndarray) -> np.ndarray:
    out = np.array(q, dtype=np.float64, copy=True)
    out[..., 1:] = -out[..., 1:]
    return out


def qnorm(q: np.ndarray) -> np.ndarray:
    return np.sqrt(np.sum(q * q, axis=-1, keepdims=True))


def qinv(q: np.ndarray) -> np.ndarray:
    n2 = np.sum(q * q, axis=-1, keepdims=True)
    return qconj(q) / n2


def _vec_to_quat(v: np.ndarray) -> np.ndarray:
    zeros = np.zeros(v.shape[:-1] + (1,), dtype=np.float64)
    return np.concatenate([zeros, v], axis=-1)


def rotate_active(q: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Active rotation q (0, v) q^-1  (AD-WIM-02)."""
    vq = _vec_to_quat(v)
    return qmul(qmul(q, vq), qinv(q))[..., 1:]


def rotate_passive(q: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Passive rotation q^-1 (0, v) q."""
    vq = _vec_to_quat(v)
    return qmul(qmul(qinv(q), vq), q)[..., 1:]


# ---------------------------------------------------------------------------
# XYZ Euler <-> quaternion (intrinsic X-Y-Z, i.e. R = Rx(a) Ry(b) Rz(c)).
# ---------------------------------------------------------------------------

def euler_xyz_to_quat(angles: np.ndarray, convention: str = "intrinsic_xyz") -> np.ndarray:
    """Convert XYZ Euler angles (radians) to a scalar-first quaternion.

    ``convention='intrinsic_xyz'`` (default) composes q = qx(a) * qy(b) * qz(c)
    (Hamilton), i.e. the intrinsic X-then-Y-then-Z rotation R = Rx(a)Ry(b)Rz(c).
    ``convention='extrinsic_xyz'`` composes q = qz(c) * qy(b) * qx(a), i.e. a
    rotation about the fixed world axes X then Y then Z (equivalently intrinsic
    ZYX).  The addendum (AD-WIM-03) says 'XYZ Euler' without disambiguating the
    two; they coincide for single-axis/identity angles and differ only at
    second order for multi-axis angles.
    """
    angles = np.asarray(angles, dtype=np.float64)
    a, b, c = angles[..., 0], angles[..., 1], angles[..., 2]
    ha, hb, hc = a / 2.0, b / 2.0, c / 2.0
    qx = np.stack([np.cos(ha), np.sin(ha), np.zeros_like(ha), np.zeros_like(ha)], axis=-1)
    qy = np.stack([np.cos(hb), np.zeros_like(hb), np.sin(hb), np.zeros_like(hb)], axis=-1)
    qz = np.stack([np.cos(hc), np.zeros_like(hc), np.zeros_like(hc), np.sin(hc)], axis=-1)
    if convention == "extrinsic_xyz":
        return qmul(qmul(qz, qy), qx)
    if convention != "intrinsic_xyz":
        raise ValueError(f"unknown Euler convention: {convention}")
    return qmul(qmul(qx, qy), qz)


def quat_to_matrix(q: np.ndarray) -> np.ndarray:
    """Rotation matrix R with R v = active rotation of v by unit q."""
    q = q / qnorm(q)
    w, x, y, z = q[..., 0], q[..., 1], q[..., 2], q[..., 3]
    r00 = 1 - 2 * (y * y + z * z)
    r01 = 2 * (x * y - w * z)
    r02 = 2 * (x * z + w * y)
    r10 = 2 * (x * y + w * z)
    r11 = 1 - 2 * (x * x + z * z)
    r12 = 2 * (y * z - w * x)
    r20 = 2 * (x * z - w * y)
    r21 = 2 * (y * z + w * x)
    r22 = 1 - 2 * (x * x + y * y)
    row0 = np.stack([r00, r01, r02], axis=-1)
    row1 = np.stack([r10, r11, r12], axis=-1)
    row2 = np.stack([r20, r21, r22], axis=-1)
    return np.stack([row0, row1, row2], axis=-2)


def quat_to_euler_xyz(q: np.ndarray) -> np.ndarray:
    """Inverse of :func:`euler_xyz_to_quat` (intrinsic XYZ extraction)."""
    r = quat_to_matrix(q)
    r02 = np.clip(r[..., 0, 2], -1.0, 1.0)
    b = np.arcsin(r02)
    a = np.arctan2(-r[..., 1, 2], r[..., 2, 2])
    c = np.arctan2(-r[..., 0, 1], r[..., 0, 0])
    return np.stack([a, b, c], axis=-1)


# ---------------------------------------------------------------------------
# Finite-difference operators.
# ---------------------------------------------------------------------------

def first_derivative(x: np.ndarray, dt: float) -> np.ndarray:
    """Centred interior first difference with one-sided ends (AD-WIM-05).

    interior: (x[t+1]-x[t-1])/(2 dt); first: (x[1]-x[0])/dt;
    last: (x[-1]-x[-2])/dt.
    """
    x = np.asarray(x, dtype=np.float64)
    n = x.shape[0]
    out = np.zeros_like(x)
    if n == 1:
        return out
    out[0] = (x[1] - x[0]) / dt
    out[-1] = (x[-1] - x[-2]) / dt
    if n > 2:
        out[1:-1] = (x[2:] - x[:-2]) / (2.0 * dt)
    return out


def second_derivative(x: np.ndarray, dt: float, scheme: str) -> np.ndarray:
    if scheme == "double_first_difference":
        return first_derivative(first_derivative(x, dt), dt)
    if scheme == "central_second_difference":
        x = np.asarray(x, dtype=np.float64)
        n = x.shape[0]
        out = np.zeros_like(x)
        if n < 3:
            return out
        out[1:-1] = (x[2:] - 2.0 * x[1:-1] + x[:-2]) / (dt * dt)
        out[0] = out[1]
        out[-1] = out[-2]
        return out
    if scheme == "gradient_twice":
        g1 = np.gradient(x, dt, axis=0)
        return np.gradient(g1, dt, axis=0)
    raise ValueError(f"unknown second_derivative_scheme: {scheme}")


# ---------------------------------------------------------------------------
# Configuration and parameter parsing.
# ---------------------------------------------------------------------------

class Config:
    """Resolved run configuration (conventions + scientific parameters)."""

    def __init__(self, params: Dict[str, Any]) -> None:
        p = params or {}

        self.sampling_rate_hz = float(p.get("sampling_rate_hz", DEFAULT_SAMPLING_RATE_HZ))
        if not math.isfinite(self.sampling_rate_hz) or self.sampling_rate_hz <= 0:
            raise ValueError("sampling_rate_hz must be a positive finite number")
        self.dt = 1.0 / self.sampling_rate_hz  # AD-WIM-07

        self.duration_s = float(p.get("duration_s", DEFAULT_DURATION_S))
        if not math.isfinite(self.duration_s) or self.duration_s <= 0:
            raise ValueError("duration_s must be a positive finite number")

        self.seed = int(p.get("seed", DEFAULT_SEED))

        self.quaternion_order = str(p.get("quaternion_order", DEFAULT_QUATERNION_ORDER))
        if self.quaternion_order not in ("wxyz", "xyzw"):
            raise ValueError("quaternion_order must be 'wxyz' or 'xyzw'")

        self.rotation_convention = str(
            p.get("rotation_convention", DEFAULT_ROTATION_CONVENTION)
        )
        if self.rotation_convention not in (
            "hamilton_active",
            "hamilton_passive",
            "jpl_active",
        ):
            raise ValueError("unsupported rotation_convention")

        self.placement_ori_format = str(
            p.get("placement_orientation_format", DEFAULT_PLACEMENT_ORI_FORMAT)
        )
        if self.placement_ori_format not in ("euler_xyz", "quaternion"):
            raise ValueError("unsupported placement_orientation_format")

        self.placement_ori_unit = str(
            p.get("placement_orientation_unit", DEFAULT_PLACEMENT_ORI_UNIT)
        )
        if self.placement_ori_unit not in ("rad", "deg"):
            raise ValueError("placement_orientation_unit must be 'rad' or 'deg'")

        self.placement_euler_convention = str(
            p.get("placement_euler_convention", DEFAULT_PLACEMENT_EULER_CONVENTION)
        )
        if self.placement_euler_convention not in ("intrinsic_xyz", "extrinsic_xyz"):
            raise ValueError("placement_euler_convention must be 'intrinsic_xyz' or 'extrinsic_xyz'")

        self.second_derivative_scheme = str(
            p.get("second_derivative_scheme", DEFAULT_SECOND_DERIVATIVE)
        )
        self.angular_velocity_scheme = str(
            p.get("angular_velocity_scheme", DEFAULT_ANGULAR_VELOCITY)
        )
        if self.angular_velocity_scheme not in (
            "centered_euler_xyz",
            "forward_consecutive",
        ):
            raise ValueError("unsupported angular_velocity_scheme")

        self.gyro_unit = str(p.get("gyro_unit", DEFAULT_GYRO_UNIT))
        if self.gyro_unit not in ("rad_s", "deg_s"):
            raise ValueError("gyro_unit must be 'rad_s' or 'deg_s'")
        self.accel_unit = str(p.get("accel_unit", DEFAULT_ACCEL_UNIT))
        if self.accel_unit not in ("m_s2", "g"):
            raise ValueError("accel_unit must be 'm_s2' or 'g'")

        self.noise_sampling = str(p.get("noise_sampling", DEFAULT_NOISE_SAMPLING))
        if self.noise_sampling not in ("gaussian_iid", "none"):
            raise ValueError("noise_sampling must be 'gaussian_iid' or 'none'")

        gravity = p.get("gravity", DEFAULT_GRAVITY)
        gvec = _as_float_array(gravity, "gravity")
        if gvec.shape != (3,):
            raise ValueError("gravity must be a length-3 vector")
        self.gravity = gvec

        self.injected_noise = p.get("injected_noise", {}) or {}
        if not isinstance(self.injected_noise, dict):
            raise ValueError("injected_noise must be an object keyed by IMU name")

    # -- quaternion order helpers --
    def to_internal_quat(self, arr: np.ndarray) -> np.ndarray:
        """Reorder incoming quaternions to internal scalar-first (w,x,y,z)."""
        arr = np.asarray(arr, dtype=np.float64)
        if self.quaternion_order == "wxyz":
            return arr
        # xyzw -> wxyz
        return np.concatenate([arr[..., 3:4], arr[..., 0:3]], axis=-1)

    # -- rotation helpers depending on chosen convention --
    def compose(self, q_parent: np.ndarray, q_rel: np.ndarray) -> np.ndarray:
        """Eq.(2)/(4) composition q_parent * q_rel."""
        if self.rotation_convention == "jpl_active":
            return qmul(q_rel, q_parent)
        return qmul(q_parent, q_rel)

    def local_to_world(self, q: np.ndarray, v: np.ndarray) -> np.ndarray:
        """Rotate a vector defined in the frame of q into the world frame."""
        if self.rotation_convention == "hamilton_passive":
            return rotate_passive(q, v)
        return rotate_active(q, v)

    def world_to_local(self, q: np.ndarray, v: np.ndarray) -> np.ndarray:
        """Rotate a world-frame vector into the local frame of q."""
        if self.rotation_convention == "hamilton_passive":
            return rotate_active(q, v)
        return rotate_passive(q, v)


# ---------------------------------------------------------------------------
# Dynamics construction.
# ---------------------------------------------------------------------------

def _smoothstep(n: int) -> np.ndarray:
    if n <= 1:
        return np.zeros(n, dtype=np.float64)
    s = np.linspace(0.0, 1.0, n)
    return 3.0 * s * s - 2.0 * s * s * s


def _default_dynamics(cfg: Config, joints: Sequence[str]) -> Dict[str, Any]:
    """Default animation: rotate R_ELBOW 0->90 deg about its Z axis."""
    n = max(1, int(round(cfg.duration_s * cfg.sampling_rate_hz)))
    joint_orientations: Dict[str, List[List[float]]] = {}
    if "R_ELBOW" in joints:
        theta = _smoothstep(n) * (math.pi / 2.0)
        q = np.stack(
            [np.cos(theta / 2.0), np.zeros(n), np.zeros(n), np.sin(theta / 2.0)],
            axis=-1,
        )
        joint_orientations["R_ELBOW"] = q.tolist()
    return {
        "num_steps": n,
        "base_translation": np.zeros((n, 3), dtype=np.float64).tolist(),
        "joint_orientations": joint_orientations,
    }


def _resolve_num_steps(dynamics: Dict[str, Any]) -> int:
    if "base_translation" in dynamics and dynamics["base_translation"] is not None:
        arr = np.asarray(dynamics["base_translation"], dtype=np.float64)
        if arr.ndim == 2 and arr.shape[0] > 0:
            return arr.shape[0]
    if "base_orientation" in dynamics and dynamics["base_orientation"] is not None:
        arr = np.asarray(dynamics["base_orientation"], dtype=np.float64)
        if arr.ndim == 2 and arr.shape[0] > 0:
            return arr.shape[0]
    jo = dynamics.get("joint_orientations") or {}
    for series in jo.values():
        arr = np.asarray(series, dtype=np.float64)
        if arr.ndim == 2 and arr.shape[0] > 0:
            return arr.shape[0]
    if "num_steps" in dynamics and dynamics["num_steps"]:
        return int(dynamics["num_steps"])
    raise ValueError("dynamics does not determine a number of time steps")


# ---------------------------------------------------------------------------
# Forward model.
# ---------------------------------------------------------------------------

def _topological_order(body: Dict[str, Any]) -> Tuple[str, Dict[str, Tuple[str, np.ndarray]]]:
    root = body.get("root", "BASE")
    edges = body.get("edges", [])
    parent_of: Dict[str, Tuple[str, np.ndarray]] = {}
    children: Dict[str, List[str]] = {root: []}
    for e in edges:
        parent, child = e["parent"], e["child"]
        rp = _as_float_array(e.get("rp", [0.0, 0.0, 0.0]), f"B_rp[{parent},{child}]")
        if rp.shape != (3,):
            raise ValueError(f"B_rp for ({parent},{child}) must be length 3")
        parent_of[child] = (parent, rp)
        children.setdefault(parent, []).append(child)
        children.setdefault(child, [])
    # BFS from root gives a valid parent-before-child ordering.
    order: List[str] = []
    stack = [root]
    seen = set()
    while stack:
        node = stack.pop(0)
        if node in seen:
            raise ValueError("body tree contains a cycle")
        seen.add(node)
        order.append(node)
        stack.extend(children.get(node, []))
    return root, parent_of, order  # type: ignore[return-value]


def _joint_dynamics(
    cfg: Config, dynamics: Dict[str, Any], joint: str, n: int
) -> np.ndarray:
    jo = dynamics.get("joint_orientations") or {}
    if joint in jo and jo[joint] is not None:
        q = cfg.to_internal_quat(_as_float_array(jo[joint], f"D[{joint}]"))
        if q.shape != (n, 4):
            raise ValueError(f"D[{joint}] must have shape [{n},4]")
        return q
    ident = np.tile(np.array(IDENTITY_QUAT_WXYZ, dtype=np.float64), (n, 1))
    return ident


def run_forward(
    body: Dict[str, Any],
    dynamics: Dict[str, Any],
    placement: Dict[str, Any],
    hardware: Dict[str, Any],
    cfg: Config,
) -> Dict[str, Any]:
    root, parent_of, order = _topological_order(body)
    n = _resolve_num_steps(dynamics)
    dt = cfg.dt

    # BASE translation and orientation.
    if dynamics.get("base_translation") is not None:
        base_pos = _as_float_array(dynamics["base_translation"], "base_translation")
        if base_pos.shape != (n, 3):
            raise ValueError("base_translation must have shape [T,3]")
    else:
        base_pos = np.zeros((n, 3), dtype=np.float64)
    if dynamics.get("base_orientation") is not None:
        base_ori = cfg.to_internal_quat(
            _as_float_array(dynamics["base_orientation"], "base_orientation")
        )
        if base_ori.shape != (n, 4):
            raise ValueError("base_orientation must have shape [T,4]")
    else:
        base_ori = np.tile(np.array(IDENTITY_QUAT_WXYZ, dtype=np.float64), (n, 1))

    pos: Dict[str, np.ndarray] = {root: base_pos}
    ori: Dict[str, np.ndarray] = {root: base_ori}

    for joint in order:
        if joint == root:
            continue
        parent, rp = parent_of[joint]
        q_parent = ori[parent]
        p_parent = pos[parent]
        # Eq.(1): child position.
        pos[joint] = p_parent + cfg.local_to_world(q_parent, rp)
        # Eq.(2): child orientation.
        d_joint = _joint_dynamics(cfg, dynamics, joint, n)
        ori[joint] = cfg.compose(q_parent, d_joint)

    # Placement -> per IMU world position/orientation (Eqs. 3, 4).
    imus = placement.get("imus", [])
    imu_names: List[str] = []
    imu_pos: Dict[str, np.ndarray] = {}
    imu_ori: Dict[str, np.ndarray] = {}
    for imu in imus:
        name = imu["name"]
        parent = imu["parent"]
        if parent not in ori:
            raise ValueError(f"IMU {name} references unknown parent joint {parent}")
        rp = _as_float_array(imu.get("rp", [0.0, 0.0, 0.0]), f"P_rp[{name}]")
        if rp.shape != (3,):
            raise ValueError(f"P_rp for {name} must be length 3")
        q_parent = ori[parent]
        p_parent = pos[parent]
        imu_pos[name] = p_parent + cfg.local_to_world(q_parent, rp)  # Eq.(3)
        # Eq.(4): placement orientation.
        ro_raw = imu.get("ro", [0.0, 0.0, 0.0])
        q_rel = _placement_orientation_quat(cfg, ro_raw, name)
        imu_ori[name] = cfg.compose(q_parent, q_rel)
        imu_names.append(name)

    # Hardware simulation (Eqs. 5-8).
    signals: Dict[str, List[float]] = {}
    for idx, name in enumerate(imu_names):
        p_ui = imu_pos[name]
        q_ui = imu_ori[name]
        hw = _hardware_for(hardware, name)

        # Eq.(5): world-frame linear acceleration.
        a_w = second_derivative(p_ui, dt, cfg.second_derivative_scheme)
        # Eq.(6): remove gravity in world frame, rotate into local frame.
        a_local = cfg.world_to_local(q_ui, a_w - cfg.gravity)
        a_out = a_local + hw["b_acc"]
        a_out = a_out + _draw_noise(cfg, name, "acc", hw["sigma_acc"], n, idx)

        # Eq.(7)/AD-WIM-06: world angular velocity, rotated to local frame.
        omega_local = _angular_velocity_local(cfg, q_ui, dt)
        w_out = omega_local + hw["b_gyro"]
        w_out = w_out + _draw_noise(cfg, name, "gyro", hw["sigma_gyro"], n, idx)

        if cfg.accel_unit == "g":
            a_out = a_out / 9.80665
        if cfg.gyro_unit == "deg_s":
            w_out = w_out * (180.0 / math.pi)

        signals[f"{name}_acc_x"] = a_out[:, 0].tolist()
        signals[f"{name}_acc_y"] = a_out[:, 1].tolist()
        signals[f"{name}_acc_z"] = a_out[:, 2].tolist()
        signals[f"{name}_gyro_x"] = w_out[:, 0].tolist()
        signals[f"{name}_gyro_y"] = w_out[:, 1].tolist()
        signals[f"{name}_gyro_z"] = w_out[:, 2].tolist()

    time_axis = (np.arange(n, dtype=np.float64) * dt).tolist()
    joint_poses = {
        j: {"position": pos[j].tolist(), "orientation": ori[j].tolist()}
        for j in order
    }
    imu_poses = {
        name: {
            "position": imu_pos[name].tolist(),
            "orientation": imu_ori[name].tolist(),
        }
        for name in imu_names
    }
    return {
        "signals": signals,
        "time": time_axis,
        "imu_order": imu_names,
        "num_steps": n,
        "joint_poses": joint_poses,
        "imu_poses": imu_poses,
    }


def _placement_orientation_quat(cfg: Config, ro_raw: Any, name: str) -> np.ndarray:
    ro = _as_float_array(ro_raw, f"P_ro[{name}]")
    if cfg.placement_ori_format == "quaternion":
        if ro.shape != (4,):
            raise ValueError(f"P_ro for {name} must be a length-4 quaternion")
        return cfg.to_internal_quat(ro)
    if ro.shape != (3,):
        raise ValueError(f"P_ro for {name} must be a length-3 Euler vector")
    if cfg.placement_ori_unit == "deg":
        ro = np.deg2rad(ro)
    return euler_xyz_to_quat(ro, convention=cfg.placement_euler_convention)


def _angular_velocity_local(cfg: Config, q_ui: np.ndarray, dt: float) -> np.ndarray:
    """World angular velocity per AD-WIM-06, rotated into the local frame."""
    n = q_ui.shape[0]
    if cfg.angular_velocity_scheme == "forward_consecutive":
        rel = np.tile(np.array(IDENTITY_QUAT_WXYZ, dtype=np.float64), (n, 1))
        if n >= 2:
            rel[1:] = qmul(q_ui[1:], qinv(q_ui[:-1]))
            rel[0] = qmul(q_ui[1], qinv(q_ui[0]))
        euler = quat_to_euler_xyz(rel)
        omega_w = euler / dt
    else:  # centered_euler_xyz (AD-WIM-06)
        rel = np.tile(np.array(IDENTITY_QUAT_WXYZ, dtype=np.float64), (n, 1))
        if n >= 2:
            rel[0] = qmul(q_ui[1], qinv(q_ui[0]))
            rel[-1] = qmul(q_ui[-1], qinv(q_ui[-2]))
        if n > 2:
            rel[1:-1] = qmul(q_ui[2:], qinv(q_ui[:-2]))
        euler = quat_to_euler_xyz(rel)
        if n > 2:
            euler[1:-1] = euler[1:-1] * 0.5
        omega_w = euler / dt
    # Rotate world angular velocity into the contemporaneous IMU local frame.
    return cfg.world_to_local(q_ui, omega_w)


def _hardware_for(hardware: Dict[str, Any], name: str) -> Dict[str, np.ndarray]:
    entry = (hardware or {}).get(name, {}) if isinstance(hardware, dict) else {}
    entry = entry or {}
    b_acc = _as_float_array(entry.get("b_acc", DEFAULT_HW_BIAS), f"b_acc[{name}]")
    b_gyro = _as_float_array(entry.get("b_gyro", DEFAULT_HW_BIAS), f"b_gyro[{name}]")
    sigma_acc = _as_float_array(entry.get("sigma_acc", DEFAULT_HW_SIGMA), f"sigma_acc[{name}]")
    sigma_gyro = _as_float_array(entry.get("sigma_gyro", DEFAULT_HW_SIGMA), f"sigma_gyro[{name}]")
    for v, label in ((b_acc, "b_acc"), (b_gyro, "b_gyro"),
                     (sigma_acc, "sigma_acc"), (sigma_gyro, "sigma_gyro")):
        if v.shape != (3,):
            raise ValueError(f"{label}[{name}] must be length 3")
    return {
        "b_acc": b_acc,
        "b_gyro": b_gyro,
        "sigma_acc": sigma_acc,
        "sigma_gyro": sigma_gyro,
    }


def _draw_noise(
    cfg: Config, name: str, sensor: str, sigma: np.ndarray, n: int, imu_index: int
) -> np.ndarray:
    """Draw or inject N(0, sigma^2) noise of shape [T,3]."""
    injected = cfg.injected_noise.get(name) if isinstance(cfg.injected_noise, dict) else None
    if injected is not None and sensor in injected and injected[sensor] is not None:
        arr = _as_float_array(injected[sensor], f"injected_noise[{name}][{sensor}]")
        if arr.shape != (n, 3):
            raise ValueError(
                f"injected_noise[{name}][{sensor}] must have shape [{n},3]"
            )
        return arr
    if cfg.noise_sampling == "none" or not np.any(sigma > 0):
        return np.zeros((n, 3), dtype=np.float64)
    sensor_index = 0 if sensor == "acc" else 1
    rng = np.random.default_rng([cfg.seed, imu_index, sensor_index])
    return rng.normal(loc=0.0, scale=1.0, size=(n, 3)) * sigma.reshape(1, 3)


# ---------------------------------------------------------------------------
# Public entry point.
# ---------------------------------------------------------------------------

def simulate(params: Dict[str, Any]) -> Dict[str, Any]:
    """Run the WIMUSim forward model and return a SensorSim response object."""
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise TypeError("params must be a JSON object")

    cfg = Config(params)

    body = params.get("body")
    if not body:
        body = DEFAULT_BODY
    placement = params.get("placement")
    if not placement:
        placement = DEFAULT_PLACEMENT
    hardware = params.get("hardware") or {}

    joints = {body.get("root", "BASE")}
    for e in body.get("edges", []):
        joints.add(e["parent"])
        joints.add(e["child"])

    dynamics = params.get("dynamics")
    if not dynamics or (
        not dynamics.get("joint_orientations")
        and dynamics.get("base_translation") is None
        and dynamics.get("base_orientation") is None
        and not dynamics.get("num_steps")
    ):
        dynamics = _default_dynamics(cfg, sorted(joints))

    include_kinematics = bool(params.get("include_kinematics", False))

    result = run_forward(body, dynamics, placement, hardware, cfg)

    response: Dict[str, Any] = {
        "signals": result["signals"],
        "time": result["time"],
        "metadata": {
            "engine": "external.wimusim",
            "model": "WIMUSim forward model f(B,D,P,H), Eqs. (1)-(8)",
            "imu_order": result["imu_order"],
            "accelerometer_unit": "m/s^2" if cfg.accel_unit == "m_s2" else "g",
            "gyroscope_unit": "rad/s" if cfg.gyro_unit == "rad_s" else "deg/s",
            "component_order": ["x", "y", "z"],
            "num_steps": result["num_steps"],
        },
        "simulation_config": {
            "sampling_rate_hz": cfg.sampling_rate_hz,
            "dt": cfg.dt,
            "seed": cfg.seed,
            "gravity": cfg.gravity.tolist(),
            "quaternion_order": cfg.quaternion_order,
            "rotation_convention": cfg.rotation_convention,
            "placement_orientation_format": cfg.placement_ori_format,
            "placement_orientation_unit": cfg.placement_ori_unit,
            "placement_euler_convention": cfg.placement_euler_convention,
            "second_derivative_scheme": cfg.second_derivative_scheme,
            "angular_velocity_scheme": cfg.angular_velocity_scheme,
            "noise_sampling": cfg.noise_sampling,
        },
    }
    if include_kinematics:
        response["statistics"] = {
            "kinematics": {
                "time": result["time"],
                "joints": result["joint_poses"],
                "imus": result["imu_poses"],
            }
        }
    return response
