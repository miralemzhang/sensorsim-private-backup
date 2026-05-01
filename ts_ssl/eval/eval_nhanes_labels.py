from __future__ import annotations

import argparse
import importlib.util
import json
import hashlib
import logging
import os
import warnings
from collections import defaultdict
import datetime as _dt
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Literal, Optional, Tuple

import numpy as np
import pandas as pd
import torch
from torch import nn
from torch.utils.data import ConcatDataset, DataLoader, Dataset
try:
    from tqdm.auto import tqdm as _tqdm
except Exception:
    _tqdm = None

from ts_ssl.methods.registry import build_experiment
from ts_ssl.run import apply_preset, infer_preset_name_from_paths, load_configs
from ts_ssl.data.patient_dataset import PatientGroupedAccelWindowDataset


@dataclass(frozen=True)
class _CombinedPatientRange:
    pid: str
    sample_start: int
    sample_count: int


def _load_motion_dataloader_module(py_path: str | Path):
    py_path = str(py_path)
    spec = importlib.util.spec_from_file_location("motion_dataloader", py_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to load motion_dataloader module from {py_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _device() -> torch.device:
    if torch.cuda.is_available():
        return torch.device("cuda")
    return torch.device("cpu")


def _seed_all(seed: int) -> None:
    torch.manual_seed(seed)
    np.random.seed(seed)


def _iter_with_progress(
    iterable: Iterable[Any],
    *,
    enabled: bool,
    total: Optional[int],
    desc: str,
):
    if enabled and _tqdm is not None:
        return _tqdm(iterable, total=total, desc=desc, leave=False, dynamic_ncols=True)
    return iterable


def _sanitize_slurm_env_for_single_process() -> None:
    """Make interactive/Jupyter runs robust to inherited SLURM env.

    PyTorch Lightning will auto-detect SLURM when SLURM_* variables are present.
    In some interactive environments, these variables can be set in ways that
    Lightning interprets as a multi-task launch (e.g., SLURM_NTASKS=4) even though
    we are not running under srun/DDP. That can crash initialization.

    NHANES eval here is always single-process; we only use CUDA_VISIBLE_DEVICES
    to pick one GPU per process.
    """

    # If this looks like an interactive SLURM allocation, clear task-related vars.
    # Keep SLURM_JOB_ID etc. for logging/accounting.
    for k in (
        "SLURM_NTASKS",
        "SLURM_NTASKS_PER_NODE",
        "SLURM_TASKS_PER_NODE",
        "SLURM_STEP_NUM_TASKS",
        "SLURM_STEP_TASKS_PER_NODE",
        "SLURM_PROCID",
        "SLURM_LOCALID",
        "SLURM_NODEID",
    ):
        if k in os.environ:
            os.environ.pop(k, None)


def _stable_hash_to_int(s: str, *, seed: int = 0) -> int:
    h = hashlib.md5(f"{seed}:{s}".encode("utf-8")).hexdigest()
    return int(h, 16)


_NHANES_DT_RE = re.compile(r"(\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2})")
_BAG_CACHE_RE = re.compile(r"^(?P<pid>.+?)_day(?P<day>\d+)_seed(?P<seed>\d+)\.pt$")


def _extract_nhanes_datetime_from_name(name: str) -> Optional[_dt.datetime]:
    m = _NHANES_DT_RE.search(str(name))
    if not m:
        return None
    try:
        return _dt.datetime.strptime(m.group(1), "%Y-%m-%d-%H-%M-%S")
    except Exception:
        return None


def _sanitize_label_for_path(label: str) -> str:
    sanitized = re.sub(r"[^A-Za-z0-9._-]+", "_", str(label).strip().lower())
    sanitized = re.sub(r"_+", "_", sanitized).strip("_")
    return sanitized or "unknown_label"


def _maybe_import_sklearn_metrics():
    try:
        from sklearn.metrics import (
            accuracy_score,
            balanced_accuracy_score,
            f1_score,
            precision_score,
            recall_score,
            roc_auc_score,
            average_precision_score,
            mean_absolute_error,
            mean_squared_error,
            r2_score,
        )

        return {
            "accuracy_score": accuracy_score,
            "balanced_accuracy_score": balanced_accuracy_score,
            "f1_score": f1_score,
            "precision_score": precision_score,
            "recall_score": recall_score,
            "roc_auc_score": roc_auc_score,
            "average_precision_score": average_precision_score,
            "mean_absolute_error": mean_absolute_error,
            "mean_squared_error": mean_squared_error,
            "r2_score": r2_score,
        }
    except Exception:
        return None


def _confusion_matrix_counts(y_true: np.ndarray, y_pred: np.ndarray, *, num_classes: int) -> list[list[int]]:
    y_true = np.asarray(y_true, dtype=int).ravel()
    y_pred = np.asarray(y_pred, dtype=int).ravel()
    cm = np.zeros((int(num_classes), int(num_classes)), dtype=np.int64)
    if y_true.size == 0:
        return cm.tolist()
    mask = (y_true >= 0) & (y_true < int(num_classes)) & (y_pred >= 0) & (y_pred < int(num_classes))
    yt = y_true[mask]
    yp = y_pred[mask]
    for t, p in zip(yt.tolist(), yp.tolist()):
        cm[int(t), int(p)] += 1
    return cm.tolist()


def _rankdata_average(x: np.ndarray) -> np.ndarray:
    """Average ranks for ties (1..n), like scipy.stats.rankdata(method='average')."""
    x = np.asarray(x, dtype=float)
    n = x.size
    if n == 0:
        return np.asarray([], dtype=float)
    order = np.argsort(x, kind="mergesort")
    ranks = np.empty(n, dtype=float)
    i = 0
    while i < n:
        j = i
        while j + 1 < n and x[order[j + 1]] == x[order[i]]:
            j += 1
        # average rank for positions [i..j] in sorted order; ranks are 1-indexed
        avg = 0.5 * ((i + 1) + (j + 1))
        ranks[order[i : j + 1]] = avg
        i = j + 1
    return ranks


def _binary_roc_auc(y_true: np.ndarray, y_score: np.ndarray) -> float:
    y_true = np.asarray(y_true, dtype=int).ravel()
    y_score = np.asarray(y_score, dtype=float).ravel()
    mask = np.isfinite(y_score)
    y_true = y_true[mask]
    y_score = y_score[mask]
    if y_true.size == 0:
        return float("nan")
    pos = (y_true == 1)
    n_pos = int(pos.sum())
    n_neg = int((~pos).sum())
    if n_pos == 0 or n_neg == 0:
        return float("nan")
    ranks = _rankdata_average(y_score)
    sum_ranks_pos = float(ranks[pos].sum())
    # Mann–Whitney U statistic normalized
    auc = (sum_ranks_pos - (n_pos * (n_pos + 1) / 2.0)) / float(n_pos * n_neg)
    return float(auc)


def _binary_average_precision(y_true: np.ndarray, y_score: np.ndarray) -> float:
    y_true = np.asarray(y_true, dtype=int).ravel()
    y_score = np.asarray(y_score, dtype=float).ravel()
    mask = np.isfinite(y_score)
    y_true = y_true[mask]
    y_score = y_score[mask]
    if y_true.size == 0:
        return float("nan")
    n_pos = int((y_true == 1).sum())
    if n_pos == 0:
        return float("nan")
    order = np.argsort(-y_score, kind="mergesort")
    y_sorted = y_true[order]
    tp = 0
    fp = 0
    precisions = []
    for yi in y_sorted.tolist():
        if int(yi) == 1:
            tp += 1
            precisions.append(tp / float(tp + fp))
        else:
            fp += 1
    return float(np.mean(precisions)) if precisions else float("nan")


def _subsample_train_label0_patient_ids(
    patient_ids: Iterable[str],
    label_map: dict[str, float | int],
    *,
    ratio: float,
    seed: int,
) -> set[str]:
    """Keep all non-zero labels; keep label==0 with probability=ratio (deterministic).

    Intended for downsampling the majority 'non-diseased' class (label 0) in *train only*.
    """
    r = float(ratio)
    if r >= 1.0:
        return set(str(pid) for pid in patient_ids)
    if r <= 0.0:
        raise ValueError(f"train_neg_patient_ratio must be in (0,1], got {ratio}")

    pos = []
    neg = []
    for pid in patient_ids:
        spid = str(pid)
        y = label_map.get(spid, None)
        if y is None:
            continue
        if int(y) == 0:
            neg.append(spid)
        else:
            pos.append(spid)

    # deterministic selection among negatives
    keep_neg = []
    thresh = int(round(r * 10000.0))
    for pid in neg:
        if (_stable_hash_to_int(pid, seed=seed) % 10000) < thresh:
            keep_neg.append(pid)
    if neg and not keep_neg:
        keep_neg.append(sorted(neg)[0])
    return set(pos + keep_neg)


def _cap_train_subjects_per_class(
    patient_ids: set[str] | Iterable[str],
    label_map: dict[str, float | int],
    *,
    max_per_class: int,
    seed: int,
) -> set[str]:
    """For binary tasks, keep at most `max_per_class` train patients per class (0 and 1)."""
    m = int(max_per_class)
    if m <= 0:
        return set(patient_ids) if isinstance(patient_ids, set) else set(patient_ids)

    pos: list[str] = []
    neg: list[str] = []
    for pid in patient_ids:
        spid = str(pid)
        y = label_map.get(spid, None)
        if y is None:
            continue
        if int(y) == 0:
            neg.append(spid)
        else:
            pos.append(spid)

    def _take_at_most(ids: list[str], k: int) -> list[str]:
        if len(ids) <= k:
            return sorted(ids)
        ids_ranked = sorted(ids, key=lambda x: _stable_hash_to_int(str(x), seed=seed))
        return sorted(ids_ranked[:k])

    return set(_take_at_most(pos, m) + _take_at_most(neg, m))


@dataclass(frozen=True)
class TaskSpec:
    name: str
    target: Literal[
        "dpq_sum",
        "depression",
        "depression_severity",
        "slq060",
        # Medication-derived subject lists (from nhanes-meds-subjects.json)
        "meds_pd",
        "meds_depression",
        "meds_insulin",
    ]
    kind: Literal["regression", "binary", "multiclass"]


TASKS: dict[str, TaskSpec] = {
    # Regression task disabled for now (keep code for easy re-enable).
    # "dpq_sum_reg": TaskSpec(name="dpq_sum_reg", target="dpq_sum", kind="regression"),

    # Depression severity (5-category) based on DPQ sum:
    # 0: <5, 1: [5,10), 2: [10,15), 3: [15,20), 4: >=20
    "depression_5cat": TaskSpec(name="depression_5cat", target="depression_severity", kind="multiclass"),

    # Backward-compatible alias (older scripts used dpq_sum_bin).
    "dpq_sum_bin": TaskSpec(name="depression_5cat", target="depression_severity", kind="multiclass"),

    "slq060_bin": TaskSpec(name="slq060_bin", target="slq060", kind="binary"),

    # Medication-derived subject-level tasks (binary).
    # Labels are loaded from --meds-subjects-json rather than --labels-csv.
    "meds_pd_bin": TaskSpec(name="meds_pd_bin", target="meds_pd", kind="binary"),
    "meds_depression_bin": TaskSpec(name="meds_depression_bin", target="meds_depression", kind="binary"),
    "meds_insulin_bin": TaskSpec(name="meds_insulin_bin", target="meds_insulin", kind="binary"),
}


def _is_meds_target(target: str) -> bool:
    return str(target).startswith("meds_")


def _load_meds_subjects_json(path: str | Path) -> Dict[str, Any]:
    p = Path(path)
    obj = json.loads(p.read_text())
    if not isinstance(obj, dict) or "categories" not in obj:
        raise ValueError(f"Invalid meds subjects JSON: missing 'categories' in {p}")
    if not isinstance(obj["categories"], dict):
        raise ValueError(f"Invalid meds subjects JSON: 'categories' must be dict in {p}")
    return obj


def _meds_category_name_for_target(target: str) -> str:
    t = str(target)
    if t == "meds_pd":
        return "Anti-PD agents (66)"
    if t == "meds_depression":
        return "Anti-depressants (249)"
    if t == "meds_insulin":
        return "Insulin (215)"
    raise ValueError(f"Unknown meds target: {target}")


def _build_meds_label_map(meds_obj: Dict[str, Any], *, target: str) -> dict[str, int]:
    categories = meds_obj.get("categories", {})
    cat_name = _meds_category_name_for_target(target)
    if cat_name not in categories:
        raise KeyError(
            f"Category '{cat_name}' not found in meds JSON. Available: {sorted(categories.keys())[:20]}..."
        )

    cat = categories[cat_name]
    pos = [str(x) for x in cat.get("positive_subject_ids", [])]
    ctrl = [str(x) for x in cat.get("control_subject_ids", [])]
    if not pos and not ctrl:
        raise ValueError(f"No subjects found for category '{cat_name}'")

    pos_set = set(pos)
    ctrl_set = set(ctrl)
    # If any overlap exists, treat as positive.
    ctrl_only = sorted(ctrl_set - pos_set)
    label_map: dict[str, int] = {pid: 1 for pid in sorted(pos_set)}
    label_map.update({pid: 0 for pid in ctrl_only})
    return label_map


def _subsample_dataset_windows(
    ds: Dataset,
    *,
    ratio: float,
    seed: int,
) -> Dataset:
    """Deterministically subsample a dataset by selecting a subset of indices.

    This is intended for *heavy* subsampling for interactive debugging.
    """
    ratio = float(ratio)
    if ratio >= 1.0:
        return ds
    if ratio <= 0.0:
        raise ValueError(f"subsample ratio must be in (0,1], got {ratio}")
    n = len(ds)
    if n <= 0:
        return ds
    n_keep = max(1, int(round(n * ratio)))
    rng = np.random.default_rng(int(seed))
    idx = rng.choice(np.arange(n, dtype=np.int64), size=n_keep, replace=False)
    idx = np.sort(idx)
    return torch.utils.data.Subset(ds, idx.tolist())


class NhanesLabeledWindowDataset(Dataset):
    """Wrap PatientGroupedAccelWindowDataset(return_id=True) to attach patient-level labels."""

    def __init__(
        self,
        base: PatientGroupedAccelWindowDataset,
        label_map: dict[str, float | int],
        *,
        kind: Literal["regression", "binary", "multiclass"],
    ):
        self.base = base
        self.label_map = label_map
        self.kind = kind

    def __len__(self) -> int:
        return len(self.base)

    def __getitem__(self, idx: int):
        x, patient_i = self.base[idx]
        pid = str(self.base.patient_ranges[int(patient_i)].pid)
        y = self.label_map.get(pid, None)
        if y is None:
            # This should not happen if allowed_patient_ids is used.
            raise KeyError(f"Missing label for pid={pid}")
        if self.kind == "regression":
            return x, torch.tensor(float(y), dtype=torch.float32)
        return x, torch.tensor(int(y), dtype=torch.long)


class NhanesPatientBagDataset(Dataset):
    """Patient-level dataset returning a bag of K windows per patient.

    Output:
      - x_bag: [K, C, T]
      - y: scalar (float for regression, long for binary)
    """

    def __init__(
        self,
        base: PatientGroupedAccelWindowDataset,
        label_map: dict[str, float | int],
        *,
        kind: Literal["regression", "binary", "multiclass"],
        bag_size: int,
        seed: int,
    ):
        if base.return_id:
            raise ValueError("NhanesPatientBagDataset expects base.return_id=False")
        if bag_size <= 0:
            raise ValueError(f"bag_size must be > 0, got {bag_size}")
        self.base = base
        self.label_map = label_map
        self.kind = kind
        self.bag_size = int(bag_size)
        self.seed = int(seed)

    def __len__(self) -> int:
        return len(self.base.patient_ranges)

    def __getitem__(self, patient_i: int):
        pr = self.base.patient_ranges[int(patient_i)]
        pid = str(pr.pid)
        y = self.label_map.get(pid, None)
        if y is None:
            raise KeyError(f"Missing label for pid={pid}")

        n = int(pr.sample_count)
        if n <= 0:
            raise ValueError(f"Patient pid={pid} has no windows")

        start = int(pr.sample_start)
        rng = np.random.default_rng(_stable_hash_to_int(pid, seed=self.seed))
        replace = n < self.bag_size
        rel = rng.choice(np.arange(n, dtype=np.int64), size=self.bag_size, replace=replace)
        idxs = (start + rel).tolist()

        xs = [self.base[i] for i in idxs]
        x_bag = torch.stack(xs, dim=0)  # [K, C, T]
        if self.kind == "regression":
            return x_bag, torch.tensor(float(y), dtype=torch.float32)
        return x_bag, torch.tensor(int(y), dtype=torch.long)


class NhanesDailyPatientBagDataset(Dataset):
    """Patient-level dataset returning a bag of K windows *per day*.

    Each item corresponds to (patient, day) and returns a bag of windows sampled
    from that day's available files.

    Output (default):
      - x_bag: [K, C, T]
      - y: scalar

    If return_meta=True:
      - x_bag, y, pid (str), day (YYYY-MM-DD)
    """

    def __init__(
        self,
        base: Any,
        label_map: dict[str, float | int],
        *,
        kind: Literal["regression", "binary", "multiclass"],
        bag_size: int,
        seed: int,
        return_meta: bool = False,
    ):
        if bag_size <= 0:
            raise ValueError(f"bag_size must be > 0, got {bag_size}")
        self.base = base
        self.label_map = label_map
        self.kind = kind
        self.bag_size = int(bag_size)
        self.seed = int(seed)
        self.return_meta = bool(return_meta)

        # Some wrappers (e.g., _DropReturnIdWrapper) proxy patient_ranges but may
        # not expose the timing metadata needed for per-day grouping.
        self._file_datetimes = getattr(base, "file_datetimes", None)
        self._file_paths = getattr(base, "file_paths", None)
        if self._file_datetimes is None and hasattr(base, "base"):
            self._file_datetimes = getattr(base.base, "file_datetimes", None)
            self._file_paths = getattr(base.base, "file_paths", None)

        if self._file_paths is None:
            raise ValueError(
                "NhanesDailyPatientBagDataset requires base.file_paths. "
                "Pass a PatientGroupedAccelWindowDataset (or a wrapper that exposes file_paths)."
            )

        nwin = getattr(base, "_nwin_per_group", None)
        if nwin is None and hasattr(base, "base"):
            nwin = getattr(base.base, "_nwin_per_group", None)
        if nwin is None:
            raise ValueError("NhanesDailyPatientBagDataset requires base._nwin_per_group")
        self._nwin_per_group = int(nwin)

        # Build (patient, day) index and the list of group_offsets for that day.
        self._items: list[tuple[int, str]] = []
        self._group_offsets_by_item: list[tuple[int, ...]] = []

        patient_ranges = getattr(base, "patient_ranges")
        patient_ids = getattr(base, "patient_ids", [str(r.pid) for r in patient_ranges])

        for patient_i, pr in enumerate(patient_ranges):
            pid = str(getattr(pr, "pid", patient_ids[int(patient_i)]))
            # Only include (patient, day) pairs that have labels.
            if pid not in self.label_map:
                continue

            day_to_group_offsets: dict[str, list[int]] = defaultdict(list)
            group_starts = getattr(pr, "group_starts", None)
            if group_starts is None:
                raise ValueError(
                    "NhanesDailyPatientBagDataset requires patient_ranges entries to have group_starts. "
                    "(This should be true for PatientGroupedAccelWindowDataset.)"
                )
            for group_offset, group_start_idx in enumerate(group_starts):
                dt = None
                if self._file_datetimes is not None:
                    dt = self._file_datetimes[int(group_start_idx)]
                if dt is None:
                    dt = _extract_nhanes_datetime_from_name(self._file_paths[int(group_start_idx)].name)
                if dt is None:
                    continue
                day = dt.date().isoformat()
                day_to_group_offsets[day].append(int(group_offset))

            for day, offsets in day_to_group_offsets.items():
                if not offsets:
                    continue
                self._items.append((int(patient_i), str(day)))
                self._group_offsets_by_item.append(tuple(offsets))

        if not self._items:
            raise ValueError(
                "No (patient, day) pairs found. "
                "Check that filenames contain timestamps and labels overlap with split."
            )

    def __len__(self) -> int:
        return len(self._items)

    def __getitem__(self, idx: int):
        patient_i, day = self._items[int(idx)]
        offsets = self._group_offsets_by_item[int(idx)]

        patient_ranges = getattr(self.base, "patient_ranges")
        pr = patient_ranges[int(patient_i)]
        pid = str(getattr(pr, "pid", getattr(self.base, "patient_ids")[int(patient_i)]))
        y = self.label_map.get(pid, None)
        if y is None:
            raise KeyError(f"Missing label for pid={pid}")

        total = int(len(offsets)) * int(self._nwin_per_group)
        if total <= 0:
            raise ValueError(f"No windows for pid={pid} day={day}")

        rng = np.random.default_rng(_stable_hash_to_int(f"{pid}:{day}", seed=self.seed))
        replace = total < self.bag_size
        rel = rng.choice(np.arange(total, dtype=np.int64), size=self.bag_size, replace=replace)

        # Convert relative day-index to global sample indices in base.
        rel_group = (rel // int(self._nwin_per_group)).astype(np.int64)
        rel_win = (rel - rel_group * int(self._nwin_per_group)).astype(np.int64)

        idxs: list[int] = []
        for g, w in zip(rel_group.tolist(), rel_win.tolist()):
            group_offset = int(offsets[int(g)])
            global_idx = int(pr.sample_start) + group_offset * int(self._nwin_per_group) + int(w)
            idxs.append(global_idx)
        idxs.sort()

        xs = [self.base[i] for i in idxs]
        x_bag = torch.stack(xs, dim=0)  # [K, C, T]

        if self.kind == "regression":
            y_t = torch.tensor(float(y), dtype=torch.float32)
        else:
            y_t = torch.tensor(int(y), dtype=torch.long)

        if self.return_meta:
            return x_bag, y_t, pid, day
        return x_bag, y_t


class CombinedPatientGroupedAccelWindowDataset(Dataset):
    """Concatenate multiple PatientGroupedAccelWindowDataset instances.

    This preserves patient identity by returning patient indices in a single
    concatenated namespace and exposing a compatible .patient_ranges list.

    Supports both return_id=True (returns (x, patient_i)) and return_id=False
    (returns x only).
    """

    def __init__(self, bases: list[PatientGroupedAccelWindowDataset]):
        if not bases:
            raise ValueError("CombinedPatientGroupedAccelWindowDataset requires at least one base")
        return_id = bool(bases[0].return_id)
        for b in bases:
            if bool(b.return_id) != return_id:
                raise ValueError("All bases must have the same return_id setting")
        self.bases = bases
        self.return_id = return_id

        self._sample_offsets: list[int] = [0]
        for b in self.bases:
            self._sample_offsets.append(self._sample_offsets[-1] + len(b))

        self._patient_offsets: list[int] = [0]
        for b in self.bases:
            self._patient_offsets.append(self._patient_offsets[-1] + len(b.patient_ranges))

        # Build a compatible patient_ranges view (only fields we use downstream).
        patient_ranges: list[_CombinedPatientRange] = []
        for base_i, b in enumerate(self.bases):
            base_sample_off = int(self._sample_offsets[base_i])
            for pr in b.patient_ranges:
                patient_ranges.append(
                    _CombinedPatientRange(
                        pid=str(pr.pid),
                        sample_start=int(pr.sample_start) + base_sample_off,
                        sample_count=int(pr.sample_count),
                    )
                )
        self.patient_ranges = patient_ranges
        self.patient_ids = [r.pid for r in self.patient_ranges]

    def __len__(self) -> int:
        return int(self._sample_offsets[-1])

    def __getitem__(self, idx: int):
        import bisect

        i = int(idx)
        if i < 0 or i >= len(self):
            raise IndexError(i)
        base_i = bisect.bisect_right(self._sample_offsets, i) - 1
        if base_i < 0:
            base_i = 0
        local_i = i - int(self._sample_offsets[base_i])
        b = self.bases[base_i]

        if self.return_id:
            x, patient_i = b[local_i]
            patient_off = int(self._patient_offsets[base_i])
            return x, (patient_i + patient_off)
        return b[local_i]


class _DropReturnIdWrapper(Dataset):
    """Adapter to reuse an indexed dataset but drop the returned patient id.

    This avoids reconstructing PatientGroupedAccelWindowDataset with return_id=False,
    which would otherwise re-scan and re-index millions of files.
    """

    def __init__(self, base: Any):
        self.base = base
        self.return_id = False
        # Expose patient metadata used by NhanesPatientBagDataset.
        self.patient_ranges = getattr(base, "patient_ranges")
        self.patient_ids = getattr(base, "patient_ids", [str(r.pid) for r in self.patient_ranges])
        # Forward file-level metadata for daily bagging.
        self.file_paths = getattr(base, "file_paths", None)
        self.file_datetimes = getattr(base, "file_datetimes", None)
        self._nwin_per_group = getattr(base, "_nwin_per_group", None)

    def __len__(self) -> int:
        return len(self.base)

    def __getitem__(self, idx: int):
        out = self.base[idx]
        # PatientGroupedAccelWindowDataset(return_id=True) returns (x, patient_i).
        if isinstance(out, tuple) and len(out) == 2:
            return out[0]
        return out


class CachedPatientBagDataset(Dataset):
    """Load precomputed per-(patient,day,seed) bags from .pt files.

    Expected tensor cache format:
      <cache_dir>/<label_or_controls>/<pid>_day<int>_seed<int>.pt
      torch.save({"x": Tensor[K, C, T]}, path)
    """

    def __init__(
        self,
        files: list[tuple[Path, str, str]],
        label_map: dict[str, float | int],
        *,
        kind: Literal["regression", "binary", "multiclass"],
        target_hz: float,
        target_window_sec: int,
        cache_native_hz: float = 20.0,
        cache_window_sec: int = 60,
        axes: int = 3,
        axis_reduce: Literal["l2", "mean", "sum"] = "l2",
        return_meta: bool = False,
    ):
        self.files = files
        self.label_map = label_map
        self.kind = kind
        self.target_hz = float(target_hz)
        self.target_window_sec = int(target_window_sec)
        self.cache_native_hz = float(cache_native_hz)
        self.cache_window_sec = int(cache_window_sec)
        self.axes = int(axes)
        self.axis_reduce = str(axis_reduce)
        self.target_len = int(round(self.target_hz * self.target_window_sec))
        if self.target_len <= 0:
            raise ValueError(f"Invalid target length from hz={target_hz}, window_sec={target_window_sec}")
        self.return_meta = bool(return_meta)

    def __len__(self) -> int:
        return len(self.files)

    def __getitem__(self, idx: int):
        path, pid, day = self.files[int(idx)]
        y = self.label_map.get(pid, None)
        if y is None:
            raise KeyError(f"Missing label for pid={pid}")

        obj = torch.load(path, map_location="cpu")
        if isinstance(obj, dict):
            x = obj.get("x", None)
        else:
            x = None
        if x is None:
            raise ValueError(f"Invalid cache file (missing key 'x'): {path}")
        if not torch.is_tensor(x):
            x = torch.as_tensor(x)
        x = x.float()  # [K, C, T]
        # Cached tensors are typically built at 20 Hz, 60 s windows.
        # For eval with lower Hz and/or shorter windows, adapt in-place:
        # 1) downsample temporal axis (hz<20), 2) center-crop to target window.
        if self.target_hz < self.cache_native_hz:
            ratio = self.cache_native_hz / self.target_hz
            step = int(round(ratio))
            if not np.isclose(ratio, float(step), rtol=1e-5, atol=1e-8):
                raise ValueError(
                    f"Non-integer downsample ratio cache_native_hz/target_hz={ratio:.4f} "
                    f"(cache_native_hz={self.cache_native_hz}, target_hz={self.target_hz})"
                )
            if step > 1:
                x = x[:, :, ::step]

        t = int(x.shape[-1])
        if t < self.target_len:
            raise ValueError(
                f"Cached bag too short for requested window: T={t} < target_len={self.target_len} "
                f"(pid={pid}, file={path.name})"
            )
        if t > self.target_len:
            # Deterministic center crop avoids adding extra randomness at eval.
            start = (t - self.target_len) // 2
            x = x[:, :, start : start + self.target_len]
        if self.axes == 1 and x.shape[1] != 1:
            if self.axis_reduce == "l2":
                x = torch.sqrt((x**2).sum(dim=1, keepdim=True) + 1e-12)
            elif self.axis_reduce == "mean":
                x = x.mean(dim=1, keepdim=True)
            elif self.axis_reduce == "sum":
                x = x.sum(dim=1, keepdim=True)
            else:
                raise ValueError(f"Unknown axis_reduce: {self.axis_reduce}")

        if self.kind == "regression":
            y_t = torch.tensor(float(y), dtype=torch.float32)
        else:
            y_t = torch.tensor(int(y), dtype=torch.long)

        if self.return_meta:
            return x, y_t, pid, day
        return x, y_t


def _collect_cached_bag_files(
    *,
    cache_root: Path,
    task: TaskSpec,
    allowed_patient_ids: set[str],
    split_pid_to_split: dict[str, str],
    split_name: str,
    cache_seed: int,
) -> list[tuple[Path, str, str]]:
    """Collect (path, pid, day) entries for one split from cache folders."""
    if split_name not in {"train", "val", "test"}:
        raise ValueError(f"split_name must be train/val/test, got {split_name}")

    label_dirs: list[Path] = []
    if _is_meds_target(task.target):
        label_dirs.append(cache_root / _sanitize_label_for_path(_meds_category_name_for_target(task.target)))
    elif task.target == "depression_severity":
        label_dirs.append(cache_root / _sanitize_label_for_path("depression_5cat"))
    elif task.target == "slq060":
        label_dirs.append(cache_root / _sanitize_label_for_path("slq060_bin"))

    # Controls are shared for all disease/meds tasks in cache layout.
    label_dirs.append(cache_root / "controls")

    out: list[tuple[Path, str, str]] = []
    seen: set[str] = set()
    for d in label_dirs:
        if not d.exists():
            continue
        for p in d.glob("*.pt"):
            m = _BAG_CACHE_RE.match(p.name)
            if m is None:
                continue
            pid = str(m.group("pid"))
            day = str(m.group("day"))
            seed = int(m.group("seed"))
            if seed != int(cache_seed):
                continue
            if pid not in allowed_patient_ids:
                continue
            if split_pid_to_split.get(pid, "") != split_name:
                continue
            # Avoid duplicate entries if same file appears via multiple dirs.
            k = str(p.resolve())
            if k in seen:
                continue
            seen.add(k)
            out.append((p, pid, day))

    out.sort(key=lambda t: (t[1], t[2], t[0].name))
    return out


def _fit_linear_multiclass_head(
    Z_train: torch.Tensor,
    y_train: torch.Tensor,
    Z_val: torch.Tensor,
    y_val: torch.Tensor,
    *,
    num_classes: int,
    epochs: int,
    lr: float,
    weight_decay: float,
    seed: int,
    device: torch.device,
) -> nn.Module:
    _seed_all(seed)
    head = nn.Linear(int(Z_train.shape[1]), int(num_classes)).to(device)
    opt = torch.optim.AdamW(head.parameters(), lr=lr, weight_decay=weight_decay)
    loss_fn = nn.CrossEntropyLoss()

    best = float("inf")
    best_state = None
    y_train_l = y_train.long()
    y_val_l = y_val.long()

    for _ in range(int(epochs)):
        head.train()
        logits = head(Z_train.to(device))
        loss = loss_fn(logits, y_train_l.to(device))
        opt.zero_grad()
        loss.backward()
        opt.step()

        head.eval()
        with torch.no_grad():
            vlogits = head(Z_val.to(device))
            vloss = loss_fn(vlogits, y_val_l.to(device)).item()
        if vloss < best:
            best = vloss
            best_state = {k: v.detach().cpu().clone() for k, v in head.state_dict().items()}

    if best_state is not None:
        head.load_state_dict(best_state)
    head.eval()
    return head


def _flatten_meta_pids(pid_batches: list[Any]) -> list[str]:
    """Turn per-batch pid containers from a DataLoader into a flat list of str ids."""
    pids: list[str] = []
    for p in pid_batches:
        if isinstance(p, torch.Tensor):
            pids.extend([str(x) for x in p.detach().cpu().tolist()])
        elif isinstance(p, (list, tuple)):
            pids.extend([str(x) for x in p])
        else:
            pids.append(str(p))
    return pids


def _aggregate_by_subject_mean(
    per_row_vals: np.ndarray,
    yt_np: np.ndarray,
    pids: list[str],
) -> tuple[np.ndarray, np.ndarray]:
    """For each subject (pid), average row values (logits or embeddings)."""
    if len(pids) != int(len(yt_np)):
        raise ValueError(f"Meta pid length mismatch: pids={len(pids)} yt={len(yt_np)}")
    by_pid: dict[str, list[np.ndarray]] = defaultdict(list)
    y_by_pid: dict[str, Any] = {}
    for i, pid in enumerate(pids):
        by_pid[pid].append(np.asarray(per_row_vals[i]))
        if pid not in y_by_pid:
            y_by_pid[pid] = yt_np[i]
    uniq = sorted(by_pid.keys())
    y_subj = np.array([y_by_pid[pid] for pid in uniq])
    stacked = [np.mean(np.stack(by_pid[pid], axis=0), axis=0) for pid in uniq]
    o_subj = np.stack(stacked, axis=0)
    return y_subj, o_subj


class _MilEncodeWrapper(nn.Module):
    """Wraps backbone.encode so nn.DataParallel can use forward() to shard windows across GPUs."""

    def __init__(self, backbone: nn.Module):
        super().__init__()
        self.backbone = backbone

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.backbone.encode(x)


class MILAttentionPool(nn.Module):
    """Classic MIL attention pooling over instances in a bag.

    Input:  Z [B, K, D]
    Output: pooled [B, D], attn [B, K]
    """

    def __init__(self, dim: int, hidden: int = 128, dropout: float = 0.0):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(dim, hidden),
            nn.Tanh(),
            nn.Dropout(p=float(dropout)),
            nn.Linear(hidden, 1),
        )

    def forward(self, Z: torch.Tensor):
        a = self.net(Z).squeeze(-1)  # [B, K]
        w = torch.softmax(a, dim=1)  # [B, K]
        pooled = (Z * w.unsqueeze(-1)).sum(dim=1)  # [B, D]
        return pooled, w


@torch.inference_mode()
def _encode_embeddings(
    module: Any,
    dl: DataLoader,
    device: torch.device,
    *,
    amp: bool,
    show_progress: bool = False,
    progress_desc: str = "encode",
) -> Tuple[torch.Tensor, torch.Tensor]:
    module.eval()
    Z_chunks = []
    Y_chunks = []
    total = len(dl) if hasattr(dl, "__len__") else None
    for xb, yb in _iter_with_progress(dl, enabled=show_progress, total=total, desc=progress_desc):
        xb = xb.to(device, non_blocking=True).float()
        with torch.cuda.amp.autocast(enabled=amp):
            z = module.encode(xb)
        Z_chunks.append(z.detach().cpu())
        Y_chunks.append(yb.detach().cpu() if torch.is_tensor(yb) else torch.tensor(yb))
    Z = torch.cat(Z_chunks, dim=0)
    Y = torch.cat(Y_chunks, dim=0)
    return Z, Y


def _fit_linear_regression_head(
    Z_train: torch.Tensor,
    y_train: torch.Tensor,
    Z_val: torch.Tensor,
    y_val: torch.Tensor,
    *,
    epochs: int,
    lr: float,
    weight_decay: float,
    seed: int,
    device: torch.device,
) -> nn.Module:
    _seed_all(seed)
    head = nn.Linear(int(Z_train.shape[1]), 1).to(device)
    opt = torch.optim.AdamW(head.parameters(), lr=lr, weight_decay=weight_decay)
    loss_fn = nn.MSELoss()

    best = float("inf")
    best_state = None
    for _ in range(int(epochs)):
        head.train()
        pred = head(Z_train.to(device)).squeeze(-1)
        loss = loss_fn(pred, y_train.to(device).float())
        opt.zero_grad()
        loss.backward()
        opt.step()

        head.eval()
        with torch.no_grad():
            vpred = head(Z_val.to(device)).squeeze(-1)
            vloss = loss_fn(vpred, y_val.to(device).float()).item()
        if vloss < best:
            best = vloss
            best_state = {k: v.detach().cpu().clone() for k, v in head.state_dict().items()}

    if best_state is not None:
        head.load_state_dict(best_state)
    head.eval()
    return head


def _fit_linear_binary_head(
    Z_train: torch.Tensor,
    y_train: torch.Tensor,
    Z_val: torch.Tensor,
    y_val: torch.Tensor,
    *,
    epochs: int,
    lr: float,
    weight_decay: float,
    seed: int,
    device: torch.device,
) -> nn.Module:
    _seed_all(seed)
    head = nn.Linear(int(Z_train.shape[1]), 1).to(device)
    opt = torch.optim.AdamW(head.parameters(), lr=lr, weight_decay=weight_decay)
    loss_fn = nn.BCEWithLogitsLoss()

    best = float("inf")
    best_state = None
    y_train_f = y_train.float()
    y_val_f = y_val.float()

    for _ in range(int(epochs)):
        head.train()
        logits = head(Z_train.to(device)).squeeze(-1)
        loss = loss_fn(logits, y_train_f.to(device))
        opt.zero_grad()
        loss.backward()
        opt.step()

        head.eval()
        with torch.no_grad():
            vlogits = head(Z_val.to(device)).squeeze(-1)
            vloss = loss_fn(vlogits, y_val_f.to(device)).item()
        if vloss < best:
            best = vloss
            best_state = {k: v.detach().cpu().clone() for k, v in head.state_dict().items()}

    if best_state is not None:
        head.load_state_dict(best_state)
    head.eval()
    return head


def _metrics_regression(y_true: np.ndarray, y_pred: np.ndarray) -> Dict[str, float]:
    sk = _maybe_import_sklearn_metrics()
    out: Dict[str, float] = {}
    if sk is not None:
        out["mae"] = float(sk["mean_absolute_error"](y_true, y_pred))
        out["rmse"] = float(np.sqrt(sk["mean_squared_error"](y_true, y_pred)))
        out["r2"] = float(sk["r2_score"](y_true, y_pred))
        return out
    # fallback
    err = y_true - y_pred
    out["mae"] = float(np.mean(np.abs(err)))
    out["rmse"] = float(np.sqrt(np.mean(err * err)))
    # R2 fallback
    denom = float(np.sum((y_true - float(np.mean(y_true))) ** 2))
    out["r2"] = float(1.0 - (float(np.sum(err * err)) / denom)) if denom > 0 else float("nan")
    return out


def _metrics_binary(y_true: np.ndarray, y_prob: np.ndarray) -> Dict[str, float]:
    sk = _maybe_import_sklearn_metrics()
    y_pred = (y_prob >= 0.5).astype(int)
    out: Dict[str, float] = {}
    y_prob = np.asarray(y_prob, dtype=float)
    out["prob_nonfinite_frac"] = float(1.0 - float(np.isfinite(y_prob).mean())) if y_prob.size else float("nan")
    # Confusion matrix is always emitted.
    out["confusion_matrix"] = _confusion_matrix_counts(y_true, y_pred, num_classes=2)

    if sk is not None:
        out["accuracy"] = float(sk["accuracy_score"](y_true, y_pred))
        out["balanced_accuracy"] = float(sk["balanced_accuracy_score"](y_true, y_pred))
        out["f1"] = float(sk["f1_score"](y_true, y_pred, zero_division=0))
        out["precision"] = float(sk["precision_score"](y_true, y_pred, zero_division=0))
        out["recall"] = float(sk["recall_score"](y_true, y_pred, zero_division=0))
        # AUCs require both classes present
        if len(np.unique(y_true)) == 2:
            try:
                out["auroc"] = float(sk["roc_auc_score"](y_true, y_prob))
            except Exception:
                out["auroc"] = float("nan")
            try:
                out["auprc"] = float(sk["average_precision_score"](y_true, y_prob))
            except Exception:
                out["auprc"] = float("nan")
        else:
            out["auroc"] = float("nan")
            out["auprc"] = float("nan")
        return out

    # fallback (no sklearn)
    out["accuracy"] = float(np.mean(y_true == y_pred))
    out["balanced_accuracy"] = float("nan")
    out["f1"] = float("nan")
    out["precision"] = float("nan")
    out["recall"] = float("nan")
    out["auroc"] = _binary_roc_auc(y_true, y_prob)
    out["auprc"] = _binary_average_precision(y_true, y_prob)
    return out


def _metrics_multiclass(y_true: np.ndarray, y_prob: np.ndarray) -> Dict[str, float]:
    """Multiclass metrics with safe AUROC handling for missing classes."""
    sk = _maybe_import_sklearn_metrics()
    y_true = y_true.astype(int)
    y_prob = np.asarray(y_prob, dtype=float)
    y_pred = np.argmax(y_prob, axis=1).astype(int)
    out: Dict[str, float] = {}

    out["prob_nonfinite_frac"] = float(1.0 - float(np.isfinite(y_prob).mean())) if y_prob.size else float("nan")

    if sk is not None:
        out["accuracy"] = float(sk["accuracy_score"](y_true, y_pred))
        out["balanced_accuracy"] = float(sk["balanced_accuracy_score"](y_true, y_pred))
        out["f1_macro"] = float(sk["f1_score"](y_true, y_pred, average="macro", zero_division=0))

        # Confusion matrix always included
        out["confusion_matrix"] = _confusion_matrix_counts(y_true, y_pred, num_classes=int(y_prob.shape[1]))

        present = np.unique(y_true)
        if present.size < 2:
            out["auroc_ovr_macro"] = float("nan")
            out["auprc_ovr_macro"] = float("nan")
            return out

        # AUROC: macro average over present classes that have both pos+neg.
        # Compute per-class to avoid a single bad column (NaN/inf) poisoning the whole metric.
        aucs = []
        for c in np.sort(present).astype(int).tolist():
            if y_prob.ndim != 2 or y_prob.shape[1] <= int(c):
                continue
            y_c = (y_true == int(c)).astype(int)
            if len(np.unique(y_c)) < 2:
                continue
            try:
                aucs.append(float(sk["roc_auc_score"](y_c, y_prob[:, int(c)])))
            except Exception:
                continue
        out["auroc_ovr_macro"] = float(np.mean(aucs)) if aucs else float("nan")
        out["auroc_ovr_macro_n_used"] = int(len(aucs))

        # AUPRC: macro average over present classes that have both pos+neg.
        ap_list = []
        for c in present.tolist():
            y_c = (y_true == int(c)).astype(int)
            if len(np.unique(y_c)) < 2:
                continue
            try:
                ap_list.append(float(sk["average_precision_score"](y_c, y_prob[:, int(c)])))
            except Exception:
                continue
        out["auprc_ovr_macro"] = float(np.mean(ap_list)) if ap_list else float("nan")
        return out

    # fallback minimal
    out["accuracy"] = float(np.mean(y_true == y_pred))
    out["balanced_accuracy"] = float("nan")
    out["f1_macro"] = float("nan")
    out["confusion_matrix"] = _confusion_matrix_counts(y_true, y_pred, num_classes=int(y_prob.shape[1]) if y_prob.ndim == 2 else int(np.max(y_true) + 1))

    # sklearn-free AUROC/AUPRC one-vs-rest macro over classes present in y_true
    present = np.unique(y_true)
    aucs = []
    aps = []
    if y_prob.ndim == 2:
        for c in np.sort(present).astype(int).tolist():
            if int(c) < 0 or int(c) >= int(y_prob.shape[1]):
                continue
            y_c = (y_true == int(c)).astype(int)
            if len(np.unique(y_c)) < 2:
                continue
            aucs.append(_binary_roc_auc(y_c, y_prob[:, int(c)]))
            aps.append(_binary_average_precision(y_c, y_prob[:, int(c)]))
    out["auroc_ovr_macro"] = float(np.nanmean(np.asarray(aucs, dtype=float))) if aucs else float("nan")
    out["auroc_ovr_macro_n_used"] = int(len(aucs))
    out["auprc_ovr_macro"] = float(np.nanmean(np.asarray(aps, dtype=float))) if aps else float("nan")
    return out


def _build_cfg_from_method(
    *,
    repo_root: Path,
    method: str,
    preset: Optional[str],
    window_sec: int,
    hz: float,
    native_hz: float,
    axes: int,
    precision: str,
    overrides: Optional[list[str]],
) -> Dict[str, Any]:
    config_paths = [
        str(repo_root / "ts_ssl" / "config" / "default.yaml"),
        str(repo_root / "ts_ssl" / "config" / "methods" / f"{method}.yaml"),
    ]
    if preset is not None:
        preset_path = repo_root / "ts_ssl" / "config" / "presets" / f"{preset}.yaml"
        if preset_path.exists():
            config_paths.append(str(preset_path))

    cfg = load_configs(config_paths, overrides=overrides)
    preset_name = infer_preset_name_from_paths(config_paths)
    if preset_name is not None:
        cfg["preset_name"] = preset_name
    cfg = apply_preset(cfg)

    # ensure data settings align with the evaluation window
    cfg.setdefault("data", {})
    cfg["data"]["window_sec"] = int(window_sec)
    cfg["data"]["hz"] = float(hz)
    cfg["data"]["native_hz"] = float(native_hz)
    cfg["data"]["axes"] = int(axes)

    cfg.setdefault("trainer", {})
    cfg["trainer"]["precision"] = str(precision)
    return cfg


def _materialize_lazy_parameters(module: Any) -> None:
    """LazyLinear / uninitialized params have no shape until forward; materialize before filtering ckpt."""
    if not isinstance(module, nn.Module):
        return
    cfg = getattr(module, "cfg", None)
    if not isinstance(cfg, dict):
        return
    dcfg = cfg.get("data", {}) or {}
    try:
        axes = int(dcfg.get("axes", dcfg.get("channels", 3)))
        window_sec = float(dcfg.get("window_sec", 30))
        hz = float(dcfg.get("hz", 20))
    except (TypeError, ValueError):
        return
    t_samples = max(1, int(round(window_sec * hz)))
    x = torch.zeros(1, axes, t_samples)
    was_training = module.training
    module.eval()
    try:
        with torch.no_grad():
            # SimCLR: outer ProjectionHead uses LazyLinear (see models/heads/projection.py).
            if hasattr(module, "encoder") and hasattr(module, "projection"):
                z = module.encoder(x)
                module.projection(z)
    finally:
        module.train(was_training)


def _load_ckpt_into_module(module: Any, ckpt_path: Optional[str]) -> Any:
    if ckpt_path is None:
        return module
    _materialize_lazy_parameters(module)
    ckpt = torch.load(str(ckpt_path), map_location="cpu")
    state = ckpt.get("state_dict", ckpt)
    if not isinstance(state, dict):
        raise TypeError(f"Unexpected checkpoint: expected a state_dict dict, got {type(state)}")

    model_state = module.state_dict()
    filtered: Dict[str, Any] = {}
    skipped: list[str] = []
    for k, v in state.items():
        if k not in model_state:
            continue
        if v.shape != model_state[k].shape:
            skipped.append(f"{k}: checkpoint {tuple(v.shape)} != model {tuple(model_state[k].shape)}")
            continue
        filtered[k] = v

    if skipped:
        hint = (
            " For AR-GRU / AR-Transformer, each patch is flattened as axes * patch_len "
            "(e.g. checkpoint [..., 15] with axes=3 implies patch_len=5; your model used a larger patch_len)."
        )
        raise RuntimeError(
            "[eval_nhanes_labels] checkpoint shape mismatch — align architecture with the pretraining run "
            f"(see --patch-len, --axes, hidden sizes). Details:\n  "
            + "\n  ".join(skipped)
            + hint
        )

    module.load_state_dict(filtered, strict=False)
    return module


def _evaluate_task(
    *,
    task: TaskSpec,
    module: Any,
    train_dl: DataLoader,
    val_dl: DataLoader,
    test_dl: DataLoader,
    finetune_mode: Literal["linear_probe", "patient_mil", "full_finetune"],
    epochs: int,
    lr: float,
    weight_decay: float,
    seed: int,
    device: torch.device,
    precision: str,
    # Optional patient-level bag loaders used for subject-level evaluation.
    patient_train_dl: DataLoader | None = None,
    patient_val_dl: DataLoader | None = None,
    patient_test_dl: DataLoader | None = None,
    patient_mil_pool: Literal["attention", "mean"] = "mean",
    mil_subject_aggregation: Literal["embedding", "mean_day_logits"] = "embedding",
    mil_dataparallel_gpus: int = 1,
    progress_log_every: int = 25,
    show_progress_bar: bool = False,
) -> Dict[str, Any]:
    amp = (device.type == "cuda") and ("16" in precision)

    def _should_eval_patient_mil() -> bool:
        # Patient-level MIL pooling is used for subject-level labels.
        return (task.target in {"depression_severity", "slq060"}) or _is_meds_target(task.target)

    def _run_patient_mil_probe(*, freeze_backbone: bool) -> Dict[str, Any]:
        # Patient-level MIL: encode K windows per bag, pool to one embedding per bag, then predict.
        # Default: mean-pool window embeddings per day; at test, optionally mean daily *embeddings*
        # per subject then apply the head once (see mil_subject_aggregation).
        if patient_train_dl is None or patient_val_dl is None or patient_test_dl is None:
            raise ValueError(
                "Patient-level MIL requested but patient_*_dl not provided. "
                "This is a bug in eval_nhanes_labels.py wiring."
            )

        _seed_all(seed)

        module_local = module.to(device)
        if freeze_backbone:
            module_local.eval()
            for p in module_local.parameters():
                p.requires_grad = False
        else:
            module_local.train()
            for p in module_local.parameters():
                p.requires_grad = True

        n_dp = int(mil_dataparallel_gpus)
        mil_encoder: nn.Module | None = None
        if n_dp > 1 and device.type == "cuda":
            avail = int(torch.cuda.device_count())
            if avail < n_dp:
                print(f"[eval_nhanes_labels] mil_dataparallel_gpus={n_dp} > visible GPUs={avail}; using {avail}.")
                n_dp = avail
            if n_dp > 1:
                mil_encoder = nn.DataParallel(
                    _MilEncodeWrapper(module_local),
                    device_ids=list(range(n_dp)),
                    output_device=0,
                )

        mil_dp_effective = int(n_dp) if mil_encoder is not None else 1
        log_every = max(1, int(progress_log_every))

        def _encode_flat(x_flat: torch.Tensor) -> torch.Tensor:
            if mil_encoder is not None:
                return mil_encoder(x_flat)
            return module_local.encode(x_flat)

        # Infer embedding dim
        b0 = next(iter(patient_train_dl))
        if isinstance(b0, (tuple, list)) and len(b0) >= 2:
            xb0 = b0[0]
        else:
            raise ValueError("Unexpected batch structure from patient_train_dl")
        xb0 = xb0.to(device).float()  # [B, K, C, T]
        b, k, c, t = xb0.shape
        x_flat0 = xb0.reshape(b * k, c, t)
        with torch.no_grad(), torch.cuda.amp.autocast(enabled=amp):
            z0 = _encode_flat(x_flat0)
        emb_dim = int(z0.shape[-1])
        del xb0, z0
        torch.cuda.empty_cache()

        use_attn_pool = patient_mil_pool == "attention"
        attn_pool: MILAttentionPool | None
        if use_attn_pool:
            attn_pool = MILAttentionPool(emb_dim, hidden=128, dropout=0.0).to(device)
        else:
            attn_pool = None

        if task.kind == "multiclass":
            num_classes = 5 if task.target == "depression_severity" else 2
            head = nn.Linear(emb_dim, int(num_classes)).to(device)
            loss_fn = nn.CrossEntropyLoss()
        else:
            head = nn.Linear(emb_dim, 1).to(device)
            loss_fn = nn.MSELoss() if task.kind == "regression" else nn.BCEWithLogitsLoss()

        params = list(head.parameters())
        if attn_pool is not None:
            params = list(attn_pool.parameters()) + params
        opt = torch.optim.AdamW(params, lr=lr, weight_decay=weight_decay)

        best_val = float("inf")
        best_state: dict[str, Any] | None = None

        def _unpack_bag_batch(batch: Any) -> tuple[torch.Tensor, torch.Tensor, Optional[tuple[Any, Any]]]:
            if not isinstance(batch, (tuple, list)):
                raise ValueError(f"Unexpected patient bag batch type: {type(batch)}")
            if len(batch) == 2:
                return batch[0], batch[1], None
            if len(batch) == 4:
                return batch[0], batch[1], (batch[2], batch[3])
            raise ValueError(f"Unexpected patient bag batch length: {len(batch)}")

        def _pool_instances(Z: torch.Tensor) -> torch.Tensor:
            # Z: [B, K, D] -> pooled [B, D]
            if attn_pool is not None:
                pooled, _ = attn_pool(Z)
                return pooled
            return Z.mean(dim=1)

        train_batches = len(patient_train_dl)
        val_batches = len(patient_val_dl)
        test_batches = len(patient_test_dl)
        print(
            "[eval_nhanes_labels] patient_mil_progress "
            f"epochs={int(epochs)} train_batches={train_batches} val_batches={val_batches} test_batches={test_batches} "
            f"bag_size={int(getattr(patient_train_dl.dataset, 'bag_size', -1))} "
            f"mil_dataparallel_gpus_effective={mil_dp_effective}"
        )

        for epoch_idx in range(int(epochs)):
            if attn_pool is not None:
                attn_pool.train()
            head.train()
            train_windows_seen = 0
            train_iter = _iter_with_progress(
                patient_train_dl,
                enabled=show_progress_bar,
                total=train_batches if train_batches > 0 else None,
                desc=f"train e{epoch_idx + 1}",
            )
            for batch_idx, batch in enumerate(train_iter, start=1):
                xb, yb, _ = _unpack_bag_batch(batch)
                xb = xb.to(device, non_blocking=True).float()  # [B, K, C, T]
                b, k, c, t = xb.shape
                x_flat = xb.reshape(b * k, c, t)
                train_windows_seen += int(b * k)

                if task.kind == "multiclass":
                    yb_f = yb.to(device, non_blocking=True).long()
                else:
                    yb_f = yb.to(device, non_blocking=True).float()

                # Backbone is typically frozen; keep no_grad for performance.
                with torch.no_grad(), torch.cuda.amp.autocast(enabled=amp):
                    z_flat = _encode_flat(x_flat)
                if not torch.isfinite(z_flat).all():
                    bad = int((~torch.isfinite(z_flat)).sum().item())
                    print(
                        "[eval_nhanes_labels] warning nonfinite_embeddings_train "
                        f"epoch={epoch_idx + 1} batch={batch_idx} count={bad}; applying nan_to_num"
                    )
                    z_flat = torch.nan_to_num(z_flat, nan=0.0, posinf=0.0, neginf=0.0)
                Z = z_flat.view(b, k, -1)

                with torch.cuda.amp.autocast(enabled=amp):
                    pooled = _pool_instances(Z)
                    out = head(pooled)
                    if not torch.isfinite(out).all():
                        bad = int((~torch.isfinite(out)).sum().item())
                        print(
                            "[eval_nhanes_labels] warning nonfinite_logits_train "
                            f"epoch={epoch_idx + 1} batch={batch_idx} count={bad}; applying nan_to_num"
                        )
                        out = torch.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)
                    if task.kind == "multiclass":
                        loss = loss_fn(out, yb_f)
                    else:
                        loss = loss_fn(out.squeeze(-1), yb_f)

                if not torch.isfinite(loss):
                    print(
                        "[eval_nhanes_labels] warning nonfinite_loss_train "
                        f"epoch={epoch_idx + 1} batch={batch_idx}; skipping optimizer step"
                    )
                    opt.zero_grad()
                    continue
                opt.zero_grad()
                loss.backward()
                opt.step()
                if batch_idx == 1 or (batch_idx % log_every == 0) or batch_idx == train_batches:
                    print(
                        "[eval_nhanes_labels] patient_mil_train "
                        f"epoch={epoch_idx + 1}/{int(epochs)} "
                        f"batch={batch_idx}/{train_batches} "
                        f"bags={int(batch_idx * b)} windows_encoded~={train_windows_seen} "
                        f"loss={float(loss.detach().item()):.6f}"
                    )

            # val
            if attn_pool is not None:
                attn_pool.eval()
            head.eval()
            vlosses = []
            val_windows_seen = 0
            with torch.no_grad():
                val_iter = _iter_with_progress(
                    patient_val_dl,
                    enabled=show_progress_bar,
                    total=val_batches if val_batches > 0 else None,
                    desc=f"val e{epoch_idx + 1}",
                )
                for batch_idx, batch in enumerate(val_iter, start=1):
                    xb, yb, _ = _unpack_bag_batch(batch)
                    xb = xb.to(device, non_blocking=True).float()
                    b, k, c, t = xb.shape
                    x_flat = xb.reshape(b * k, c, t)
                    val_windows_seen += int(b * k)
                    if task.kind == "multiclass":
                        yb_f = yb.to(device, non_blocking=True).long()
                    else:
                        yb_f = yb.to(device, non_blocking=True).float()

                    with torch.cuda.amp.autocast(enabled=amp):
                        z_flat = _encode_flat(x_flat)
                        if not torch.isfinite(z_flat).all():
                            bad = int((~torch.isfinite(z_flat)).sum().item())
                            print(
                                "[eval_nhanes_labels] warning nonfinite_embeddings_val "
                                f"epoch={epoch_idx + 1} batch={batch_idx} count={bad}; applying nan_to_num"
                            )
                            z_flat = torch.nan_to_num(z_flat, nan=0.0, posinf=0.0, neginf=0.0)
                        Z = z_flat.view(b, k, -1)
                        pooled = _pool_instances(Z)
                        out = head(pooled)
                        if not torch.isfinite(out).all():
                            bad = int((~torch.isfinite(out)).sum().item())
                            print(
                                "[eval_nhanes_labels] warning nonfinite_logits_val "
                                f"epoch={epoch_idx + 1} batch={batch_idx} count={bad}; applying nan_to_num"
                            )
                            out = torch.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)
                        if task.kind == "multiclass":
                            v = float(loss_fn(out, yb_f).item())
                            if np.isfinite(v):
                                vlosses.append(v)
                        else:
                            v = float(loss_fn(out.squeeze(-1), yb_f).item())
                            if np.isfinite(v):
                                vlosses.append(v)
                    if batch_idx == 1 or (batch_idx % log_every == 0) or batch_idx == val_batches:
                        curr_vloss = vlosses[-1] if vlosses else float("nan")
                        print(
                            "[eval_nhanes_labels] patient_mil_val "
                            f"epoch={epoch_idx + 1}/{int(epochs)} "
                            f"batch={batch_idx}/{val_batches} "
                            f"windows_encoded~={val_windows_seen} "
                            f"loss={curr_vloss:.6f}"
                        )

            vloss = float(np.mean(vlosses)) if vlosses else float("inf")
            print(
                "[eval_nhanes_labels] patient_mil_epoch_end "
                f"epoch={epoch_idx + 1}/{int(epochs)} val_loss={vloss:.6f} best_val={best_val:.6f}"
            )
            if vloss < best_val:
                best_val = vloss
                st: dict[str, Any] = {"head": {k: v.detach().cpu().clone() for k, v in head.state_dict().items()}}
                if attn_pool is not None:
                    st["attn"] = {k: v.detach().cpu().clone() for k, v in attn_pool.state_dict().items()}
                best_state = st

        if best_state is not None:
            if attn_pool is not None and "attn" in best_state:
                attn_pool.load_state_dict(best_state["attn"], strict=True)
            head.load_state_dict(best_state["head"], strict=True)

        if attn_pool is not None:
            attn_pool.eval()
        head.eval()
        y_true: list[torch.Tensor] = []
        y_out: list[torch.Tensor] = []
        pooled_rows: list[torch.Tensor] = []
        meta_pid: list[Any] = []
        meta_day: list[Any] = []
        test_windows_seen = 0
        with torch.no_grad():
            test_iter = _iter_with_progress(
                patient_test_dl,
                enabled=show_progress_bar,
                total=test_batches if test_batches > 0 else None,
                desc="test",
            )
            for batch_idx, batch in enumerate(test_iter, start=1):
                xb, yb, meta = _unpack_bag_batch(batch)
                xb = xb.to(device, non_blocking=True).float()
                b, k, c, t = xb.shape
                x_flat = xb.reshape(b * k, c, t)
                test_windows_seen += int(b * k)
                with torch.cuda.amp.autocast(enabled=amp):
                    z_flat = _encode_flat(x_flat)
                    if not torch.isfinite(z_flat).all():
                        z_flat = torch.nan_to_num(z_flat, nan=0.0, posinf=0.0, neginf=0.0)
                    Z = z_flat.view(b, k, -1)
                    pooled = _pool_instances(Z)
                    out = head(pooled)
                    if not torch.isfinite(out).all():
                        out = torch.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)
                y_true.append(yb.detach().cpu())
                y_out.append(out.detach().cpu())
                pooled_rows.append(pooled.detach().cpu())
                if meta is not None:
                    meta_pid.append(meta[0])
                    meta_day.append(meta[1])
                if batch_idx == 1 or (batch_idx % log_every == 0) or batch_idx == test_batches:
                    print(
                        "[eval_nhanes_labels] patient_mil_test "
                        f"batch={batch_idx}/{test_batches} "
                        f"windows_encoded~={test_windows_seen}"
                    )

        yt = torch.cat(y_true, dim=0).numpy()
        yo = torch.cat(y_out, dim=0).numpy()
        pooled_np = torch.cat(pooled_rows, dim=0).numpy()

        has_daily_meta = len(meta_pid) > 0
        use_embedding_subject = has_daily_meta and mil_subject_aggregation == "embedding"

        def _build_result_dict(
            *,
            metrics_primary: Dict[str, Any],
            metrics_daily_out: Dict[str, Any] | None = None,
            bag_lvl: Optional[str] = None,
        ) -> Dict[str, Any]:
            agg_label = (
                f"mil_pool_{patient_mil_pool}"
                + (f"_subject_{mil_subject_aggregation}" if has_daily_meta else "")
            )
            out_d: Dict[str, Any] = {
                "task": task.name,
                "mode": finetune_mode,
                "eval_level": "patient",
                "eval_aggregation": agg_label,
                "patient_mil_pool": patient_mil_pool,
                "mil_dataparallel_gpus": mil_dp_effective,
                "metrics": metrics_primary,
            }
            if has_daily_meta:
                out_d["mil_subject_aggregation"] = mil_subject_aggregation
                if bag_lvl:
                    out_d["bag_level"] = bag_lvl
                if metrics_daily_out is not None:
                    out_d["metrics_daily"] = metrics_daily_out
            return out_d

        def _subject_logits_from_embedding_agg() -> tuple[np.ndarray, np.ndarray]:
            pids_flat = _flatten_meta_pids(meta_pid)
            y_subj, z_subj = _aggregate_by_subject_mean(pooled_np, yt, pids_flat)
            z_t = torch.from_numpy(z_subj).to(device=device, dtype=torch.float32)
            with torch.cuda.amp.autocast(enabled=amp):
                o_t = head(z_t)
            o_np = o_t.detach().cpu().numpy()
            if task.kind != "multiclass":
                o_np = np.reshape(o_np, (-1,))
            return y_subj, o_np

        def _subject_logits_from_mean_day_logits() -> tuple[np.ndarray, np.ndarray]:
            pids_flat = _flatten_meta_pids(meta_pid)
            return _aggregate_by_subject_mean(yo, yt, pids_flat)

        # --- multiclass ---
        if task.kind == "multiclass":
            prob_daily = torch.softmax(torch.tensor(yo), dim=-1).numpy()
            metrics_daily = _metrics_multiclass(yt.astype(int), prob_daily.astype(float))
            metrics_daily["n_test"] = int(len(yt))

            if has_daily_meta:
                if use_embedding_subject:
                    y_subj, o_subj = _subject_logits_from_embedding_agg()
                    prob_subj = torch.softmax(torch.tensor(o_subj), dim=-1).numpy()
                    metrics_subj = _metrics_multiclass(y_subj.astype(int), prob_subj.astype(float))
                    metrics_subj["n_test"] = int(len(y_subj))
                    return _build_result_dict(
                        metrics_primary=metrics_subj,
                        metrics_daily_out=metrics_daily,
                        bag_lvl="day",
                    )
                y_subj, o_subj = _subject_logits_from_mean_day_logits()
                prob_subj = torch.softmax(torch.tensor(o_subj), dim=-1).numpy()
                metrics_subj = _metrics_multiclass(y_subj.astype(int), prob_subj.astype(float))
                metrics_subj["n_test"] = int(len(y_subj))
                return _build_result_dict(
                    metrics_primary=metrics_subj,
                    metrics_daily_out=metrics_daily,
                    bag_lvl="day",
                )

            return _build_result_dict(metrics_primary=metrics_daily)

        # --- regression ---
        if task.kind == "regression":
            metrics_daily = _metrics_regression(yt.astype(float), yo.astype(float))
            metrics_daily["n_test"] = int(len(yt))
            if has_daily_meta:
                if use_embedding_subject:
                    y_subj, o_subj = _subject_logits_from_embedding_agg()
                    metrics_subj = _metrics_regression(y_subj.astype(float), o_subj.astype(float))
                    metrics_subj["n_test"] = int(len(y_subj))
                    return _build_result_dict(
                        metrics_primary=metrics_subj,
                        metrics_daily_out=metrics_daily,
                        bag_lvl="day",
                    )
                y_subj, o_subj = _subject_logits_from_mean_day_logits()
                metrics_subj = _metrics_regression(y_subj.astype(float), o_subj.astype(float))
                metrics_subj["n_test"] = int(len(y_subj))
                return _build_result_dict(
                    metrics_primary=metrics_subj,
                    metrics_daily_out=metrics_daily,
                    bag_lvl="day",
                )
            return _build_result_dict(metrics_primary=metrics_daily)

        # --- binary ---
        prob_daily = 1.0 / (1.0 + np.exp(-yo))
        metrics_daily = _metrics_binary(yt.astype(int), prob_daily.astype(float))
        metrics_daily["n_test"] = int(len(yt))

        if has_daily_meta:
            if use_embedding_subject:
                y_subj, o_subj = _subject_logits_from_embedding_agg()
                prob_subj = 1.0 / (1.0 + np.exp(-np.asarray(o_subj, dtype=float)))
                metrics_subj = _metrics_binary(y_subj.astype(int), prob_subj.astype(float))
                metrics_subj["n_test"] = int(len(y_subj))
                return _build_result_dict(
                    metrics_primary=metrics_subj,
                    metrics_daily_out=metrics_daily,
                    bag_lvl="day",
                )
            y_subj, o_subj = _subject_logits_from_mean_day_logits()
            prob_subj = 1.0 / (1.0 + np.exp(-o_subj))
            metrics_subj = _metrics_binary(y_subj.astype(int), prob_subj.astype(float))
            metrics_subj["n_test"] = int(len(y_subj))
            return _build_result_dict(
                metrics_primary=metrics_subj,
                metrics_daily_out=metrics_daily,
                bag_lvl="day",
            )

        return _build_result_dict(metrics_primary=metrics_daily)

    if finetune_mode == "linear_probe":
        # For NHANES depression + sleep tasks, evaluate at the patient level using
        # MIL-style bags (mean or attention pooling over windows), even when running
        # linear_probe.
        if _should_eval_patient_mil():
            return _run_patient_mil_probe(freeze_backbone=True)

        Ztr, ytr = _encode_embeddings(module, train_dl, device, amp=amp)
        Zv, yv = _encode_embeddings(module, val_dl, device, amp=amp)
        Zte, yte = _encode_embeddings(module, test_dl, device, amp=amp)

        if task.kind == "regression":
            head = _fit_linear_regression_head(
                Ztr, ytr.float(), Zv, yv.float(),
                epochs=epochs, lr=lr, weight_decay=weight_decay, seed=seed, device=device,
            )
            with torch.no_grad():
                yhat = head(Zte.to(device)).squeeze(-1).detach().cpu().numpy()
            yt = yte.detach().cpu().numpy().astype(float)
            metrics = _metrics_regression(yt, yhat)
            metrics["n_test"] = int(len(yt))
            return {"task": task.name, "mode": finetune_mode, "eval_level": "window", "metrics": metrics}

        if task.kind == "binary":
            head = _fit_linear_binary_head(
                Ztr, ytr.long(), Zv, yv.long(),
                epochs=epochs, lr=lr, weight_decay=weight_decay, seed=seed, device=device,
            )
            with torch.no_grad():
                logits = head(Zte.to(device)).squeeze(-1)
                prob = torch.sigmoid(logits).detach().cpu().numpy()
            yt = yte.detach().cpu().numpy().astype(int)
            metrics = _metrics_binary(yt, prob)
            metrics["n_test"] = int(len(yt))
            return {"task": task.name, "mode": finetune_mode, "eval_level": "window", "metrics": metrics}

        # multiclass
        num_classes = 5 if task.target == "depression_severity" else int(len(np.unique(ytr.detach().cpu().numpy())))
        head = _fit_linear_multiclass_head(
            Ztr, ytr.long(), Zv, yv.long(),
            num_classes=num_classes,
            epochs=epochs, lr=lr, weight_decay=weight_decay, seed=seed, device=device,
        )
        with torch.no_grad():
            logits = head(Zte.to(device))
            prob = torch.softmax(logits, dim=-1).detach().cpu().numpy()
        yt = yte.detach().cpu().numpy().astype(int)
        metrics = _metrics_multiclass(yt, prob)
        metrics["n_test"] = int(len(yt))
        return {"task": task.name, "mode": finetune_mode, "eval_level": "window", "metrics": metrics}

    if finetune_mode == "patient_mil":
        # Existing patient-level MIL mode stays as-is (patient-level fit + eval).
        # Reuse the shared implementation.
        return _run_patient_mil_probe(freeze_backbone=True)

    if finetune_mode != "full_finetune":
        raise ValueError(f"Unknown finetune_mode: {finetune_mode}")

    # Full finetune: train backbone + head on raw windows.
    _seed_all(seed)
    module.train()
    for p in module.parameters():
        p.requires_grad = True
    module = module.to(device)

    # Infer embedding dim
    xb0, _ = next(iter(train_dl))
    xb0 = xb0.to(device).float()
    with torch.no_grad():
        z0 = module.encode(xb0)
    emb_dim = int(z0.shape[-1])
    del xb0, z0
    torch.cuda.empty_cache()

    if task.kind == "multiclass":
        num_classes = 5 if task.target == "depression_severity" else 2
        head = nn.Linear(emb_dim, int(num_classes)).to(device)
        loss_fn = nn.CrossEntropyLoss()
    else:
        head = nn.Linear(emb_dim, 1).to(device)
        loss_fn = nn.MSELoss() if task.kind == "regression" else nn.BCEWithLogitsLoss()

    opt = torch.optim.AdamW(list(module.parameters()) + list(head.parameters()), lr=lr, weight_decay=weight_decay)

    best_val = float("inf")
    best_state = None

    for _ in range(int(epochs)):
        module.train()
        head.train()
        for xb, yb in train_dl:
            xb = xb.to(device, non_blocking=True).float()
            if task.kind == "multiclass":
                yb = yb.to(device, non_blocking=True).long()
            else:
                yb = yb.to(device, non_blocking=True).float()

            with torch.cuda.amp.autocast(enabled=amp):
                z = module.encode(xb)
                out = head(z)
                if task.kind == "multiclass":
                    loss = loss_fn(out, yb)
                else:
                    loss = loss_fn(out.squeeze(-1), yb)
            opt.zero_grad()
            loss.backward()
            opt.step()

        # val
        module.eval()
        head.eval()
        vlosses = []
        with torch.no_grad():
            for xb, yb in val_dl:
                xb = xb.to(device, non_blocking=True).float()
                if task.kind == "multiclass":
                    yb = yb.to(device, non_blocking=True).long()
                else:
                    yb = yb.to(device, non_blocking=True).float()
                with torch.cuda.amp.autocast(enabled=amp):
                    z = module.encode(xb)
                    out = head(z)
                    if task.kind == "multiclass":
                        vlosses.append(float(loss_fn(out, yb).item()))
                    else:
                        vlosses.append(float(loss_fn(out.squeeze(-1), yb).item()))
        vloss = float(np.mean(vlosses)) if vlosses else float("inf")
        if vloss < best_val:
            best_val = vloss
            best_state = {
                "module": {k: v.detach().cpu().clone() for k, v in module.state_dict().items()},
                "head": {k: v.detach().cpu().clone() for k, v in head.state_dict().items()},
            }

    if best_state is not None:
        module.load_state_dict(best_state["module"], strict=False)
        head.load_state_dict(best_state["head"], strict=True)

    # For NHANES depression + sleep tasks, evaluate at the patient level using
    # MIL attention pooling (one prediction per patient) on the test split.
    # This keeps other tasks (if enabled) as per-window evaluation.
    if _should_eval_patient_mil():
        return _run_patient_mil_probe(freeze_backbone=True)

    # Otherwise: standard per-window test metrics.
    module.eval()
    head.eval()
    y_true = []
    y_out = []
    with torch.no_grad():
        for xb, yb in test_dl:
            xb = xb.to(device, non_blocking=True).float()
            with torch.cuda.amp.autocast(enabled=amp):
                z = module.encode(xb)
                out = head(z)
            y_true.append(yb.detach().cpu())
            y_out.append(out.detach().cpu())

    yt = torch.cat(y_true, dim=0).numpy()
    yo = torch.cat(y_out, dim=0).numpy()

    if task.kind == "multiclass":
        prob = torch.softmax(torch.tensor(yo), dim=-1).numpy()
        metrics = _metrics_multiclass(yt.astype(int), prob.astype(float))
        metrics["n_test"] = int(len(yt))
        return {"task": task.name, "mode": finetune_mode, "eval_level": "window", "metrics": metrics}

    if task.kind == "regression":
        metrics = _metrics_regression(yt.astype(float), yo.astype(float))
        metrics["n_test"] = int(len(yt))
        return {"task": task.name, "mode": finetune_mode, "eval_level": "window", "metrics": metrics}

    prob = 1.0 / (1.0 + np.exp(-yo))
    metrics = _metrics_binary(yt.astype(int), prob.astype(float))
    metrics["n_test"] = int(len(yt))
    return {"task": task.name, "mode": finetune_mode, "eval_level": "window", "metrics": metrics}


def _silence_eval_warnings_and_noise_logs() -> None:
    """Reduce noisy FutureWarnings / transformer hints / Lightning SLURM hints during eval."""
    if os.environ.get("NHANES_EVAL_VERBOSE_WARNINGS", "").strip().lower() in ("1", "true", "yes"):
        return
    warnings.filterwarnings("ignore", category=FutureWarning)
    warnings.filterwarnings(
        "ignore",
        category=UserWarning,
        module="torch.nn.modules.transformer",
    )
    # Lightning Fabric prints SLURM hints even when running single-process under salloc/sbatch.
    logging.getLogger("lightning_fabric.plugins.environments.slurm").setLevel(logging.ERROR)


def main() -> None:
    _silence_eval_warnings_and_noise_logs()
    # Important for interactive / Jupyter sessions on SLURM allocations.
    _sanitize_slurm_env_for_single_process()

    ap = argparse.ArgumentParser(
        description=(
            "Evaluate NHANES DD labels using patient head-out split (train/val/test). "
            "This script trains using the train split and evaluates on val+test combined."
        )
    )

    ap.add_argument("--data-root", type=str, required=True, help="NHANES patient data root (contains per-patient subdirs).")
    ap.add_argument("--split-csv", type=str, required=True, help="CSV with columns patient_id,split (train/val/test).")
    ap.add_argument(
        "--labels-csv",
        type=str,
        required=False,
        default=None,
        help=(
            "nhanes-dd-labels.csv path (required for non-meds tasks). "
            "For meds_* tasks, labels come from --meds-subjects-json instead."
        ),
    )
    ap.add_argument(
        "--meds-subjects-json",
        type=str,
        default=None,
        help=(
            "Path to nhanes-meds-subjects.json (required when running meds_* tasks). "
            "Used to create binary labels from positive/control subject lists."
        ),
    )
    ap.add_argument(
        "--motion-dataloader-py",
        type=str,
        default=str(Path(__file__).resolve().parents[2] / "motion_dataloader.py"),
        help="Path to motion_dataloader.py (for label helpers).",
    )

    ap.add_argument("--ckpt-path", type=str, default=None, help="Optional checkpoint path to load into the method module.")
    ap.add_argument("--method", type=str, required=True, help="Method name (e.g. simclr, dino, patchtst, selfpab, ar_gru).")
    ap.add_argument("--preset", type=str, default=None, help="Optional preset name under ts_ssl/config/presets/*.yaml")
    ap.add_argument("--repo-root", type=str, default=str(Path(__file__).resolve().parents[2]), help="Repo root.")
    ap.add_argument("--overrides", type=str, nargs="*", default=None, help="Dotlist overrides (e.g. model.params.encoder_name=...).")

    ap.add_argument("--window-sec", type=int, default=30)
    ap.add_argument("--hz", type=float, default=20.0)
    ap.add_argument(
        "--native-hz",
        type=float,
        default=None,
        help="Native sampling rate of the stored data. If unset, defaults to --hz.",
    )
    ap.add_argument("--axes", type=int, default=3)
    ap.add_argument(
        "--patch-len",
        type=int,
        default=None,
        help="Optional override for method.params.patch_len (useful for PatchTST checkpoint compatibility).",
    )
    ap.add_argument(
        "--patch-stride",
        type=int,
        default=None,
        help="Optional override for method.params.stride (useful for PatchTST checkpoint compatibility).",
    )
    ap.add_argument(
        "--concat-files",
        type=int,
        default=1,
        help="Number of consecutive 10-min files to concatenate before windowing (needed for long windows like 2h).",
    )
    ap.add_argument(
        "--file-duration-sec",
        type=int,
        default=600,
        help="Duration of each source file in seconds (NHANES parquet typically 600s).",
    )
    ap.add_argument("--batch-size", type=int, default=256)
    ap.add_argument("--num-workers", type=int, default=4)
    ap.add_argument("--precision", type=str, default="16-mixed")

    ap.add_argument(
        "--prefetch-factor",
        type=int,
        default=4,
        help="DataLoader prefetch_factor (only used when num_workers > 0).",
    )
    ap.add_argument(
        "--persistent-workers",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Enable persistent DataLoader workers (only used when num_workers > 0).",
    )

    ap.add_argument(
        "--finetune-mode",
        type=str,
        choices=["linear_probe", "patient_mil", "full_finetune"],
        default="full_finetune",
        help=(
            "linear_probe: typically window-level head on embeddings (NHANES depression+sleep eval uses patient-level MIL pooling); "
            "patient_mil: patient-level bag-of-windows MIL pooling; "
            "full_finetune: train backbone+head on windows (NHANES depression+sleep eval uses patient-level MIL pooling)"
        ),
    )
    ap.add_argument(
        "--patient-bag-level",
        type=str,
        choices=["patient", "day"],
        default="day",
        help=(
            "How to form patient-level MIL bags: "
            "'patient' samples K windows over the patient's entire time range; "
            "'day' samples K windows per calendar day of wear (default) and forms a subject-level score from days."
        ),
    )
    ap.add_argument(
        "--bag-size",
        type=int,
        default=512,
        help=(
            "Number of windows per bag (K). With --patient-bag-level=patient, this is per-subject bag size. "
            "With --patient-bag-level=day, this is the number of windows randomly drawn per day (default 512)."
        ),
    )
    ap.add_argument(
        "--patient-mil-pool",
        type=str,
        choices=["mean", "attention"],
        default="mean",
        help=(
            "Instance pooling within each bag: 'mean' averages window embeddings (default for disease tasks); "
            "'attention' uses learnable MIL attention over window embeddings."
        ),
    )
    ap.add_argument(
        "--mil-subject-aggregation",
        type=str,
        choices=["embedding", "mean_day_logits"],
        default="embedding",
        help=(
            "When using --patient-bag-level=day, how to form the subject-level score: "
            "'embedding' mean-pools each day's embedding, then mean-pools those per subject, then applies the head once; "
            "'mean_day_logits' mean-pools the per-day head outputs (logits) per subject (legacy)."
        ),
    )
    ap.add_argument(
        "--mil-dataparallel-gpus",
        type=int,
        default=1,
        help=(
            "For patient MIL (linear_probe / patient_mil with meds + depression tasks): "
            "if >1 and CUDA has enough devices, shard backbone.encode over this many GPUs via nn.DataParallel "
            "(splits the flattened window batch). Head/MIL pooling stay on cuda:0. Default 1."
        ),
    )
    ap.add_argument("--epochs", type=int, default=10)
    ap.add_argument(
        "--progress-log-every",
        type=int,
        default=25,
        help=(
            "Emit patient-MIL progress logs every N batches for train/val/test "
            "(also logs first and last batch of each loop)."
        ),
    )
    ap.add_argument(
        "--progress-bar",
        action=argparse.BooleanOptionalAction,
        default=False,
        help=(
            "Show tqdm progress bars for encoding-heavy train/val/test loops in patient-MIL paths. "
            "Falls back to plain logs if tqdm is unavailable."
        ),
    )
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--weight-decay", type=float, default=1e-4)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument(
        "--tensor-cache-root",
        type=str,
        default=None,
        help=(
            "Optional root containing precomputed bag tensors (<label>/<pid>_day*_seed*.pt). "
            "If set, disease/meds patient-level MIL loaders use cache files instead of parquet scanning."
        ),
    )
    ap.add_argument(
        "--tensor-cache-seed",
        type=int,
        default=0,
        help="Seed suffix to load from cache filenames (<pid>_day*_seed<int>.pt).",
    )
    ap.add_argument(
        "--tensor-cache-native-hz",
        type=float,
        default=20.0,
        help="Native Hz of cached tensors (default 20).",
    )
    ap.add_argument(
        "--tensor-cache-window-sec",
        type=int,
        default=60,
        help="Window seconds used in cached tensors before adaptation (default 60).",
    )
    ap.add_argument(
        "--train-neg-patient-ratio",
        type=float,
        default=1.0,
        help=(
            "Train-only subsampling for the 'non-diseased' class (label==0). "
            "Keeps all label!=0 patients; keeps only this fraction of label==0 patients. "
            "Applied after split selection and label filtering."
        ),
    )
    ap.add_argument(
        "--max-train-subjects-per-class",
        type=int,
        default=None,
        help=(
            "If set (e.g. 500), for binary tasks cap the *train* set to at most this many "
            "subjects for label 0 and at most this many for label 1. "
            "Applied after --train-neg-patient-ratio. Val/test are unchanged."
        ),
    )
    ap.add_argument(
        "--tasks",
        type=str,
        nargs="*",
        default=["depression_5cat", "slq060_bin"],
        help=f"Tasks to run. Available: {sorted(TASKS.keys())}",
    )
    ap.add_argument("--out-dir", type=str, required=True, help="Directory to write metrics JSON.")
    ap.add_argument("--depression-threshold", type=float, default=5.0)

    # Heavy subsampling controls (window-level) for interactive runs.
    ap.add_argument("--train-window-ratio", type=float, default=1.0, help="Keep this fraction of train windows.")
    ap.add_argument("--val-window-ratio", type=float, default=1.0, help="Keep this fraction of val windows.")
    ap.add_argument("--test-window-ratio", type=float, default=1.0, help="Keep this fraction of test windows.")

    # Patient-level subsampling (applies before filesystem scan; huge speed lever).
    ap.add_argument("--train-patient-ratio", type=float, default=1.0, help="Keep this fraction of train patients.")
    ap.add_argument("--val-patient-ratio", type=float, default=1.0, help="Keep this fraction of val patients.")
    ap.add_argument("--test-patient-ratio", type=float, default=1.0, help="Keep this fraction of test patients.")

    args = ap.parse_args()

    repo_root = Path(args.repo_root)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Determine which label sources we need based on requested tasks.
    requested = [str(t) for t in (args.tasks or [])]
    missing = [t for t in requested if t not in TASKS]
    if missing:
        raise ValueError(f"Unknown task(s) {missing}. Available: {sorted(TASKS.keys())}")

    need_meds = any(_is_meds_target(TASKS[t].target) for t in requested)
    need_dd_labels = any(not _is_meds_target(TASKS[t].target) for t in requested)

    meds_obj: Dict[str, Any] | None = None
    if need_meds:
        if args.meds_subjects_json is None:
            raise ValueError("--meds-subjects-json is required when running meds_* tasks")
        meds_obj = _load_meds_subjects_json(args.meds_subjects_json)

    motion = _load_motion_dataloader_module(args.motion_dataloader_py)
    labels_df = None
    if need_dd_labels:
        if args.labels_csv is None:
            raise ValueError("--labels-csv is required when running non-meds tasks")
        labels_df = motion.load_nhanes_dd_labels(args.labels_csv)

    device = _device()
    print(f"[eval_nhanes_labels] device={device.type}")

    def _dl_kwargs(*, batch_size: int, shuffle: bool) -> dict[str, Any]:
        kw: dict[str, Any] = {
            "batch_size": int(batch_size),
            "shuffle": bool(shuffle),
            "num_workers": int(args.num_workers),
            "pin_memory": (device.type == "cuda"),
            "drop_last": False,
        }
        if int(args.num_workers) > 0:
            kw["persistent_workers"] = bool(args.persistent_workers)
            kw["prefetch_factor"] = int(args.prefetch_factor)
        return kw

    cfg = _build_cfg_from_method(
        repo_root=repo_root,
        method=str(args.method),
        preset=str(args.preset) if args.preset is not None else None,
        window_sec=int(args.window_sec),
        hz=float(args.hz),
        native_hz=float(args.native_hz) if args.native_hz is not None else float(args.hz),
        axes=int(args.axes),
        precision=str(args.precision),
        overrides=list(args.overrides) if args.overrides else None,
    )
    method_name = str(args.method).lower()
    if method_name in {"patchtst", "ar_transformer", "ar_gru"}:
        cfg.setdefault("method", {})
        cfg["method"].setdefault("params", {})
        if args.patch_len is not None:
            cfg["method"]["params"]["patch_len"] = int(args.patch_len)
        if method_name == "patchtst" and args.patch_stride is not None:
            cfg["method"]["params"]["stride"] = int(args.patch_stride)

    # Ensure method routers can inspect the actual eval checkpoint path before module build.
    # This is required for architecture-compatible dispatch (e.g., AR-Transformer OG checkpoints).
    cfg.setdefault("run", {})
    cfg["run"]["stage"] = "finetune"
    if args.ckpt_path is not None:
        cfg["run"]["ckpt_path"] = str(args.ckpt_path)

    exp = build_experiment(cfg)
    module = exp["module"]
    module = _load_ckpt_into_module(module, args.ckpt_path)
    module = module.to(device)

    # Run each task independently (separate label filtering).
    all_results: Dict[str, Any] = {
        "method": str(args.method),
        "preset": str(args.preset or ""),
        "ckpt_path": str(args.ckpt_path or ""),
        "window_sec": int(args.window_sec),
        "hz": int(args.hz),
        "axes": int(args.axes),
        "finetune_mode": str(args.finetune_mode),
        "epochs": int(args.epochs),
        "lr": float(args.lr),
        "weight_decay": float(args.weight_decay),
        "seed": int(args.seed),
        "train_neg_patient_ratio": float(args.train_neg_patient_ratio),
        "max_train_subjects_per_class": args.max_train_subjects_per_class,
        "mil_dataparallel_gpus_requested": int(args.mil_dataparallel_gpus),
        "tasks": {},
    }

    for tname in args.tasks:
        task = TASKS[tname]
        print(f"\n[eval_nhanes_labels] task={task.name} target={task.target} kind={task.kind}")

        if _is_meds_target(task.target):
            if meds_obj is None:
                raise RuntimeError("meds_obj not loaded but meds task requested")
            if task.kind != "binary":
                raise ValueError(f"Meds targets currently support only binary tasks; got kind={task.kind}")
            label_map = _build_meds_label_map(meds_obj, target=task.target)
        else:
            if labels_df is None:
                raise RuntimeError("labels_df not loaded but non-meds task requested")
            label_map = motion.build_nhanes_label_map(
                labels_df,
                target=task.target,
                depression_threshold=float(args.depression_threshold),
            )
        allowed_all = set(label_map.keys())

        # Read frozen patient split membership so we can apply *train-only* label==0 subsampling.
        split_df = pd.read_csv(args.split_csv)
        if "patient_id" not in split_df.columns or "split" not in split_df.columns:
            raise ValueError("split_csv must have columns [patient_id, split]")
        split_df = split_df.copy()
        split_df["patient_id"] = split_df["patient_id"].astype(str).str.strip()
        split_df["split"] = split_df["split"].astype(str).str.strip().str.lower()
        split_pid_to_split = {
            str(pid): str(sp)
            for pid, sp in zip(split_df["patient_id"].tolist(), split_df["split"].tolist())
        }

        train_ids = [pid for pid in split_df.loc[split_df["split"] == "train", "patient_id"].tolist() if pid in allowed_all]
        val_ids = [pid for pid in split_df.loc[split_df["split"] == "val", "patient_id"].tolist() if pid in allowed_all]
        test_ids = [pid for pid in split_df.loc[split_df["split"] == "test", "patient_id"].tolist() if pid in allowed_all]

        allowed_train = _subsample_train_label0_patient_ids(
            train_ids,
            label_map,
            ratio=float(args.train_neg_patient_ratio),
            seed=int(args.seed) + 999,
        )

        mx = args.max_train_subjects_per_class
        if mx is not None and task.kind == "binary":
            allowed_train = _cap_train_subjects_per_class(
                allowed_train,
                label_map,
                max_per_class=int(mx),
                seed=int(args.seed) + 4242,
            )

        # For val/test we keep all labeled patients by default (full evaluation).
        allowed_val = set(val_ids)
        allowed_test = set(test_ids)

        use_tensor_cache = (
            args.tensor_cache_root is not None
            and (task.target in {"depression_severity", "slq060"} or _is_meds_target(task.target))
        )
        cache_root = Path(args.tensor_cache_root) if args.tensor_cache_root is not None else None
        if use_tensor_cache and cache_root is not None and not cache_root.exists():
            raise FileNotFoundError(f"--tensor-cache-root does not exist: {cache_root}")

        train_base = PatientGroupedAccelWindowDataset(
            data_root=args.data_root,
            split_csv=args.split_csv,
            split="train",
            window_size=int(round(float(args.window_sec) * float(args.hz))),
            stride=int(round(float(args.window_sec) * float(args.hz))),
            hz=float(args.hz),
            native_hz=float(args.native_hz) if args.native_hz is not None else float(args.hz),
            concat_files=int(args.concat_files),
            file_duration_sec=int(args.file_duration_sec),
            axes=int(args.axes),
            return_id=(str(args.finetune_mode) != "patient_mil"),
            seed=int(args.seed),
            patient_subsample_ratio=float(args.train_patient_ratio),
            allowed_patient_ids=allowed_train,
        )
        val_base = PatientGroupedAccelWindowDataset(
            data_root=args.data_root,
            split_csv=args.split_csv,
            split="val",
            window_size=int(round(float(args.window_sec) * float(args.hz))),
            stride=int(round(float(args.window_sec) * float(args.hz))),
            hz=float(args.hz),
            native_hz=float(args.native_hz) if args.native_hz is not None else float(args.hz),
            concat_files=int(args.concat_files),
            file_duration_sec=int(args.file_duration_sec),
            axes=int(args.axes),
            return_id=(str(args.finetune_mode) != "patient_mil"),
            seed=int(args.seed),
            patient_subsample_ratio=float(args.val_patient_ratio),
            allowed_patient_ids=allowed_val,
        )
        test_base = PatientGroupedAccelWindowDataset(
            data_root=args.data_root,
            split_csv=args.split_csv,
            split="test",
            window_size=int(round(float(args.window_sec) * float(args.hz))),
            stride=int(round(float(args.window_sec) * float(args.hz))),
            hz=float(args.hz),
            native_hz=float(args.native_hz) if args.native_hz is not None else float(args.hz),
            concat_files=int(args.concat_files),
            file_duration_sec=int(args.file_duration_sec),
            axes=int(args.axes),
            return_id=(str(args.finetune_mode) != "patient_mil"),
            seed=int(args.seed),
            patient_subsample_ratio=float(args.test_patient_ratio),
            allowed_patient_ids=allowed_test,
        )

        # Evaluate on val+test combined.
        eval_base = CombinedPatientGroupedAccelWindowDataset([val_base, test_base])

        if str(args.finetune_mode) == "patient_mil":
            if str(args.patient_bag_level) == "day":
                train_ds = NhanesDailyPatientBagDataset(
                    train_base,
                    label_map,
                    kind=task.kind,
                    bag_size=int(args.bag_size),
                    seed=int(args.seed) + 1,
                    return_meta=False,
                )
                # Train-only finetuning: do not use val split for model selection.
                val_ds = train_ds
                eval_daily = ConcatDataset(
                    [
                        NhanesDailyPatientBagDataset(
                            val_base,
                            label_map,
                            kind=task.kind,
                            bag_size=int(args.bag_size),
                            seed=int(args.seed) + 3,
                            return_meta=True,
                        ),
                        NhanesDailyPatientBagDataset(
                            test_base,
                            label_map,
                            kind=task.kind,
                            bag_size=int(args.bag_size),
                            seed=int(args.seed) + 5,
                            return_meta=True,
                        ),
                    ]
                )
                test_ds = eval_daily
            else:
                train_ds = NhanesPatientBagDataset(
                    train_base,
                    label_map,
                    kind=task.kind,
                    bag_size=int(args.bag_size),
                    seed=int(args.seed) + 1,
                )
                # Train-only finetuning: do not use val split for model selection.
                val_ds = train_ds
                test_ds = NhanesPatientBagDataset(
                    eval_base,
                    label_map,
                    kind=task.kind,
                    bag_size=int(args.bag_size),
                    seed=int(args.seed) + 3,
                )
        else:
            train_ds = NhanesLabeledWindowDataset(train_base, label_map, kind=task.kind)
            # Train-only finetuning: do not use val split for model selection.
            val_ds = train_ds
            test_ds = NhanesLabeledWindowDataset(eval_base, label_map, kind=task.kind)

            train_ds = _subsample_dataset_windows(train_ds, ratio=float(args.train_window_ratio), seed=int(args.seed) + 1)
            # val_ds is intentionally train_ds; keep val_window_ratio unused.
            test_ds = _subsample_dataset_windows(test_ds, ratio=float(args.test_window_ratio), seed=int(args.seed) + 3)

        train_dl = DataLoader(
            train_ds,
            **_dl_kwargs(
                batch_size=int(args.batch_size),
                shuffle=(str(args.finetune_mode) in ("full_finetune", "patient_mil")),
            ),
        )
        val_dl = DataLoader(
            val_ds,
            **_dl_kwargs(batch_size=int(args.batch_size), shuffle=False),
        )
        test_dl = DataLoader(
            test_ds,
            **_dl_kwargs(batch_size=int(args.batch_size), shuffle=False),
        )

        # Optional patient-bag loaders for patient-level MIL evaluation.
        # Only needed for depression severity (5-class) + sleep disorder (binary).
        patient_train_dl = None
        patient_val_dl = None
        patient_test_dl = None
        if str(args.finetune_mode) == "patient_mil":
            # In patient_mil mode, the primary loaders are already patient-level bags.
            patient_train_dl = train_dl
            patient_val_dl = val_dl
            patient_test_dl = test_dl
        elif task.target in {"depression_severity", "slq060"} or _is_meds_target(task.target):
            if use_tensor_cache and cache_root is not None:
                train_files = _collect_cached_bag_files(
                    cache_root=cache_root,
                    task=task,
                    allowed_patient_ids=allowed_train,
                    split_pid_to_split=split_pid_to_split,
                    split_name="train",
                    cache_seed=int(args.tensor_cache_seed),
                )
                val_files = _collect_cached_bag_files(
                    cache_root=cache_root,
                    task=task,
                    allowed_patient_ids=allowed_val,
                    split_pid_to_split=split_pid_to_split,
                    split_name="val",
                    cache_seed=int(args.tensor_cache_seed),
                )
                test_files = _collect_cached_bag_files(
                    cache_root=cache_root,
                    task=task,
                    allowed_patient_ids=allowed_test,
                    split_pid_to_split=split_pid_to_split,
                    split_name="test",
                    cache_seed=int(args.tensor_cache_seed),
                )
                if not train_files:
                    raise ValueError(f"No cached train bags found for task={task.name} under {cache_root}")
                if not val_files and not test_files:
                    raise ValueError(f"No cached val/test bags found for task={task.name} under {cache_root}")

                print(
                    f"[eval_nhanes_labels] tensor_cache task={task.name} "
                    f"train_days={len(train_files)} val_days={len(val_files)} test_days={len(test_files)} "
                    f"seed={int(args.tensor_cache_seed)} root={cache_root}"
                )

                train_bag_ds = CachedPatientBagDataset(
                    train_files,
                    label_map,
                    kind=task.kind,
                    target_hz=float(args.hz),
                    target_window_sec=int(args.window_sec),
                    cache_native_hz=float(args.tensor_cache_native_hz),
                    cache_window_sec=int(args.tensor_cache_window_sec),
                    axes=int(args.axes),
                    axis_reduce="l2",
                    return_meta=False,
                )
                # Train-only fitting policy remains the same.
                val_bag_ds = train_bag_ds
                test_bag_ds = ConcatDataset(
                    [
                        CachedPatientBagDataset(
                            val_files,
                            label_map,
                            kind=task.kind,
                            target_hz=float(args.hz),
                            target_window_sec=int(args.window_sec),
                            cache_native_hz=float(args.tensor_cache_native_hz),
                            cache_window_sec=int(args.tensor_cache_window_sec),
                            axes=int(args.axes),
                            axis_reduce="l2",
                            return_meta=True,
                        ),
                        CachedPatientBagDataset(
                            test_files,
                            label_map,
                            kind=task.kind,
                            target_hz=float(args.hz),
                            target_window_sec=int(args.window_sec),
                            cache_native_hz=float(args.tensor_cache_native_hz),
                            cache_window_sec=int(args.tensor_cache_window_sec),
                            axes=int(args.axes),
                            axis_reduce="l2",
                            return_meta=True,
                        ),
                    ]
                )

                patient_train_dl = DataLoader(
                    train_bag_ds,
                    **_dl_kwargs(batch_size=max(1, int(args.batch_size) // 8), shuffle=True),
                )
                patient_val_dl = DataLoader(
                    val_bag_ds,
                    **_dl_kwargs(batch_size=max(1, int(args.batch_size) // 8), shuffle=False),
                )
                patient_test_dl = DataLoader(
                    test_bag_ds,
                    **_dl_kwargs(batch_size=max(1, int(args.batch_size) // 8), shuffle=False),
                )
            else:
            # Reuse the already-indexed window datasets and simply drop the patient id.
            # This avoids re-scanning and re-indexing the filesystem a second time.
                train_base_bag = train_base if not bool(train_base.return_id) else _DropReturnIdWrapper(train_base)
                val_base_bag = val_base if not bool(val_base.return_id) else _DropReturnIdWrapper(val_base)
                test_base_bag = test_base if not bool(test_base.return_id) else _DropReturnIdWrapper(test_base)

                if str(args.patient_bag_level) == "day":
                    train_bag_ds = NhanesDailyPatientBagDataset(
                        train_base_bag,
                        label_map,
                        kind=task.kind,
                        bag_size=int(args.bag_size),
                        seed=int(args.seed) + 11,
                        return_meta=False,
                    )
                    # Train-only finetuning: do not use val split for model selection.
                    val_bag_ds = train_bag_ds
                    test_bag_ds = ConcatDataset(
                        [
                            NhanesDailyPatientBagDataset(
                                val_base_bag,
                                label_map,
                                kind=task.kind,
                                bag_size=int(args.bag_size),
                                seed=int(args.seed) + 13,
                                return_meta=True,
                            ),
                            NhanesDailyPatientBagDataset(
                                test_base_bag,
                                label_map,
                                kind=task.kind,
                                bag_size=int(args.bag_size),
                                seed=int(args.seed) + 17,
                                return_meta=True,
                            ),
                        ]
                    )
                else:
                    eval_base_bag = CombinedPatientGroupedAccelWindowDataset([val_base_bag, test_base_bag])

                    train_bag_ds = NhanesPatientBagDataset(
                        train_base_bag,
                        label_map,
                        kind=task.kind,
                        bag_size=int(args.bag_size),
                        seed=int(args.seed) + 11,
                    )
                    # Train-only finetuning: do not use val split for model selection.
                    val_bag_ds = train_bag_ds
                    test_bag_ds = NhanesPatientBagDataset(
                        eval_base_bag,
                        label_map,
                        kind=task.kind,
                        bag_size=int(args.bag_size),
                        seed=int(args.seed) + 13,
                    )

                patient_train_dl = DataLoader(
                    train_bag_ds,
                    **_dl_kwargs(batch_size=max(1, int(args.batch_size) // 8), shuffle=True),
                )
                patient_val_dl = DataLoader(
                    val_bag_ds,
                    **_dl_kwargs(batch_size=max(1, int(args.batch_size) // 8), shuffle=False),
                )
                patient_test_dl = DataLoader(
                    test_bag_ds,
                    **_dl_kwargs(batch_size=max(1, int(args.batch_size) // 8), shuffle=False),
                )

        result = _evaluate_task(
            task=task,
            module=module,
            train_dl=train_dl,
            val_dl=val_dl,
            test_dl=test_dl,
            finetune_mode=str(args.finetune_mode),
            epochs=int(args.epochs),
            lr=float(args.lr),
            weight_decay=float(args.weight_decay),
            seed=int(args.seed),
            device=device,
            precision=str(args.precision),
            patient_train_dl=patient_train_dl,
            patient_val_dl=patient_val_dl,
            patient_test_dl=patient_test_dl,
            patient_mil_pool=str(args.patient_mil_pool),  # type: ignore[arg-type]
            mil_subject_aggregation=str(args.mil_subject_aggregation),  # type: ignore[arg-type]
            mil_dataparallel_gpus=int(args.mil_dataparallel_gpus),
            progress_log_every=int(args.progress_log_every),
            show_progress_bar=bool(args.progress_bar),
        )

        all_results["tasks"][task.name] = result

    out_path = out_dir / "nhanes_label_results.json"
    out_path.write_text(json.dumps(all_results, indent=2))
    print(f"\n[eval_nhanes_labels] Wrote {out_path}")


if __name__ == "__main__":
    main()
