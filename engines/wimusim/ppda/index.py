"""S2 -- clip indexing and activity segmentation for PPDA recordings.

Frequencies and lengths are kept native (no resampling, no length unification;
that is deferred to preprocessing). The only cutting done here is *segmentation
by activity label*, which is required to obtain labelled clips:

* realdisp -- one long ~60 min session per subject with a per-frame label
  array ``target`` (0-33). We split it into maximal contiguous runs of the same
  non-zero label (mirrors the PPDAplus segmentation policy).
* realworld -- one pkl == one activity (label read from the filename); a single
  whole-clip segment.
* mmfit -- one pkl == one workout recording. The per-frame exercise label lives
  in ``PPDA/mmfit/*.npz`` (frame-aligned to D, see ``mmfit_labels``); we split it
  into maximal contiguous non-background runs (0-10), exactly like realdisp.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .loader import PPDAParams, list_members, load

# realdisp activity id -> name
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dataset_configs.realdisp.consts import ACTIVITY_NAME_ID_DICT  # noqa: E402

_REALDISP_ID_TO_NAME = {v: k for k, v in ACTIVITY_NAME_ID_DICT.items()}


@dataclass
class Segment:
    """A labelled, native-rate window into one PPDA recording."""

    dataset: str
    member: str
    clip_id: str
    activity_id: int | None
    label: str
    start: int
    end: int          # exclusive
    sample_rate: float

    @property
    def n_frames(self) -> int:
        return self.end - self.start

    @property
    def duration_s(self) -> float:
        return self.n_frames / self.sample_rate


# ---------------------------------------------------------------------------
# Filename parsing
# ---------------------------------------------------------------------------
def parse_realworld_name(member: str) -> tuple[str, str, str]:
    """``realworld_p001_climbingdown_1_wimusim_params.pkl`` -> (p001, climbingdown, 1)."""
    stem = Path(member).stem.replace("_wimusim_params", "")
    parts = stem.split("_")
    # parts = ['realworld', 'p001', 'climbingdown', '1']
    subject = parts[1] if len(parts) > 1 else "?"
    trial = parts[-1] if len(parts) > 3 else "1"
    activity = "_".join(parts[2:-1]) if len(parts) > 3 else (parts[2] if len(parts) > 2 else "unknown")
    return subject, activity, trial


def parse_realdisp_name(member: str) -> tuple[str, str]:
    """``realdisp_ideal_p001_wimusim_params_25Hz.pkl`` -> (ideal, p001)."""
    stem = Path(member).stem
    parts = stem.split("_")
    scenario = parts[1] if len(parts) > 1 else "?"
    subject = parts[2] if len(parts) > 2 else "?"
    return scenario, subject


# ---------------------------------------------------------------------------
# Segmentation
# ---------------------------------------------------------------------------
def _split_by_label(target: np.ndarray, *, min_frames: int) -> list[tuple[int, int, int]]:
    """Return ``[(activity_id, start, end), ...]`` for maximal contiguous runs of
    the same non-zero label with ``end - start >= min_frames``."""
    labels = np.asarray(target).astype(int)
    if labels.size == 0:
        return []
    transitions = np.concatenate(([True], labels[1:] != labels[:-1]))
    run_ids = np.cumsum(transitions) - 1
    out: list[tuple[int, int, int]] = []
    for rid in np.unique(run_ids):
        idx = np.where(run_ids == rid)[0]
        start, end = int(idx[0]), int(idx[-1]) + 1
        aid = int(labels[start])
        if aid == 0:
            continue  # 0 = Null / background
        if end - start < min_frames:
            continue
        out.append((aid, start, end))
    return out


def build_segments(pp: PPDAParams, *, min_seconds: float = 2.0) -> list[Segment]:
    """Segment one loaded recording into labelled native-rate clips."""
    sr = pp.sample_rate
    min_frames = int(round(min_seconds * sr))

    if pp.dataset == "realdisp":
        scenario, subject = parse_realdisp_name(pp.member)
        segs: list[Segment] = []
        for aid, start, end in _split_by_label(pp.target, min_frames=min_frames):
            name = _REALDISP_ID_TO_NAME.get(aid, f"activity_{aid}")
            segs.append(Segment(
                dataset="realdisp", member=pp.member,
                clip_id=f"realdisp_{scenario}_{subject}_a{aid:02d}_{start}",
                activity_id=aid, label=name, start=start, end=end, sample_rate=sr,
            ))
        return segs

    if pp.dataset == "realworld":
        subject, activity, trial = parse_realworld_name(pp.member)
        return [Segment(
            dataset="realworld", member=pp.member,
            clip_id=f"realworld_{subject}_{activity}_{trial}",
            activity_id=None, label=activity, start=0, end=pp.n_samples, sample_rate=sr,
        )]

    # mmfit: split the frame-aligned per-frame exercise target like realdisp.
    from .mmfit_labels import MMFIT_LABELS, mmfit_target
    rec = Path(pp.member).stem.replace("_opt_best", "")   # e.g. w00_356
    target, _ = mmfit_target(pp, pp.member)
    segs = []
    for aid, start, end in _split_by_label(target, min_frames=min_frames):
        name = MMFIT_LABELS.get(aid, f"activity_{aid}")
        segs.append(Segment(
            dataset="mmfit", member=pp.member,
            clip_id=f"mmfit_{rec}_a{aid:02d}_{start}",
            activity_id=aid, label=name, start=start, end=end, sample_rate=sr,
        ))
    return segs


if __name__ == "__main__":
    # Self-check S2: segment one recording per dataset, report label distribution.
    for ds in ("realdisp", "realworld", "mmfit"):
        m = list_members(ds)[0]
        pp = load(m)
        segs = build_segments(pp)
        print(f"\n=== {ds}: {len(segs)} segment(s) from {Path(m).name} ===")
        for s in segs[:8]:
            print(f"  {s.clip_id:<32} label={s.label:<28} "
                  f"{s.n_frames:>6}f {s.duration_s:6.1f}s")
        if len(segs) > 8:
            labels = sorted({s.label for s in segs})
            print(f"  ... total {len(segs)} segments, {len(labels)} distinct labels")
