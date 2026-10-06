"""Two-GPU IMU-to-CLIP contrastive pretraining for HumanML3D."""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
import math
import os
import random
import time
import traceback
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.distributed as dist
import torch.nn as nn
import yaml
from torch.nn.parallel import DistributedDataParallel
from torch.utils.data import DataLoader, DistributedSampler

from .data import HMLRetrievalDataset, load_caption_catalog, normalize_caption
from .evaluate import build_positive_mask, collect_embeddings, evaluate_bidirectional
from .losses import SymmetricMultiPositiveInfoNCE, positive_mask
from .models import IMURetrievalTower, parameter_counts


class RetrievalSystem(nn.Module):
    def __init__(self, backbone: str, modality: str):
        super().__init__()
        self.tower = IMURetrievalTower(backbone, modality)
        self.criterion = SymmetricMultiPositiveInfoNCE(temperature=0.1)

    def forward(
        self,
        imu: torch.Tensor,
        text: torch.Tensor,
        mask: torch.Tensor,
    ) -> tuple[torch.Tensor, dict[str, torch.Tensor]]:
        return self.criterion(self.tower(imu), text, mask)


def initialize_distributed() -> tuple[int, int, int, torch.device]:
    if "RANK" in os.environ:
        os.environ.setdefault("TORCH_NCCL_ASYNC_ERROR_HANDLING", "1")
        dist.init_process_group(backend="nccl")
        rank = dist.get_rank()
        world_size = dist.get_world_size()
        local_rank = int(os.environ["LOCAL_RANK"])
        torch.cuda.set_device(local_rank)
        return rank, world_size, local_rank, torch.device("cuda", local_rank)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    return 0, 1, 0, device


def seed_everything(seed: int, rank: int) -> None:
    effective = int(seed) + rank
    random.seed(effective)
    np.random.seed(effective)
    torch.manual_seed(effective)
    torch.cuda.manual_seed_all(effective)


def rng_state() -> dict[str, Any]:
    return {
        "python": random.getstate(),
        "numpy": np.random.get_state(),
        "torch": torch.get_rng_state(),
        "cuda": torch.cuda.get_rng_state_all() if torch.cuda.is_available() else [],
    }


def restore_rng(state: dict[str, Any]) -> None:
    random.setstate(state["python"])
    np.random.set_state(state["numpy"])
    torch.set_rng_state(state["torch"])
    if torch.cuda.is_available():
        torch.cuda.set_rng_state_all(state["cuda"])


def validate_resume_config(saved: dict, current: dict, world_size: int, rng_states: list) -> None:
    saved_max_epochs = int(saved["training"]["max_epochs"])
    current_max_epochs = int(current["training"]["max_epochs"])
    if current_max_epochs < saved_max_epochs:
        raise ValueError(
            f"Resume may not shorten max_epochs: saved={saved_max_epochs}, "
            f"current={current_max_epochs}"
        )
    saved_comparable = deepcopy(saved)
    current_comparable = deepcopy(current)
    # Extending max_epochs is the intended and only protocol-safe resume change.
    saved_comparable["training"].pop("max_epochs", None)
    current_comparable["training"].pop("max_epochs", None)
    if saved_comparable != current_comparable:
        raise ValueError(
            "Resume config mismatch outside max_epochs.\n"
            f"saved={json.dumps(saved_comparable, sort_keys=True)}\n"
            f"current={json.dumps(current_comparable, sort_keys=True)}"
        )
    if len(rng_states) != world_size:
        raise ValueError(
            f"Checkpoint has {len(rng_states)} rank RNG states, current world_size={world_size}"
        )


def gather_rng_states(local: dict[str, Any], rank: int, world_size: int) -> list[dict] | None:
    if world_size == 1:
        return [local]
    gathered = [None] * world_size if rank == 0 else None
    dist.gather_object(local, gathered, dst=0)
    return gathered


def text_batch(text_cache: np.ndarray, indices: torch.Tensor, device: torch.device) -> torch.Tensor:
    values = np.asarray(text_cache[indices.cpu().numpy()]).copy()
    return torch.from_numpy(values).to(device, non_blocking=True)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def code_sha256(root: Path) -> str:
    digest = hashlib.sha256()
    paths = sorted(
        path
        for pattern in ("*.py", "*.yaml", "*.sbatch")
        for path in root.rglob(pattern)
        if "__pycache__" not in path.parts
    )
    for path in paths:
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def build_provenance(config: dict) -> dict:
    paths = {
        "train_manifest": Path(
            "/work/nvme/besp/miralemzhang/hml3d_data_hml22/manifest.json"
        ),
        "train_index": Path(
            "/work/nvme/besp/miralemzhang/hml3d_data_hml22/retrieval_train_index.json"
        ),
        "identity_val_manifest": Path(
            "/work/nvme/besp/miralemzhang/hml3d_identity/val/manifest.json"
        ),
        "text_cache_metadata": Path(config["data"]["text_cache"]) / "metadata.json",
        "text_cache_embeddings": Path(config["data"]["text_cache"]) / "embeddings.npy",
    }
    return {
        "imu2clip_reference_commit": "6353031682073c605982586ecf241a5087907593",
        "retrieval_code_sha256": code_sha256(Path(__file__).resolve().parent),
        "files": {
            name: {"path": str(path), "sha256": file_sha256(path)}
            for name, path in paths.items()
        },
    }


def gradient_norm(parameters) -> float:
    squared = torch.zeros((), device=next(iter(parameters)).device)
    for parameter in parameters:
        if parameter.grad is not None:
            squared += parameter.grad.detach().float().square().sum()
    return float(squared.sqrt().item())


def save_checkpoint(
    path: Path,
    system: RetrievalSystem,
    optimizer: torch.optim.Optimizer,
    epoch: int,
    best_val_loss: float,
    all_rng_states: list[dict],
    config: dict,
    provenance: dict,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    torch.save(
        {
            "model": system.tower.state_dict(),
            "criterion": system.criterion.state_dict(),
            "optimizer": optimizer.state_dict(),
            "epoch": epoch,
            "best_val_loss": best_val_loss,
            "rng_states": all_rng_states,
            "config": config,
            "provenance": provenance,
        },
        temporary,
    )
    os.replace(temporary, path)


@torch.inference_mode()
def validate_full_gallery(
    system: RetrievalSystem,
    dataset: HMLRetrievalDataset,
    text_cache: np.ndarray,
    device: torch.device,
    batch_size: int,
    num_workers: int,
    chunk_size: int,
) -> tuple[float, dict]:
    imu, text, _, canonical_ids, captions = collect_embeddings(
        system.tower,
        dataset,
        text_cache,
        device=device,
        batch_size=batch_size,
        num_workers=num_workers,
    )
    normalized = [normalize_caption(caption) for caption in captions]
    mask = build_positive_mask(canonical_ids, normalized)
    loss, directions = system.criterion(
        imu.to(device),
        text.to(device),
        mask.to(device),
    )
    metrics = evaluate_bidirectional(imu, text, mask, chunk_size=chunk_size)
    metrics["loss"] = float(loss.item())
    metrics["imu_to_text_loss"] = float(directions["imu_to_text"].item())
    metrics["text_to_imu_loss"] = float(directions["text_to_imu"].item())
    metrics["temperature"] = float(system.criterion.temperature.item())
    return float(loss.item()), metrics


def train(config: dict, output_dir: Path, resume: Path | None) -> None:
    rank, world_size, local_rank, device = initialize_distributed()
    expected_world_size = int(config["training"]["world_size"])
    if world_size != expected_world_size and not config["training"].get("allow_single_process", False):
        raise RuntimeError(f"Expected world_size={expected_world_size}, got {world_size}")
    seed = int(config["training"]["seed"])
    seed_everything(seed, rank)

    caption_to_index, text_cache = load_caption_catalog(Path(config["data"]["text_cache"]))
    provenance_holder = [build_provenance(config) if rank == 0 else None]
    if world_size > 1:
        dist.broadcast_object_list(provenance_holder, src=0)
    provenance = provenance_holder[0]
    train_dataset = HMLRetrievalDataset(
        "train",
        config["model"]["modality"],
        caption_to_index,
        seed=seed,
        limit=config["data"].get("limit_train"),
    )
    val_dataset = HMLRetrievalDataset(
        "val",
        config["model"]["modality"],
        caption_to_index,
        seed=seed,
        limit=config["data"].get("limit_val"),
    )
    sampler = (
        DistributedSampler(
            train_dataset,
            num_replicas=world_size,
            rank=rank,
            shuffle=True,
            seed=seed,
            drop_last=True,
        )
        if world_size > 1
        else None
    )
    loader = DataLoader(
        train_dataset,
        batch_size=int(config["training"]["batch_size_per_gpu"]),
        sampler=sampler,
        shuffle=sampler is None,
        drop_last=True,
        num_workers=int(config["training"]["num_workers"]),
        pin_memory=True,
        persistent_workers=False,
    )

    system = RetrievalSystem(config["model"]["backbone"], config["model"]["modality"]).to(device)
    optimizer = torch.optim.Adam(
        system.parameters(),
        lr=float(config["training"]["learning_rate"]),
        betas=tuple(config["training"]["betas"]),
        eps=float(config["training"]["eps"]),
        weight_decay=float(config["training"]["weight_decay"]),
    )
    start_epoch = 0
    best_val_loss = math.inf
    if resume is not None:
        checkpoint = torch.load(resume, map_location="cpu", weights_only=False)
        validate_resume_config(
            checkpoint["config"],
            config,
            world_size,
            checkpoint["rng_states"],
        )
        if checkpoint.get("provenance") != provenance:
            raise ValueError("Resume data/reference provenance does not match the checkpoint")
        system.tower.load_state_dict(checkpoint["model"])
        system.criterion.load_state_dict(checkpoint["criterion"])
        optimizer.load_state_dict(checkpoint["optimizer"])
        start_epoch = int(checkpoint["epoch"]) + 1
        best_val_loss = float(checkpoint["best_val_loss"])
        restore_rng(checkpoint["rng_states"][rank])

    ddp_system: nn.Module = system
    if world_size > 1:
        ddp_system = DistributedDataParallel(system, device_ids=[local_rank])

    if rank == 0:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "config.yaml").write_text(yaml.safe_dump(config, sort_keys=False))
        (output_dir / "provenance.json").write_text(json.dumps(provenance, indent=2) + "\n")
        counts = parameter_counts(system.tower)
        samples_per_epoch = (
            len(loader)
            * int(config["training"]["batch_size_per_gpu"])
            * world_size
        )
        print(
            f"model={config['model']} parameters={counts} "
            f"train={len(train_dataset)} samples_per_epoch={samples_per_epoch} "
            f"dropped_per_epoch={len(train_dataset) - samples_per_epoch} "
            f"val={len(val_dataset)} world={world_size}",
            flush=True,
        )
    max_epochs = int(config["training"]["max_epochs"])
    max_steps = config["training"].get("max_steps_per_epoch")
    log_path = output_dir / "metrics.jsonl"

    for epoch in range(start_epoch, max_epochs):
        epoch_start = time.time()
        if device.type == "cuda":
            torch.cuda.reset_peak_memory_stats(device)
        train_dataset.set_epoch(epoch)
        if sampler is not None:
            sampler.set_epoch(epoch)
        ddp_system.train()
        running_loss = 0.0
        running_steps = 0
        last_grad_norm = math.nan
        for step, batch in enumerate(loader):
            if max_steps is not None and step >= int(max_steps):
                break
            imu = batch["imu"].to(device, non_blocking=True)
            text = text_batch(text_cache, batch["text_index"], device)
            mask = positive_mask(
                list(batch["canonical_id"]),
                list(batch["caption_norm"]),
                device=device,
            )
            optimizer.zero_grad(set_to_none=True)
            loss, _ = ddp_system(imu, text, mask)
            if not torch.isfinite(loss):
                raise FloatingPointError(f"Non-finite loss at epoch={epoch} step={step}")
            loss.backward()
            last_grad_norm = gradient_norm(list(system.parameters()))
            optimizer.step()
            temperature = float(system.criterion.temperature.detach().item())
            if not math.isfinite(temperature) or temperature <= 1e-6:
                raise FloatingPointError(
                    f"Invalid temperature={temperature} at epoch={epoch} step={step}"
                )
            running_loss += float(loss.detach().item())
            running_steps += 1

        train_stats = torch.tensor(
            [running_loss, running_steps], dtype=torch.float64, device=device
        )
        if world_size > 1:
            dist.all_reduce(train_stats, op=dist.ReduceOp.SUM)
        mean_train_loss = float(train_stats[0].item() / max(train_stats[1].item(), 1))
        peak_memory = torch.tensor(
            torch.cuda.max_memory_allocated(device) if device.type == "cuda" else 0,
            dtype=torch.float64,
            device=device,
        )
        if world_size > 1:
            dist.all_reduce(peak_memory, op=dist.ReduceOp.MAX)

        if world_size > 1:
            dist.barrier()
        record = None
        improved = False
        validation_error = [None]
        if rank == 0:
            try:
                system.eval()
                val_loss, val_metrics = validate_full_gallery(
                    system,
                    val_dataset,
                    text_cache,
                    device,
                    batch_size=int(config["evaluation"]["batch_size"]),
                    num_workers=int(config["evaluation"]["num_workers"]),
                    chunk_size=int(config["evaluation"]["chunk_size"]),
                )
                record = {
                    "epoch": epoch,
                    "train_loss": mean_train_loss,
                    "grad_norm_unclipped": last_grad_norm,
                    "peak_memory_gib": float(peak_memory.item() / (1024**3)),
                    "val": val_metrics,
                    "seconds": time.time() - epoch_start,
                }
                improved = val_loss < best_val_loss
                if improved:
                    best_val_loss = val_loss
            except Exception:
                validation_error[0] = traceback.format_exc()
        if world_size > 1:
            dist.broadcast_object_list(validation_error, src=0)
        if validation_error[0] is not None:
            raise RuntimeError(f"Rank-0 validation failed:\n{validation_error[0]}")
        if world_size > 1:
            dist.barrier()
        # Validation creates DataLoader iterators on rank 0 and advances its RNG.
        # Save each rank's post-validation state so resume matches uninterrupted training.
        all_rng_states = gather_rng_states(rng_state(), rank, world_size)
        checkpoint_error = [None]
        if rank == 0:
            try:
                with log_path.open("a") as handle:
                    handle.write(json.dumps(record) + "\n")
                save_checkpoint(
                    output_dir / "last.pt",
                    system,
                    optimizer,
                    epoch,
                    best_val_loss,
                    all_rng_states,
                    config,
                    provenance,
                )
                if improved:
                    save_checkpoint(
                        output_dir / "best_val_loss.pt",
                        system,
                        optimizer,
                        epoch,
                        best_val_loss,
                        all_rng_states,
                        config,
                        provenance,
                    )
                print(json.dumps(record), flush=True)
            except Exception:
                checkpoint_error[0] = traceback.format_exc()
        if world_size > 1:
            dist.broadcast_object_list(checkpoint_error, src=0)
        if checkpoint_error[0] is not None:
            raise RuntimeError(f"Rank-0 checkpoint/log write failed:\n{checkpoint_error[0]}")
        if world_size > 1:
            dist.barrier()

    if world_size > 1:
        dist.destroy_process_group()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--resume", type=Path)
    parser.add_argument("--max-epochs", type=int)
    parser.add_argument("--max-steps-per-epoch", type=int)
    parser.add_argument("--limit-train", type=int)
    parser.add_argument("--limit-val", type=int)
    parser.add_argument("--backbone", choices=("attend", "tinyhar", "deepconvlstm", "cnn1d", "transformer"))
    parser.add_argument("--modality", choices=("acc", "accgyro"))
    parser.add_argument("--allow-single-process", action="store_true")
    args = parser.parse_args()
    config = yaml.safe_load(args.config.read_text())
    if args.max_epochs is not None:
        config["training"]["max_epochs"] = args.max_epochs
    if args.max_steps_per_epoch is not None:
        config["training"]["max_steps_per_epoch"] = args.max_steps_per_epoch
    if args.limit_train is not None:
        config["data"]["limit_train"] = args.limit_train
    if args.limit_val is not None:
        config["data"]["limit_val"] = args.limit_val
    if args.backbone is not None:
        config["model"]["backbone"] = args.backbone
    if args.modality is not None:
        config["model"]["modality"] = args.modality
    if args.allow_single_process:
        config["training"]["allow_single_process"] = True
    train(config, args.output_dir, args.resume)


if __name__ == "__main__":
    main()
