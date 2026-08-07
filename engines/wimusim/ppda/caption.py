"""Assemble a layered, ground-truth caption for one PPDA clip.

v1 layers (all computed EXACTLY from the clip's D / P — no signal, no noise, no
event detection, no external cut-points):

  L0  semantic   : the activity label (given).
  L1a placement  : each IMU's body-part / offset / tilt, from Placement rp/ro.
  L2  kinematics : per-region angular-speed magnitude (deg/s RMS), from D.
  L4  relative   : dimensionless inter-region comparisons (upper vs lower,
                   left vs right, ranking) — the differentiating, threshold-free
                   layer the advisor asked for ("left arm moves more than right").

Deliberately NOT in v1 (kept in kinematics.py but unused here): cadence / stride /
gait-speed (not grounded on 12-link, no forward root displacement), absolute
intensity (needs wrist/hip VO2-calibrated cut-points), and ROM / phase
(orientation excursion of the fitted D is noisy / not clean anatomical angle —
deferred until validated).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import kinematics as kin
from . import parts

_REALWORLD_PHRASE = {
    "climbingdown": "climbing down stairs",
    "climbingup": "climbing up stairs",
    "jumping": "jumping",
    "lying": "lying down",
    "running": "running",
    "sitting": "sitting",
    "standing": "standing",
    "walking": "walking",
}


def activity_phrase(meta) -> str:
    if meta.dataset == "mmfit":
        return "a mixed workout session (multiple exercises concatenated)"
    if meta.dataset == "realworld":
        return _REALWORLD_PHRASE.get(meta.label.lower(), meta.label.lower())
    return meta.label.lower()


def _cmp_word(a: float, b: float) -> tuple[str, float]:
    r = a / b if b > 1e-9 else float("inf")
    if 0.85 <= r <= 1.18:
        return "comparable to", r
    if r > 1.18:
        return ("far more than" if r >= 2.0 else "more than"), r
    return ("far less than" if r <= 0.5 else "less than"), r


def _sym_word(a_left: float, a_right: float) -> tuple[str, float]:
    si = (a_left - a_right) / (a_left + a_right + 1e-9)
    if abs(si) < 0.10:
        return "symmetric", si
    side = "left" if si > 0 else "right"
    strength = "much more" if abs(si) >= 0.30 else "more"
    return f"{side}-{strength}-active", si


@dataclass
class CaptionFeatures:
    dataset: str
    label: str
    activity: str
    fs: float
    duration_s: float
    joints: list[str]
    joint_activity: dict[str, float]
    limb_activity: dict[str, float]
    upper: float
    lower: float
    trunk: float
    # L2 structural (per-region), all computed on the ACTIVITY SLICE
    joint_rom: dict[str, float] = field(default_factory=dict)
    joint_rhythm: dict[str, dict] = field(default_factory=dict)
    region_rom: dict[str, float] = field(default_factory=dict)
    region_rhythm: dict[str, dict] = field(default_factory=dict)
    trunk_posture: dict = field(default_factory=dict)
    sites: list[dict] = field(default_factory=list)
    comparisons: dict = field(default_factory=dict)
    l3: dict = field(default_factory=dict)   # per-IMU signal stats (L3), optional


def _np(x):
    import torch
    if isinstance(x, torch.Tensor):
        return x.detach().cpu().numpy()
    return np.asarray(x)


def _tilt_deg(ro) -> float:
    """Proper geodesic rotation angle (0-180 deg) of the sensor's orientation
    offset from the joint frame. ro is Euler XYZ (rad); the L2-norm of the Euler
    3-vector is NOT a rotation angle (it can exceed 180 deg), so convert
    Euler -> matrix -> axis-angle and take its magnitude."""
    import torch
    import pytorch3d.transforms.rotation_conversions as rc
    e = torch.as_tensor(np.asarray(_np(ro)), dtype=torch.float64)
    R = rc.euler_angles_to_matrix(e, "XYZ")
    ang = float(rc.matrix_to_axis_angle(R).norm())
    return ang * 180.0 / np.pi


RHYTHM_CONC_MIN = 0.10   # spectral concentration above which motion is "rhythmic"

# Clean, deterministic reference H/E for the L3 signal (no sensor noise/bias,
# standard gravity, no placement perturbation). Domain-randomised draws only
# shift the L3 numbers; the reference is what the activity fundamentally reads.
CLEAN_PARAMS = dict(
    acc_sigma=0.0, gyro_sigma=0.0, acc_bias=0.0, gyro_bias=0.0,
    gravity_x=0.0, gravity_y=0.0, gravity_z=-9.81, body_scale=1.0,
    placement_perturbation_m=0.0, placement_perturbation_deg=0.0,
)


def _caption_placement(pp):
    """The Placement the IMU generator actually uses (clean, no perturbation),
    so L1a and L3 describe the SAME sensors as the generated training data.

    Mirrors ``generator._build_P`` clean path: realdisp uses SensorSim's 9-IMU
    ``P_DEFAULT`` (BACK/RUA/RLA/LUA/LLA/RT/RC/LT/LC), realworld/mmfit use the
    pickle's own Placement. Cheap (no simulation)."""
    from wimusim.wimusim import WIMUSim
    if pp.dataset == "realdisp":
        from dataset_configs.realdisp import consts as realdisp
        rp = {k: np.asarray(v, dtype=np.float64)
              for k, v in realdisp.P_DEFAULT["rp"].items()}
        ro = {k: np.asarray(v, dtype=np.float64)
              for k, v in realdisp.P_DEFAULT["ro"].items()}
    else:
        rp = {k: _np(v).astype(np.float64) for k, v in pp.P.rp.items()}
        ro = {k: _np(v).astype(np.float64) for k, v in pp.P.ro.items()}
    return WIMUSim.Placement(rp=rp, ro=ro, device="cpu", requires_grad=False)


def compute_l3(pp, seg) -> dict:
    """Generate the CLEAN reference IMU signal for ``seg`` and return per-IMU L3
    statistics keyed by IMU name. Runs one WIMUSim forward pass (lazy-imports the
    generator, which pulls in ``engines``)."""
    from .generator import WIMUSimPPDAEngine
    from . import signal_stats as ss

    eng = WIMUSimPPDAEngine(device="cpu")
    res = eng.generate(pp, seg, seed=0, params=dict(CLEAN_PARAMS))
    fs = float(seg.sample_rate)
    joint_by_imu = {imu: j for (j, imu) in res.metadata["joint_imu_pairs"]}
    out: dict[str, dict] = {}
    for imu in res.metadata["imu_names"]:
        st = ss.stats_from_signals(res.signals, imu, fs)
        st["imu"] = imu
        st["joint"] = joint_by_imu.get(imu)
        st["part"] = parts.part_word(joint_by_imu.get(imu, ""))
        out[imu] = st
    return out


def _slice_orient(pp, seg) -> dict:
    """The per-joint quaternion series sliced to the labelled ACTIVITY window.

    Critical: realdisp packs ~24 activities into one recording, so features MUST
    be computed on ``[seg.start:seg.end]`` — otherwise the numbers describe the
    whole file, not the captioned activity (verified: un-sliced knee ROM 190 deg
    vs ~80 deg on the Walking slice). No-op for realworld/mmfit (seg == file)."""
    orient = pp.D.orientation
    if seg is None:
        return dict(orient)
    s, e = int(seg.start), int(seg.end)
    return {j: q[s:e] for j, q in orient.items()}


def compute_features(pp, meta, seg=None, with_l3: bool = False) -> CaptionFeatures:
    fs = float(pp.sample_rate)
    orient = _slice_orient(pp, seg)
    joints = list(orient.keys())
    act = kin.joint_activity(orient, fs)
    rom = kin.joint_rom(orient)
    rhythm = kin.joint_rhythm(orient, fs)
    groups = parts.group_joints(joints)

    def _active(js: list[str]) -> list[str]:
        # drop the world-heading root and un-fitted leaf joints (const D)
        return [j for j in js if j != "BASE" and act.get(j, 0.0) >= kin.INACTIVE_DEG_S]

    def limb_mean(g: str) -> float:
        js = groups.get(g, [])
        return float(np.mean([act[j] for j in js])) if js else float("nan")

    def region_rom(g: str) -> float:
        js = _active(groups.get(g, []))
        return float(np.median([rom[j] for j in js])) if js else float("nan")

    def region_rhythm(g: str) -> dict:
        # rhythm of the region's MOST ACTIVE joint (the one that drives it)
        js = _active(groups.get(g, []))
        if not js:
            return {"freq_hz": None, "concentration": 0.0}
        drive = max(js, key=lambda j: act[j])
        return rhythm[drive]

    limb_act = {g: limb_mean(g) for g in parts.LIMB_GROUPS}
    reg_rom = {g: region_rom(g) for g in parts.LIMB_GROUPS}
    reg_rhythm = {g: region_rhythm(g) for g in parts.LIMB_GROUPS}
    upper = float(np.nanmean([limb_act["left_arm"], limb_act["right_arm"]]))
    lower = float(np.nanmean([limb_act["left_leg"], limb_act["right_leg"]]))
    trunk = limb_act["trunk"]

    posture = kin.trunk_tilt(orient["BASE"]) if "BASE" in orient else {}

    # L1a uses the SAME placement the IMU generator uses (so L1a + L3 describe
    # the identical sensors as the generated training data — realdisp = 9 IMUs).
    place = _caption_placement(pp)
    sites: list[dict] = []
    for (joint, imu) in place.joint_imu_pairs:
        rp = np.asarray(_np(place.rp[(joint, imu)]))
        ro = np.asarray(_np(place.ro[(joint, imu)]))
        sites.append({
            "imu": imu, "joint": joint, "part": parts.part_word(joint),
            "joint_index": parts.JOINT_INDEX.get(joint),
            "offset_cm": float(np.linalg.norm(rp) * 100.0),
            "tilt_deg": _tilt_deg(ro),
        })

    ud_word, ud_ratio = _cmp_word(lower, upper)
    arm_word, arm_si = _sym_word(limb_act["left_arm"], limb_act["right_arm"])
    leg_word, leg_si = _sym_word(limb_act["left_leg"], limb_act["right_leg"])
    ranking = sorted(
        [(g, v) for g, v in limb_act.items() if not np.isnan(v)],
        key=lambda kv: kv[1], reverse=True,
    )

    def _coord(right_g: str, left_g: str) -> dict:
        """L/R coordination from the most-active homologous joint pair present."""
        rjs, ljs = _active(groups.get(right_g, [])), _active(groups.get(left_g, []))
        best = None
        for rj in rjs:
            lj = parts.homologous(rj)
            if lj in ljs:
                score = act[rj] + act[lj]
                if best is None or score > best[0]:
                    best = (score, rj, lj)
        if best is None:
            return {"pair": None, "word": "n/a", "corr0": None, "corr_half": None}
        _, rj, lj = best
        c = kin.coordination(orient[rj], orient[lj], fs)
        c["pair"] = f"{lj}/{rj}"
        return c

    comparisons = {
        "lower_vs_upper": {"word": ud_word, "ratio": ud_ratio,
                            "lower": lower, "upper": upper},
        "arm_symmetry": {"word": arm_word, "si": arm_si,
                          "left": limb_act["left_arm"], "right": limb_act["right_arm"]},
        "leg_symmetry": {"word": leg_word, "si": leg_si,
                          "left": limb_act["left_leg"], "right": limb_act["right_leg"]},
        "arm_coordination": _coord("right_arm", "left_arm"),
        "leg_coordination": _coord("right_leg", "left_leg"),
        "ranking": ranking,
    }

    l3 = compute_l3(pp, seg) if (with_l3 and seg is not None) else {}

    return CaptionFeatures(
        dataset=meta.dataset, label=meta.label, activity=activity_phrase(meta),
        fs=fs, duration_s=float(meta.duration_s), joints=joints,
        joint_activity=act, limb_activity=limb_act, upper=upper, lower=lower,
        trunk=trunk, joint_rom=rom, joint_rhythm=rhythm, region_rom=reg_rom,
        region_rhythm=reg_rhythm, trunk_posture=posture,
        sites=sites, comparisons=comparisons, l3=l3,
    )


_PRETTY = {
    "left_arm": "left arm", "right_arm": "right arm",
    "left_leg": "left leg", "right_leg": "right leg", "trunk": "trunk",
}


def _si_phrase(which: str, s: dict) -> str:
    left, right = s["left"], s["right"]
    if np.isnan(left) or np.isnan(right):
        return ""
    word, _ = _cmp_word(left, right)
    if s["word"] == "symmetric":
        return f"The two {which} move symmetrically (left \u2248 right)."
    heavier = "left" if s["si"] > 0 else "right"
    lighter = "right" if heavier == "left" else "left"
    single = which[:-1]
    return (f"The {heavier} {single} moves {word.replace('than', '').strip()} than the "
            f"{lighter} {single} (SI={s['si']:+.2f}).")


def render_caption(f: CaptionFeatures) -> dict[str, str]:
    l0 = f"A person is performing {f.activity}."

    if f.sites:
        def _site_txt(s: dict) -> str:
            jslot = (f"12-link joint {s['joint_index']}"
                     if s["joint_index"] is not None
                     else f"joint {s['joint']}, outside the 12-link set")
            return (f"the {s['imu']} sensor on the {s['part']} "
                    f"({jslot}, ~{s['offset_cm']:.0f} cm from the joint, "
                    f"tilted ~{s['tilt_deg']:.0f}\u00b0)")
        l1a = "Sensors: " + "; ".join(_site_txt(s) for s in f.sites) + "."
    else:
        l1a = "Sensors: (none placed)."

    # ---- L2 : per-region STRUCTURAL scalars (speed / ROM / rhythm / posture) --
    rank = f.comparisons["ranking"]  # [(limb_group, deg/s RMS), ...] high->low
    regions = ", ".join(f"{_PRETTY[g]} ~{v:.0f}" for g, v in rank)
    speed_txt = (f"Per-region angular speed (deg/s RMS), most to least active: "
                 f"{regions}.")

    def _pair_mean(a: str, b: str) -> float:
        return float(np.nanmean([f.region_rom.get(a, np.nan),
                                 f.region_rom.get(b, np.nan)]))
    arm_rom = _pair_mean("left_arm", "right_arm")
    leg_rom = _pair_mean("left_leg", "right_leg")
    trunk_rom = f.region_rom.get("trunk", float("nan"))
    rom_bits = [f"{name} ~{v:.0f}\u00b0" for name, v in
                (("legs", leg_rom), ("arms", arm_rom), ("trunk", trunk_rom))
                if not np.isnan(v)]
    rom_txt = ("Range of motion (principal-axis peak-to-peak): "
               + ", ".join(rom_bits) + ".") if rom_bits else ""

    def _region_rhythm(a: str, b: str):
        best = None
        for g in (a, b):
            r = f.region_rhythm.get(g, {})
            if r.get("freq_hz") is not None and r.get("concentration", 0) >= RHYTHM_CONC_MIN:
                if best is None or r["concentration"] > best["concentration"]:
                    best = r
        return best
    leg_r = _region_rhythm("left_leg", "right_leg")
    arm_r = _region_rhythm("left_arm", "right_arm")
    rhythmic = []
    if leg_r:
        rhythmic.append(f"the legs cycle rhythmically at ~{leg_r['freq_hz']:.1f} Hz")
    if arm_r:
        rhythmic.append(f"the arms cycle at ~{arm_r['freq_hz']:.1f} Hz")
    if rhythmic:
        rhythm_txt = ("Rhythm: " + ", ".join(rhythmic)
                      + (" (other regions show no steady rhythm)."
                         if not (leg_r and arm_r) else "."))
    else:
        rhythm_txt = "Rhythm: no region shows a steady periodic cycle (aperiodic motion)."

    posture_txt = ""
    p = f.trunk_posture
    if p and p.get("mean") is not None:
        m, p95 = p["mean"], p.get("p95", p["mean"])
        if p95 < 15:
            pose = "stays essentially upright"
        elif p95 < 30:
            pose = "leans / bends moderately"
        else:
            pose = "bends substantially"
        posture_txt = (f"Trunk posture: {pose} "
                       f"(tilt from vertical ~{m:.0f}\u00b0, up to ~{p95:.0f}\u00b0).")

    l2 = " ".join(t for t in (speed_txt, rom_txt, rhythm_txt, posture_txt) if t)

    # ---- L4 : cross-region RELATIONAL scalars (dominance / symmetry / coord) --
    c = f.comparisons
    ud = c["lower_vs_upper"]
    lo, up = ud["lower"], ud["upper"]
    if lo >= up:
        ud_txt = (f"Motion is lower-limb dominant "
                  f"(legs move {lo / up:.1f}\u00d7 the arms)."
                  if up > 1e-9 else "Motion is lower-limb dominant.")
    else:
        ud_txt = (f"Motion is upper-limb dominant "
                  f"(arms move {up / lo:.1f}\u00d7 the legs)."
                  if lo > 1e-9 else "Motion is upper-limb dominant.")
    arm_txt = _si_phrase("arms", c["arm_symmetry"])
    leg_txt = _si_phrase("legs", c["leg_symmetry"])

    def _coord_txt(which: str, key: str) -> str:
        co = c.get(key, {})
        if not co or co.get("corr0") is None or co.get("word", "n/a") == "n/a":
            return ""
        return f"The two {which} are {co['word']}."
    legc_txt = _coord_txt("legs", "leg_coordination")
    armc_txt = _coord_txt("arms", "arm_coordination")
    l4 = " ".join(t for t in (ud_txt, arm_txt, leg_txt, legc_txt, armc_txt) if t).strip()

    # ---- L3 : signal-derived per-IMU statistics (clean reference signal) -------
    l3 = ""
    if f.l3:
        from . import signal_stats as ss
        items = list(f.l3.values())
        mean_enmo = float(np.mean([s["enmo_g"] for s in items]))
        peak = max(items, key=lambda s: s["enmo_g"])
        gmeans = [s["gyro_mag_mean"] for s in items]
        jerks = [s["jerk_rms"] for s in items]
        l3 = (f"Sensor signals (clean reference, {len(items)} IMU"
              f"{'s' if len(items) != 1 else ''}): overall "
              f"{ss.intensity_word(mean_enmo)} motion (mean ENMO ~{mean_enmo:.2f} g). "
              f"The {peak['part']} sensor ({peak.get('imu', '')}) reads strongest "
              f"(ENMO ~{peak['enmo_g']:.2f} g, |gyro| ~{peak['gyro_mag_mean']:.0f}\u00b0/s). "
              f"Rotational intensity |gyro| ~{min(gmeans):.0f}\u2013{max(gmeans):.0f}\u00b0/s, "
              f"jerk ~{min(jerks):.0f}\u2013{max(jerks):.0f} m/s\u00b3 across sensors.")

    full = " ".join(t for t in (l0, l4, l2, l3, l1a) if t)
    return {"L0": l0, "L1a": l1a, "L2": l2, "L3": l3, "L4": l4, "full": full}


# ======================================================================
# Training-pool renderer (abstraction ladder, ONE atomic fact per line,
# each line kept short enough for CLIP's 77-token limit).
#
#   L0  activity (most abstract)
#   L1  which regions / where the sensors sit           (no numbers)
#   L2  QUALITATIVE comparisons (faster / wider / ...)   (no numbers)
#   L3  per-sensor signal character                      (no numbers)
#   L4  a few CONCRETE numeric anchors (most concrete)   (reduced numbers)
#
# All facts are re-rendered from the SAME ground-truth features already in
# CaptionFeatures (D-derived speed / ROM / rhythm / posture, dimensionless
# comparisons, and the clean-signal L3 stats). No new computation, no change
# to compute_features / render_caption. Rhythm numbers/words are emitted only
# when the spectral concentration passes the gate (never fabricated).
# ======================================================================

# collapse the 5 limb groups to side-free super-regions for readable prose
_SUPER = {
    "left_arm": "arms", "right_arm": "arms",
    "left_leg": "legs", "right_leg": "legs", "trunk": "trunk",
}


def _round_to(x: float, step: int) -> int:
    return int(round(x / step) * step)


def _ratio_word(r: float) -> str:
    """about N times, for the L4 concrete dominance anchor."""
    if r >= 2.0:
        return f"about {round(r)} times"
    return f"about {r:.1f} times"


def _region_rhythmic(f: CaptionFeatures, a: str, b: str):
    """Return the best gated rhythm dict for a homologous region pair, or None."""
    best = None
    for g in (a, b):
        r = f.region_rhythm.get(g, {})
        if r.get("freq_hz") is not None and r.get("concentration", 0) >= RHYTHM_CONC_MIN:
            if best is None or r["concentration"] > best["concentration"]:
                best = r
    return best


def _widest_in_region(f: CaptionFeatures, super_region: str) -> str | None:
    """Body-part word of the widest-ROM ACTIVE joint within one super-region
    ('legs' / 'arms'). Kept region-scoped (not a global max) so the superlative
    can never contradict the robust region-median ROM comparison, and so an
    unconstrained fitted joint on the other region can't hijack the claim."""
    want = "_leg" if super_region == "legs" else "_arm"
    cands = [(j, v) for j, v in f.joint_rom.items()
             if not np.isnan(v) and parts.limb_of(j).endswith(want)
             and f.joint_activity.get(j, 0.0) >= kin.INACTIVE_DEG_S]
    if not cands:
        return None
    j, _ = max(cands, key=lambda kv: kv[1])
    return parts.part_word(j)


def _deg_word(x: float) -> str:
    n = max(1, _round_to(x, 1))
    return f"{n} degree" if n == 1 else f"{n} degrees"


def render_pool(f: CaptionFeatures) -> list[dict]:
    """List of atomic {'layer', 'text'} caption lines for the training pool."""
    out: list[dict] = []

    def add(layer: str, text: str):
        if text:
            out.append({"layer": layer, "text": text})

    c = f.comparisons

    # ---- L0 : activity -------------------------------------------------
    add("L0", f"A person is performing {f.activity}.")

    # ---- L1 : involved regions + placement (no numbers) ----------------
    rank = c["ranking"]  # [(group, deg/s), ...] high -> low
    if rank:
        top_super = _SUPER.get(rank[0][0], rank[0][0])
        add("L1", f"The movement mainly involves the {top_super}.")
    if f.sites:
        seen, parts_list = set(), []
        for s in f.sites:
            p = s["part"]
            if p not in seen:
                seen.add(p)
                parts_list.append(p)
        add("L1", "Inertial sensors are worn on the " + ", ".join(parts_list) + ".")

    # ---- L2 : qualitative comparisons (NO numbers) ---------------------
    ud = c["lower_vs_upper"]
    lo, up = ud["lower"], ud["upper"]
    if lo > 1e-9 and up > 1e-9:
        r = lo / up if lo >= up else up / lo
        dom, oth = ("legs", "arms") if lo >= up else ("arms", "legs")
        if r < 1.18:
            add("L2", "The arms and legs move by a similar amount.")
        else:
            deg = "much more" if r >= 2.0 else "more"
            add("L2", f"The {dom} move {deg} than the {oth}.")

    def _sym_line(pair_key: str, region: str):
        s = c[pair_key]
        left, right = s["left"], s["right"]
        if np.isnan(left) or np.isnan(right):
            return
        si = s["si"]
        if abs(si) < 0.10:
            add("L2", f"Both {region}s move by about the same amount.")
        else:
            side = "left" if si > 0 else "right"
            other = "right" if side == "left" else "left"
            deg = "much more" if abs(si) >= 0.30 else "more"
            add("L2", f"The {side} {region} moves {deg} than the {other} {region}.")

    _sym_line("leg_symmetry", "leg")
    _sym_line("arm_symmetry", "arm")

    # ROM comparison (legs vs arms) + the single widest-range joint
    leg_rom = float(np.nanmean([f.region_rom.get("left_leg", np.nan),
                                f.region_rom.get("right_leg", np.nan)]))
    arm_rom = float(np.nanmean([f.region_rom.get("left_arm", np.nan),
                                f.region_rom.get("right_arm", np.nan)]))
    rom_winner = None  # 'legs' / 'arms' / None (similar); reused to scope 'widest'
    if not np.isnan(leg_rom) and not np.isnan(arm_rom):
        rr = leg_rom / arm_rom if arm_rom > 1e-9 else float("inf")
        if 0.85 <= rr <= 1.18:
            add("L2", "The arms and legs swing through a similar range of motion.")
        elif rr > 1.18:
            rom_winner = "legs"
            add("L2", "The legs swing through a wider range than the arms.")
        else:
            rom_winner = "arms"
            add("L2", "The arms swing through a wider range than the legs.")
    if rom_winner:
        widest = _widest_in_region(f, rom_winner)
        if widest:
            add("L2", f"The {widest} has the widest range of motion.")

    # rhythm (gated) — qualitative
    leg_r = _region_rhythmic(f, "left_leg", "right_leg")
    arm_r = _region_rhythmic(f, "left_arm", "right_arm")
    if leg_r or arm_r:
        who = "legs" if leg_r else "arms"
        add("L2", f"The {who} move in a steady, repeating rhythm.")
    else:
        add("L2", "The movement is irregular, without a steady rhythm.")

    # L/R coordination (only the confident alternating / synchronised cases)
    def _coord_line(key: str, region: str):
        co = c.get(key, {})
        w = co.get("word", "n/a")
        if "alternat" in w:
            add("L2", f"The two {region}s alternate, moving out of phase.")
        elif "synchron" in w:
            add("L2", f"The two {region}s move together, in sync.")

    _coord_line("leg_coordination", "leg")
    _coord_line("arm_coordination", "arm")

    # trunk posture (qualitative)
    p = f.trunk_posture
    if p and p.get("p95") is not None:
        p95 = p["p95"]
        if p95 < 15:
            add("L2", "The trunk stays upright throughout the movement.")
        elif p95 < 30:
            add("L2", "The trunk leans and bends moderately.")
        else:
            add("L2", "The trunk bends substantially during the movement.")

    # ---- L3 : per-sensor signal character (no numbers) -----------------
    if f.l3:
        items = list(f.l3.values())
        peak = max(items, key=lambda s: s["enmo_g"])
        add("L3", f"The {peak['part']} sensor shows the strongest, "
                  f"most rotational motion.")
        # leg-region vs arm-region signal intensity (only if both present)
        leg_e = [s["enmo_g"] for s in items
                 if parts.limb_of(s.get("joint") or "").endswith("_leg")]
        arm_e = [s["enmo_g"] for s in items
                 if parts.limb_of(s.get("joint") or "").endswith("_arm")]
        if leg_e and arm_e:
            if np.mean(leg_e) > np.mean(arm_e) * 1.15:
                add("L3", "The leg sensors read more intense than the arm sensors.")
            elif np.mean(arm_e) > np.mean(leg_e) * 1.15:
                add("L3", "The arm sensors read more intense than the leg sensors.")

    # ---- L4 : a few concrete numeric anchors (reduced) -----------------
    if lo > 1e-9 and up > 1e-9:
        if lo >= up:
            dom_speed, r, dom, oth = lo, lo / up, "legs", "arms"
        else:
            dom_speed, r, dom, oth = up, up / lo, "arms", "legs"
        add("L4", f"The {dom} move around {_round_to(dom_speed, 10)} degrees per "
                  f"second, {_ratio_word(r)} the {oth}.")

    # second concrete line: rhythm (gated) + dominant-region ROM (+ trunk tilt)
    dom_rom = leg_rom if lo >= up else arm_rom
    dom_word = "legs" if lo >= up else "arms"
    rr = leg_r if lo >= up else arm_r
    bits: list[str] = []
    if rr:
        bits.append(f"cycle near {rr['freq_hz']:.1f} Hz")
    if not np.isnan(dom_rom):
        bits.append(f"swing through about {_round_to(dom_rom, 5)} degrees")
    trunk_bit = ""
    if p and p.get("mean") is not None:
        trunk_bit = f"the trunk tilts about {_deg_word(p['mean'])}"
    if bits:
        clause = f"The {dom_word} " + ", ".join(bits)
        clause += f", and {trunk_bit}." if trunk_bit else "."
        add("L4", clause)
    elif trunk_bit:
        add("L4", trunk_bit[0].upper() + trunk_bit[1:] + ".")

    return out


# ======================================================================
# Single ≤77-token hierarchical caption (the ACTUAL UniMTS training text).
#
# Unlike render_pool (atomic facts, kept only as debug/LLM-input), this packs
# the WHOLE L0→L4 ladder into ONE self-contained sentence group, matching how
# UniMTS consumes text: data.py does `random.choice(lines)` over a pool where
# every line is a COMPLETE description, and pretrain.py feeds ONE line (<=77,
# truncate=True) to CLIP. Later, LLM paraphrasing (cf. text_aug.py) expands this
# single seed into N equivalent rephrasings to fill the pool.
#
# Keeps exactly 4 grounded numbers: speed (deg/s), dominance ratio (x),
# rhythm (Hz, gated), and the dominant region's ROM (deg). Everything else is
# qualitative. L1 (coarse placement) and L3 (strongest sensor) are included but
# low-priority: if the assembled text ever exceeds `limit` CLIP tokens (needs a
# tokenizer via `ntok`), they are dropped first (graceful degradation).
# ======================================================================

def _l0_clause(activity: str) -> str:
    a = activity.strip()
    if a.lower() in ("null", "none", "background", "unknown", ""):
        # background/no-label segments: a real English phrase (not the token
        # "null") so the LLM rephrase keeps the meaning instead of inventing one.
        return "A person is not performing any specific activity."
    first = a.split()[0] if a.split() else ""
    # gerund head (e.g. "walking", "climbing down stairs") reads as "is X";
    # noun-phrase realdisp labels (e.g. "jump up", "waist bends forward") need
    # "is performing X" to stay grammatical.
    if first.endswith("ing") and not a.startswith(("a ", "an ")):
        return f"A person is {a}."
    return f"A person is performing {a}."


def _join_and(xs: list[str]) -> str:
    if len(xs) == 1:
        return xs[0]
    if len(xs) == 2:
        return f"{xs[0]} and {xs[1]}"
    return ", ".join(xs[:-1]) + f", and {xs[-1]}"


def _l1_place_clause(f: CaptionFeatures) -> str:
    present = set()
    for s in f.sites:
        sup = _SUPER.get(parts.limb_of(s.get("joint") or ""))
        if sup:
            present.add(sup)
    order = [x for x in ("trunk", "arms", "legs") if x in present]
    if not order:
        return ""
    return "Sensors are worn on the " + _join_and(order) + "."


def _posture_word(f: CaptionFeatures) -> str:
    p = f.trunk_posture
    if not p or p.get("p95") is None:
        return ""
    p95 = p["p95"]
    if p95 < 15:
        return "the trunk stays upright"
    if p95 < 30:
        return "the trunk leans moderately"
    return "the trunk bends substantially"


def render_caption_77(f: CaptionFeatures, ntok=None, limit: int = 77) -> str:
    """One complete hierarchical caption (<=`limit` CLIP tokens if `ntok` given)."""
    c = f.comparisons
    lo, up = c["lower_vs_upper"]["lower"], c["lower_vs_upper"]["upper"]
    dom, oth = ("legs", "arms") if lo >= up else ("arms", "legs")
    speed = _round_to(max(lo, up), 10)
    r = max(lo, up) / max(1e-9, min(lo, up))

    # --- L2 dominance + L4 speed/ratio (core) ---
    if r < 1.15:
        core = f"The arms and legs move by a similar amount (~{speed} degrees per second)"
    else:
        cmp = "much more" if r >= 2.0 else "more"
        rtxt = f", {round(r)}x" if r >= 2.0 else f", {r:.1f}x"
        core = (f"The {dom} move {cmp} than the {oth} "
                f"(~{speed} degrees per second{rtxt})")

    # --- L4 rhythm (gated) + L2 coordination ---
    rr = _region_rhythmic(f, "left_leg", "right_leg") or \
        _region_rhythmic(f, "left_arm", "right_arm")
    coord = c.get("leg_coordination", {}).get("word", "") if dom == "legs" \
        else c.get("arm_coordination", {}).get("word", "")
    if rr and "alternat" in coord:
        core += f", cycling rhythmically near {rr['freq_hz']:.1f} Hz and alternating side to side"
    elif rr:
        core += f", cycling rhythmically near {rr['freq_hz']:.1f} Hz"
    elif "synchron" in coord:
        core += ", with the two sides moving together"

    # --- L4 dominant-region ROM ---
    dom_rom = float(np.nanmean([f.region_rom.get(f"left_{dom[:-1]}", np.nan),
                                f.region_rom.get(f"right_{dom[:-1]}", np.nan)]))
    if not np.isnan(dom_rom):
        core += f", swinging through about {_round_to(dom_rom, 5)} degrees"

    # --- L2 posture ---
    pw = _posture_word(f)
    core = core + (f"; {pw}." if pw else ".")

    # --- L2 notable asymmetry (optional) ---
    leg_si = c["leg_symmetry"]["si"]
    asym = ""
    if not np.isnan(leg_si) and abs(leg_si) >= 0.10:
        side = "left" if leg_si > 0 else "right"
        asym = f"The {side} leg dominates the movement."

    # --- L3 strongest sensor (optional) ---
    l3c = ""
    if f.l3:
        peak = max(f.l3.values(), key=lambda s: s["enmo_g"])
        l3c = f"The {peak['part']} sensor reads strongest."

    l0 = _l0_clause(f.activity)
    l1 = _l1_place_clause(f)

    # assemble in reading order; drop OPTIONAL clauses (l3 -> l1 -> asym) first
    # if a tokenizer is supplied and we exceed the budget.
    order = [x for x in (l0, l1, core, asym, l3c) if x]
    if ntok is None:
        return " ".join(order)
    drop_seq = [l3c, l1, asym]
    while ntok(" ".join(order)) > limit:
        removed = False
        for d in drop_seq:
            if d and d in order:
                order.remove(d)
                removed = True
                break
        if not removed:
            break
    return " ".join(order)
