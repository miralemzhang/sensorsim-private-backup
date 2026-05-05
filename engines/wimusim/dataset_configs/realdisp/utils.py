"""REALDISP raw .log → WIMUSim Dynamics extraction utilities.

REALDISP records per-IMU world-frame quaternions (Xsens sensor-fusion output).
WIMUSim's ``Dynamics`` wants per-joint LOCAL (relative-to-parent) quaternions.
This module inverts that mapping using the placement orientation defined in
``consts.P_DEFAULT['ro']``.

Convention notes
----------------
* Quaternion ordering:
    - REALDISP CSV columns are ``QuatW, QuatX, QuatY, QuatZ`` (WXYZ).
    - WIMUSim / pytorch3d use WXYZ.
    - scipy.spatial.transform.Rotation uses XYZW.
  We accept WXYZ at the boundary (REALDISP) and emit WXYZ (Dynamics-ready);
  internally use scipy with a conversion helper.
* Composition (matches utils.py:resolve_child_pose):
    q_child_world = q_parent_world ⊗ rel_q_child
* Placement (P.ro) is XYZ-extrinsic Euler in radians.

Translation
-----------
REALDISP does not expose mocap pelvis position; v1 emits zeros for
``Dynamics.translation``. This loses forward-acceleration component of walking
but preserves all rotation information (gravity-compensated acc + gyro readings
remain accurate).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import torch
from scipy.spatial.transform import Rotation as R

from .consts import (
    IMU_NAMES,
    JOINT_CHILD_PARENT_PAIRS,
    JOINT_IMU_PAIRS,
    P_DEFAULT,
    REALDISP_COLUMNS,
    SAMPLING_RATE,
)


# All 12 joints WIMUSim's REALDISP topology models, in PARENT-before-CHILD order.
JOINT_NAMES_TOPOLOGICAL = [
    "BASE",
    "PELVIS",
    "R_CLAVICLE", "R_SHOULDER", "R_ELBOW",
    "L_CLAVICLE", "L_SHOULDER", "L_ELBOW",
    "R_HIP", "R_KNEE",
    "L_HIP", "L_KNEE",
]

# Joints with no IMU directly attached — set to identity in the recovered Dynamics.
# (BASE: floor anchor; CLAVICLEs: absorbed by SHOULDER IMU placement.)
JOINTS_WITHOUT_IMU = {"BASE", "R_CLAVICLE", "L_CLAVICLE"}

# parent dict from JOINT_CHILD_PARENT_PAIRS for fast lookup
_PARENT_OF = {child: parent for child, parent in JOINT_CHILD_PARENT_PAIRS}
_IMU_OF_JOINT = {joint: imu for joint, imu in JOINT_IMU_PAIRS}


# ════════════════════════════════════════════════════════════════════
# Quaternion conversion helpers (boundary between scipy XYZW and WIMUSim WXYZ)
# ════════════════════════════════════════════════════════════════════


def _wxyz_to_xyzw(q_wxyz: np.ndarray) -> np.ndarray:
    """Reorder the last axis from WXYZ → XYZW (for scipy)."""
    return q_wxyz[..., [1, 2, 3, 0]]


def _xyzw_to_wxyz(q_xyzw: np.ndarray) -> np.ndarray:
    """Reorder the last axis from XYZW → WXYZ (for WIMUSim/pytorch3d)."""
    return q_xyzw[..., [3, 0, 1, 2]]


def _placement_quat_xyzw(joint: str, imu: str) -> np.ndarray:
    """Return q_placement (joint→IMU rotation) as a scipy XYZW quat."""
    ro = P_DEFAULT["ro"][(joint, imu)]
    return R.from_euler("XYZ", ro, degrees=False).as_quat()


# ════════════════════════════════════════════════════════════════════
# Loading + activity segmentation
# ════════════════════════════════════════════════════════════════════


def load_realdisp_log(path: Path | str) -> pd.DataFrame:
    """Read a REALDISP .log file into a DataFrame with named columns.

    Files are whitespace-separated with no header and 119 columns
    (see REALDISP_COLUMNS in consts.py).
    """
    path = Path(path)
    df = pd.read_csv(path, sep=r"\s+", header=None, engine="python")
    if df.shape[1] != len(REALDISP_COLUMNS):
        raise ValueError(
            f"REALDISP .log {path} has {df.shape[1]} cols, expected {len(REALDISP_COLUMNS)}"
        )
    df.columns = REALDISP_COLUMNS
    df["ActivityLabel"] = df["ActivityLabel"].astype(int)
    return df


def split_by_activity(
    df: pd.DataFrame, *, min_frames: int = 100
) -> dict[int, list[pd.DataFrame]]:
    """Split a per-trial DataFrame into contiguous activity segments.

    A segment is a maximal run of consecutive rows sharing the same
    ``ActivityLabel`` (≠ 0). Segments shorter than ``min_frames`` are dropped.

    Returns a dict ``{activity_id: [segment_df, ...]}``. Segments preserve
    their original row order; index is reset to a 0-based RangeIndex inside
    each segment.
    """
    if df.empty:
        return {}

    labels = df["ActivityLabel"].to_numpy()
    # Mark transitions where the activity changes; cumulative sum gives a unique
    # run-id per contiguous block.
    transitions = np.concatenate(([True], labels[1:] != labels[:-1]))
    run_ids = np.cumsum(transitions) - 1

    out: dict[int, list[pd.DataFrame]] = {}
    for run_id in np.unique(run_ids):
        mask = run_ids == run_id
        seg = df.loc[mask].reset_index(drop=True)
        aid = int(seg["ActivityLabel"].iloc[0])
        if aid == 0:
            continue  # 0 = Null (no activity)
        if len(seg) < min_frames:
            continue
        out.setdefault(aid, []).append(seg)
    return out


# ════════════════════════════════════════════════════════════════════
# Per-IMU world quat → per-joint LOCAL quat inversion
# ════════════════════════════════════════════════════════════════════


def _read_imu_world_quats_xyzw(df_seg: pd.DataFrame) -> dict[str, np.ndarray]:
    """Pull per-IMU world quaternions out of a REALDISP segment.

    Returns ``{imu_name: ndarray(T, 4)}`` in scipy XYZW order. Frames where an
    IMU's quaternion is exactly all-zero (REALDISP missing-data marker) are
    flagged by NaNs in the output to be handled by the caller.
    """
    out: dict[str, np.ndarray] = {}
    for imu in IMU_NAMES:
        cols = [f"{imu}_Quat{ax}" for ax in "WXYZ"]
        q_wxyz = df_seg[cols].to_numpy(dtype=np.float64)
        # missing-data rows are exactly zero → mark as NaN so we can interpolate later
        zero_rows = np.all(q_wxyz == 0.0, axis=1)
        q_wxyz[zero_rows] = np.nan
        out[imu] = _wxyz_to_xyzw(q_wxyz)
    return out


def _interpolate_nan_quats_xyzw(q_xyzw: np.ndarray) -> np.ndarray:
    """Forward-fill then back-fill NaN quaternions in a (T, 4) array.

    REALDISP missing frames are sparse; per-axis ffill on XYZW then re-normalize
    is a cheap stand-in for slerp interpolation. The result is unit-normalized.
    """
    if not np.isnan(q_xyzw).any():
        return q_xyzw
    df = pd.DataFrame(q_xyzw)
    df = df.ffill().bfill()
    arr = df.to_numpy()
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return arr / norms


def imu_quats_to_joint_local_quats_wxyz(
    df_seg: pd.DataFrame,
) -> dict[str, np.ndarray]:
    """Invert per-IMU world quaternions to per-joint LOCAL (relative-to-parent) quats.

    For each (joint, imu) in JOINT_IMU_PAIRS:
        q_joint_world(joint) = q_imu_world(imu) ⊗ q_placement(joint, imu).inv()
    BASE/CLAVICLE joints have no IMU → q_joint_world = q_parent_world.

    Local quats are then:
        q_joint_local = q_parent_world.inv() ⊗ q_joint_world

    Returns ``{joint: ndarray(T, 4)}`` in WXYZ (WIMUSim/pytorch3d) order.
    """
    imu_world_xyzw = _read_imu_world_quats_xyzw(df_seg)
    imu_world_xyzw = {imu: _interpolate_nan_quats_xyzw(q) for imu, q in imu_world_xyzw.items()}

    T = len(df_seg)
    identity_xyzw = np.tile(np.array([0.0, 0.0, 0.0, 1.0]), (T, 1))

    # Step 1: per-joint WORLD-frame quats (XYZW).
    q_joint_world: dict[str, np.ndarray] = {}
    for joint in JOINT_NAMES_TOPOLOGICAL:
        if joint in JOINTS_WITHOUT_IMU:
            # No direct measurement → assume identity (we'll roll this into the
            # parent's frame via the topological chain below, except for BASE).
            q_joint_world[joint] = identity_xyzw.copy()
            continue
        imu = _IMU_OF_JOINT[joint]
        q_imu = imu_world_xyzw[imu]                            # (T, 4) XYZW
        q_pl_inv = R.from_quat(_placement_quat_xyzw(joint, imu)).inv().as_quat()
        # Per-frame multiply: q_joint = q_imu * q_pl_inv
        q_joint_world[joint] = (R.from_quat(q_imu) * R.from_quat(q_pl_inv)).as_quat()

    # For CLAVICLE joints (no IMU), set world quat = parent's world quat so the
    # local quat below collapses to identity. BASE stays identity.
    for clav in ("R_CLAVICLE", "L_CLAVICLE"):
        parent = _PARENT_OF[clav]
        q_joint_world[clav] = q_joint_world[parent].copy()

    # Step 2: per-joint LOCAL quats (relative to parent, XYZW).
    q_joint_local_xyzw: dict[str, np.ndarray] = {}
    for joint in JOINT_NAMES_TOPOLOGICAL:
        if joint == "BASE":
            q_joint_local_xyzw[joint] = q_joint_world[joint]
            continue
        parent = _PARENT_OF[joint]
        # q_local = q_parent_world.inv() * q_joint_world
        q_p_inv = R.from_quat(q_joint_world[parent]).inv()
        q_jw = R.from_quat(q_joint_world[joint])
        q_local = (q_p_inv * q_jw).as_quat()
        q_joint_local_xyzw[joint] = q_local

    # Step 3: convert to WXYZ for WIMUSim/pytorch3d consumption.
    return {j: _xyzw_to_wxyz(q) for j, q in q_joint_local_xyzw.items()}


# ════════════════════════════════════════════════════════════════════
# Top-level: DataFrame segment → engine-ready dict
# ════════════════════════════════════════════════════════════════════


def df_segment_to_dynamics_dict(
    df_seg: pd.DataFrame, *, sample_rate: float = float(SAMPLING_RATE)
) -> dict:
    """Convert one activity segment into a dict consumable by engine._build_D.

    Output schema (saved as a torch .pt):
        {
            "orientation": {joint_name: torch.Tensor[T, 4] (WXYZ), ...},
            "translation": torch.Tensor[T, 3]  (zeros, v1),
            "sample_rate_hz": 50.0,
            "n_frames": T,
        }
    """
    T = len(df_seg)
    joint_local_wxyz = imu_quats_to_joint_local_quats_wxyz(df_seg)

    orientation = {
        joint: torch.from_numpy(q.astype(np.float32)) for joint, q in joint_local_wxyz.items()
    }
    translation = torch.zeros((T, 3), dtype=torch.float32)

    return {
        "orientation": orientation,
        "translation": translation,
        "sample_rate_hz": float(sample_rate),
        "n_frames": int(T),
    }
