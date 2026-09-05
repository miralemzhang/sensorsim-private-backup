"""Table A for the 22-link (SMPL) skeleton — the joint-name ↔ index ↔ part-word
mapping the 22-link caption/build modules use.

Mirrors ``ppda.parts`` but for the SMPL 22-node order defined in
``dataset_configs.realdisp.consts_22lk``. Names are the 22-link SMPL namespace
(PELVIS/SPINE1/SPINE2/SPINE3/L_COLLAR/.../L_FOOT), a DIFFERENT namespace from the
19-link ``parts.py`` (see consts_22lk.REMAP_19_TO_22).

The canonical joint order MUST match ``UniMTS_22lk/model.py`` Graph.get_edge and
``consts_22lk.JOINT_CHILD_PARENT_PAIRS``.
"""
from __future__ import annotations

from dataclasses import dataclass

from dataset_configs.realdisp import consts_22lk as _sk

JOINT_ORDER: list[str] = list(_sk.JOINT_ORDER)
JOINT_INDEX: dict[str, int] = dict(_sk.JOINT_INDEX)
JOINT_PARENT: dict[str, str | None] = dict(_sk.JOINT_PARENT)

# ---------------------------------------------------------------------------
# Body-part words. An IMU/quat at joint J describes the CHILD segment driven by
# J. SPINE1/2/3 subdivide the trunk; ANKLE drives the foot, FOOT the toes.
# ---------------------------------------------------------------------------
PART_WORD: dict[str, str] = {
    "BASE": "pelvis",
    "SPINE1": "lower trunk",
    "SPINE2": "mid trunk",
    "SPINE3": "upper trunk",
    "NECK": "upper trunk",
    "HEAD": "head",
    "R_COLLAR": "right shoulder girdle",
    "L_COLLAR": "left shoulder girdle",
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
    "R_FOOT": "right toes",
    "L_FOOT": "left toes",
}


def part_word(joint: str) -> str:
    if joint in PART_WORD:
        return PART_WORD[joint]
    return joint.replace("_", " ").lower()


# ---------------------------------------------------------------------------
# Limb grouping / side — joint-NAME based.
# ---------------------------------------------------------------------------
_ARM_SEG = ("COLLAR", "SHOULDER", "ELBOW", "WRIST")
_LEG_SEG = ("HIP", "KNEE", "ANKLE", "FOOT")
_TRUNK = ("BASE", "SPINE1", "SPINE2", "SPINE3", "NECK", "HEAD")


def side_of(joint: str) -> str | None:
    if joint.startswith("R_"):
        return "R"
    if joint.startswith("L_"):
        return "L"
    return None


def limb_of(joint: str) -> str:
    """One of: 'right_arm','left_arm','right_leg','left_leg','trunk','head'."""
    if joint in ("HEAD",):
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
    s = side_of(joint)
    if s == "R":
        return "L_" + joint[2:]
    if s == "L":
        return "R_" + joint[2:]
    return None


LIMB_GROUPS: tuple[str, ...] = (
    "right_arm", "left_arm", "right_leg", "left_leg", "trunk",
)


def group_joints(joints: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {g: [] for g in LIMB_GROUPS}
    for j in joints:
        g = limb_of(j)
        if g in out:
            out[g].append(j)
    return out


# ---------------------------------------------------------------------------
# IMU -> joint site resolver (mirrors parts.imu_sites).
# ---------------------------------------------------------------------------
@dataclass
class ImuSite:
    imu: str
    joint: str
    part: str
    joint_index: int | None


def imu_sites(pp) -> list[ImuSite]:
    sites: list[ImuSite] = []
    for joint, imu in pp.joint_imu_pairs:
        sites.append(ImuSite(
            imu=imu, joint=joint, part=part_word(joint),
            joint_index=JOINT_INDEX.get(joint),
        ))
    return sites
