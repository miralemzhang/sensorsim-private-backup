"""HumanML3D retrieval datasets with clip-level draw sampling."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import unicodedata
import zipfile
from pathlib import Path
from typing import Any

import ijson
import numpy as np
import torch
from torch.utils.data import Dataset

HML_ROOT = Path("/projects/besp/miralemzhang/hml3d_data/HumanML3D")
TEXT_ZIP = Path("/projects/besp/miralemzhang/hml3d_tools/HumanML3D/texts.zip")
SIM_ROOT = Path("/work/nvme/besp/miralemzhang/hml3d_data_hml22")
IDENTITY_ROOT = Path("/work/nvme/besp/miralemzhang/hml3d_identity")
DEFAULT_INDEX = SIM_ROOT / "retrieval_train_index.json"
GRAVITY_STANDARD = 9.80665
EXPECTED_SHAPE = (200, 22, 6)
MODALITIES = ("acc", "accgyro")


def read_split_ids(split: str) -> list[str]:
    path = HML_ROOT / f"{split}.txt"
    ids = [line.strip() for line in path.read_text().splitlines() if line.strip()]
    if len(ids) != len(set(ids)):
        raise ValueError(f"Duplicate IDs in {path}")
    return ids


def canonical_clip_id(clip_id: str) -> str:
    return clip_id[1:] if re.fullmatch(r"M\d+", clip_id) else clip_id


def normalize_caption(caption: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", caption).casefold().split())


def load_captions(
    clip_ids: list[str],
    text_zip: Path = TEXT_ZIP,
) -> dict[str, list[str]]:
    output: dict[str, list[str]] = {}
    with zipfile.ZipFile(text_zip) as archive:
        names = set(archive.namelist())
        for clip_id in clip_ids:
            candidates = (f"texts/{clip_id}.txt", f"{clip_id}.txt")
            name = next((item for item in candidates if item in names), None)
            if name is None:
                raise KeyError(f"No caption file for {clip_id} in {text_zip}")
            captions = []
            raw = archive.read(name).decode("utf-8", "ignore")
            for line in raw.splitlines():
                caption = line.strip().split("#", 1)[0].strip()
                if caption:
                    captions.append(caption)
            if not captions:
                raise ValueError(f"No non-empty captions for {clip_id}")
            output[clip_id] = captions
    return output


def _stable_choice(count: int, seed: int, epoch: int, canonical_id: str, purpose: str) -> int:
    if count < 1:
        raise ValueError("Cannot choose from an empty sequence")
    payload = f"{seed}|{epoch}|{canonical_id}|{purpose}".encode()
    value = int.from_bytes(hashlib.sha256(payload).digest()[:8], byteorder="big")
    return value % count


def build_train_index(
    manifest_path: Path = SIM_ROOT / "manifest.json",
    output_path: Path = DEFAULT_INDEX,
) -> dict[str, Any]:
    official_train = read_split_ids("train")
    official_set = set(official_train)
    by_clip: dict[str, dict[int, int]] = {}
    with manifest_path.open("rb") as handle:
        for row in ijson.items(handle, "streams.item"):
            clip_id = str(row["clip_id"])
            if clip_id not in official_set:
                continue
            param_index = int(row["param_index"])
            stream_index = int(row["idx"])
            clip_rows = by_clip.setdefault(clip_id, {})
            if param_index in clip_rows:
                raise ValueError(f"Duplicate param_index={param_index} for {clip_id}")
            clip_rows[param_index] = stream_index

    expected_draws = set(range(30))
    malformed = {
        clip_id: sorted(rows)
        for clip_id, rows in by_clip.items()
        if set(rows) != expected_draws
    }
    if malformed:
        first = next(iter(malformed.items()))
        raise ValueError(f"Clips do not have exactly draws 0..29; first={first}")
    valid_ids = [clip_id for clip_id in official_train if clip_id in by_clip]
    missing_ids = [clip_id for clip_id in official_train if clip_id not in by_clip]
    compact = {
        "manifest": str(manifest_path),
        "official_train_count": len(official_train),
        "valid_train_count": len(valid_ids),
        "draws_per_clip": 30,
        "missing_clip_ids": missing_ids,
        "clips": {
            clip_id: [by_clip[clip_id][draw] for draw in range(30)]
            for clip_id in valid_ids
        },
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(compact, indent=2) + "\n")
    return compact


def load_train_index(path: Path = DEFAULT_INDEX) -> dict[str, Any]:
    data = json.loads(path.read_text())
    if data.get("draws_per_clip") != 30:
        raise ValueError(f"{path} is not a 30-draw index")
    if len(data["clips"]) != data["valid_train_count"]:
        raise ValueError(f"{path} clip count is inconsistent")
    return data


def load_caption_catalog(path: Path) -> tuple[dict[str, int], np.ndarray]:
    metadata_path = path / "metadata.json"
    embedding_path = path / "embeddings.npy"
    metadata = json.loads(metadata_path.read_text())
    captions = metadata["captions"]
    caption_to_index = {caption: index for index, caption in enumerate(captions)}
    if len(caption_to_index) != len(captions):
        raise ValueError(f"Duplicate exact captions in {metadata_path}")
    embeddings = np.load(embedding_path, mmap_mode="r")
    expected = (len(captions), 512)
    if embeddings.shape != expected or embeddings.dtype != np.float32:
        raise ValueError(
            f"Expected text cache {expected} float32, got {embeddings.shape} {embeddings.dtype}"
        )
    return caption_to_index, embeddings


class HMLRetrievalDataset(Dataset):
    """One item per clip; train draw/caption choices are epoch-deterministic."""

    def __init__(
        self,
        split: str,
        modality: str,
        caption_to_index: dict[str, int],
        *,
        seed: int = 1234,
        train_index_path: Path = DEFAULT_INDEX,
        sim_root: Path = SIM_ROOT,
        identity_root: Path = IDENTITY_ROOT,
        limit: int | None = None,
    ):
        if split not in {"train", "val", "test"}:
            raise ValueError(f"Unknown split {split}")
        if modality not in MODALITIES:
            raise ValueError(f"Unknown modality {modality}; expected {MODALITIES}")
        self.split = split
        self.modality = modality
        self.caption_to_index = caption_to_index
        self.seed = int(seed)
        self.sim_root = Path(sim_root)
        self.identity_root = Path(identity_root)
        self.epoch = 0

        if split == "train":
            train_index = load_train_index(train_index_path)
            self.draw_indices: dict[str, list[int]] = train_index["clips"]
            clip_ids = list(self.draw_indices)
        else:
            self.draw_indices = {}
            clip_ids = read_split_ids(split)
        if limit is not None:
            clip_ids = clip_ids[: int(limit)]
        self.clip_ids = clip_ids
        self.captions = load_captions(clip_ids)
        absent = sorted(
            {
                caption
                for captions in self.captions.values()
                for caption in captions
                if caption not in caption_to_index
            }
        )
        if absent:
            raise KeyError(f"{len(absent)} captions absent from text cache; first={absent[:2]}")

    def set_epoch(self, epoch: int) -> None:
        self.epoch = int(epoch)

    def __len__(self) -> int:
        return len(self.clip_ids)

    def choices_for(self, clip_id: str) -> tuple[int | None, int]:
        canonical_id = canonical_clip_id(clip_id)
        if self.split == "train":
            draw_position = _stable_choice(30, self.seed, self.epoch, canonical_id, "draw")
            caption_position = _stable_choice(
                len(self.captions[clip_id]),
                self.seed,
                self.epoch,
                canonical_id,
                "caption",
            )
            return draw_position, caption_position
        return None, 0

    def _load_imu(self, clip_id: str, draw_position: int | None) -> torch.Tensor:
        if self.split == "train":
            if draw_position is None:
                raise ValueError("Train sample requires a draw")
            stream_index = self.draw_indices[clip_id][draw_position]
            path = self.sim_root / "sim" / f"{stream_index}.npy"
        else:
            path = self.identity_root / self.split / f"{clip_id}.npy"
        array = np.load(path)
        if array.shape != EXPECTED_SHAPE:
            raise ValueError(f"{path}: expected {EXPECTED_SHAPE}, got {array.shape}")
        if array.dtype != np.float32 or not np.isfinite(array).all():
            raise ValueError(f"{path}: expected finite float32")
        if self.modality == "acc":
            selected = array[:, :, :3].copy()
            selected /= GRAVITY_STANDARD
        else:
            selected = array.copy()
            selected[:, :, :3] /= GRAVITY_STANDARD
        return torch.from_numpy(selected.transpose(1, 2, 0).copy())

    def __getitem__(self, index: int) -> dict[str, Any]:
        clip_id = self.clip_ids[index]
        draw_position, caption_position = self.choices_for(clip_id)
        caption = self.captions[clip_id][caption_position]
        return {
            "imu": self._load_imu(clip_id, draw_position),
            "clip_id": clip_id,
            "canonical_id": canonical_clip_id(clip_id),
            "caption": caption,
            "caption_norm": normalize_caption(caption),
            "text_index": self.caption_to_index[caption],
            "draw_index": -1 if draw_position is None else draw_position,
            "caption_index": caption_position,
        }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--build-train-index", action="store_true")
    parser.add_argument("--manifest", type=Path, default=SIM_ROOT / "manifest.json")
    parser.add_argument("--output", type=Path, default=DEFAULT_INDEX)
    args = parser.parse_args()
    if not args.build_train_index:
        parser.error("Specify --build-train-index")
    result = build_train_index(args.manifest, args.output)
    print(
        f"Built {args.output}: {result['valid_train_count']} valid, "
        f"{len(result['missing_clip_ids'])} missing"
    )
    print("Missing:", result["missing_clip_ids"])


if __name__ == "__main__":
    main()
