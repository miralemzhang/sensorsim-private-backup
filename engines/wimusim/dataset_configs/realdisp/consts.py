import numpy as np


def deg2rad(deg):
    """
    Convert degrees to radians.
    :param deg: degrees in float or numpy array.
    :return: degrees in radians.
    """
    return deg * np.pi / 180


SAMPLING_RATE = 50  # Hz
N_SUBJECT = 17

SCENARIO_NAMES = ["ideal", "self", "mutual"]

# DO NOT change the order as it is used in the code when loading the dataset.
IMU_NAMES = ["RLA", "RUA", "BACK", "LUA", "LLA", "RC", "RT", "LT", "LC"]
IMU_COLUMNS = [
    f"{sensor}{axis}" for sensor in ["Acc", "Gyro", "Mag"] for axis in "XYZ"
] + [f"Quat{axis}" for axis in "WXYZ"]
REALDISP_COLUMNS = (
    ["timestamp_s", "timestamp_us"]
    + [f"{imu_name}_{imu_col}" for imu_name in IMU_NAMES for imu_col in IMU_COLUMNS]
    + ["ActivityLabel"]
)

XSENS_HWD = np.array([0.058, 0.058, 0.033])  # Height, Width, and Depth
RGBA_ORANGE = (249 / 255, 105 / 255, 14 / 255, 255 / 255)
IMU_SIZES = [XSENS_HWD for _ in IMU_NAMES]
IMU_COLORS = [RGBA_ORANGE for _ in IMU_NAMES]

# Synthetic IMUs added to fill the remaining nodes of the UNIFIED 19-link
# skeleton that the physical REALDISP setup (9 XSens units above) never
# instrumented. The unified skeleton = realworld's 20-joint tree minus NOSE:
#   trunk : BASE(ROOT), R/L_CLAVICLE(RCL/LCL), BELLY(BLY), NECK(NCK), HEAD(HED)
#   distal: R/L_WRIST(RWR/LWR), R/L_ANKLE(RAN/LAN)
# These do NOT exist in the raw REALDISP CSVs, so they are kept OUT of IMU_NAMES /
# REALDISP_COLUMNS (which parse the raw recording) and exposed only through the
# *_GEN lists used by the WIMUSim generator. All three PPDA datasets (realdisp/
# realworld/mmfit) share this ONE 19-sensor placement; only D (motion) varies.
# Sources: 12 nodes from realdisp's authored anchors, BELLY/NECK from realworld's
# fitted P, HEAD/wrist/ankle authored (see P_DEFAULT below).
IMU_NAMES_EXTRA = ["ROOT", "RCL", "LCL", "BLY", "NCK", "HED",
                   "RWR", "LWR", "RAN", "LAN"]
IMU_NAMES_GEN = IMU_NAMES + IMU_NAMES_EXTRA
IMU_SIZES_GEN = IMU_SIZES + [XSENS_HWD for _ in IMU_NAMES_EXTRA]
IMU_COLORS_GEN = IMU_COLORS + [RGBA_ORANGE for _ in IMU_NAMES_EXTRA]

JOINT_IMU_PAIRS = [
    ("PELVIS", "BACK"),
    ("R_SHOULDER", "RUA"),
    ("R_ELBOW", "RLA"),
    ("L_SHOULDER", "LUA"),
    ("L_ELBOW", "LLA"),
    ("R_HIP", "RT"),
    ("R_KNEE", "RC"),
    ("L_HIP", "LT"),
    ("L_KNEE", "LC"),
]

# Generator-only joint->IMU pairs: the 9 real ones plus the 10 synthetic sensors,
# covering all 19 unified-skeleton nodes.
JOINT_IMU_PAIRS_GEN = JOINT_IMU_PAIRS + [
    ("BASE", "ROOT"),
    ("R_CLAVICLE", "RCL"),
    ("L_CLAVICLE", "LCL"),
    ("BELLY", "BLY"),
    ("NECK", "NCK"),
    ("HEAD", "HED"),
    ("R_WRIST", "RWR"),
    ("L_WRIST", "LWR"),
    ("R_ANKLE", "RAN"),
    ("L_ANKLE", "LAN"),
]

# Unified 19-node skeleton tree (realworld's 20-joint tree minus NOSE; HEAD
# attaches directly to NECK). Ordered topologically (parent resolved before
# child) because WIMUSim.Body derives child_parent_pairs from B_DEFAULT's rp key
# order and simulate() walks it as a forward-kinematics chain.
JOINT_CHILD_PARENT_PAIRS = [
    ("PELVIS", "BASE"),
    ("BELLY", "PELVIS"),
    ("NECK", "BELLY"),
    ("HEAD", "NECK"),
    ("R_CLAVICLE", "BELLY"),
    ("R_SHOULDER", "R_CLAVICLE"),
    ("R_ELBOW", "R_SHOULDER"),
    ("R_WRIST", "R_ELBOW"),
    ("L_CLAVICLE", "BELLY"),
    ("L_SHOULDER", "L_CLAVICLE"),
    ("L_ELBOW", "L_SHOULDER"),
    ("L_WRIST", "L_ELBOW"),
    ("R_HIP", "BASE"),
    ("R_KNEE", "R_HIP"),
    ("R_ANKLE", "R_KNEE"),
    ("L_HIP", "BASE"),
    ("L_KNEE", "L_HIP"),
    ("L_ANKLE", "L_KNEE"),
]

# Joint -> PyBullet link (visualization + validate_P/D_params key check). Links
# are defined in wimusim/consts.HUMANOID_PARAMS_DEFAULT. Distal nodes map to the
# hand/foot/head links; BELLY->torso_1, NECK->torso_2 (upper trunk).
JOINT_WIMUSIM_LINK_PAIRS = [
    ("BASE", "pelvis"),
    ("PELVIS", "torso_1"),
    ("BELLY", "torso_1"),
    ("NECK", "torso_2"),
    ("HEAD", "head"),
    ("R_CLAVICLE", "right_clavicle"),
    ("R_SHOULDER", "right_upperarm"),
    ("R_ELBOW", "right_lowerarm"),
    ("R_WRIST", "right_hand"),
    ("L_CLAVICLE", "left_clavicle"),
    ("L_SHOULDER", "left_upperarm"),
    ("L_ELBOW", "left_lowerarm"),
    ("L_WRIST", "left_hand"),
    ("R_HIP", "right_upperleg"),
    ("R_KNEE", "right_lowerleg"),
    ("R_ANKLE", "right_foot"),
    ("L_HIP", "left_upperleg"),
    ("L_KNEE", "left_lowerleg"),
    ("L_ANKLE", "left_foot"),
]
JOINT_WIMUSIM_LINK_DICT = {
    joint_name: link_name for joint_name, link_name in JOINT_WIMUSIM_LINK_PAIRS
}

# This should ideally be [-0, 0] # but due to the limitation of the current implementation, it is set to [-20, 20].
ROM_RANGE_ADJ = [-20, 20]  # ADJ: Adjustment
JOINT_ROM_DICT = {  # "JOINT_NAME": np.array([[min, max], [min, max], [min, max]])
    "BASE": np.deg2rad(
        np.array([[-180, 180], [-90, 90], [-180, 180]])
    ),  # No limit for the base
    "PELVIS": np.deg2rad(
        np.array([[-60, 30], [-50, 50], [-40, 40]])
    ),  # np.deg2rad(np.array([[-45, 30], [-50, 50], [-40, 40]])), # default values
    "R_CLAVICLE": np.deg2rad(np.array([ROM_RANGE_ADJ, [-20, +10], [-20, 20]])),
    "L_CLAVICLE": np.deg2rad(np.array([ROM_RANGE_ADJ, [-10, +20], [-20, 20]])),
    "R_SHOULDER": np.deg2rad(np.array([[-140, 90], [-90, 90], [-30, 135]])),
    "L_SHOULDER": np.deg2rad(np.array([[-140, 90], [-90, 90], [-135, 30]])),
    "R_ELBOW": np.deg2rad(np.array([[-90, 90], ROM_RANGE_ADJ, [-5, 145]])),
    "L_ELBOW": np.deg2rad(np.array([[-90, 90], ROM_RANGE_ADJ, [-145, 5]])),
    "R_HIP": np.deg2rad(np.array([[-15, 125], [-45, 20], [-45, 45]])),
    "L_HIP": np.deg2rad(np.array([[-15, 125], [-20, 45], [-45, 45]])),
    "R_KNEE": np.deg2rad(np.array([[-130, 0], ROM_RANGE_ADJ, ROM_RANGE_ADJ])),
    "L_KNEE": np.deg2rad(np.array([[-130, 0], ROM_RANGE_ADJ, ROM_RANGE_ADJ])),
    # --- unified 19-link additions (values mirror wimusim.consts.JOINT_ROM_DEFAULT) ---
    "BELLY": np.deg2rad(np.array([[-45, 30], [-40, 40], [-45, 45]])),
    "NECK": np.deg2rad(np.array([[-50, 60], [-60, 60], [-50, 50]])),
    "HEAD": np.deg2rad(np.array([ROM_RANGE_ADJ, ROM_RANGE_ADJ, ROM_RANGE_ADJ])),
    "R_WRIST": np.deg2rad(np.array([ROM_RANGE_ADJ, ROM_RANGE_ADJ, ROM_RANGE_ADJ])),
    "L_WRIST": np.deg2rad(np.array([ROM_RANGE_ADJ, ROM_RANGE_ADJ, ROM_RANGE_ADJ])),
    "R_ANKLE": np.deg2rad(np.array([ROM_RANGE_ADJ, ROM_RANGE_ADJ, ROM_RANGE_ADJ])),
    "L_ANKLE": np.deg2rad(np.array([ROM_RANGE_ADJ, ROM_RANGE_ADJ, ROM_RANGE_ADJ])),
}

# "world2pelvis": np.array([0.0, 0.0, 0.0]),  # No need to be tuned
# "pelvis2shoulder": np.array([0.22, -0.09, 0.43]),
# "shoulder2elbow": np.array([0.27, 0.0, 0.0]),
# Key naming rule: f"{JOINT_NAME(PARENT)}2{JOINT_NAME(CHILD)}"
# Unified 19-node canonical body (bone segment vectors, m). Lengths lifted from
# realworld's fitted B, cleaned + left/right-symmetric. Key order is topological
# (parent before child) so WIMUSim.Body.child_parent_pairs (derived from these
# keys) is a valid forward-kinematics order. Per-subject size diversity, when
# enabled, still arrives via custom_B_overrides in the parameter bank.
B_DEFAULT = {
    "rp": {
        ("BASE", "PELVIS"): np.array([0.0, 0.0, 0.0]),
        ("PELVIS", "BELLY"): np.array([0.0, 0.0, 0.34]),
        ("BELLY", "NECK"): np.array([0.0, 0.0, 0.31]),
        ("NECK", "HEAD"): np.array([0.0, 0.0, 0.25]),
        ("BELLY", "R_CLAVICLE"): np.array([0.0, 0.0, 0.29]),
        ("R_CLAVICLE", "R_SHOULDER"): np.array([0.20, -0.01, 0.0]),
        ("R_SHOULDER", "R_ELBOW"): np.array([0.30, 0.0, 0.0]),
        ("R_ELBOW", "R_WRIST"): np.array([0.25, 0.0, 0.0]),
        ("BELLY", "L_CLAVICLE"): np.array([0.0, 0.0, 0.29]),
        ("L_CLAVICLE", "L_SHOULDER"): np.array([-0.20, -0.01, 0.0]),
        ("L_SHOULDER", "L_ELBOW"): np.array([-0.30, 0.0, 0.0]),
        ("L_ELBOW", "L_WRIST"): np.array([-0.25, 0.0, 0.0]),
        ("BASE", "R_HIP"): np.array([0.13, 0.0, 0.0]),
        ("R_HIP", "R_KNEE"): np.array([0.0, 0.0, -0.44]),
        ("R_KNEE", "R_ANKLE"): np.array([0.0, 0.0, -0.36]),
        ("BASE", "L_HIP"): np.array([-0.13, 0.0, 0.0]),
        ("L_HIP", "L_KNEE"): np.array([0.0, 0.0, -0.44]),
        ("L_KNEE", "L_ANKLE"): np.array([0.0, 0.0, -0.36]),
    },
    "ro": {},
}

# Use B_DEFAULT values to specify the initial rp params.
# Key naming rule: f"{JOINT_NAME(PARENT)}2{IMU_NAME(CHILD)}"
P_DEFAULT = {
    "rp": {
        ("PELVIS", "BACK"): np.array([0.0, -0.12, 0.30]),
        ("R_SHOULDER", "RUA"): np.array([0.12, 0.0, 0.06]),
        ("R_ELBOW", "RLA"): np.array([0.20, 0.0, 0.04]),
        ("L_SHOULDER", "LUA"): np.array([-0.12, 0.0, 0.06]),
        ("L_ELBOW", "LLA"): np.array([-0.20, 0.0, 0.04]),
        ("R_HIP", "RT"): np.array([0, 0.06, -0.2]),
        ("R_KNEE", "RC"): np.array([0, 0.04, -0.2]),
        ("L_HIP", "LT"): np.array([0, 0.06, -0.2]),
        ("L_KNEE", "LC"): np.array([0, 0.04, -0.2]),
        # --- synthetic trunk sensors (fill BASE / clavicles) ---
        # rp is the sensor offset in the parent-joint frame (mid-segment on the
        # trunk); values are approximate (rp precision is uncritical -- per-joint
        # SO(3) rotation aug during pretraining removes any absolute placement).
        ("BASE", "ROOT"): np.array([0.0, -0.10, 0.0]),    # sacrum / lower back
        ("R_CLAVICLE", "RCL"): np.array([0.05, -0.06, 0.10]),   # right upper chest
        ("L_CLAVICLE", "LCL"): np.array([-0.05, -0.06, 0.10]),  # left upper chest
        # --- unified 19-link additions ---
        # BELLY/NECK: realworld's fitted chest/head sensor offsets (used verbatim).
        ("BELLY", "BLY"): np.array([-0.057, 0.085, 0.248]),
        ("NECK", "NCK"): np.array([-0.157, 0.05, 0.226]),
        # HEAD: small forehead offset (craniocaudal axis, see ro below).
        ("HEAD", "HED"): np.array([0.0, -0.05, 0.10]),
        # WRIST/ANKLE: SMALL offset that hugs the distal joint. NOT the mid-segment
        # elbow/knee rp (~0.20): those anchor mid-forearm / mid-shank, so copying
        # them onto the wrist/ankle node would stack on top of the already-distal
        # bone (0.25/0.36 m) and push the sensor 0.19/0.20 m past the hand/foot
        # (verified by FK, ppda/_probe_positions.py). rp here = wrist/ankle surface.
        ("R_WRIST", "RWR"): np.array([0.03, 0.0, 0.03]),
        ("L_WRIST", "LWR"): np.array([-0.03, 0.0, 0.03]),
        ("R_ANKLE", "RAN"): np.array([0.0, 0.04, -0.04]),
        ("L_ANKLE", "LAN"): np.array([0.0, 0.04, -0.04]),
    },
    "ro": {
        ("PELVIS", "BACK"): deg2rad(np.array([90.0, 0, -90.0])),
        ("R_SHOULDER", "RUA"): deg2rad(np.array([0.0, 0.0, 0.0])),
        ("R_ELBOW", "RLA"): deg2rad(np.array([0.0, 0.0, 0.0])),
        ("L_SHOULDER", "LUA"): deg2rad(np.array([0.0, 0.0, 180.0])),
        ("L_ELBOW", "LLA"): deg2rad(np.array([0.0, 0.0, 180.0])),
        ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
        ("R_KNEE", "RC"): deg2rad(np.array([-90.0, 0.0, 90.0])),
        ("L_HIP", "LT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
        ("L_KNEE", "LC"): deg2rad(np.array([-90.0, 0.0, 90.0])),
        # --- synthetic trunk sensors: aligned to the trunk anatomical axes, i.e.
        # co-oriented with the only real trunk sensor (BACK), whose ro WIMUSim
        # already fitted to [90, 0, -90]. Verified by forward-kinematics on 6
        # subjects (see ppda/_derive_ro.py):
        #   * R_CLAVICLE / L_CLAVICLE world frame == PELVIS(BACK) world frame to
        #     <0.2 deg across all subjects -> [90,0,-90] IS the co-oriented value.
        #   * BASE (root node) differs from the PELVIS frame by an intrinsic,
        #     mildly subject-varying ~13 deg (root-vs-pelvis); no single fixed ro
        #     co-orients it exactly, so we keep the BACK value [90,0,-90] (leaves
        #     ROOT ~13 deg off BACK -- the natural root/pelvis difference).
        # Absolute ro is in any case washed out by the per-joint SO(3) rotation
        # aug at pretraining, so this only fixes trunk-internal consistency.
        # (Advisor sign-off: "align to BACK's setting".) ---
        ("BASE", "ROOT"): deg2rad(np.array([90.0, 0.0, -90.0])),
        ("R_CLAVICLE", "RCL"): deg2rad(np.array([90.0, 0.0, -90.0])),
        ("L_CLAVICLE", "LCL"): deg2rad(np.array([90.0, 0.0, -90.0])),
        # --- unified 19-link additions ---
        # BELLY/NECK: realworld's fitted chest/head sensor orientations (verbatim).
        ("BELLY", "BLY"): deg2rad(np.array([90.0, 0.0, -90.0])),
        ("NECK", "NCK"): deg2rad(np.array([90.0, 0.0, -90.0])),
        # HEAD: craniocaudal (long) axis of the head, per forehead-IMU convention.
        ("HEAD", "HED"): deg2rad(np.array([90.0, 0.0, -90.0])),
        # WRIST: reuse the same-side ELBOW orientation (wrist & forearm sensors are
        # mounted with a near-identical convention). ANKLE: reuse the same-side KNEE
        # orientation. (Advisor sign-off; absolute ro is washed out by rotation aug.)
        ("R_WRIST", "RWR"): deg2rad(np.array([0.0, 0.0, 0.0])),
        ("L_WRIST", "LWR"): deg2rad(np.array([0.0, 0.0, 180.0])),
        ("R_ANKLE", "RAN"): deg2rad(np.array([-90.0, 0.0, 90.0])),
        ("L_ANKLE", "LAN"): deg2rad(np.array([-90.0, 0.0, 90.0])),
    },
}


# [[min, max], [min, max], [min, max]] for each joint
_B_NEAR_ZERO = [-0.01, 0.01]
B_RANGE_DEFAULT = {
    "rp": {
        ("BASE", "PELVIS"): np.array([_B_NEAR_ZERO, _B_NEAR_ZERO, _B_NEAR_ZERO]),
        ("PELVIS", "BELLY"): np.array([_B_NEAR_ZERO, _B_NEAR_ZERO, [0.28, 0.40]]),
        ("BELLY", "NECK"): np.array([_B_NEAR_ZERO, _B_NEAR_ZERO, [0.25, 0.37]]),
        ("NECK", "HEAD"): np.array([_B_NEAR_ZERO, _B_NEAR_ZERO, [0.20, 0.30]]),
        ("BELLY", "R_CLAVICLE"): np.array([_B_NEAR_ZERO, _B_NEAR_ZERO, [0.23, 0.35]]),
        ("R_CLAVICLE", "R_SHOULDER"): np.array(
            [[0.15, 0.25], [-0.05, 0.03], _B_NEAR_ZERO]
        ),
        ("R_SHOULDER", "R_ELBOW"): np.array([[0.24, 0.36], _B_NEAR_ZERO, _B_NEAR_ZERO]),
        ("R_ELBOW", "R_WRIST"): np.array([[0.20, 0.30], _B_NEAR_ZERO, _B_NEAR_ZERO]),
        ("BELLY", "L_CLAVICLE"): np.array([_B_NEAR_ZERO, _B_NEAR_ZERO, [0.23, 0.35]]),
        ("L_CLAVICLE", "L_SHOULDER"): np.array(
            [[-0.25, -0.15], [-0.05, 0.03], _B_NEAR_ZERO]
        ),
        ("L_SHOULDER", "L_ELBOW"): np.array(
            [[-0.36, -0.24], _B_NEAR_ZERO, _B_NEAR_ZERO]
        ),
        ("L_ELBOW", "L_WRIST"): np.array(
            [[-0.30, -0.20], _B_NEAR_ZERO, _B_NEAR_ZERO]
        ),
        ("BASE", "R_HIP"): np.array([[0.09, 0.17], _B_NEAR_ZERO, _B_NEAR_ZERO]),
        ("R_HIP", "R_KNEE"): np.array([_B_NEAR_ZERO, _B_NEAR_ZERO, [-0.50, -0.38]]),
        ("R_KNEE", "R_ANKLE"): np.array([_B_NEAR_ZERO, _B_NEAR_ZERO, [-0.42, -0.30]]),
        ("BASE", "L_HIP"): np.array([[-0.17, -0.09], _B_NEAR_ZERO, _B_NEAR_ZERO]),
        ("L_HIP", "L_KNEE"): np.array([_B_NEAR_ZERO, _B_NEAR_ZERO, [-0.50, -0.38]]),
        ("L_KNEE", "L_ANKLE"): np.array([_B_NEAR_ZERO, _B_NEAR_ZERO, [-0.42, -0.30]]),
    },
    "ro": {},
}

_Pp_NEAR_ZERO = [-0.03, 0.03]
_Po_NEAR_ZERO = [-5.0, 5.0]
P_RANGE_DEFAULT = {
    "rp": {
        ("PELVIS", "BACK"): np.array(
            [_Pp_NEAR_ZERO, [-0.16, -0.08], [0.20, 0.40]]
        ),  # np.array([0.0, -0.12, 0.30]),
        ("R_SHOULDER", "RUA"): np.array(
            [[0.05, 0.25], _Pp_NEAR_ZERO, [0.04, 0.08]]
        ),  # np.array([0.12, 0.0, 0.06]),
        ("R_ELBOW", "RLA"): np.array(
            [[0.1, 0.3], _Pp_NEAR_ZERO, [0.02, 0.06]]
        ),  # np.array([0.20, 0.0, 0.04]),
        ("L_SHOULDER", "LUA"): np.array(
            [[-0.25, -0.05], _Pp_NEAR_ZERO, [0.04, 0.08]]
        ),  # np.array([-0.12, 0.0, 0.06]),
        ("L_ELBOW", "LLA"): np.array(
            [[-0.3, -0.1], _Pp_NEAR_ZERO, [0.02, 0.06]]
        ),  # np.array([-0.20, 0.0, 0.04]),
        ("R_HIP", "RT"): np.array(
            [_Pp_NEAR_ZERO, [0.04, 0.10], [-0.3, -0.15]]
        ),  # np.array([0, 0.06, -0.2]),
        ("R_KNEE", "RC"): np.array(
            [_Pp_NEAR_ZERO, [0.02, 0.08], [-0.3, -0.1]]
        ),  # np.array([0, 0.04, -0.2]),
        ("L_HIP", "LT"): np.array(
            [_Pp_NEAR_ZERO, [0.04, 0.10], [-0.3, -0.15]]
        ),  # np.array([0, 0.06, -0.2]),
        ("L_KNEE", "LC"): np.array(
            [_Pp_NEAR_ZERO, [0.02, 0.08], [-0.3, -0.1]]
        ),  # np.array([0, 0.04, -0.2]),
        # --- synthetic trunk sensors (brackets around the P_DEFAULT anchors) ---
        ("BASE", "ROOT"): np.array(
            [_Pp_NEAR_ZERO, [-0.15, -0.05], _Pp_NEAR_ZERO]
        ),  # np.array([0.0, -0.10, 0.0])
        ("R_CLAVICLE", "RCL"): np.array(
            [[0.02, 0.08], [-0.09, -0.03], [0.05, 0.15]]
        ),  # np.array([0.05, -0.06, 0.10])
        ("L_CLAVICLE", "LCL"): np.array(
            [[-0.08, -0.02], [-0.09, -0.03], [0.05, 0.15]]
        ),  # np.array([-0.05, -0.06, 0.10])
        # --- unified 19-link additions (brackets around the P_DEFAULT anchors) ---
        ("BELLY", "BLY"): np.array(
            [[-0.10, -0.01], [0.04, 0.13], [0.20, 0.30]]
        ),  # np.array([-0.057, 0.085, 0.248])
        ("NECK", "NCK"): np.array(
            [[-0.20, -0.11], [0.00, 0.10], [0.18, 0.28]]
        ),  # np.array([-0.157, 0.05, 0.226])
        ("HEAD", "HED"): np.array(
            [_Pp_NEAR_ZERO, [-0.09, -0.01], [0.05, 0.15]]
        ),  # np.array([0.0, -0.05, 0.10])
        ("R_WRIST", "RWR"): np.array(
            [[0.00, 0.06], _Pp_NEAR_ZERO, [0.00, 0.06]]
        ),  # np.array([0.03, 0.0, 0.03])
        ("L_WRIST", "LWR"): np.array(
            [[-0.06, 0.00], _Pp_NEAR_ZERO, [0.00, 0.06]]
        ),  # np.array([-0.03, 0.0, 0.03])
        ("R_ANKLE", "RAN"): np.array(
            [_Pp_NEAR_ZERO, [0.01, 0.07], [-0.07, -0.01]]
        ),  # np.array([0.0, 0.04, -0.04])
        ("L_ANKLE", "LAN"): np.array(
            [_Pp_NEAR_ZERO, [0.01, 0.07], [-0.07, -0.01]]
        ),  # np.array([0.0, 0.04, -0.04])
    },  # TODO: Specify default values
    "ro": {
        ("PELVIS", "BACK"): deg2rad(
            np.array([[85.0, 95.0], [-5.0, 5.0], [-95.0, -85.0]])
        ),  # np.array([90.0, 0, -90.0])
        ("R_SHOULDER", "RUA"): deg2rad(
            np.array([[-5.0, 5.0], [0.0, 10.0], [-5.0, 5.0]])
        ),  # np.array([0.0, 0.0, 0.0])
        ("R_ELBOW", "RLA"): deg2rad(
            np.array([[-5.0, 5.0], [0.0, 10.0], [-5.0, 5.0]])
        ),  # np.array([0.0, 0.0, 0.0])
        ("L_SHOULDER", "LUA"): deg2rad(
            np.array([[-5.0, 5.0], [0.0, 10.0], [175.0, 185.0]])
        ),  # np.array([0.0, 0.0, 180.0])
        ("L_ELBOW", "LLA"): deg2rad(
            np.array([[-5.0, 5.0], [0.0, 10.0], [175.0, 185.0]])
        ),  # np.array([0.0, 0.0, 180.0])
        ("R_HIP", "RT"): deg2rad(
            np.array([[-95.0, -85.0], [0.0, 15.0], [85.0, 95.0]])
        ),  # np.array([-90.0, 0.0, 90.0])
        ("R_KNEE", "RC"): deg2rad(
            np.array([[-100.0, -80.0], [0.0, 15.0], [85.0, 95.0]])
        ),  # np.array([-90.0, 0.0, 90.0])
        ("L_HIP", "LT"): deg2rad(
            np.array([[-95.0, -85.0], [0.0, 15.0], [85.0, 95.0]])
        ),  # np.array([-90.0, 0.0, 90.0])
        ("L_KNEE", "LC"): deg2rad(
            np.array([[-100.0, -80.0], [0.0, 15.0], [85.0, 95.0]])
        ),  # np.array([-90.0, 0.0, 90.0])
        # --- synthetic trunk sensors (±5 deg around [90, 0, -90], as BACK) ---
        ("BASE", "ROOT"): deg2rad(
            np.array([[85.0, 95.0], [-5.0, 5.0], [-95.0, -85.0]])
        ),  # np.array([90.0, 0.0, -90.0])
        ("R_CLAVICLE", "RCL"): deg2rad(
            np.array([[85.0, 95.0], [-5.0, 5.0], [-95.0, -85.0]])
        ),  # np.array([90.0, 0.0, -90.0])
        ("L_CLAVICLE", "LCL"): deg2rad(
            np.array([[85.0, 95.0], [-5.0, 5.0], [-95.0, -85.0]])
        ),  # np.array([90.0, 0.0, -90.0])
        # --- unified 19-link additions (±5 deg around each P_DEFAULT anchor) ---
        ("BELLY", "BLY"): deg2rad(
            np.array([[85.0, 95.0], [-5.0, 5.0], [-95.0, -85.0]])
        ),  # np.array([90.0, 0.0, -90.0])
        ("NECK", "NCK"): deg2rad(
            np.array([[85.0, 95.0], [-5.0, 5.0], [-95.0, -85.0]])
        ),  # np.array([90.0, 0.0, -90.0])
        ("HEAD", "HED"): deg2rad(
            np.array([[85.0, 95.0], [-5.0, 5.0], [-95.0, -85.0]])
        ),  # np.array([90.0, 0.0, -90.0])
        ("R_WRIST", "RWR"): deg2rad(
            np.array([[-5.0, 5.0], [0.0, 10.0], [-5.0, 5.0]])
        ),  # np.array([0.0, 0.0, 0.0])  (same as R_ELBOW)
        ("L_WRIST", "LWR"): deg2rad(
            np.array([[-5.0, 5.0], [0.0, 10.0], [175.0, 185.0]])
        ),  # np.array([0.0, 0.0, 180.0])  (same as L_ELBOW)
        ("R_ANKLE", "RAN"): deg2rad(
            np.array([[-95.0, -85.0], [0.0, 15.0], [85.0, 95.0]])
        ),  # np.array([-90.0, 0.0, 90.0])  (same as R_KNEE)
        ("L_ANKLE", "LAN"): deg2rad(
            np.array([[-95.0, -85.0], [0.0, 15.0], [85.0, 95.0]])
        ),  # np.array([-90.0, 0.0, 90.0])  (same as L_KNEE)
    },
}

ACTIVITY_NAME_ID_DICT = {
    "Null": 0,
    "Walking": 1,
    "Jogging": 2,
    "Running": 3,
    "Jump Up": 4,
    "Jump Front & Back": 5,
    "Jump Sideways": 6,
    "Jump Leg/Arms Open/Closed": 7,
    "Jump Rope": 8,
    "Trunk Twist (arms outstretched)": 9,
    "Trunk Twist (elbows bended)": 10,
    "Waist Bends Forward": 11,
    "Waist Rotation": 12,
    "Waist Bends (reach foot with opposite hand)": 13,
    "Reach Heels Backwards": 14,
    "Lateral Bend (left or right)": 15,
    "Lateral Bend Arm Up (left or right)": 16,
    "Repetitive Forward Stretching": 17,
    "Upper Trunk and Lower Body Opposite Twist": 18,
    "Arms Lateral Elevation": 19,
    "Arms Frontal Elevation": 20,
    "Frontal Hand Claps": 21,
    "Arms Frontal Crossing": 22,
    "Shoulders High Amplitude Rotation": 23,
    "Shoulders Low Amplitude Rotation": 24,
    "Arms Inner Rotation": 25,
    "Knees (alternatively) to the Breast": 26,
    "Heels (alternatively) to the Backside": 27,
    "Knees Bending (crouching)": 28,
    "Knees (alternatively) Bend Forward": 29,
    "Rotation on the Knees": 30,
    "Rowing": 31,
    "Elliptic Bike": 32,
    "Cycling": 33,
}

P_SELF_DEFAULT_DICT = {
    "P_001": {
        "rp": P_DEFAULT["rp"],
        "ro": {
            ("PELVIS", "BACK"): deg2rad(np.array([90.0, 0, -90.0])),
            ("R_SHOULDER", "RUA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("R_ELBOW", "RLA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("L_SHOULDER", "LUA"): deg2rad(np.array([-90, 0, 180.0])),
            ("L_ELBOW", "LLA"): deg2rad(np.array([0, 0, 180.0])),
            ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
            ("R_KNEE", "RC"): deg2rad(np.array([-90.0, -90.0, -90.0])),
            ("L_HIP", "LT"): deg2rad(np.array([-90.0, 0.0, -90.0])),
            ("L_KNEE", "LC"): deg2rad(np.array([-90, -90.0, 90.0])),
        },
    },
    "P_002": {
        "rp": P_DEFAULT["rp"],
        "ro": {
            ("PELVIS", "BACK"): deg2rad(np.array([90.0, 0, -90.0])),
            ("R_SHOULDER", "RUA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("R_ELBOW", "RLA"): deg2rad(np.array([135, 0, 0])),
            ("L_SHOULDER", "LUA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("L_ELBOW", "LLA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
            ("R_KNEE", "RC"): deg2rad(np.array([-90.0, 0, 90.0])),
            ("L_HIP", "LT"): deg2rad(np.array([-90.0, 0.0, -90.0])),
            ("L_KNEE", "LC"): deg2rad(np.array([-90, 0.0, 90.0])),
        },
    },
    "P_003": {
        "rp": P_DEFAULT["rp"],
        "ro": {
            ("PELVIS", "BACK"): deg2rad(
                np.array([90.0, -90, -90.0])
            ),  # [90.0, 0, -90.0]
            ("R_SHOULDER", "RUA"): deg2rad(np.array([45, 0.0, 180])),  # [0.0, 0.0, 0.0]
            ("R_ELBOW", "RLA"): deg2rad(np.array([90, 0, 0])),  # OK
            ("L_SHOULDER", "LUA"): deg2rad(np.array([0.0, 0.0, 180.0])),  # OK
            ("L_ELBOW", "LLA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0, 90.0])),
            ("R_KNEE", "RC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
            ("L_HIP", "LT"): deg2rad(
                np.array([-90.0, 0, 90.0])
            ),  # default val: [-90.0, 0, 90.0]
            ("L_KNEE", "LC"): deg2rad(
                np.array([90.0, 0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
        },
    },
    "P_004": {
        "rp": P_DEFAULT["rp"],
        "ro": {
            ("PELVIS", "BACK"): deg2rad(np.array([90.0, 0, -90.0])),
            ("R_SHOULDER", "RUA"): deg2rad(np.array([0.0, 0.0, 00.0])),
            ("R_ELBOW", "RLA"): deg2rad(np.array([180.0, 0.0, 0.0])),
            ("L_SHOULDER", "LUA"): deg2rad(
                np.array([0.0, 0.0, 180.0])
            ),  # (0, 0, -45) ?
            ("L_ELBOW", "LLA"): deg2rad(np.array([0.0, 180.0, 180.0])),
            ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
            ("R_KNEE", "RC"): deg2rad(np.array([-90.0, 180.0, 90.0])),  # Hasn't fixed
            ("L_HIP", "LT"): deg2rad(
                np.array([-90.0, 0, 90.0])
            ),  # default val: [-90.0, 0, 90.0]
            ("L_KNEE", "LC"): deg2rad(
                np.array([-90.0, -45.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
        },
    },
    "P_005": {
        "rp": P_DEFAULT["rp"],
        "ro": {
            ("PELVIS", "BACK"): deg2rad(np.array([90.0, -120, -90.0])),
            ("R_SHOULDER", "RUA"): deg2rad(np.array([45.0, -45.0, 0.0])),
            ("R_ELBOW", "RLA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("L_SHOULDER", "LUA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("L_ELBOW", "LLA"): deg2rad(np.array([135.0, 0.0, 180.0])),
            ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
            ("R_KNEE", "RC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
            ("L_HIP", "LT"): deg2rad(
                np.array([-90.0, 0, 90.0])
            ),  # default val: [-90.0, 0, 90.0]
            ("L_KNEE", "LC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
        },
    },
    # P_006 has no data
    "P_007": {
        "rp": P_DEFAULT["rp"],
        "ro": {
            ("PELVIS", "BACK"): deg2rad(np.array([90.0, 0, -90.0])),
            ("R_SHOULDER", "RUA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("R_ELBOW", "RLA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("L_SHOULDER", "LUA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("L_ELBOW", "LLA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
            ("R_KNEE", "RC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
            ("L_HIP", "LT"): deg2rad(
                np.array([-90.0, 0, 90.0])
            ),  # default val: [-90.0, 0, 90.0]
            ("L_KNEE", "LC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
        },
    },
    "P_008": {
        "rp": P_DEFAULT["rp"],
        "ro": {
            ("PELVIS", "BACK"): deg2rad(np.array([90.0, -30, -90.0])),
            ("R_SHOULDER", "RUA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("R_ELBOW", "RLA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("L_SHOULDER", "LUA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("L_ELBOW", "LLA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
            ("R_KNEE", "RC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
            ("L_HIP", "LT"): deg2rad(
                np.array([-90.0, 0, -90.0])
            ),  # default val: [-90.0, 0, 90.0]
            ("L_KNEE", "LC"): deg2rad(
                np.array([-90.0, 0.0, -90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
        },
    },
    "P_009": {
        "rp": P_DEFAULT["rp"],
        "ro": {
            ("PELVIS", "BACK"): deg2rad(np.array([90.0, -45, -90.0])),
            ("R_SHOULDER", "RUA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("R_ELBOW", "RLA"): deg2rad(np.array([-90.0, 0.0, 0.0])),
            ("L_SHOULDER", "LUA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("L_ELBOW", "LLA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
            ("R_KNEE", "RC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
            ("L_HIP", "LT"): deg2rad(
                np.array([-90.0, 0, 90.0])
            ),  # default val: [-90.0, 0, 90.0]
            ("L_KNEE", "LC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
        },
    },
    "P_010": {
        "rp": P_DEFAULT["rp"],
        "ro": {
            ("PELVIS", "BACK"): deg2rad(np.array([90.0, 0, -90.0])),
            ("R_SHOULDER", "RUA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("R_ELBOW", "RLA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("L_SHOULDER", "LUA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("L_ELBOW", "LLA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
            ("R_KNEE", "RC"): deg2rad(
                np.array([-90.0, 180.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
            ("L_HIP", "LT"): deg2rad(
                np.array([-90.0, 0, 90.0])
            ),  # default val: [-90.0, 0, 90.0]
            ("L_KNEE", "LC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
        },
    },
    "P_011": {
        "rp": P_DEFAULT["rp"],
        "ro": {
            ("PELVIS", "BACK"): deg2rad(np.array([90.0, 135, -90.0])),
            ("R_SHOULDER", "RUA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("R_ELBOW", "RLA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("L_SHOULDER", "LUA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("L_ELBOW", "LLA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
            ("R_KNEE", "RC"): deg2rad(
                np.array([-90.0, 90.0, -90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
            ("L_HIP", "LT"): deg2rad(
                np.array([90.0, 0, 90.0])
            ),  # default val: [-90.0, 0, 90.0]
            ("L_KNEE", "LC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
        },
    },
    "P_012": {
        "rp": P_DEFAULT["rp"],
        "ro": {
            ("PELVIS", "BACK"): deg2rad(np.array([90.0, 0, -90.0])),
            ("R_SHOULDER", "RUA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("R_ELBOW", "RLA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("L_SHOULDER", "LUA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("L_ELBOW", "LLA"): deg2rad(np.array([180.0, 0.0, 0.0])),
            ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
            ("R_KNEE", "RC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
            ("L_HIP", "LT"): deg2rad(
                np.array([-90.0, 0, 90.0])
            ),  # default val: [-90.0, 0, 90.0]
            ("L_KNEE", "LC"): deg2rad(
                np.array([-90.0, 0.0, -90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
        },
    },
    # P013 no data
    "P_014": {
        "rp": P_DEFAULT["rp"],
        "ro": {
            ("PELVIS", "BACK"): deg2rad(np.array([90.0, 0, -90.0])),
            ("R_SHOULDER", "RUA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("R_ELBOW", "RLA"): deg2rad(np.array([180.0, 0.0, 180.0])),
            ("L_SHOULDER", "LUA"): deg2rad(np.array([-90.0, 0.0, 0.0])),
            ("L_ELBOW", "LLA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
            ("R_KNEE", "RC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
            ("L_HIP", "LT"): deg2rad(
                np.array([-90.0, 0, 90.0])
            ),  # default val: [-90.0, 0, 90.0]
            ("L_KNEE", "LC"): deg2rad(
                np.array([-90.0, 0.0, -90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
        },
    },
    "P_015": {
        "rp": P_DEFAULT["rp"],
        "ro": {
            ("PELVIS", "BACK"): deg2rad(np.array([90.0, 90, -90.0])),
            ("R_SHOULDER", "RUA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("R_ELBOW", "RLA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("L_SHOULDER", "LUA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("L_ELBOW", "LLA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("R_HIP", "RT"): deg2rad(np.array([-90.0, 90.0, 90.0])),
            ("R_KNEE", "RC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
            ("L_HIP", "LT"): deg2rad(
                np.array([-90.0, 0, 90.0])
            ),  # default val: [-90.0, 0, 90.0]
            ("L_KNEE", "LC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
        },
    },
    "P_016": {
        "rp": P_DEFAULT["rp"],
        "ro": {
            ("PELVIS", "BACK"): deg2rad(np.array([90.0, 135, 90.0])),
            ("R_SHOULDER", "RUA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("R_ELBOW", "RLA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("L_SHOULDER", "LUA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("L_ELBOW", "LLA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
            ("R_KNEE", "RC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
            ("L_HIP", "LT"): deg2rad(
                np.array([-90.0, 0, 90.0])
            ),  # default val: [-90.0, 0, 90.0]
            ("L_KNEE", "LC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
        },
    },
    "P_017": {
        "rp": P_DEFAULT["rp"],
        "ro": {
            ("PELVIS", "BACK"): deg2rad(np.array([90.0, 0, -90.0])),
            ("R_SHOULDER", "RUA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("R_ELBOW", "RLA"): deg2rad(np.array([0.0, 0.0, 0.0])),
            ("L_SHOULDER", "LUA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("L_ELBOW", "LLA"): deg2rad(np.array([0.0, 0.0, 180.0])),
            ("R_HIP", "RT"): deg2rad(np.array([-90.0, 0.0, 90.0])),
            ("R_KNEE", "RC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
            ("L_HIP", "LT"): deg2rad(
                np.array([-90.0, 0, 90.0])
            ),  # default val: [-90.0, 0, 90.0]
            ("L_KNEE", "LC"): deg2rad(
                np.array([-90.0, 0.0, 90.0])
            ),  # default val: [-90.0, 0.0, 90.0]
        },
    },
}
