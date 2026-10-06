"""S0 -- D preprocessing: 20 Hz quaternion-slerp resample + fixed 10 s windowing.

The training-set build starts from PPDA fitted Dynamics (D), NOT the raw PPDAplus
npz signals: every labelled segment of a recording is

  1. segmented by contiguous label (background / Null runs are KEPT, they become
     genuine low-motion clips), then
  2. resampled from the native rate (25 Hz realdisp / 30 Hz realworld & mmfit) to
     a unified ``FS_TARGET`` (20 Hz) by proper SLERP on the per-joint LOCAL
     orientation quaternions (wxyz) and linear interp on the root translation,
     then
  3. cut into non-overlapping ``WIN_S``-second windows (``WIN`` frames). A tail
     shorter than one window is dropped; every window inherits the segment label.

Each window is a :class:`DClip` carrying the 20 Hz orientation (and translation)
that both the caption (kinematics at fs=20) and the WIMUSim IMU render are then
grounded on. All three datasets (realdisp / realworld / mmfit) map onto the one
unified 12-link skeleton; mmfit's per-frame exercise labels come from
``mmfit_labels`` (frame-aligned to D).

Quaternion convention: PPDA stores wxyz (see kinematics.py); scipy Slerp wants
xyzw, so we roll on the way in/out.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .index import _REALDISP_ID_TO_NAME, parse_realdisp_name, parse_realworld_name
from .loader import PPDAParams, list_members, load

FS_TARGET = 20.0
WIN_S = 10.0
WIN = int(round(FS_TARGET * WIN_S))          # 200 frames / clip

DATASETS = ("realdisp", "realworld", "mmfit")   # all on the unified 12-link map


@dataclass
class DClip:
    """One 20 Hz, WIN-frame window of preprocessed Dynamics."""

    clip_id: str
    dataset: str
    member: str
    activity_id: int | None
    label: str
    is_background: bool
    seg_start: int                  # native-rate segment start (provenance)
    win_index: int
    orient: dict[str, np.ndarray]   # joint -> (WIN, 4) wxyz float64 @ 20 Hz
    translation: np.ndarray | None  # (WIN, 3) float64 @ 20 Hz, or None

    @property
    def n_frames(self) -> int:
        return WIN


# ---------------------------------------------------------------------------
# label-preserving segmentation (background KEPT, unlike index.build_segments)
# ---------------------------------------------------------------------------
def _runs(target: np.ndarray) -> list[tuple[int, int, int]]:
    """(label, start, end) contiguous runs, background included."""
    t = np.asarray(target).astype(int)
    if t.size == 0:
        return []
    out: list[tuple[int, int, int]] = []
    cur, start = int(t[0]), 0
    for i in range(1, len(t)):
        if int(t[i]) != cur:
            out.append((cur, start, i))
            cur, start = int(t[i]), i
    out.append((cur, start, len(t)))
    return out


def _segments(pp: PPDAParams) -> list[tuple[int, int | None, str, int, int, bool]]:
    """Per-dataset segments as (activity_id, label, start, end, is_bg) tuples,
    keeping background. Returns (idx-in-file order)."""
    if pp.dataset == "realdisp":
        scenario, subject = parse_realdisp_name(pp.member)
        segs = []
        for aid, s, e in _runs(pp.target):
            name = _REALDISP_ID_TO_NAME.get(aid, f"activity_{aid}")
            segs.append((aid, name, s, e, aid == 0))
        return segs
    if pp.dataset == "realworld":
        _, act, _ = parse_realworld_name(pp.member)
        return [(None, act, 0, pp.n_samples, False)]
    if pp.dataset == "mmfit":
        from .mmfit_labels import MMFIT_LABELS, mmfit_target
        target, _ = mmfit_target(pp, pp.member)
        segs = []
        for aid, s, e in _runs(target):
            name = MMFIT_LABELS.get(aid, f"activity_{aid}")
            segs.append((aid, name, s, e, aid == 0))
        return segs
    raise ValueError(f"unsupported dataset for preprocess: {pp.dataset}")


# ---------------------------------------------------------------------------
# resampling
# ---------------------------------------------------------------------------
def _slerp_wxyz(q_wxyz: np.ndarray, t_src: np.ndarray, t_dst: np.ndarray) -> np.ndarray:
    """SLERP a (N,4) wxyz quaternion series from t_src onto t_dst -> (M,4) wxyz."""
    from scipy.spatial.transform import Rotation, Slerp

    q = np.asarray(q_wxyz, dtype=np.float64)
    q = q / np.linalg.norm(q, axis=1, keepdims=True).clip(1e-12)
    if len(q) == 1:                                  # constant joint (leaf): hold
        return np.repeat(q, len(t_dst), axis=0)
    rot = Rotation.from_quat(q[:, [1, 2, 3, 0]])     # wxyz -> xyzw
    out = Slerp(t_src, rot)(t_dst).as_quat()         # xyzw
    return out[:, [3, 0, 1, 2]]                       # xyzw -> wxyz


def _resample_segment(pp: PPDAParams, s: int, e: int
                      ) -> tuple[dict[str, np.ndarray], np.ndarray | None]:
    """Resample [s:e] of every joint's orientation (+ translation) to 20 Hz."""
    sr = float(pp.sample_rate)
    n = e - s
    t_src = np.arange(n) / sr
    n_dst = int(np.floor((n - 1) / sr * FS_TARGET)) + 1
    t_dst = np.arange(n_dst) / FS_TARGET
    t_dst = t_dst[t_dst <= t_src[-1] + 1e-9]          # no extrapolation

    orient20: dict[str, np.ndarray] = {}
    for j, q in pp.D.orientation.items():
        qs = q[s:e].detach().cpu().numpy().astype(np.float64)
        orient20[j] = _slerp_wxyz(qs, t_src, t_dst)

    tr20 = None
    trans = pp.D.translation.get("XYZ") if pp.D.translation is not None else None
    if trans is not None and getattr(trans, "ndim", 0) == 2 and trans.shape[0] >= e:
        trs = trans[s:e].detach().cpu().numpy().astype(np.float64)
        tr20 = np.stack([np.interp(t_dst, t_src, trs[:, k]) for k in range(3)], axis=1)
    return orient20, tr20


# ---------------------------------------------------------------------------
# public
# ---------------------------------------------------------------------------
def _n_windows(n_native: int, sr: float) -> int:
    """WIN-frame window count a native segment of ``n_native`` frames yields at
    20 Hz -- computed from length only (no resampling), for cheap bg planning."""
    if n_native < int(np.ceil(WIN_S * sr)):
        return 0
    n_dst = int(np.floor((n_native - 1) / sr * FS_TARGET)) + 1
    return n_dst // WIN


def _member_tag(pp: PPDAParams) -> str:
    if pp.dataset == "realdisp":
        scenario, subject = parse_realdisp_name(pp.member)
        return f"realdisp_{scenario}_{subject}"
    if pp.dataset == "mmfit":
        rec = Path(pp.member).stem.replace("_opt_best", "")   # e.g. w00_356
        return f"mmfit_{rec}"
    subject, act, trial = parse_realworld_name(pp.member)
    return f"realworld_{subject}_{act}_{trial}"


def plan_bg_subsample(datasets=DATASETS, *, bg_ratio: float = 0.15, seed: int = 0,
                      members_limit: int | None = None
                      ) -> tuple[set[tuple[str, int, int]], dict]:
    """Decide which background windows to KEEP so bg count ~= ``bg_ratio`` * the
    activity-window count. Length-only pass (no resampling). Returns the kept-bg
    key set ``{(member, seg_start, win_index)}`` and a stats dict."""
    n_active = 0
    bg_keys: list[tuple[str, int, int]] = []
    for ds in datasets:
        members = list_members(ds)
        if members_limit:
            members = members[:members_limit]
        for m in members:
            pp = load(m)
            for aid, _label, s, e, is_bg in _segments(pp):
                nw = _n_windows(e - s, pp.sample_rate)
                if nw == 0:
                    continue
                if is_bg:
                    bg_keys.extend((m, s, w) for w in range(nw))
                else:
                    n_active += nw
    target = min(len(bg_keys), int(round(bg_ratio * n_active)))
    rng = np.random.default_rng(seed)
    keep_idx = rng.choice(len(bg_keys), size=target, replace=False) if target else []
    kept = {bg_keys[i] for i in keep_idx}
    stats = {"n_active": n_active, "n_bg_total": len(bg_keys),
             "n_bg_kept": len(kept), "bg_ratio": bg_ratio}
    return kept, stats


def clips_from_pp(pp: PPDAParams, *, keep_background: bool = True,
                  bg_keep_keys: set[tuple[str, int, int]] | None = None
                  ) -> list[DClip]:
    """All 20 Hz, WIN-frame windows of one loaded recording.

    ``bg_keep_keys`` (from :func:`plan_bg_subsample`): when given, a background
    window is emitted only if ``(member, seg_start, win_index)`` is in the set,
    and background segments with no kept window are skipped before resampling."""
    tag = _member_tag(pp)
    out: list[DClip] = []
    for aid, label, s, e, is_bg in _segments(pp):
        if is_bg and not keep_background:
            continue
        n_win = _n_windows(e - s, pp.sample_rate)
        if n_win == 0:
            continue                                  # segment shorter than a window
        if is_bg and bg_keep_keys is not None:
            keep_w = [w for w in range(n_win) if (pp.member, s, w) in bg_keep_keys]
            if not keep_w:
                continue                              # skip resample entirely
        else:
            keep_w = list(range(n_win))
        orient20, tr20 = _resample_segment(pp, s, e)
        for w in keep_w:
            a, b = w * WIN, (w + 1) * WIN
            out.append(DClip(
                clip_id=f"{tag}_a{(aid if aid is not None else 0):02d}_{s}_w{w:03d}",
                dataset=pp.dataset, member=pp.member,
                activity_id=aid, label=label, is_background=is_bg,
                seg_start=s, win_index=w,
                orient={j: q[a:b] for j, q in orient20.items()},
                translation=(tr20[a:b] if tr20 is not None else None),
            ))
    return out


def iter_clips(datasets=DATASETS, *, keep_background: bool = True,
               bg_keep_keys: set[tuple[str, int, int]] | None = None,
               members_limit: int | None = None):
    """Yield (pp, [DClip,...]) member-by-member so each pkl is loaded once."""
    for ds in datasets:
        members = list_members(ds)
        if members_limit:
            members = members[:members_limit]
        for m in members:
            pp = load(m)
            yield pp, clips_from_pp(pp, keep_background=keep_background,
                                    bg_keep_keys=bg_keep_keys)


if __name__ == "__main__":
    # Self-check S0: one member per dataset -> report window counts + invariants.
    import sys

    only = sys.argv[1] if len(sys.argv) > 1 else None
    for ds in DATASETS:
        if only and ds != only:
            continue
        m = list_members(ds)[0]
        pp = load(m)
        clips = clips_from_pp(pp)
        n_bg = sum(1 for c in clips if c.is_background)
        print(f"\n=== {ds}: {Path(m).name}  {pp.sample_rate:.0f}Hz -> {FS_TARGET:.0f}Hz ===")
        print(f"  segments kept, windows={len(clips)} (bg={n_bg}), "
              f"joints={len(pp.joints)}")
        if clips:
            c = clips[0]
            q = next(iter(c.orient.values()))
            norms = np.linalg.norm(q, axis=1)
            print(f"  clip[0]={c.clip_id}  label={c.label!r} bg={c.is_background}")
            print(f"    frames={q.shape[0]} (expect {WIN})  "
                  f"|q| mean={norms.mean():.4f} (expect ~1)  "
                  f"trans={'yes' if c.translation is not None else 'none'}")
            assert q.shape[0] == WIN
            assert abs(norms.mean() - 1.0) < 1e-3

    # bg-subsample planning (first 2 members/dataset to stay fast)
    kept, stats = plan_bg_subsample(members_limit=2, bg_ratio=0.15)
    print(f"\nbg plan (2 members/ds): active={stats['n_active']} "
          f"bg_total={stats['n_bg_total']} -> bg_kept={stats['n_bg_kept']} "
          f"(target 15%)")
    print("\nOK: S0 preprocess produced 20 Hz, 200-frame windows")
