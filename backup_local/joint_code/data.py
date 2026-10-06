"""CLIPDataset for the PPDA+HML joint pool (dual-root, no flattened sim/).

If data_path/sources.json exists, IMU is loaded from the original PPDA/HML sim/
directories and texts from the cached short-sentence tables. Otherwise this
module falls back to the original hml3d_proto CLIPDataset (single sim/ + aug_texts/).

Eval loaders (load / load_multiple) are imported unchanged from hml3d_proto.
"""
from __future__ import annotations

import importlib.util
import json
import os
import random

import numpy as np
from torch.utils.data import Dataset

_ORIG_DATA = "/projects/besp/miralemzhang/hml3d_proto/train/data.py"
_spec = importlib.util.spec_from_file_location("_hml3d_proto_data", _ORIG_DATA)
_orig = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_orig)
select_samples = _orig.select_samples
load = _orig.load
load_multiple = _orig.load_multiple
load_custom_data = _orig.load_custom_data
_OrigCLIP = _orig.CLIPDataset


def _clip_key(i, offset, draws):
    i = int(i)
    if i < offset:
        return ("ppda", i // draws)
    return ("hml", (i - offset) // draws)


def _group_streams_into_clips(stream_paths, offset, draws):
    """Collapse (npy, lines, idx, dataset) streams into one item per clip.

    Each clip must be exactly `draws` consecutive stream indices. Returns
    (npy_list, lines, first_idx, dataset) with len(npy_list)==draws.
    """
    groups = {}
    order = []
    for npy, lines, i, dataset in stream_paths:
        i = int(i)
        key = _clip_key(i, offset, draws)
        if key not in groups:
            groups[key] = {"npys": {}, "lines": lines, "dataset": dataset}
            order.append(key)
        groups[key]["npys"][i] = npy
    out = []
    for key in order:
        g = groups[key]
        ids = sorted(g["npys"])
        if len(ids) != draws:
            raise ValueError(
                f"clip {key} has {len(ids)} unique draws, expected {draws}"
            )
        if ids != list(range(ids[0], ids[0] + draws)):
            raise ValueError(
                f"clip {key} draws are not consecutive: {ids[0]}..{ids[-1]}"
            )
        npy_list = [g["npys"][j] for j in ids]
        out.append((npy_list, g["lines"], ids[0], g["dataset"]))
    return out


class JointCLIPDataset(Dataset):
    """Dual-root joint pool. paths entries: (npy, lines, new_idx, dataset[, line_i]).

    With random_one_draw=1, npy is a list of 30 draw paths; __getitem__ picks
    one IMU path and one caption line with random.choice each access.
    """

    def __init__(self, args):
        src = json.loads(open(os.path.join(args.data_path, "sources.json")).read())
        offset = int(src["offset_hml"])
        draws = int(src.get("draws", 30))
        ppda_sim = src["ppda_sim"]
        hml_sim = src["hml_sim"]
        ppda_meta = json.loads(open(src["ppda_meta"]).read())
        ppda_texts = json.loads(open(src["ppda_texts"]).read())
        hml_texts = json.loads(open(src["hml_texts"]).read())
        ci2cid = json.loads(open(src["hml_ci2cid"]).read())

        split_file = getattr(args, "split_file", "")
        split = getattr(args, "split", "")
        if not (split_file and split):
            raise ValueError("joint pool CLIPDataset requires --split_file and split=")
        idxs = json.loads(open(split_file).read())[split]

        self.paths = []
        for i in idxs:
            i = int(i)
            if i < offset:
                meta = ppda_meta[str(i)]
                npy = os.path.join(ppda_sim, f"{i}.npy")
                lines = ppda_texts[meta["activity_name"]]
                dataset = meta.get("dataset")
            else:
                old = i - offset
                cid = ci2cid[str(old // draws)]
                npy = os.path.join(hml_sim, f"{old}.npy")
                lines = hml_texts[cid]
                dataset = "hml"
            self.paths.append((npy, lines, i, dataset))

        self.args = args
        self.random_one_draw = bool(getattr(args, "random_one_draw", 0))
        self.n_draws = draws
        if self.random_one_draw:
            n_stream = len(self.paths)
            self.paths = _group_streams_into_clips(self.paths, offset, draws)
            print(
                f"[random_one_draw] split={split} clips={len(self.paths)} "
                f"from {n_stream} streams (draw=random.choice/{draws}, "
                f"text=random.choice)",
                flush=True,
            )

        if args.sample < 1:
            self.paths = random.sample(self.paths, int(len(self.paths) * args.sample))

        self.text_mode = getattr(args, "text_mode", "full")
        self.expanded = bool(getattr(args, "expand_rephrases", 0)) and self.text_mode == "full"
        if self.expanded and self.random_one_draw:
            raise ValueError("random_one_draw=1 is incompatible with expand_rephrases=1")
        if self.expanded:
            expanded = []
            for npy, lines, i, dataset in self.paths:
                for li in range(len(lines)):
                    expanded.append((npy, lines, i, dataset, li))
            self.paths = expanded

        self.mmfit_wrist_only = bool(getattr(args, "mmfit_wrist_only", 1))
        self.MMFIT_WRIST_NODES = np.array([20, 21])
        self._all_nodes = np.arange(22)

    def __len__(self):
        return len(self.paths)

    def __getitem__(self, idx):
        if self.expanded:
            imu_path, lines, k_idx, dataset, line_idx = self.paths[idx]
        elif self.random_one_draw:
            npy_list, lines, k_idx, dataset = self.paths[idx]
            imu_path = random.choice(npy_list)
            line_idx = None
        else:
            imu_path, lines, k_idx, dataset = self.paths[idx]
            line_idx = None

        imu = np.load(imu_path)
        imu[np.isnan(imu)] = 0
        if len(imu) < self.args.padding_size:
            imu = np.pad(imu, ((0, self.args.padding_size - len(imu)), (0, 0), (0, 0)),
                         mode="wrap")
        imu = imu[: self.args.padding_size]

        if self.mmfit_wrist_only and dataset == "mmfit":
            pool = self.MMFIT_WRIST_NODES
        else:
            pool = self._all_nodes
        mask = np.zeros_like(imu)
        k = np.random.randint(1, min(6, len(pool) + 1))
        selected_joints = np.random.choice(pool, k, replace=False)
        mask[:, selected_joints] = 1
        imu = imu.reshape(len(imu), -1)
        mask = mask.reshape(len(mask), -1)

        if self.text_mode == "label":
            # PPDA: first sentence is a short description, not the raw label;
            # label mode is not used by the two joint experiments (text_mode=full).
            text = lines[0]
        elif self.text_mode == "seed":
            text = lines[0]
        elif self.expanded:
            text = lines[line_idx] if line_idx < len(lines) else lines[-1]
        else:
            text = random.choice(lines)

        return {"imu": imu, "text": text, "mask": mask}


def CLIPDataset(args):
    src = os.path.join(getattr(args, "data_path", ""), "sources.json")
    if src and os.path.isfile(src):
        return JointCLIPDataset(args)
    return _OrigCLIP(args)
