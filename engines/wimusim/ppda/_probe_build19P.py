"""Assemble + self-check the full 19-link P (and the 19-node B tree) per the
advisor's final source rule:

  12  realdisp   (existing consts P_DEFAULT, unchanged)
   2  realworld  (BELLY, NECK -- fitted rp+ro used verbatim)
   2  wrist      (ro copied from the ELBOW; rp SMALL on the wrist node --
                  copying the elbow's axial rp overshoots ~1.8x, verified)
   2  ankle      (ro copied from the KNEE; rp SMALL on the ankle node)
   1  head       (trunk/craniocaudal axis == NECK/BACK convention; lit-backed)

Prints a clean table and runs consistency checks. Nothing is written to consts.

Run:  python -m engines.wimusim.ppda._probe_build19P
"""
from __future__ import annotations

import sys
sys.path.insert(0, "engines/wimusim")

import numpy as np

from engines.wimusim.ppda.loader import list_members, load
from dataset_configs.realdisp import consts as rd

np.set_printoptions(precision=3, suppress=True)


def _np(v):
    try:
        v = v.detach().cpu().numpy()
    except AttributeError:
        pass
    return np.asarray(v).reshape(-1)


# ---- 19-node tree (realworld tree minus NOSE; HEAD attaches to NECK) --------
CHILD_PARENT = [
    ("PELVIS", "BASE"),
    ("BELLY", "PELVIS"), ("NECK", "BELLY"), ("HEAD", "NECK"),
    ("R_CLAVICLE", "BELLY"), ("R_SHOULDER", "R_CLAVICLE"),
    ("R_ELBOW", "R_SHOULDER"), ("R_WRIST", "R_ELBOW"),
    ("L_CLAVICLE", "BELLY"), ("L_SHOULDER", "L_CLAVICLE"),
    ("L_ELBOW", "L_SHOULDER"), ("L_WRIST", "L_ELBOW"),
    ("R_HIP", "BASE"), ("R_KNEE", "R_HIP"), ("R_ANKLE", "R_KNEE"),
    ("L_HIP", "BASE"), ("L_KNEE", "L_HIP"), ("L_ANKLE", "L_KNEE"),
]
NODES19 = ["BASE"] + [c for c, _ in CHILD_PARENT]

# ---- B: 19-node canonical bone lengths (draft A, from realworld, symmetric) -
B_RP = {
    ("BASE", "PELVIS"): [0.00, 0.00, 0.00],
    ("PELVIS", "BELLY"): [0.00, 0.00, 0.34],
    ("BELLY", "NECK"): [0.00, 0.00, 0.31],
    ("NECK", "HEAD"): [0.00, 0.00, 0.25],
    ("BELLY", "R_CLAVICLE"): [0.00, 0.00, 0.29],
    ("R_CLAVICLE", "R_SHOULDER"): [0.20, -0.01, 0.00],
    ("R_SHOULDER", "R_ELBOW"): [0.30, 0.00, 0.00],
    ("R_ELBOW", "R_WRIST"): [0.25, 0.00, 0.00],
    ("BELLY", "L_CLAVICLE"): [0.00, 0.00, 0.29],
    ("L_CLAVICLE", "L_SHOULDER"): [-0.20, -0.01, 0.00],
    ("L_SHOULDER", "L_ELBOW"): [-0.30, 0.00, 0.00],
    ("L_ELBOW", "L_WRIST"): [-0.25, 0.00, 0.00],
    ("BASE", "R_HIP"): [0.13, 0.00, 0.00],
    ("R_HIP", "R_KNEE"): [0.00, 0.00, -0.44],
    ("R_KNEE", "R_ANKLE"): [0.00, 0.00, -0.36],
    ("BASE", "L_HIP"): [-0.13, 0.00, 0.00],
    ("L_HIP", "L_KNEE"): [0.00, 0.00, -0.44],
    ("L_KNEE", "L_ANKLE"): [0.00, 0.00, -0.36],
}


def build_P():
    """Return dict: joint -> (imu, rp(np), ro_deg(np), source)."""
    P = {}

    # --- 12 realdisp (verbatim from consts) ---
    for (j, imu), rp in rd.P_DEFAULT["rp"].items():
        ro = np.rad2deg(_np(rd.P_DEFAULT["ro"][(j, imu)]))
        P[j] = (imu, _np(rp), ro, "realdisp")

    # --- 2 realworld (BELLY, NECK) verbatim fitted rp + ro ---
    rwpp = load(list_members("realworld")[0])
    rw = {jj: (imu, _np(rwpp.P.rp[(jj, imu)]), np.rad2deg(_np(rwpp.P.ro[(jj, imu)])))
          for (jj, imu) in rwpp.P.joint_imu_pairs}
    P["BELLY"] = ("BLY", rw["BELLY"][1], rw["BELLY"][2], "realworld")
    P["NECK"] = ("NCK", rw["NECK"][1], rw["NECK"][2], "realworld")

    # --- 2 wrist: ro from elbow, rp SMALL on wrist node ---
    ro_relbow = P["R_ELBOW"][2]
    ro_lelbow = P["L_ELBOW"][2]
    P["R_WRIST"] = ("RWR", np.array([0.03, 0.00, 0.03]), ro_relbow, "wrist<-elbow ro / small rp")
    P["L_WRIST"] = ("LWR", np.array([-0.03, 0.00, 0.03]), ro_lelbow, "wrist<-elbow ro / small rp")

    # --- 2 ankle: ro from knee, rp SMALL on ankle node ---
    ro_rknee = P["R_KNEE"][2]
    ro_lknee = P["L_KNEE"][2]
    P["R_ANKLE"] = ("RAN", np.array([0.00, 0.04, -0.04]), ro_rknee, "ankle<-knee ro / small rp")
    P["L_ANKLE"] = ("LAN", np.array([0.00, 0.04, -0.04]), ro_lknee, "ankle<-knee ro / small rp")

    # --- 1 head: trunk/craniocaudal axis (lit-backed) == BACK ro ---
    ro_back = P["PELVIS"][2]  # BACK sensor ro = [90,0,-90]
    P["HEAD"] = ("HED", np.array([0.00, -0.05, 0.10]), ro_back, "head: craniocaudal==trunk (lit)")

    return P


def main():
    P = build_P()

    order = ["BASE", "PELVIS", "BELLY", "NECK", "HEAD",
             "R_CLAVICLE", "R_SHOULDER", "R_ELBOW", "R_WRIST",
             "L_CLAVICLE", "L_SHOULDER", "L_ELBOW", "L_WRIST",
             "R_HIP", "R_KNEE", "R_ANKLE", "L_HIP", "L_KNEE", "L_ANKLE"]

    print(f"{'joint':<12s}{'imu':<5s}{'rp (m)':<24s}{'ro (deg)':<24s}source")
    print("-" * 92)
    for j in order:
        imu, rp, ro, src = P[j]
        print(f"{j:<12s}{imu:<5s}{str(rp):<24s}{str(np.round(ro,1)):<24s}{src}")

    # ---- checks ----
    print("\n==== CHECKS ====")
    print(f"[P] entries: {len(P)} (expect 19) -> {'OK' if len(P)==19 else 'FAIL'}")
    all_in = all(j in NODES19 for j in P)
    print(f"[P] all anchors in 19 nodes: {'OK' if all_in else 'FAIL'}")
    covered = set(P.keys()); missing = set(NODES19) - covered
    print(f"[P] every node sensored: {'OK' if not missing else 'FAIL, missing '+str(missing)}")
    # tree checks
    print(f"[B] segments: {len(B_RP)} (expect 18) -> {'OK' if len(B_RP)==18 else 'FAIL'}")
    edge_set = {(p, c) for c, p in CHILD_PARENT}
    b_edges = set(B_RP.keys())
    print(f"[B] B segments == tree edges: {'OK' if edge_set==b_edges else 'FAIL'}")
    if edge_set != b_edges:
        print("    only-in-tree:", edge_set - b_edges)
        print("    only-in-B   :", b_edges - edge_set)
    print(f"[tree] nodes: {len(NODES19)} (expect 19) -> {'OK' if len(NODES19)==19 else 'FAIL'}")
    src_counts = {}
    for _, _, _, s in P.values():
        key = s.split("<")[0].split(":")[0].strip()
        src_counts[key] = src_counts.get(key, 0) + 1
    print(f"[src] counts: {src_counts}")


if __name__ == "__main__":
    main()
