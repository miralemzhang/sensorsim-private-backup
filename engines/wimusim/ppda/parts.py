"""Table A — the single canonical mapping used by all caption layers:

    joint index (UniMTS 12-link order)  ↔  joint name  ↔  parent  ↔
    natural-language body-part word     ↔  limb group / side

Why this exists
---------------
UniMTS encodes *sensor position* purely by **which skeleton node an IMU signal
is placed into** (ST-GCN graph node; no position embedding). So a caption phrase
like "right thigh" must map to a FIXED joint (index 8 = R_HIP) so that
text ↔ position is learnable and consistent with the ``(T, 12, 6)`` tensor slot
and the graph node in ``UniMTS_12lk/model.py``.

Cross-dataset reality (verified from the PPDA pickles)
------------------------------------------------------
* realdisp  D : the 12-link skeleton exactly (12 joints).
* realworld/mmfit D : a fuller 20-joint skeleton (adds ANKLE/WRIST/HEAD/NECK/…).

So the helpers here are **joint-set agnostic**: limb grouping / side / part word
work by joint-NAME pattern and cover both the 12-link set and the 20-joint
superset. The 12-link table below is the canonical UniMTS target (realdisp is
already 12-link; realworld/mmfit are supersets that get down-mapped to 12-link
for UniMTS, which — per ``build_full_12lk.py`` — excludes mmfit).
"""
from __future__ import annotations

from dataclasses import dataclass

# ---------------------------------------------------------------------------
# Canonical UniMTS 12-link order (must match UniMTS_12lk/model.py Graph.get_edge)
# ---------------------------------------------------------------------------
JOINT_ORDER: list[str] = [
    "BASE",        # 0
    "PELVIS",      # 1
    "R_CLAVICLE",  # 2
    "R_SHOULDER",  # 3
    "R_ELBOW",     # 4
    "L_CLAVICLE",  # 5
    "L_SHOULDER",  # 6
    "L_ELBOW",     # 7
    "R_HIP",       # 8
    "R_KNEE",      # 9
    "L_HIP",       # 10
    "L_KNEE",      # 11
]
JOINT_INDEX: dict[str, int] = {j: i for i, j in enumerate(JOINT_ORDER)}

# parent per 12-link node (from model.py neighbor_link); None for the root.
JOINT_PARENT: dict[str, str | None] = {
    "BASE": None,
    "PELVIS": "BASE",
    "R_CLAVICLE": "PELVIS",
    "R_SHOULDER": "R_CLAVICLE",
    "R_ELBOW": "R_SHOULDER",
    "L_CLAVICLE": "PELVIS",
    "L_SHOULDER": "L_CLAVICLE",
    "L_ELBOW": "L_SHOULDER",
    "R_HIP": "BASE",
    "R_KNEE": "R_HIP",
    "L_HIP": "BASE",
    "L_KNEE": "L_HIP",
}

# ---------------------------------------------------------------------------
# Body-part words. An IMU/quat attached at joint J describes the CHILD segment
# driven by J (e.g. R_SHOULDER's child bone is the right upper arm). Covers both
# the 12-link set and the 20-joint superset (ANKLE/WRIST/HEAD/NECK/BELLY/NOSE).
# ---------------------------------------------------------------------------
PART_WORD: dict[str, str] = {
    "BASE": "root",
    "PELVIS": "pelvis",
    "BELLY": "lower trunk",
    "NECK": "upper trunk",
    "HEAD": "head",
    "NOSE": "head",
    "R_CLAVICLE": "right shoulder girdle",
    "L_CLAVICLE": "left shoulder girdle",
    "R_SHOULDER": "right upper arm",
    "L_SHOULDER": "left upper arm",
    "R_ELBOW": "right forearm",
    "L_ELBOW": "left forearm",
    "R_WRIST": "right hand",
    "L_WRIST": "left hand",
    "R_HIP": "right thigh",
    "L_HIP": "left thigh",
    "R_KNEE": "right shank",
    "L_KNEE": "left shank",
    "R_ANKLE": "right foot",
    "L_ANKLE": "left foot",
}


def part_word(joint: str) -> str:
    """Natural-language body-part word for a joint (falls back to a cleaned name)."""
    if joint in PART_WORD:
        return PART_WORD[joint]
    return joint.replace("_", " ").lower()


# ---------------------------------------------------------------------------
# Limb grouping / side — joint-NAME based, so it works for 12-link AND 20-joint.
# ---------------------------------------------------------------------------
_ARM_SEG = ("CLAVICLE", "SHOULDER", "ELBOW", "WRIST")
_LEG_SEG = ("HIP", "KNEE", "ANKLE")
_TRUNK = ("BASE", "PELVIS", "BELLY", "NECK", "HEAD", "NOSE")


def side_of(joint: str) -> str | None:
    """'R' / 'L' / None (midline)."""
    if joint.startswith("R_"):
        return "R"
    if joint.startswith("L_"):
        return "L"
    return None


def limb_of(joint: str) -> str:
    """One of: 'right_arm','left_arm','right_leg','left_leg','trunk','head'."""
    if joint in ("HEAD", "NOSE"):
        return "head"
    if joint in _TRUNK:
        return "trunk"
    s = side_of(joint)
    base = joint[2:] if s else joint
    if any(seg in base for seg in _ARM_SEG):
        return f"{'right' if s == 'R' else 'left'}_arm" if s else "trunk"
    if any(seg in base for seg in _LEG_SEG):
        return f"{'right' if s == 'R' else 'left'}_leg" if s else "trunk"
    return "trunk"


def homologous(joint: str) -> str | None:
    """Mirror joint on the other side (R_KNEE <-> L_KNEE); None if midline."""
    s = side_of(joint)
    if s == "R":
        return "L_" + joint[2:]
    if s == "L":
        return "R_" + joint[2:]
    return None


# Limb groups we compare in L4 (each maps to a set of joints, filtered to those
# actually present in a given clip's skeleton at runtime).
LIMB_GROUPS: tuple[str, ...] = (
    "right_arm", "left_arm", "right_leg", "left_leg", "trunk",
)


def group_joints(joints: list[str]) -> dict[str, list[str]]:
    """Bucket the joints present in a clip into limb groups (skips 'head')."""
    out: dict[str, list[str]] = {g: [] for g in LIMB_GROUPS}
    for j in joints:
        g = limb_of(j)
        if g in out:
            out[g].append(j)
    return out


# ---------------------------------------------------------------------------
# IMU -> joint (Table A's per-dataset column), read from the loaded Placement.
# ---------------------------------------------------------------------------
@dataclass
class ImuSite:
    imu: str
    joint: str
    part: str          # body-part word
    joint_index: int | None  # 12-link index if the joint is in the 12-link set


def imu_sites(pp) -> list[ImuSite]:
    """Resolve each IMU of a loaded PPDAParams to (joint, part word, 12lk index)."""
    sites: list[ImuSite] = []
    for joint, imu in pp.joint_imu_pairs:
        sites.append(ImuSite(
            imu=imu, joint=joint, part=part_word(joint),
            joint_index=JOINT_INDEX.get(joint),
        ))
    return sites
