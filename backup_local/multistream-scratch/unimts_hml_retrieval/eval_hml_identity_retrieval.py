"""Full-gallery language retrieval of UniMTS checkpoints on HumanML3D identity-test.

Compares the official UniMTS.pth (UniMTS joint order) against our latest 22lk
HumanML3D pretrains (SMPL parts_22lk order) on the same identity IMU + first
native caption. This is instance retrieval (gallery = all test captions), not
the downstream HAR class-name R@k.

Protocol (aligned with the HML IMU2CLIP eval, except text comes from each
ckpt's own CLIP tower rather than a frozen cache):
  - split: official HumanML3D test (4384 clips), identity render (200,22,6)
  - IMU units: m/s^2 as stored (same as UniMTS training / HAR eval)
  - gyro=0, stft=0: keep the 3 acc axes per node
  - caption: first native line of texts/{clip_id}.txt
  - rankings: strict identity + duplicate-aware (mirrors + exact caption dupes)
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
import types
import unicodedata
import zipfile
from collections import Counter
from pathlib import Path

import clip
import numpy as np
import torch
import torch.nn.functional as F

OURS_DIR = Path("/projects/besp/miralemzhang/hml3d_proto/train")
OFFICIAL_DIR = Path("/projects/besp/miralemzhang/UniMTS_orig_eval")
OFFICIAL_CKPT = OFFICIAL_DIR / "checkpoint" / "UniMTS.pth"
REPRO_DIR = Path(
    "/work/nvme/besp/miralemzhang/unimts_official_repro/checkpoint/official_repro"
)
CKPT_ROOT = OURS_DIR / "checkpoint"
IDENTITY_ROOT = Path("/work/nvme/besp/miralemzhang/hml3d_identity")
HML_ROOT = Path("/projects/besp/miralemzhang/hml3d_data/HumanML3D")
TEXT_ZIP = Path("/projects/besp/miralemzhang/hml3d_tools/HumanML3D/texts.zip")
DEFAULT_OUT = Path(
    "/work/hdd/bgbj/miralemzhang/multistream-scratch/unimts_hml_retrieval/out"
)

NUM_NODE = 22
EXPECTED_SHAPE = (200, 22, 6)

# UniMTS node u -> our SMPL index (evaluate_via_official_22lk.UNI2OURS).
# identity npy is SMPL; official ST-GCN expects UniMTS tree order.
UNI2OURS = {
    0: 0, 1: 1, 2: 4, 3: 7, 4: 10, 5: 2, 6: 5, 7: 8, 8: 11, 9: 3, 10: 6, 11: 9,
    12: 12, 13: 15, 14: 13, 15: 16, 16: 18, 17: 20, 18: 14, 19: 17, 20: 19, 21: 21,
}
SMPL_IDX_FOR_UNI_NODE = np.array([UNI2OURS[u] for u in range(NUM_NODE)], dtype=np.int64)

DEFAULT_OURS = [
    "hml_exp0_d1",
    "hml_exp0_d10",
    "hml_exp0_d30",
    "hml_exp1_d1",
    "hml_exp1_d10",
    "hml_exp1_d30",
    "hml_exp2_d1",
    "hml_exp2_d1_ev",
]
# Official Graph / UniMTS joint order (same permute as published UniMTS.pth).
# last.pth is a resume wrapper of epoch_100 and is omitted.
DEFAULT_REPRO = [
    (f"repro_epoch{ep}", REPRO_DIR / f"epoch_{ep}.pth")
    for ep in (10, 20, 30, 40, 50, 60, 70, 80, 90, 100)
] + [
    ("repro_best_loss", REPRO_DIR / "best_loss.pth"),
]
# Joint PPDA+HML 22lk (SMPL order, same Graph as hml3d_proto).
JOINT_DIR = Path("/work/nvme/besp/miralemzhang/joint_code/checkpoint")
JOINT_WHICH = ("best_map", "best_auroc", "best_r1", "best_r10", "best_loss", "last")
DEFAULT_JOINT_TAGS = (
    "joint_random_0901",
    "joint_6x_0901",
    "joint_d1rand_0904",
)
DEFAULT_JOINT = [
    (f"{tag}/{which}", JOINT_DIR / tag / f"{which}.pth")
    for tag in DEFAULT_JOINT_TAGS
    for which in JOINT_WHICH
]


def canonical_clip_id(clip_id: str) -> str:
    return clip_id[1:] if re.fullmatch(r"M\d+", clip_id) else clip_id


def normalize_caption(caption: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", caption).casefold().split())


def read_split_ids(split: str) -> list[str]:
    path = HML_ROOT / f"{split}.txt"
    ids = [line.strip() for line in path.read_text().splitlines() if line.strip()]
    if len(ids) != len(set(ids)):
        raise ValueError(f"Duplicate IDs in {path}")
    return ids


def load_first_captions(clip_ids: list[str]) -> list[str]:
    captions = []
    with zipfile.ZipFile(TEXT_ZIP) as archive:
        names = set(archive.namelist())
        for clip_id in clip_ids:
            name = next(
                (c for c in (f"texts/{clip_id}.txt", f"{clip_id}.txt") if c in names),
                None,
            )
            if name is None:
                raise KeyError(f"No caption file for {clip_id}")
            raw = archive.read(name).decode("utf-8", "ignore")
            first = None
            for line in raw.splitlines():
                cap = line.strip().split("#", 1)[0].strip()
                if cap:
                    first = cap
                    break
            if first is None:
                raise ValueError(f"Empty captions for {clip_id}")
            captions.append(first)
    return captions


def permute_smpl_to_uni(imu: np.ndarray) -> np.ndarray:
    """imu (N, T, 22, C) SMPL -> UniMTS joint order on axis 2."""
    return imu[:, :, SMPL_IDX_FOR_UNI_NODE, :]


def import_contrastive(src_dir: Path):
    """Load ContrastiveModule from src_dir without clobbering a later import.

    contrastive.py does `from model import ST_GCN_18`, so we temporarily bind
    that directory's model.py as sys.modules['model'].
    """
    src_dir = Path(src_dir)
    old_model = sys.modules.get("model")
    old_contr = sys.modules.get("contrastive")
    model_spec = importlib.util.spec_from_file_location("model", src_dir / "model.py")
    model_mod = importlib.util.module_from_spec(model_spec)
    sys.modules["model"] = model_mod
    model_spec.loader.exec_module(model_mod)
    contr_spec = importlib.util.spec_from_file_location(
        "contrastive", src_dir / "contrastive.py"
    )
    contr_mod = importlib.util.module_from_spec(contr_spec)
    sys.modules["contrastive"] = contr_mod
    contr_spec.loader.exec_module(contr_mod)
    cls = contr_mod.ContrastiveModule
    cls._src_model_mod = model_mod
    cls._src_contr_mod = contr_mod
    if old_model is not None:
        sys.modules["model"] = old_model
    else:
        sys.modules.pop("model", None)
    if old_contr is not None:
        sys.modules["contrastive"] = old_contr
    else:
        sys.modules.pop("contrastive", None)
    return cls


def load_state(model, ckpt_path: Path, device: torch.device):
    state = torch.load(ckpt_path, map_location=device, weights_only=False)
    if isinstance(state, dict) and not any(
        str(k).startswith("acc.") or str(k).startswith("transformer") for k in state
    ):
        if "state_dict" in state:
            state = state["state_dict"]
        elif "model" in state:
            state = state["model"]
    model.model.load_state_dict(state)
    model.eval()
    return model


def build_positive_mask(canonical_ids: list[str], normalized_captions: list[str]) -> torch.Tensor:
    size = len(canonical_ids)
    mask = torch.eye(size, dtype=torch.bool)
    by_id: dict[str, list[int]] = {}
    by_caption: dict[str, list[int]] = {}
    for i, (cid, cap) in enumerate(zip(canonical_ids, normalized_captions)):
        by_id.setdefault(cid, []).append(i)
        by_caption.setdefault(cap, []).append(i)
    for groups in (by_id.values(), by_caption.values()):
        for indices in groups:
            if len(indices) > 1:
                sel = torch.tensor(indices)
                mask[sel[:, None], sel[None, :]] = True
    return mask


def ranks_from_embeddings(
    query: torch.Tensor,
    gallery: torch.Tensor,
    positives: torch.Tensor,
    chunk_size: int = 256,
) -> torch.Tensor:
    query = F.normalize(query.float(), dim=-1)
    gallery = F.normalize(gallery.float(), dim=-1)
    ranks = []
    for start in range(0, len(query), chunk_size):
        sim = query[start : start + chunk_size] @ gallery.T
        order = torch.argsort(sim, dim=1, descending=True, stable=True)
        ordered_pos = torch.gather(positives[start : start + chunk_size], 1, order)
        if not ordered_pos.any(dim=1).all():
            raise ValueError("A query has no positive in the gallery")
        ranks.append(ordered_pos.to(torch.int64).argmax(dim=1).cpu() + 1)
    return torch.cat(ranks)


def summarize_ranks(ranks: torch.Tensor) -> dict[str, float]:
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
    gallery_size = positives.shape[1]
    multiplicities = Counter(int(v) for v in positives.sum(dim=1).tolist())
    mixture = np.zeros(gallery_size, dtype=np.float64)
    nq = positives.shape[0]
    for n_pos, qcount in multiplicities.items():
        probs = np.zeros(gallery_size, dtype=np.float64)
        p = n_pos / gallery_size
        last = gallery_size - n_pos + 1
        for rank in range(1, last + 1):
            probs[rank - 1] = p
            if rank < last:
                p *= (gallery_size - rank - n_pos + 1) / (gallery_size - rank)
        mixture += probs * (qcount / nq)
    cumulative = np.cumsum(mixture)
    ranks = np.arange(1, gallery_size + 1, dtype=np.float64)
    return {
        "num_queries": int(nq),
        "R@1": float(cumulative[0] * 100.0),
        "R@5": float(cumulative[min(4, gallery_size - 1)] * 100.0),
        "R@10": float(cumulative[min(9, gallery_size - 1)] * 100.0),
        "R@20": float(cumulative[min(19, gallery_size - 1)] * 100.0),
        "MRR": float(np.sum(mixture / ranks)),
        "MedR": float(np.searchsorted(cumulative, 0.5) + 1),
        "MeanR": float(np.sum(mixture * ranks)),
    }


def evaluate_bidirectional(imu_emb: torch.Tensor, text_emb: torch.Tensor, dup_mask: torch.Tensor):
    strict = torch.eye(len(imu_emb), dtype=torch.bool)
    out = {}
    for name, mask in (("strict", strict), ("duplicate_aware", dup_mask)):
        out[name] = {
            "imu_to_text": summarize_ranks(ranks_from_embeddings(imu_emb, text_emb, mask)),
            "text_to_imu": summarize_ranks(
                ranks_from_embeddings(text_emb, imu_emb, mask.T)
            ),
        }
    return out


@torch.inference_mode()
def encode_imu(model, imu: np.ndarray, device: torch.device, batch_size: int) -> torch.Tensor:
    """imu: (N, T, V, 3) acc-only, already in the model's joint order."""
    parts = []
    n = imu.shape[0]
    for start in range(0, n, batch_size):
        chunk = torch.from_numpy(imu[start : start + batch_size]).to(device)
        x = chunk.permute(0, 3, 1, 2).unsqueeze(-1)
        feat = model.encode_image(x)
        feat = feat / feat.norm(dim=-1, keepdim=True)
        parts.append(feat.float().cpu())
    return torch.cat(parts)


@torch.inference_mode()
def encode_text(model, captions: list[str], device: torch.device, batch_size: int) -> torch.Tensor:
    parts = []
    for start in range(0, len(captions), batch_size):
        tokens = clip.tokenize(captions[start : start + batch_size], truncate=True).to(device)
        feat = model.encode_text(tokens)
        feat = feat / feat.norm(dim=-1, keepdim=True)
        parts.append(feat.float().cpu())
    return torch.cat(parts)


def load_identity_imu(split: str, clip_ids: list[str]) -> np.ndarray:
    root = IDENTITY_ROOT / split
    arrays = []
    for clip_id in clip_ids:
        path = root / f"{clip_id}.npy"
        arr = np.load(path)
        if arr.shape != EXPECTED_SHAPE:
            raise ValueError(f"{path}: expected {EXPECTED_SHAPE}, got {arr.shape}")
        if arr.dtype != np.float32 or not np.isfinite(arr).all():
            raise ValueError(f"{path}: expected finite float32")
        arrays.append(arr)
    return np.stack(arrays, axis=0)


def make_model(cls, device: torch.device):
    args = types.SimpleNamespace(gyro=0, stft=0, stage="pretrain")
    model = cls(args).to(device)
    model.eval()
    return model


def eval_one(
    tag: str,
    ckpt: Path,
    joint_order: str,
    cls,
    imu_smpl_acc: np.ndarray,
    captions: list[str],
    dup_mask: torch.Tensor,
    device: torch.device,
    batch_size: int,
) -> dict:
    print(f"\n=== {tag}  {ckpt}  order={joint_order} ===", flush=True)
    model = make_model(cls, device)
    load_state(model, ckpt, device)
    imu = imu_smpl_acc
    if joint_order == "uni":
        imu = permute_smpl_to_uni(imu)
    elif joint_order != "smpl":
        raise ValueError(joint_order)
    imu_emb = encode_imu(model, imu, device, batch_size)
    text_emb = encode_text(model, captions, device, batch_size)
    results = evaluate_bidirectional(imu_emb, text_emb, dup_mask)
    i2t = results["duplicate_aware"]["imu_to_text"]
    print(
        f"  dup IMU->Text  R@1={i2t['R@1']:.3f}  R@10={i2t['R@10']:.3f}  "
        f"R@20={i2t['R@20']:.3f}  MedR={i2t['MedR']:.1f}  MRR={i2t['MRR']:.4f}",
        flush=True,
    )
    del model
    if device.type == "cuda":
        torch.cuda.empty_cache()
    return {
        "tag": tag,
        "ckpt": str(ckpt),
        "joint_order": joint_order,
        **results,
    }


def fmt_row(tag: str, block: dict) -> str:
    m = block["duplicate_aware"]["imu_to_text"]
    s = block["strict"]["imu_to_text"]
    return (
        f"{tag:22s}  "
        f"{s['R@1']:7.3f} {s['R@10']:7.3f} {s['R@20']:7.3f} {s['MedR']:7.1f}  "
        f"{m['R@1']:7.3f} {m['R@10']:7.3f} {m['R@20']:7.3f} {m['MedR']:7.1f} {m['MRR']:7.4f}"
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=("val", "test"), default="test")
    ap.add_argument("--which", default="best_map")
    ap.add_argument("--tags", nargs="+", default=DEFAULT_OURS)
    ap.add_argument("--official-ckpt", type=Path, default=OFFICIAL_CKPT)
    ap.add_argument("--skip-official", action="store_true")
    ap.add_argument("--skip-ours", action="store_true")
    ap.add_argument("--skip-repro", action="store_true")
    ap.add_argument("--skip-joint", action="store_true")
    ap.add_argument(
        "--joint-tags",
        nargs="+",
        default=None,
        help="joint_code checkpoint tags to eval (default: random/6x/d1rand 0904)",
    )
    ap.add_argument("--batch-size", type=int, default=64)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--output", type=Path, default=None)
    args = ap.parse_args()
    if args.output is None:
        args.output = DEFAULT_OUT / f"hml_identity_{args.split}_retrieval.json"

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    clip_ids = read_split_ids(args.split)
    if args.limit:
        clip_ids = clip_ids[: args.limit]
    print(f"split={args.split} N={len(clip_ids)} device={device}", flush=True)

    captions = load_first_captions(clip_ids)
    canonical_ids = [canonical_clip_id(c) for c in clip_ids]
    norms = [normalize_caption(c) for c in captions]
    dup_mask = build_positive_mask(canonical_ids, norms)
    n_dup = int(dup_mask.sum().item()) - len(clip_ids)
    print(
        f"captions loaded; extra duplicate-aware positives beyond diagonal: {n_dup}",
        flush=True,
    )

    imu_full = load_identity_imu(args.split, clip_ids)
    imu_acc = imu_full[:, :, :, :3]
    print(f"IMU {imu_acc.shape} acc-only, units m/s^2", flush=True)

    ContrastiveOurs = import_contrastive(OURS_DIR)
    ContrastiveOff = import_contrastive(OFFICIAL_DIR)

    jobs = []
    if not args.skip_official:
        jobs.append(("official", args.official_ckpt, "uni", ContrastiveOff))
    if not args.skip_repro:
        for tag, ckpt in DEFAULT_REPRO:
            if not ckpt.exists():
                print(f"[skip] missing {ckpt}", flush=True)
                continue
            jobs.append((tag, ckpt, "uni", ContrastiveOff))
    if not args.skip_joint:
        tags = args.joint_tags or list(DEFAULT_JOINT_TAGS)
        joint_jobs = [
            (f"{tag}/{which}", JOINT_DIR / tag / f"{which}.pth")
            for tag in tags
            for which in JOINT_WHICH
        ]
        for tag, ckpt in joint_jobs:
            if not ckpt.exists():
                print(f"[skip] missing {ckpt}", flush=True)
                continue
            jobs.append((tag, ckpt, "smpl", ContrastiveOurs))
    if not args.skip_ours:
        for tag in args.tags:
            ckpt = CKPT_ROOT / tag / f"{args.which}.pth"
            if not ckpt.exists():
                print(f"[skip] missing {ckpt}", flush=True)
                continue
            jobs.append((tag, ckpt, "smpl", ContrastiveOurs))

    per_ckpt = []
    for tag, ckpt, order, cls in jobs:
        per_ckpt.append(
            eval_one(
                tag,
                ckpt,
                order,
                cls,
                imu_acc,
                captions,
                dup_mask,
                device,
                args.batch_size,
            )
        )

    payload = {
        "split": args.split,
        "num_clips": len(clip_ids),
        "which": args.which,
        "gyro": 0,
        "stft": 0,
        "caption": "first_native",
        "identity_root": str(IDENTITY_ROOT / args.split),
        "analytic_random_baseline": {
            "strict": analytic_random_baseline(torch.eye(len(clip_ids), dtype=torch.bool)),
            "duplicate_aware": analytic_random_baseline(dup_mask),
        },
        "results": per_ckpt,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"\nwrote {args.output}", flush=True)
    print(
        f"{'tag':22s}  {'sR@1':>7s} {'sR@10':>7s} {'sR@20':>7s} {'sMedR':>7s}  "
        f"{'dR@1':>7s} {'dR@10':>7s} {'dR@20':>7s} {'dMedR':>7s} {'dMRR':>7s}",
        flush=True,
    )
    rnd = payload["analytic_random_baseline"]
    print(
        f"{'random_strict':22s}  {rnd['strict']['R@1']:7.3f} {rnd['strict']['R@10']:7.3f} "
        f"{rnd['strict']['R@20']:7.3f} {rnd['strict']['MedR']:7.1f}",
        flush=True,
    )
    print(
        f"{'random_dup':22s}  {'':>7s} {'':>7s} {'':>7s} {'':>7s}  "
        f"{rnd['duplicate_aware']['R@1']:7.3f} {rnd['duplicate_aware']['R@10']:7.3f} "
        f"{rnd['duplicate_aware']['R@20']:7.3f} {rnd['duplicate_aware']['MedR']:7.1f} "
        f"{rnd['duplicate_aware']['MRR']:7.4f}",
        flush=True,
    )
    for block in per_ckpt:
        print(fmt_row(block["tag"], block), flush=True)


if __name__ == "__main__":
    main()
