"""Full-gallery, duplicate-aware bidirectional retrieval evaluation."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import json
from pathlib import Path
from typing import Iterable

import nltk
import numpy as np
import torch
import torch.nn.functional as F
from nltk.stem import WordNetLemmatizer
from torch.utils.data import DataLoader

from .data import HMLRetrievalDataset, load_caption_catalog, normalize_caption
from .models import IMURetrievalTower


def build_positive_mask(canonical_ids: list[str], normalized_captions: list[str]) -> torch.Tensor:
    if len(canonical_ids) != len(normalized_captions):
        raise ValueError("ID and caption lists must have the same length")
    size = len(canonical_ids)
    mask = torch.eye(size, dtype=torch.bool)
    by_id: dict[str, list[int]] = {}
    by_caption: dict[str, list[int]] = {}
    for index, (canonical_id, caption) in enumerate(zip(canonical_ids, normalized_captions)):
        by_id.setdefault(canonical_id, []).append(index)
        by_caption.setdefault(caption, []).append(index)
    for groups in (by_id.values(), by_caption.values()):
        for indices in groups:
            if len(indices) > 1:
                selection = torch.tensor(indices)
                mask[selection[:, None], selection[None, :]] = True
    return mask


def ranks_from_embeddings(
    query_embeddings: torch.Tensor,
    gallery_embeddings: torch.Tensor,
    positives: torch.Tensor,
    *,
    chunk_size: int = 256,
    query_indices: Iterable[int] | None = None,
) -> torch.Tensor:
    query = F.normalize(query_embeddings.float(), dim=-1)
    gallery = F.normalize(gallery_embeddings.float(), dim=-1)
    if positives.shape != (len(query), len(gallery)) or positives.dtype != torch.bool:
        raise ValueError(
            f"Positive mask must be bool {(len(query), len(gallery))}, got {positives.shape}"
        )
    selected = (
        torch.arange(len(query), dtype=torch.long)
        if query_indices is None
        else torch.as_tensor(list(query_indices), dtype=torch.long)
    )
    ranks = []
    for start in range(0, len(selected), chunk_size):
        indices = selected[start : start + chunk_size]
        similarities = query[indices] @ gallery.transpose(0, 1)
        # Stable sorting gives deterministic strict ranks when duplicate captions tie exactly.
        order = torch.argsort(similarities, dim=1, descending=True, stable=True)
        ordered_positive = torch.gather(positives[indices], dim=1, index=order)
        if not ordered_positive.any(dim=1).all():
            raise ValueError("A query has no positive in the gallery")
        ranks.append(ordered_positive.to(torch.int64).argmax(dim=1).cpu() + 1)
    return torch.cat(ranks) if ranks else torch.empty(0, dtype=torch.long)


def summarize_ranks(ranks: torch.Tensor) -> dict[str, float]:
    if ranks.numel() == 0:
        raise ValueError("Cannot summarize empty ranks")
    values = ranks.float()
    return {
        "num_queries": int(len(ranks)),
        "R@1": float((values <= 1).float().mean().item() * 100.0),
        "R@5": float((values <= 5).float().mean().item() * 100.0),
        "R@10": float((values <= 10).float().mean().item() * 100.0),
        "R@20": float((values <= 20).float().mean().item() * 100.0),
        "MRR": float((1.0 / values).mean().item()),
        "MedR": float(values.median().item()),
        "MeanR": float(values.mean().item()),
    }


def analytic_random_baseline(positives: torch.Tensor) -> dict[str, float]:
    """Expected best-positive rank under a uniform random gallery permutation."""
    gallery_size = positives.shape[1]
    multiplicities = Counter(int(value) for value in positives.sum(dim=1).tolist())
    mixture = np.zeros(gallery_size, dtype=np.float64)
    num_queries = positives.shape[0]
    for num_positives, query_count in multiplicities.items():
        if not 1 <= num_positives <= gallery_size:
            raise ValueError(f"Invalid positive multiplicity {num_positives}")
        probabilities = np.zeros(gallery_size, dtype=np.float64)
        probability = num_positives / gallery_size
        last_rank = gallery_size - num_positives + 1
        for rank in range(1, last_rank + 1):
            probabilities[rank - 1] = probability
            if rank < last_rank:
                probability *= (gallery_size - rank - num_positives + 1) / (
                    gallery_size - rank
                )
        mixture += probabilities * (query_count / num_queries)
    cumulative = np.cumsum(mixture)
    ranks = np.arange(1, gallery_size + 1, dtype=np.float64)
    return {
        "num_queries": int(num_queries),
        "R@1": float(cumulative[0] * 100.0),
        "R@5": float(cumulative[min(4, gallery_size - 1)] * 100.0),
        "R@10": float(cumulative[min(9, gallery_size - 1)] * 100.0),
        "R@20": float(cumulative[min(19, gallery_size - 1)] * 100.0),
        "MRR": float(np.sum(mixture / ranks)),
        "MedR": float(np.searchsorted(cumulative, 0.5) + 1),
        "MeanR": float(np.sum(mixture * ranks)),
    }


def evaluate_bidirectional(
    imu_embeddings: torch.Tensor,
    text_embeddings: torch.Tensor,
    duplicate_mask: torch.Tensor,
    *,
    chunk_size: int = 256,
    query_indices: Iterable[int] | None = None,
) -> dict[str, dict[str, dict[str, float]]]:
    strict = torch.eye(len(imu_embeddings), dtype=torch.bool)
    output = {}
    for protocol, mask in (("strict", strict), ("duplicate_aware", duplicate_mask)):
        output[protocol] = {
            "imu_to_text": summarize_ranks(
                ranks_from_embeddings(
                    imu_embeddings,
                    text_embeddings,
                    mask,
                    chunk_size=chunk_size,
                    query_indices=query_indices,
                )
            ),
            "text_to_imu": summarize_ranks(
                ranks_from_embeddings(
                    text_embeddings,
                    imu_embeddings,
                    mask.transpose(0, 1),
                    chunk_size=chunk_size,
                    query_indices=query_indices,
                )
            ),
        }
    return output


VERB2CONCEPT = {
    "walk": "walk",
    "stroll": "walk",
    "pace": "walk",
    "run": "run",
    "jog": "jog",
    "stand": "stand",
    "sit": "sit",
    "lie": "lie",
    "lay": "lie",
    "jump": "jump",
    "hop": "jump",
    "leap": "jump",
    "squat": "squat",
    "crouch": "crouch",
    "clap": "clap",
    "wave": "wave",
    "throw": "throw",
    "kick": "kick",
    "punch": "punch",
    "box": "punch",
    "shuffle": "shuffle",
    "point": "point",
}
_LEMMATIZER = WordNetLemmatizer()


def har_like_indices(captions: list[str]) -> tuple[list[int], list[int]]:
    """Match the existing VERB2CONCEPT POS/lemmatization sensitivity split."""
    har_like = []
    non_har_like = []
    for index, caption in enumerate(captions):
        matched = False
        for word, tag in nltk.pos_tag(nltk.word_tokenize(caption.casefold())):
            if tag.startswith("VB") and _LEMMATIZER.lemmatize(word, pos="v") in VERB2CONCEPT:
                matched = True
                break
        target = har_like if matched else non_har_like
        target.append(index)
    return har_like, non_har_like


@torch.inference_mode()
def collect_embeddings(
    model: IMURetrievalTower,
    dataset: HMLRetrievalDataset,
    text_cache: np.ndarray,
    *,
    device: torch.device,
    batch_size: int,
    num_workers: int,
) -> tuple[torch.Tensor, torch.Tensor, list[str], list[str], list[str]]:
    loader = DataLoader(
        dataset,
        batch_size=batch_size,
        shuffle=False,
        drop_last=False,
        num_workers=num_workers,
        pin_memory=True,
    )
    model.eval()
    imu_parts = []
    text_parts = []
    clip_ids: list[str] = []
    canonical_ids: list[str] = []
    captions: list[str] = []
    for batch in loader:
        imu_parts.append(model(batch["imu"].to(device, non_blocking=True)).float().cpu())
        indices = batch["text_index"].numpy()
        text_parts.append(torch.from_numpy(np.asarray(text_cache[indices]).copy()))
        clip_ids.extend(batch["clip_id"])
        canonical_ids.extend(batch["canonical_id"])
        captions.extend(batch["caption"])
    return (
        torch.cat(imu_parts),
        torch.cat(text_parts),
        clip_ids,
        canonical_ids,
        captions,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--backbone", required=True)
    parser.add_argument("--modality", choices=("acc", "accgyro"), required=True)
    parser.add_argument("--split", choices=("val", "test"), default="test")
    parser.add_argument(
        "--text-cache",
        type=Path,
        default=Path("/work/nvme/besp/miralemzhang/hml3d_clip_vitb32_text"),
    )
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--num-workers", type=int, default=10)
    parser.add_argument("--chunk-size", type=int, default=256)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    args = parser.parse_args()

    caption_to_index, text_cache = load_caption_catalog(args.text_cache)
    dataset = HMLRetrievalDataset(
        args.split,
        args.modality,
        caption_to_index,
        limit=args.limit,
    )
    model = IMURetrievalTower(args.backbone, args.modality).to(args.device)
    checkpoint = torch.load(args.checkpoint, map_location="cpu", weights_only=False)
    model.load_state_dict(checkpoint["model"])
    imu, text, clip_ids, canonical_ids, captions = collect_embeddings(
        model,
        dataset,
        text_cache,
        device=torch.device(args.device),
        batch_size=args.batch_size,
        num_workers=args.num_workers,
    )
    normalized_captions = [normalize_caption(caption) for caption in captions]
    duplicate_mask = build_positive_mask(canonical_ids, normalized_captions)
    results = {
        "split": args.split,
        "num_clips": len(clip_ids),
        "full": evaluate_bidirectional(imu, text, duplicate_mask, chunk_size=args.chunk_size),
        "analytic_random_baseline": {
            "strict": analytic_random_baseline(torch.eye(len(imu), dtype=torch.bool)),
            "duplicate_aware": analytic_random_baseline(duplicate_mask),
        },
    }
    har_like, non_har_like = har_like_indices(captions)
    results["har_like"] = evaluate_bidirectional(
        imu, text, duplicate_mask, chunk_size=args.chunk_size, query_indices=har_like
    )
    results["non_har_like"] = evaluate_bidirectional(
        imu, text, duplicate_mask, chunk_size=args.chunk_size, query_indices=non_har_like
    )
    non_mirror = [index for index, clip_id in enumerate(clip_ids) if not clip_id.startswith("M")]
    non_mirror_tensor = torch.tensor(non_mirror, dtype=torch.long)
    non_mirror_mask = duplicate_mask[non_mirror_tensor][:, non_mirror_tensor]
    results["non_mirror_sensitivity"] = evaluate_bidirectional(
        imu[non_mirror_tensor],
        text[non_mirror_tensor],
        non_mirror_mask,
        chunk_size=args.chunk_size,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, indent=2) + "\n")
    csv_rows = []
    for group, group_values in results.items():
        if not isinstance(group_values, dict):
            continue
        for protocol, protocol_values in group_values.items():
            if not isinstance(protocol_values, dict):
                continue
            if all(isinstance(value, (int, float)) for value in protocol_values.values()):
                csv_rows.append({"group": group, "protocol": protocol, **protocol_values})
                continue
            for direction, metrics in protocol_values.items():
                if isinstance(metrics, dict) and all(
                    isinstance(value, (int, float)) for value in metrics.values()
                ):
                    csv_rows.append(
                        {
                            "group": group,
                            "protocol": protocol,
                            "direction": direction,
                            **metrics,
                        }
                    )
    csv_path = args.output.with_suffix(".csv")
    fieldnames = sorted({key for row in csv_rows for key in row})
    with csv_path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(csv_rows)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
