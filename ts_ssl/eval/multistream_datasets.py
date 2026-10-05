"""Project-owned multi-stream dataset factory for joint HAR full finetuning.

This module plugs OUR downstream HAR datasets (real IMU) and OUR WIMUSim/PPDA
simulated IMU into the wrist-pretrained multi-stream pipeline defined in
``ts_ssl.eval.multistream_full_finetune``.

The pipeline contract (see that module and scripts/eval/README.md):

    build_multistream_loaders(cfg) -> {
        "train": DataLoader,   # batches are (x:[B,K,3,200], y:[B])
        "val":   DataLoader,
        "test":  DataLoader,
        "stream_names": [<K sensor-position names>],
        "num_classes": int,
        "class_names": [<num_classes strings>],   # optional
    }

``x`` is **3-axis accelerometer only**, 20 Hz, 10 s windows (T=200), one stream
per sensor placement (K = number of placements of the downstream dataset).

Three experiment modes are supported via ``multistream.dataset.mode``:
    * ``real_only``      : finetune on real train only.
    * ``real_plus_sim``  : real train + ``sim_ratio`` x |real train| simulated
                           samples (10/20/50/100/200% -> 0.1/0.2/0.5/1.0/2.0).
    * ``sim_only``       : finetune on simulated data, evaluate on the real test
                           set (sim->real transfer).

Test split is ALWAYS the real held-out test set, so every mode is comparable.

Data sources (defaults; override in the dataset YAML):
    real: /projects/besp/miralemzhang/UniMTS_orig_eval/UniMTS_data/<DS>/{X,y}_{train,test}.npy
    sim : /projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2/
             sim/<idx>.npy               # each (200, 22, 6) = 200 frames x 22 SMPL nodes x (accel3+gyro3)
             manifest.json               # per-stream {idx, dataset, activity_name, ...}
             splits_clip.json            # clip-level 8:1:1 stream-index split

Per-dataset sensor placement -> raw column block (accel) and SMPL node index are
taken verbatim from the authoritative 22-link eval remap
(UniMTS_22lk/evaluate_all_19lk.py::build_all_X) so the simulated streams read the
SAME physical SMPL node that each real sensor is aligned to during training/eval.

NOTE on units: sim accel and (after the per-dataset scaling below) real accel are
both in m/s^2 (gravity included). ``accel_unit`` rescales the model input:
``g`` divides by 9.80665, ``m/s2`` keeps m/s^2. The correct choice depends on the
preprocessing the wrist checkpoint was pretrained with; expose it as a knob and
confirm against the checkpoint owner.
"""

from __future__ import annotations

import json
import os
import random
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

import numpy as np
import torch
from scipy.signal import resample
from torch.utils.data import DataLoader, Dataset, TensorDataset

G = 9.80665

DEFAULT_REAL_ROOT = "/projects/besp/miralemzhang/UniMTS_orig_eval/UniMTS_data"
DEFAULT_SIM_ROOT = "/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2"


# ---------------------------------------------------------------------------
# Per-dataset specification
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class StreamSpec:
    name: str          # sensor placement name (cosmetic, ordered)
    col: int           # start column of the accel triplet in the raw real X
    node: int          # SMPL-22 node index the sim clip is read at
    accel_scale: float = 1.0  # multiply raw accel to reach m/s^2


@dataclass(frozen=True)
class DatasetSpec:
    name: str
    fs: int                       # native sampling rate of the raw real X
    num_classes: int
    class_names: Tuple[str, ...]
    streams: Tuple[StreamSpec, ...]
    # normalized sim activity_name -> real class index
    sim_label_map: Mapping[str, int] = field(default_factory=dict)


def _norm(s: str) -> str:
    """Normalize an activity name for robust matching."""
    return "".join(ch for ch in str(s).lower() if ch.isalnum())


# realworld: 7 placements, native alphabetical column order; raw accel already m/s^2.
_REALWORLD = DatasetSpec(
    name="realworld",
    fs=50,
    num_classes=8,
    class_names=(
        "lying", "jumping", "standing", "walking",
        "sitting", "climbing down", "climbing up", "running",
    ),
    streams=(
        StreamSpec("chest", 0, 12),
        StreamSpec("forearm", 6, 18),
        StreamSpec("head", 12, 15),
        StreamSpec("shin", 18, 4),
        StreamSpec("thigh", 24, 1),
        StreamSpec("upperarm", 30, 16),
        StreamSpec("waist", 36, 3),
    ),
    sim_label_map={
        _norm("lying"): 0,
        _norm("jumping"): 1,
        _norm("standing"): 2,
        _norm("walking"): 3,
        _norm("sitting"): 4,
        _norm("climbingdown"): 5,
        _norm("climbingup"): 6,
        _norm("running"): 7,
    },
)

# Opp_g (Opportunity locomotion): 5 placements BACK,RUA,RLA,LUA,LLA; milli-g -> m/s^2.
_OPP_G = DatasetSpec(
    name="Opp_g",
    fs=30,
    num_classes=4,
    class_names=("stand", "walk", "sit", "lie"),
    streams=(
        StreamSpec("back", 0, 12, accel_scale=G / 1000.0),
        StreamSpec("rua", 9, 17, accel_scale=G / 1000.0),
        StreamSpec("rla", 18, 19, accel_scale=G / 1000.0),
        StreamSpec("lua", 27, 16, accel_scale=G / 1000.0),
        StreamSpec("lla", 36, 18, accel_scale=G / 1000.0),
    ),
    sim_label_map={
        # PPDA activity_name spellings
        _norm("standing"): 0,
        _norm("walking"): 1,
        _norm("sitting"): 2,
        _norm("lying"): 3,
        # HumanML3D concept labels (from build_hml3d_sim_root.py VERB2CONCEPT)
        _norm("stand"): 0,
        _norm("walk"): 1,
        _norm("sit"): 2,
        _norm("lie"): 3,
    },
)

# har70plus: 2 placements back(lower-back)+thigh(right), 7 classes, raw accel in g.
# Sensor->SMPL node follows the SAME anatomical convention as realworld/Opp_g:
#   trunk-upper(chest/BACK)->Neck(12); waist/lower-back->Spine1(3);
#   thigh->same-side Hip; shin/calf->Knee. har70plus's sensors are the LOWER
#   back and the RIGHT thigh, hence back->Spine1(3), thigh->R_Hip(2).
_HAR70PLUS = DatasetSpec(
    name="har70plus",
    fs=50,
    num_classes=7,
    class_names=(
        "walking", "shuffling", "stairs ascending", "stairs descending",
        "standing", "sitting", "lying",
    ),
    streams=(
        StreamSpec("back", 0, 3, accel_scale=G),    # lower back -> Spine1(3)
        StreamSpec("thigh", 3, 2, accel_scale=G),   # right thigh -> R_Hip(2)
    ),
    sim_label_map={
        # PPDA activity_name spellings
        _norm("walking"): 0,
        _norm("climbingup"): 2,
        _norm("climbingdown"): 3,
        _norm("standing"): 4,
        _norm("sitting"): 5,
        _norm("lying"): 6,
        # HumanML3D concept labels
        _norm("walk"): 0,
        _norm("shuffle"): 1,   # HML3D-only class
        _norm("stand"): 4,
        _norm("sit"): 5,
        _norm("lie"): 6,
    },
)

# Mhealth: 3 placements chest+left-ankle+right-lower-arm, 12 classes, raw accel m/s^2.
# Raw X_train is [N,500,23] in native MHEALTH column order (verified by per-col RMS):
#   0:3   chest accel        3:5  ECG(2)
#   5:8   left-ankle accel   8:11 ankle gyro   11:14 ankle mag
#   14:17 right-lower-arm accel  17:20 arm gyro  20:23 arm mag
# accel triplet magnitudes ~10-12 => already m/s^2 (accel_scale=1.0).
# Sensor->SMPL node follows the same convention as realworld/Opp_g:
#   chest(upper trunk)->Neck(12); ankle->L_Ankle(7); lower-arm/forearm->Elbow(19).
_MHEALTH = DatasetSpec(
    name="Mhealth",
    fs=50,
    num_classes=12,
    class_names=(
        "standing still", "sitting relaxing", "lying down", "walking",
        "climbing stairs", "waist bends forward", "frontal elevation of arms",
        "knees bending crouching", "cycling", "jogging", "running",
        "jump front and back",
    ),
    streams=(
        StreamSpec("chest", 0, 12),      # chest -> Neck(12)
        StreamSpec("ankle", 5, 7),       # left ankle -> L_Ankle(7)
        StreamSpec("arm", 14, 19),       # right lower arm -> R_Elbow(19)
    ),
    sim_label_map={
        # 0 standing still
        _norm("standing"): 0, _norm("stand"): 0,
        # 1 sitting relaxing
        _norm("sitting"): 1, _norm("sit"): 1,
        # 2 lying down
        _norm("lying"): 2, _norm("lie"): 2,
        # 3 walking
        _norm("walking"): 3, _norm("walk"): 3,
        # 4 climbing stairs (Mhealth doesn't split direction -> up+down both map here)
        _norm("climbingup"): 4, _norm("climbingdown"): 4,
        # 5 waist bends forward (PPDA exact)
        _norm("waistbendsforward"): 5,
        # 6 frontal elevation of arms (PPDA exact)
        _norm("armsfrontalelevation"): 6,
        # 7 knees bending crouching
        _norm("kneesbendingcrouching"): 7, _norm("crouch"): 7,
        # 8 cycling (PPDA exact)
        _norm("cycling"): 8,
        # 9 jogging
        _norm("jogging"): 9, _norm("jog"): 9,
        # 10 running
        _norm("running"): 10, _norm("run"): 10,
        # 11 jump front and back (PPDA exact spelling)
        _norm("jumpfrontback"): 11,
    },
)

# UCIHAR: single waist smartphone, 6 classes, raw accel in g (total-accel triplet).
# UniMTS data.py: accel = X[:,6:9] (total accel, g) ; gyro = X[:,3:6] ; fs=50.
# Sensor->SMPL node (our anatomical convention): waist/lower-trunk -> Spine1(3)
#   (same as har70plus lower-back). Single stream (K=1).
_UCIHAR = DatasetSpec(
    name="UCIHAR",
    fs=50,
    num_classes=6,
    class_names=(
        "walk", "walk upstairs", "walk downstairs", "sit", "stand", "lay",
    ),
    streams=(
        StreamSpec("waist", 6, 3, accel_scale=G),   # col6:9 total accel(g) -> Spine1(3)
    ),
    sim_label_map={
        _norm("walking"): 0, _norm("walk"): 0,
        _norm("climbingup"): 1,     # walk upstairs
        _norm("climbingdown"): 2,   # walk downstairs
        _norm("sitting"): 3, _norm("sit"): 3,
        _norm("standing"): 4, _norm("stand"): 4,
        _norm("lying"): 5, _norm("lie"): 5,
    },
)

# w-HAR: single ankle IMU, 7 classes, raw accel in g. UniMTS data.py:
#   accel = X[:,0:3] (g) ; gyro = X[:,3:6] (deg) ; fs=250.
# Sensor->SMPL node: ankle -> L_Ankle(7) (same convention as mhealth ankle).
# NOTE: test split only contains 5/7 classes (stairs up/down absent in test).
_WHAR = DatasetSpec(
    name="w-HAR",
    fs=250,
    num_classes=7,
    class_names=(
        "walk", "sit", "stand", "jump", "lie down", "stairs up", "stairs down",
    ),
    streams=(
        StreamSpec("ankle", 0, 7, accel_scale=G),   # col0:3 accel(g) -> L_Ankle(7)
    ),
    sim_label_map={
        _norm("walking"): 0, _norm("walk"): 0,
        _norm("sitting"): 1, _norm("sit"): 1,
        _norm("standing"): 2, _norm("stand"): 2,
        _norm("jumping"): 3, _norm("jump"): 3,
        _norm("lying"): 4, _norm("lie"): 4,
        _norm("climbingup"): 5,     # stairs up
        _norm("climbingdown"): 6,   # stairs down
    },
)

# Shoaib: 5 placements, 7 classes (only 0-5 present in data; downstairs=6 is sim-only),
# raw accel already m/s^2 (accel_scale=1.0). fs=50.
# Column order (UniMTS data.py + verified empirically via static-gravity axis &
# dynamic gyro energy): 0:6 left pocket ; 6:12 right pocket ; 12:18 right wrist ;
# 18:24 right upper arm ; 24:30 belt.
# Sensor->SMPL node (our anatomical convention, same as opp_g/realworld/har70plus):
#   pocket/thigh->same-side Hip ; wrist->R_Wrist(21) ; upper arm->R_Shoulder(17) ;
#   belt/waist->Spine1(3).
_SHOAIB = DatasetSpec(
    name="Shoaib",
    fs=50,
    num_classes=7,
    class_names=(
        "walking", "standing", "jogging", "sitting", "biking",
        "upstairs", "downstairs",
    ),
    streams=(
        StreamSpec("lpocket", 0, 1),    # left pocket -> L_Hip(1)
        StreamSpec("rpocket", 6, 2),    # right pocket -> R_Hip(2)
        StreamSpec("wrist", 12, 21),    # right wrist -> R_Wrist(21)
        StreamSpec("uarm", 18, 17),     # right upper arm -> R_Shoulder(17)
        StreamSpec("belt", 24, 3),      # belt/waist -> Spine1(3)
    ),
    sim_label_map={
        _norm("walking"): 0, _norm("walk"): 0,
        _norm("standing"): 1, _norm("stand"): 1,
        _norm("jogging"): 2, _norm("jog"): 2,
        _norm("sitting"): 3, _norm("sit"): 3,
        _norm("cycling"): 4,        # biking
        _norm("climbingup"): 5,     # upstairs
        _norm("climbingdown"): 6,   # downstairs
    },
)

DATASET_SPECS: Dict[str, DatasetSpec] = {
    "realworld": _REALWORLD,
    "opp_g": _OPP_G,
    "Opp_g": _OPP_G,
    "har70plus": _HAR70PLUS,
    "Mhealth": _MHEALTH,
    "mhealth": _MHEALTH,
    "UCIHAR": _UCIHAR,
    "ucihar": _UCIHAR,
    "w-HAR": _WHAR,
    "w_HAR": _WHAR,
    "whar": _WHAR,
    "Shoaib": _SHOAIB,
    "shoaib": _SHOAIB,
}


# ---------------------------------------------------------------------------
# Config access
# ---------------------------------------------------------------------------
def _dcfg(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return (cfg.get("multistream", {}) or {}).get("dataset", {}) or {}


def _resample_to_200(x: np.ndarray, fs: int) -> np.ndarray:
    """Resample [N, T, C] from ``fs`` Hz to 20 Hz, then pad/crop to T=200."""
    new_len = int(round(x.shape[1] / fs * 20))
    y = resample(x, new_len, axis=1) if new_len != x.shape[1] else x
    if y.shape[1] < 200:
        pad = 200 - y.shape[1]
        y = np.pad(y, ((0, 0), (0, pad), (0, 0)), mode="wrap")
    return y[:, :200, :]


def _apply_unit(x: np.ndarray, accel_unit: str) -> np.ndarray:
    if accel_unit == "g":
        return x / G
    if accel_unit in ("m/s2", "ms2", "mps2"):
        return x
    raise ValueError(f"Unknown accel_unit={accel_unit!r} (use 'g' or 'm/s2').")


# ---------------------------------------------------------------------------
# Real data
# ---------------------------------------------------------------------------
def _load_real_split(
    spec: DatasetSpec, real_root: str, split: str, accel_unit: str
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Return real (x:[N,K,3,200], y:[N]) for split in {train,test}."""
    d = os.path.join(real_root, spec.name)
    X = np.load(os.path.join(d, f"X_{split}.npy")).astype(np.float64)  # [N, T, C_raw]
    y = np.load(os.path.join(d, f"y_{split}.npy")).astype(np.int64)    # [N]
    N = X.shape[0]

    per_stream = []  # each [N, T, 3]
    for s in spec.streams:
        acc = X[:, :, s.col : s.col + 3] * s.accel_scale
        per_stream.append(acc)
    stacked = np.stack(per_stream, axis=2)  # [N, T, K, 3]
    stacked = np.nan_to_num(stacked)

    K = len(spec.streams)
    flat = stacked.reshape(N, stacked.shape[1], K * 3)
    flat = _resample_to_200(flat, spec.fs)                 # [N, 200, K*3]
    arr = flat.reshape(N, 200, K, 3)
    arr = _apply_unit(arr, accel_unit)
    # -> [N, K, 3, 200]
    x = torch.from_numpy(np.ascontiguousarray(arr.transpose(0, 2, 3, 1))).float()
    return x, torch.from_numpy(y).long()


# ---------------------------------------------------------------------------
# Sim data
# ---------------------------------------------------------------------------
def _sim_pool_for_split(
    spec: DatasetSpec, sim_root: str, split: str
) -> List[Tuple[int, int]]:
    """Return [(sim_idx, class_idx), ...] for sim streams whose activity maps to a
    class of this dataset, restricted to the given clip-split (train/val)."""
    manifest = json.load(open(os.path.join(sim_root, "manifest.json")))
    splits = json.load(open(os.path.join(sim_root, "splits_clip.json")))
    keep_idx = set(int(i) for i in splits[split])
    label_map = spec.sim_label_map
    pool: List[Tuple[int, int]] = []
    for s in manifest["streams"]:
        i = int(s["idx"])
        if i not in keep_idx:
            continue
        if s.get("is_background", False):
            continue
        cls = label_map.get(_norm(s["activity_name"]))
        if cls is None:
            continue
        pool.append((i, cls))
    return pool


def _load_sim_samples(
    spec: DatasetSpec, sim_root: str, pool: List[Tuple[int, int]], accel_unit: str,
    align_R: Optional[np.ndarray] = None,
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Materialize a sim subset into (x:[N,K,3,200], y:[N]).

    ``align_R`` (optional [K,3,3]) rotates each stream's accel triplet from the
    simulated SMPL sensor frame into the real device frame (frame calibration).
    Being a rotation it commutes with the ``accel_unit`` rescale.
    """
    nodes = [s.node for s in spec.streams]
    sim_dir = os.path.join(sim_root, "sim")
    xs = np.empty((len(pool), len(nodes), 3, 200), dtype=np.float32)
    ys = np.empty((len(pool),), dtype=np.int64)
    for row, (idx, cls) in enumerate(pool):
        clip = np.load(os.path.join(sim_dir, f"{idx}.npy"))   # [200, 22, 6]
        clip = np.nan_to_num(clip)
        acc = clip[:, nodes, :3]                              # [200, K, 3]
        if align_R is not None:
            acc = np.einsum("kdc,tkc->tkd", align_R, acc)     # rotate per node
        acc = _apply_unit(acc, accel_unit)
        xs[row] = np.ascontiguousarray(acc.transpose(1, 2, 0))  # [K, 3, 200]
        ys[row] = cls
    return torch.from_numpy(xs).float(), torch.from_numpy(ys).long()


# ---------------------------------------------------------------------------
# Split helper
# ---------------------------------------------------------------------------
def _stratified_val_split(
    y: torch.Tensor, val_frac: float, seed: int
) -> Tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    train_idx, val_idx = [], []
    labels = y.numpy()
    for c in np.unique(labels):
        idx = np.where(labels == c)[0]
        rng.shuffle(idx)
        n_val = max(1, int(round(len(idx) * val_frac))) if len(idx) > 1 else 0
        val_idx.extend(idx[:n_val].tolist())
        train_idx.extend(idx[n_val:].tolist())
    rng.shuffle(train_idx)
    rng.shuffle(val_idx)
    return np.array(train_idx, dtype=np.int64), np.array(val_idx, dtype=np.int64)


def _stratified_subsample(y: torch.Tensor, frac: float, seed: int) -> np.ndarray:
    """Return stratified indices keeping ``frac`` of each class (few-shot real)."""
    rng = np.random.default_rng(seed + 1)  # offset so it differs from the val-split rng
    labels = y.numpy()
    keep = []
    for c in np.unique(labels):
        idx = np.where(labels == c)[0]
        rng.shuffle(idx)
        n_keep = max(1, int(round(len(idx) * frac)))
        keep.extend(idx[:n_keep].tolist())
    rng.shuffle(keep)
    return np.array(keep, dtype=np.int64)


def _kshot_subsample(y: torch.Tensor, k: int, seed: int) -> np.ndarray:
    """Return per-class k-shot indices: keep ``min(k, class_count)`` samples of each
    class (few-shot real by absolute count, not fraction). Classes with fewer than
    ``k`` samples keep all of theirs (e.g. mhealth 'jump' has only 6 -> min(k,6)).
    Reproducible via ``seed`` (same +1 offset as the fraction variants so a given
    seed draws a stable subset; real_only@k and pretrain->k-shot ft share the draw)."""
    rng = np.random.default_rng(seed + 1)
    labels = y.numpy()
    keep: List[int] = []
    for c in np.unique(labels):
        idx = np.where(labels == c)[0]
        rng.shuffle(idx)
        keep.extend(idx[: min(int(k), len(idx))].tolist())
    rng.shuffle(keep)
    return np.array(sorted(int(i) for i in keep), dtype=np.int64)


def _random_subsample(y: torch.Tensor, frac: float, seed: int) -> np.ndarray:
    """Return random (NON-stratified) indices keeping ``frac`` of the whole real
    train pool (few-shot real). Unlike ``_stratified_subsample`` this does NOT
    guarantee every class appears -- rare classes may be dropped entirely. This
    is intentional: it unifies the real few-shot draw with the (uniform-random)
    sim draw so real_only and real+sim share one 'both random' regime, giving a
    weaker/realistic few-shot baseline and letting sim fill dropped classes.
    Reproducible via ``seed`` (same +1 offset as the stratified variant)."""
    rng = np.random.default_rng(seed + 1)
    n = len(y)
    k = max(1, int(round(n * frac)))
    idx = rng.permutation(n)[:k]
    return np.array(sorted(int(i) for i in idx), dtype=np.int64)


def _make_loader(dataset: Dataset, batch_size: int, shuffle: bool, num_workers: int) -> DataLoader:
    return DataLoader(
        dataset,
        batch_size=batch_size,
        shuffle=shuffle,
        num_workers=num_workers,
        pin_memory=torch.cuda.is_available(),
        drop_last=False,
        persistent_workers=bool(num_workers),
    )


# ---------------------------------------------------------------------------
# Multi-source sim helpers (PPDA + HumanML3D joint pool)
# ---------------------------------------------------------------------------
def _load_align_table(fa: Any, spec: DatasetSpec) -> Optional[np.ndarray]:
    """Load a per-node rotation [K,3,3] for this dataset from a frame-align JSON.
    Returns None when ``fa`` is falsy (alignment off)."""
    if not fa:
        return None
    table = json.load(open(str(fa)))
    key = "opp_g" if spec.name in ("Opp_g", "opp_g") else spec.name
    if key not in table:
        raise ValueError(f"sim_frame_align file {fa} has no entry for {key!r}.")
    R = np.asarray(table[key], dtype=np.float64)
    if R.shape != (len(spec.streams), 3, 3):
        raise ValueError(
            f"sim_frame_align[{key}] shape {R.shape}, expected {(len(spec.streams), 3, 3)}."
        )
    return R


def _build_sim_sources(dc: Dict[str, Any], spec: DatasetSpec) -> List[Tuple[str, Optional[np.ndarray]]]:
    """Return an ordered list of sim sources ``[(root, align_R), ...]``.

    Backward compatible: with neither ``sim_sources`` nor ``sim_root_hml`` set this
    yields exactly one PPDA source ``[(sim_root, align_R)]`` so PPDA-only runs are
    byte-for-byte unchanged. A second HumanML3D pool is appended when
    ``sim_root_hml`` (+ optional ``sim_frame_align_hml``) is provided, or an
    arbitrary list can be given via ``sim_sources=[{root,frame_align?}, ...]``.
    """
    explicit = dc.get("sim_sources", None)
    if explicit:
        out: List[Tuple[str, Optional[np.ndarray]]] = []
        for s in explicit:
            out.append((str(s["root"]), _load_align_table(s.get("frame_align"), spec)))
        return out
    root = str(dc.get("sim_root", DEFAULT_SIM_ROOT))
    out = [(root, _load_align_table(dc.get("sim_frame_align"), spec))]
    hml_root = dc.get("sim_root_hml", None)
    if hml_root:
        out.append((str(hml_root), _load_align_table(dc.get("sim_frame_align_hml"), spec)))
    return out


def _combined_sim_pool(
    spec: DatasetSpec, sources: List[Tuple[str, Optional[np.ndarray]]], split: str
) -> List[Tuple[int, int, int]]:
    """Return ``[(src_idx, sim_idx, class_idx), ...]`` across all sim sources."""
    out: List[Tuple[int, int, int]] = []
    for si, (root, _) in enumerate(sources):
        for (idx, cls) in _sim_pool_for_split(spec, root, split):
            out.append((si, idx, cls))
    return out


def _load_sim_multi(
    spec: DatasetSpec, sources: List[Tuple[str, Optional[np.ndarray]]],
    chosen: List[Tuple[int, int, int]], accel_unit: str,
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Materialize source-tagged sim rows, applying each source's own align_R."""
    K = len(spec.streams)
    if not chosen:
        return torch.empty(0, K, 3, 200), torch.empty(0, dtype=torch.long)
    xs, ys = [], []
    for si, (root, R) in enumerate(sources):
        sub = [(idx, cls) for (s, idx, cls) in chosen if s == si]
        if sub:
            x, y = _load_sim_samples(spec, root, sub, accel_unit, R)
            xs.append(x)
            ys.append(y)
    return torch.cat(xs, 0), torch.cat(ys, 0)


def _pool_src_hist(pool: List[Tuple[int, int, int]], n_src: int) -> List[int]:
    h = [0] * n_src
    for (s, _i, _c) in pool:
        h[s] += 1
    return h


# ---------------------------------------------------------------------------
# Public factory
# ---------------------------------------------------------------------------
def build_multistream_loaders(cfg: Dict[str, Any]) -> Dict[str, Any]:
    dc = _dcfg(cfg)
    name = str(dc.get("name", "")).strip()
    if name not in DATASET_SPECS:
        raise ValueError(
            f"multistream.dataset.name must be one of {sorted(set(DATASET_SPECS))}, got {name!r}."
        )
    spec = DATASET_SPECS[name]

    real_root = str(dc.get("real_root", DEFAULT_REAL_ROOT))
    mode = str(dc.get("mode", "real_only")).lower()
    sim_ratio = float(dc.get("sim_ratio", 0.0))
    val_frac = float(dc.get("val_frac", 0.1))
    batch_size = int(dc.get("batch_size", 128))
    num_workers = int(dc.get("num_workers", 4))
    seed = int(dc.get("seed", 0))
    accel_unit = str(dc.get("accel_unit", "g")).lower()
    sim_max_train = dc.get("sim_max_train", None)  # optional cap for sim_only/mix pools
    return_domain = bool(dc.get("return_domain", False))  # emit (x,y,d) train batches (d: real=0/sim=1) for domain-alignment losses
    real_frac = float(dc.get("real_frac", 1.0))  # <1 => few-shot real (keep frac of real train)
    if not (0.0 < real_frac <= 1.0):
        raise ValueError(f"real_frac must be in (0,1], got {real_frac}.")
    # few-shot real subsampling: "stratified" (per-class, default; every class kept)
    # or "random" (uniform over the pool; classes may be dropped -> unified with the
    # random sim draw). Default keeps the original behavior so in-flight jobs that do
    # not set this knob are byte-for-byte unchanged.
    real_sample = str(dc.get("real_sample", "stratified")).lower()
    if real_sample not in ("stratified", "random"):
        raise ValueError(f"real_sample must be 'stratified' or 'random', got {real_sample!r}.")
    # per-class k-shot real (absolute count). Mutually exclusive with real_frac<1.
    # When set, keep min(k, class_count) per class (see _kshot_subsample). Used by the
    # sim-pretrain -> real k-shot finetune matrix; default None keeps old behavior.
    real_shots = dc.get("real_shots", None)
    if real_shots is not None:
        real_shots = int(real_shots)
        if real_shots < 1:
            raise ValueError(f"real_shots must be a positive int, got {real_shots}.")
        if real_frac != 1.0:
            raise ValueError("Set either real_frac (<1) OR real_shots, not both.")

    # Sim sources: one PPDA pool by default; a second HumanML3D pool is appended
    # when sim_root_hml is set. Each source carries its own optional per-node
    # rotation aligning the SIM sensor frame to the real device frame.
    sources = _build_sim_sources(dc, spec)
    n_src = len(sources)

    random.seed(seed)
    np.random.seed(seed)

    # --- real splits (test is always real) ---
    real_train_x, real_train_y = _load_real_split(spec, real_root, "train", accel_unit)
    test_x, test_y = _load_real_split(spec, real_root, "test", accel_unit)
    tr_idx, va_idx = _stratified_val_split(real_train_y, val_frac, seed)

    real_tr_x, real_tr_y = real_train_x[tr_idx], real_train_y[tr_idx]
    real_va_x, real_va_y = real_train_x[va_idx], real_train_y[va_idx]

    # Few-shot real: keep only ``real_frac`` of the real training pool (stratified).
    # N_real_full is the real_only training size, used below to "fill" with sim so
    # that few-shot mixes total the same number of samples as real_only.
    n_real_full = len(real_tr_y)
    if real_shots is not None:
        sub = _kshot_subsample(real_tr_y, real_shots, seed)
        real_tr_x, real_tr_y = real_tr_x[sub], real_tr_y[sub]
    elif real_frac < 1.0:
        if real_sample == "random":
            sub = _random_subsample(real_tr_y, real_frac, seed)
        else:
            sub = _stratified_subsample(real_tr_y, real_frac, seed)
        real_tr_x, real_tr_y = real_tr_x[sub], real_tr_y[sub]

    def _rng_sample(pool: List[Any], k: Optional[int]) -> List[Any]:
        """Sample k items. If k exceeds the pool size, top up with replacement so
        the requested count is honored (needed for large sim_ratio on a small
        per-concept pool). k<len uses uniform sampling without replacement."""
        if k is None or k == len(pool):
            return list(pool)
        if k < len(pool):
            return random.sample(pool, k)
        if not pool:
            return []
        extra = random.choices(pool, k=k - len(pool))
        print(
            f"[multistream_datasets] requested {k} sim > pool {len(pool)}; "
            f"topping up {len(extra)} with replacement.",
            flush=True,
        )
        return list(pool) + extra

    src_info = ""
    if mode == "real_only":
        train_x, train_y = real_tr_x, real_tr_y
        val_x, val_y = real_va_x, real_va_y
        train_d = torch.zeros(len(train_y), dtype=torch.long)  # all real

    elif mode == "real_plus_sim":
        # sim count is measured against the FULL real-train size (n_real_full),
        # not the (possibly few-shot subsampled) |real|. With real_frac=1.0 this
        # is identical to the original ratio*|real| semantics; with real_frac<1
        # it realizes the "sim = X% of the full real set" matrix.
        n_sim = int(round(sim_ratio * n_real_full))
        pool = _combined_sim_pool(spec, sources, "train")
        if sim_max_train is not None:
            pool = pool[: int(sim_max_train)]
        chosen = _rng_sample(pool, n_sim)
        sim_x, sim_y = _load_sim_multi(spec, sources, chosen, accel_unit)
        train_x = torch.cat([real_tr_x, sim_x], dim=0) if len(sim_y) else real_tr_x
        train_y = torch.cat([real_tr_y, sim_y], dim=0) if len(sim_y) else real_tr_y
        train_d = torch.cat([
            torch.zeros(len(real_tr_y), dtype=torch.long),   # real=0
            torch.ones(len(sim_y), dtype=torch.long),         # sim=1
        ]) if len(sim_y) else torch.zeros(len(real_tr_y), dtype=torch.long)
        val_x, val_y = real_va_x, real_va_y  # validation stays real
        ch_hist = _pool_src_hist(chosen, n_src)
        src_info = f" | sim_pool={len(pool)} sim_chosen={len(sim_y)} src_hist={ch_hist}"

    elif mode == "sim_only":
        tr_pool = _combined_sim_pool(spec, sources, "train")
        va_pool = _combined_sim_pool(spec, sources, "val")
        # Default: match the real-training size so sim_only is directly comparable
        # to real_only (avoids a ~30x larger, unbalanced sim training set). An
        # explicit sim_max_train overrides this.
        cap = int(sim_max_train) if sim_max_train is not None else len(real_tr_y)
        tr_pool = _rng_sample(tr_pool, cap)
        va_pool = _rng_sample(va_pool, max(1, cap // 8))
        train_x, train_y = _load_sim_multi(spec, sources, tr_pool, accel_unit)
        val_x, val_y = _load_sim_multi(spec, sources, va_pool, accel_unit)
        train_d = torch.ones(len(train_y), dtype=torch.long)  # all sim
        src_info = f" | src_hist_train={_pool_src_hist(tr_pool, n_src)}"

    else:
        raise ValueError(f"Unknown mode={mode!r} (real_only|real_plus_sim|sim_only).")

    print(
        f"[multistream_datasets] {spec.name} mode={mode} sim_ratio={sim_ratio} "
        f"real_frac={real_frac} real_shots={real_shots} real_sample={real_sample} "
        f"n_src={n_src} K={len(spec.streams)} "
        f"classes={spec.num_classes} | train={len(train_y)} "
        f"(real={int((train_d == 0).sum())} sim={int((train_d == 1).sum())}) "
        f"val={len(val_y)} test={len(test_y)}{src_info}",
        flush=True,
    )

    train_ds = (
        TensorDataset(train_x, train_y, train_d) if return_domain
        else TensorDataset(train_x, train_y)
    )
    return {
        "train": _make_loader(train_ds, batch_size, True, num_workers),
        "val": _make_loader(TensorDataset(val_x, val_y), batch_size, False, num_workers),
        "test": _make_loader(TensorDataset(test_x, test_y), batch_size, False, num_workers),
        "stream_names": [s.name for s in spec.streams],
        "num_classes": spec.num_classes,
        "class_names": list(spec.class_names),
    }
