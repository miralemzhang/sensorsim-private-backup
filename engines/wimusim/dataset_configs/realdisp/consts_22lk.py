"""22-link (SMPL-topology) skeleton for the UniMTS-22 variant of the pipeline.

This is a NON-INVASIVE extension of the unified 19-link skeleton (``consts.py``):
it does NOT modify or replace the 19-link tables. The 22-link generator /
build / caption modules (``ppda.*_22lk``) import from here.

Design (advisor-confirmed, verified lossless -- see ppda/_probe_base_pelvis.py):
  * We do NOT merge BASE+PELVIS. Probing the fitted D showed the 19lk PELVIS
    carries a real lumbar rotation (7-22 deg), so a merge would be lossy.
  * Instead the 19-link nodes map 1:1 onto SMPL nodes as:
        BASE  -> BASE(0)      (SMPL root/pelvis; drives both hips + spine)
        PELVIS-> SPINE1(3)    (its D IS the lumbar rotation)
        BELLY -> SPINE3(9)    (collar branch point == our clavicle branch point)
    and the remaining 16 map by name (hips/knees/ankles/clavicles->collars/
    shoulders/elbows/wrists/neck/head).
  * Only 3 SMPL nodes have no source motion and are identity-filled:
        SPINE2(6), L_FOOT(10), R_FOOT(11).

NAMING NOTE: SMPL index 0 (the pelvis/root) is labelled "BASE" here, NOT
"PELVIS". This is REQUIRED because WIMUSim hard-codes the skeleton root string as
"BASE" (wimusim.py validate_child_parent_pairs). It also matches the 19-link
convention (its root was "BASE" too). The SMPL joint index for this node is
still 0; only the string label is "BASE". The 22lk name "SPINE1" == 19lk PELVIS.

FK preservation: with ``BASE->SPINE1`` bone = [0,0,0] (the old zero-length
BASE->PELVIS) and the old PELVIS->BELLY (0.34 m) split across SPINE1->SPINE2 +
SPINE2->SPINE3, every original node keeps its exact world position AND
orientation, so all 19 original sensors render identically; only the 3 filler
nodes add new (parent-driven) signals.

Bone geometry unchanged from 19-link except:
  * BASE->SPINE1  = [0,0,0]                        (old BASE->PELVIS, zero)
  * SPINE1->SPINE2 = [0,0,0.17], SPINE2->SPINE3 = [0,0,0.17]  (old 0.34 split)
  * R/L_ANKLE->R/L_FOOT = [0,0.12,-0.04]           (anthropometry: ankle->
    metatarsal ~0.12 m forward, ~0.04 m down; Winter 2009 / moment-arm study)
"""
import numpy as np


def deg2rad(deg):
    return deg * np.pi / 180


# ---------------------------------------------------------------------------
# Canonical SMPL 22-link order (index -> name). Standard SMPL/HumanML3D order.
# ---------------------------------------------------------------------------
JOINT_ORDER = [
    "BASE",        # 0   SMPL pelvis/root (19lk BASE); named BASE per WIMUSim
    "L_HIP",       # 1
    "R_HIP",       # 2
    "SPINE1",      # 3   (19lk PELVIS)
    "L_KNEE",      # 4
    "R_KNEE",      # 5
    "SPINE2",      # 6   (filler)
    "L_ANKLE",     # 7
    "R_ANKLE",     # 8
    "SPINE3",      # 9   (19lk BELLY)
    "L_FOOT",      # 10  (filler)
    "R_FOOT",      # 11  (filler)
    "NECK",        # 12
    "L_COLLAR",    # 13  (19lk L_CLAVICLE)
    "R_COLLAR",    # 14  (19lk R_CLAVICLE)
    "HEAD",        # 15
    "L_SHOULDER",  # 16
    "R_SHOULDER",  # 17
    "L_ELBOW",     # 18
    "R_ELBOW",     # 19
    "L_WRIST",     # 20
    "R_WRIST",     # 21
]
JOINT_INDEX = {j: i for i, j in enumerate(JOINT_ORDER)}

# parent per SMPL node (None for root). Matches pos2bvh.py:16 parents
# [-1,0,0,0,1,2,3,4,5,6,7,8,9,9,9,12,13,14,16,17,18,19].
JOINT_PARENT = {
    "BASE": None,
    "L_HIP": "BASE", "R_HIP": "BASE", "SPINE1": "BASE",
    "L_KNEE": "L_HIP", "R_KNEE": "R_HIP", "SPINE2": "SPINE1",
    "L_ANKLE": "L_KNEE", "R_ANKLE": "R_KNEE", "SPINE3": "SPINE2",
    "L_FOOT": "L_ANKLE", "R_FOOT": "R_ANKLE",
    "NECK": "SPINE3", "L_COLLAR": "SPINE3", "R_COLLAR": "SPINE3",
    "HEAD": "NECK",
    "L_SHOULDER": "L_COLLAR", "R_SHOULDER": "R_COLLAR",
    "L_ELBOW": "L_SHOULDER", "R_ELBOW": "R_SHOULDER",
    "L_WRIST": "L_ELBOW", "R_WRIST": "R_ELBOW",
}

# ---------------------------------------------------------------------------
# 19-link joint name -> 22-link SMPL node name. NOSE is dropped (as in 19-link).
# Used by generator_22lk._build_D to relabel the fitted D onto SMPL nodes.
# ---------------------------------------------------------------------------
REMAP_19_TO_22 = {
    "BASE": "BASE",
    "PELVIS": "SPINE1",
    "BELLY": "SPINE3",
    "NECK": "NECK",
    "HEAD": "HEAD",
    "R_CLAVICLE": "R_COLLAR",
    "L_CLAVICLE": "L_COLLAR",
    "R_SHOULDER": "R_SHOULDER",
    "L_SHOULDER": "L_SHOULDER",
    "R_ELBOW": "R_ELBOW",
    "L_ELBOW": "L_ELBOW",
    "R_WRIST": "R_WRIST",
    "L_WRIST": "L_WRIST",
    "R_HIP": "R_HIP",
    "L_HIP": "L_HIP",
    "R_KNEE": "R_KNEE",
    "L_KNEE": "L_KNEE",
    "R_ANKLE": "R_ANKLE",
    "L_ANKLE": "L_ANKLE",
}
# SMPL nodes with NO source motion -> identity-filled (rigid parent-follow).
FILLER_NODES = ("SPINE2", "L_FOOT", "R_FOOT")
# 22-link root (world-heading carrier); WIMUSim requires this to be "BASE".
ROOT_JOINT = "BASE"

# ---------------------------------------------------------------------------
# Bone segment vectors (m), parent->child, topological (parent before child).
# ---------------------------------------------------------------------------
B_DEFAULT = {
    "rp": {
        ("BASE", "L_HIP"): np.array([-0.13, 0.0, 0.0]),
        ("BASE", "R_HIP"): np.array([0.13, 0.0, 0.0]),
        ("BASE", "SPINE1"): np.array([0.0, 0.0, 0.0]),        # old BASE->PELVIS (zero)
        ("L_HIP", "L_KNEE"): np.array([0.0, 0.0, -0.44]),
        ("R_HIP", "R_KNEE"): np.array([0.0, 0.0, -0.44]),
        ("SPINE1", "SPINE2"): np.array([0.0, 0.0, 0.17]),     # half of old 0.34
        ("L_KNEE", "L_ANKLE"): np.array([0.0, 0.0, -0.36]),
        ("R_KNEE", "R_ANKLE"): np.array([0.0, 0.0, -0.36]),
        ("SPINE2", "SPINE3"): np.array([0.0, 0.0, 0.17]),     # half of old 0.34
        ("L_ANKLE", "L_FOOT"): np.array([0.0, 0.12, -0.04]),  # new foot bone
        ("R_ANKLE", "R_FOOT"): np.array([0.0, 0.12, -0.04]),
        ("SPINE3", "NECK"): np.array([0.0, 0.0, 0.31]),       # old BELLY->NECK
        ("SPINE3", "L_COLLAR"): np.array([0.0, 0.0, 0.29]),   # old BELLY->L_CLAVICLE
        ("SPINE3", "R_COLLAR"): np.array([0.0, 0.0, 0.29]),
        ("NECK", "HEAD"): np.array([0.0, 0.0, 0.25]),
        ("L_COLLAR", "L_SHOULDER"): np.array([-0.20, -0.01, 0.0]),
        ("R_COLLAR", "R_SHOULDER"): np.array([0.20, -0.01, 0.0]),
        ("L_SHOULDER", "L_ELBOW"): np.array([-0.30, 0.0, 0.0]),
        ("R_SHOULDER", "R_ELBOW"): np.array([0.30, 0.0, 0.0]),
        ("L_ELBOW", "L_WRIST"): np.array([-0.25, 0.0, 0.0]),
        ("R_ELBOW", "R_WRIST"): np.array([0.25, 0.0, 0.0]),
    },
    "ro": {},
}

# ---------------------------------------------------------------------------
# Sensor placement (parent joint -> IMU): rp offset (m) + ro tilt (rad, XYZ).
# 19 sensors carried over verbatim (relabelled to SMPL parent) + 3 new sensors
# (SP2 on SPINE2, LFT/RFT on the feet). Absolute rp/ro precision is uncritical
# (per-joint SO(3) aug at pretraining washes it out).
# ---------------------------------------------------------------------------
P_DEFAULT = {
    "rp": {
        ("SPINE1", "BACK"): np.array([0.0, -0.12, 0.30]),   # was (PELVIS,BACK)
        ("R_SHOULDER", "RUA"): np.array([0.12, 0.0, 0.06]),
        ("R_ELBOW", "RLA"): np.array([0.20, 0.0, 0.04]),
        ("L_SHOULDER", "LUA"): np.array([-0.12, 0.0, 0.06]),
        ("L_ELBOW", "LLA"): np.array([-0.20, 0.0, 0.04]),
        ("R_HIP", "RT"): np.array([0.0, 0.06, -0.2]),
        ("R_KNEE", "RC"): np.array([0.0, 0.04, -0.2]),
        ("L_HIP", "LT"): np.array([0.0, 0.06, -0.2]),
        ("L_KNEE", "LC"): np.array([0.0, 0.04, -0.2]),
        ("BASE", "ROOT"): np.array([0.0, -0.10, 0.0]),      # SMPL root sensor
        ("R_COLLAR", "RCL"): np.array([0.05, -0.06, 0.10]),
        ("L_COLLAR", "LCL"): np.array([-0.05, -0.06, 0.10]),
        ("SPINE3", "BLY"): np.array([-0.057, 0.085, 0.248]),  # was (BELLY,BLY)
        ("NECK", "NCK"): np.array([-0.157, 0.05, 0.226]),
        ("HEAD", "HED"): np.array([0.0, -0.05, 0.10]),
        ("R_WRIST", "RWR"): np.array([0.03, 0.0, 0.03]),
        ("L_WRIST", "LWR"): np.array([-0.03, 0.0, 0.03]),
        ("R_ANKLE", "RAN"): np.array([0.0, 0.04, -0.04]),
        ("L_ANKLE", "LAN"): np.array([0.0, 0.04, -0.04]),
        # --- 3 new sensors for the filler nodes ---
        ("SPINE2", "SP2"): np.array([0.0, -0.10, 0.05]),    # mid-back
        ("R_FOOT", "RFT"): np.array([0.0, 0.03, 0.0]),      # top of foot
        ("L_FOOT", "LFT"): np.array([0.0, 0.03, 0.0]),
    },
    "ro": {
        ("SPINE1", "BACK"): deg2rad(np.array([90.0, 0.0, -90.0])),
        ("R_SHOULDER", "RUA"): deg2rad(np.array([0.0, 0.0, 0.0])),
        ("R_ELBOW", "RLA"): deg2rad(np.array([0.0, 0.0, 0.0])),
        ("L_SHOULDER", "LUA"): deg2rad(np.array([0.0, 0.0, 180.0])),
        ("L_ELBOW", "LLA"): deg2rad(np.array([0.0, 0.0, 180.0])),
        ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
        ("R_KNEE", "RC"): deg2rad(np.array([-90.0, 0.0, 90.0])),
        ("L_HIP", "LT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
        ("L_KNEE", "LC"): deg2rad(np.array([-90.0, 0.0, 90.0])),
        ("BASE", "ROOT"): deg2rad(np.array([90.0, 0.0, -90.0])),
        ("R_COLLAR", "RCL"): deg2rad(np.array([90.0, 0.0, -90.0])),
        ("L_COLLAR", "LCL"): deg2rad(np.array([90.0, 0.0, -90.0])),
        ("SPINE3", "BLY"): deg2rad(np.array([90.0, 0.0, -90.0])),
        ("NECK", "NCK"): deg2rad(np.array([90.0, 0.0, -90.0])),
        ("HEAD", "HED"): deg2rad(np.array([90.0, 0.0, -90.0])),
        ("R_WRIST", "RWR"): deg2rad(np.array([0.0, 0.0, 0.0])),
        ("L_WRIST", "LWR"): deg2rad(np.array([0.0, 0.0, 180.0])),
        ("R_ANKLE", "RAN"): deg2rad(np.array([-90.0, 0.0, 90.0])),
        ("L_ANKLE", "LAN"): deg2rad(np.array([-90.0, 0.0, 90.0])),
        # --- 3 new sensors ---
        ("SPINE2", "SP2"): deg2rad(np.array([90.0, 0.0, -90.0])),  # trunk axis
        ("R_FOOT", "RFT"): deg2rad(np.array([-90.0, 0.0, 90.0])),  # ankle axis
        ("L_FOOT", "LFT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
    },
}

# ---------------------------------------------------------------------------
# Tree (child, parent), topological. Derived from JOINT_PARENT / B_DEFAULT.
# ---------------------------------------------------------------------------
JOINT_CHILD_PARENT_PAIRS = [
    ("L_HIP", "BASE"), ("R_HIP", "BASE"), ("SPINE1", "BASE"),
    ("L_KNEE", "L_HIP"), ("R_KNEE", "R_HIP"), ("SPINE2", "SPINE1"),
    ("L_ANKLE", "L_KNEE"), ("R_ANKLE", "R_KNEE"), ("SPINE3", "SPINE2"),
    ("L_FOOT", "L_ANKLE"), ("R_FOOT", "R_ANKLE"),
    ("NECK", "SPINE3"), ("L_COLLAR", "SPINE3"), ("R_COLLAR", "SPINE3"),
    ("HEAD", "NECK"),
    ("L_SHOULDER", "L_COLLAR"), ("R_SHOULDER", "R_COLLAR"),
    ("L_ELBOW", "L_SHOULDER"), ("R_ELBOW", "R_SHOULDER"),
    ("L_WRIST", "L_ELBOW"), ("R_WRIST", "R_ELBOW"),
]

# ---------------------------------------------------------------------------
# IMU names + joint->IMU pairs (one sensor per SMPL node, 22 total).
# 9 real realdisp IMUs + 13 synthetic (10 old extras + SP2/RFT/LFT).
# ---------------------------------------------------------------------------
IMU_NAMES = ["RLA", "RUA", "BACK", "LUA", "LLA", "RC", "RT", "LT", "LC"]
IMU_NAMES_EXTRA = ["ROOT", "RCL", "LCL", "BLY", "NCK", "HED",
                   "RWR", "LWR", "RAN", "LAN", "SP2", "RFT", "LFT"]
IMU_NAMES_GEN = IMU_NAMES + IMU_NAMES_EXTRA

JOINT_IMU_PAIRS_GEN = [
    ("BASE", "ROOT"),
    ("SPINE1", "BACK"),
    ("SPINE2", "SP2"),
    ("SPINE3", "BLY"),
    ("NECK", "NCK"),
    ("HEAD", "HED"),
    ("R_COLLAR", "RCL"),
    ("R_SHOULDER", "RUA"),
    ("R_ELBOW", "RLA"),
    ("R_WRIST", "RWR"),
    ("L_COLLAR", "LCL"),
    ("L_SHOULDER", "LUA"),
    ("L_ELBOW", "LLA"),
    ("L_WRIST", "LWR"),
    ("R_HIP", "RT"),
    ("R_KNEE", "RC"),
    ("R_ANKLE", "RAN"),
    ("R_FOOT", "RFT"),
    ("L_HIP", "LT"),
    ("L_KNEE", "LC"),
    ("L_ANKLE", "LAN"),
    ("L_FOOT", "LFT"),
]
