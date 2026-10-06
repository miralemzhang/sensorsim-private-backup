"""Cache frozen OpenAI CLIP ViT-B/32 embeddings for HumanML3D captions."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

import clip
import numpy as np
import torch
from clip.simple_tokenizer import SimpleTokenizer

try:
    from .data import load_captions, read_split_ids
except ImportError:  # direct script execution
    from data import load_captions, read_split_ids

DEFAULT_OUT = Path("/work/nvme/besp/miralemzhang/hml3d_clip_vitb32_text")


def collect_unique_captions() -> tuple[list[str], dict[str, int]]:
    split_counts = {}
    captions: list[str] = []
    seen = set()
    for split in ("train", "val", "test"):
        mapping = load_captions(read_split_ids(split))
        split_counts[split] = sum(len(values) for values in mapping.values())
        for values in mapping.values():
            for caption in values:
                if caption not in seen:
                    seen.add(caption)
                    captions.append(caption)
    return captions, split_counts


def caption_digest(captions: list[str]) -> str:
    payload = "\n".join(captions).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def build_cache(output_dir: Path, batch_size: int, device: str, limit: int | None) -> None:
    captions, split_counts = collect_unique_captions()
    if limit is not None:
        captions = captions[:limit]
    output_dir.mkdir(parents=True, exist_ok=True)
    final_embeddings = output_dir / "embeddings.npy"
    temporary_embeddings = output_dir / f"embeddings.npy.tmp-{os.getpid()}"

    model, _ = clip.load("ViT-B/32", device=device, jit=False)
    model.eval()
    for parameter in model.parameters():
        parameter.requires_grad_(False)

    embeddings = np.lib.format.open_memmap(
        temporary_embeddings,
        mode="w+",
        dtype=np.float32,
        shape=(len(captions), 512),
    )
    with torch.inference_mode():
        for start in range(0, len(captions), batch_size):
            stop = min(start + batch_size, len(captions))
            tokens = clip.tokenize(captions[start:stop], truncate=True).to(device)
            features = model.encode_text(tokens).float().cpu().numpy()
            if features.shape != (stop - start, 512) or not np.isfinite(features).all():
                raise ValueError(f"Invalid CLIP output for rows {start}:{stop}: {features.shape}")
            embeddings[start:stop] = features
            embeddings.flush()
            print(f"encoded {stop}/{len(captions)}", flush=True)
    del embeddings
    os.replace(temporary_embeddings, final_embeddings)

    tokenizer = SimpleTokenizer()
    token_lengths = [len(tokenizer.encode(caption)) + 2 for caption in captions]
    metadata = {
        "model": "OpenAI CLIP ViT-B/32",
        "clip_module": str(Path(clip.__file__).resolve()),
        "dtype": "float32",
        "shape": [len(captions), 512],
        "caption_sha256": caption_digest(captions),
        "split_caption_counts_before_dedup": split_counts,
        "num_unique_captions": len(captions),
        "num_over_context_77": sum(length > 77 for length in token_lengths),
        "max_tokens_including_sot_eot": max(token_lengths),
        "tokenization": "clip.tokenize(..., truncate=True)",
        "captions": captions,
    }
    (output_dir / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")
    verify_cache(output_dir, model=model, device=device)


def verify_cache(
    output_dir: Path,
    *,
    model: torch.nn.Module | None = None,
    device: str | None = None,
) -> None:
    metadata = json.loads((output_dir / "metadata.json").read_text())
    captions = metadata["captions"]
    embeddings = np.load(output_dir / "embeddings.npy", mmap_mode="r")
    if embeddings.shape != (len(captions), 512) or embeddings.dtype != np.float32:
        raise ValueError(f"Invalid cache shape/dtype: {embeddings.shape}, {embeddings.dtype}")
    if not np.isfinite(embeddings).all():
        raise ValueError("Text cache contains non-finite values")
    if caption_digest(captions) != metadata["caption_sha256"]:
        raise ValueError("Caption digest mismatch")

    own_model = model is None
    device = device or ("cuda" if torch.cuda.is_available() else "cpu")
    if own_model:
        model, _ = clip.load("ViT-B/32", device=device, jit=False)
        model.eval()
    sample_indices = sorted(set((0, len(captions) // 2, len(captions) - 1)))
    with torch.inference_mode():
        online = (
            model.encode_text(
                clip.tokenize([captions[index] for index in sample_indices], truncate=True).to(device)
            )
            .float()
            .cpu()
            .numpy()
        )
    cached = np.asarray(embeddings[sample_indices])
    max_abs_error = float(np.max(np.abs(online - cached)))
    if max_abs_error > 1e-5:
        raise ValueError(f"Cached/online CLIP mismatch: max abs error {max_abs_error}")
    print(
        f"verified {len(captions)} embeddings; max_abs_error={max_abs_error}; "
        f"over77={metadata['num_over_context_77']}"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--batch-size", type=int, default=512)
    parser.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    if args.verify_only:
        verify_cache(args.out, device=args.device)
    else:
        build_cache(args.out, args.batch_size, args.device, args.limit)


if __name__ == "__main__":
    main()
