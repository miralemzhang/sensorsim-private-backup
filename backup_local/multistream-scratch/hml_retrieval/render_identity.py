"""Render deterministic identity-parameter HumanML3D IMU with WIMUSim."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import traceback
from pathlib import Path
from typing import Iterable

import numpy as np
import torch

PIPELINE_ROOT = Path("/projects/besp/miralemzhang/hml3d_proto/pipeline")
SENSORSIM_ROOT = Path("/projects/besp/miralemzhang/SensorSim")
HML_TOOLS_ROOT = Path("/projects/besp/miralemzhang/hml3d_tools")
HML_DATA_ROOT = Path("/projects/besp/miralemzhang/hml3d_data/HumanML3D")
JOINTS_ROOT = HML_DATA_ROOT / "new_joints"
DEFAULT_OUT = Path("/work/nvme/besp/miralemzhang/hml3d_identity")

for _path in (PIPELINE_ROOT, SENSORSIM_ROOT, HML_TOOLS_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
os.environ.setdefault("PPDA_BANK_NAME", "unified22")

import hml_common as hml  # noqa: E402
from engines.wimusim.ppda import parts_22lk as parts  # noqa: E402
from engines.wimusim.ppda.index import Segment  # noqa: E402
from engines.wimusim.ppda.loader import PPDAParams, install_import_guards  # noqa: E402
from hml_generator22 import HML22Engine  # noqa: E402

install_import_guards()

IDENTITY_PARAMS = {
    "body_scale": 1.0,
    "custom_B_overrides": {},
    "placement_perturbation_m": 0.0,
    "placement_perturbation_deg": 0.0,
    "loose_strap": False,
    "acc_sigma": 0.0,
    "gyro_sigma": 0.0,
    "acc_bias": 0.0,
    "gyro_bias": 0.0,
    "gravity_x": 0.0,
    "gravity_y": 0.0,
    "gravity_z": -9.81,
    "random_seed": 0,
}
EXPECTED_SHAPE = (200, 22, 6)


class _ProxyD:
    def __init__(self, orientation: dict, translation: torch.Tensor):
        self.orientation = {joint: quat.float() for joint, quat in orientation.items()}
        self.translation = {"XYZ": translation.float()}
        self.sample_rate = 20.0
        self.n_samples = int(translation.shape[0])
        self.data_type = "tensor"


def split_ids(split: str) -> list[str]:
    path = HML_DATA_ROOT / f"{split}.txt"
    ids = [line.strip() for line in path.read_text().splitlines() if line.strip()]
    if len(ids) != len(set(ids)):
        raise ValueError(f"Duplicate clip IDs in {path}")
    return ids


def build_motion_index() -> dict[str, Path]:
    index: dict[str, Path] = {}
    for path in JOINTS_ROOT.rglob("*.npy"):
        if path.name.startswith("._"):
            continue
        clip_id = path.stem
        if clip_id in index:
            raise ValueError(f"Duplicate motion source for {clip_id}: {index[clip_id]} and {path}")
        index[clip_id] = path
    return index


def _signals_to_array(result, native_frames: int) -> tuple[np.ndarray, list[int]]:
    out = np.zeros((native_frames, 22, 6), dtype=np.float32)
    active: list[int] = []
    for joint, imu_name in result.metadata["joint_imu_pairs"]:
        joint_index = parts.JOINT_INDEX.get(joint)
        if joint_index is None:
            continue
        out[:, joint_index, :3] = np.stack(
            [result.signals[f"{imu_name}_acc_{axis}"] for axis in "xyz"], axis=1
        )[:native_frames]
        out[:, joint_index, 3:] = np.stack(
            [result.signals[f"{imu_name}_gyro_{axis}"] for axis in "xyz"], axis=1
        )[:native_frames]
        active.append(joint_index)
    return out, sorted(active)


def validate_array(array: np.ndarray) -> None:
    if array.shape != EXPECTED_SHAPE:
        raise ValueError(f"Expected shape {EXPECTED_SHAPE}, got {array.shape}")
    if array.dtype != np.float32:
        raise ValueError(f"Expected float32, got {array.dtype}")
    if not np.isfinite(array).all():
        raise ValueError("Rendered array contains non-finite values")


def render_clip(engine: HML22Engine, clip_id: str, motion_path: Path) -> tuple[np.ndarray, dict]:
    joints = np.load(motion_path)
    if joints.ndim != 3 or joints.shape[1:] != (22, 3):
        raise ValueError(f"{motion_path} has invalid shape {joints.shape}")
    orientation, root, native_frames = hml.recover_D(joints)
    proxy = PPDAParams(
        dataset="hml",
        member=clip_id,
        D=_ProxyD(orientation, root),
        B=None,
        P=None,
        H=None,
        target=None,
    )
    segment = Segment(
        dataset="hml",
        member=clip_id,
        clip_id=clip_id,
        activity_id=None,
        label="hml",
        start=0,
        end=native_frames,
        sample_rate=20.0,
    )
    result = engine.generate(proxy, segment, seed=0, params=dict(IDENTITY_PARAMS))
    array, active_joints = _signals_to_array(result, native_frames)
    if active_joints != list(range(22)):
        raise ValueError(f"{clip_id} active joints are {active_joints}, expected 0..21")
    array = np.ascontiguousarray(hml.pad_to(array, 200), dtype=np.float32)
    validate_array(array)
    metadata = {
        "clip_id": clip_id,
        "source": str(motion_path),
        "n_frames_native": int(native_frames),
        "shape": list(array.shape),
        "dtype": str(array.dtype),
        "active_joints": active_joints,
    }
    return array, metadata


def _atomic_save(path: Path, array: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".tmp-{os.getpid()}")
    with temporary.open("wb") as handle:
        np.save(handle, array)
    os.replace(temporary, path)


def _digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def render_many(
    clip_ids: Iterable[str],
    output_dir: Path,
    motion_index: dict[str, Path],
    overwrite: bool,
) -> tuple[list[dict], list[dict]]:
    engine = HML22Engine(device="cpu")
    records: list[dict] = []
    failures: list[dict] = []
    for position, clip_id in enumerate(clip_ids, start=1):
        destination = output_dir / f"{clip_id}.npy"
        started = time.time()
        try:
            source = motion_index[clip_id]
            if destination.exists() and not overwrite:
                existing = np.load(destination, mmap_mode="r")
                validate_array(existing)
                metadata = {
                    "clip_id": clip_id,
                    "source": str(source),
                    "n_frames_native": None,
                    "shape": list(existing.shape),
                    "dtype": str(existing.dtype),
                    "active_joints": list(range(22)),
                    "reused": True,
                }
            else:
                array, metadata = render_clip(engine, clip_id, source)
                _atomic_save(destination, array)
                metadata["reused"] = False
            metadata.update(
                {
                    "path": str(destination),
                    "sha256": _digest(destination),
                    "seconds": round(time.time() - started, 4),
                }
            )
            records.append(metadata)
            print(f"[{position}] {clip_id}: ok ({metadata['seconds']}s)", flush=True)
        except Exception as error:  # keep shard diagnostics complete
            failure = {
                "clip_id": clip_id,
                "error": f"{type(error).__name__}: {error}",
                "traceback": traceback.format_exc(),
            }
            failures.append(failure)
            print(f"[{position}] {clip_id}: FAILED {failure['error']}", flush=True)
    return records, failures


def finalize(split: str, output_root: Path) -> None:
    expected = split_ids(split)
    output_dir = output_root / split
    records = []
    missing = []
    for clip_id in expected:
        path = output_dir / f"{clip_id}.npy"
        if not path.exists():
            missing.append(clip_id)
            continue
        array = np.load(path, mmap_mode="r")
        validate_array(array)
        records.append(
            {
                "clip_id": clip_id,
                "path": str(path),
                "shape": list(array.shape),
                "dtype": str(array.dtype),
                "sha256": _digest(path),
            }
        )
    if missing:
        raise RuntimeError(f"{split}: {len(missing)} missing clips; first={missing[:10]}")
    manifest = {
        "kind": "hml3d_wimusim_identity",
        "split": split,
        "num_clips": len(records),
        "fs": 20.0,
        "padding_frames": 200,
        "units": {"acc": "m/s^2", "gyro": "rad/s"},
        "params": IDENTITY_PARAMS,
        "streams": records,
    }
    destination = output_dir / "manifest.json"
    destination.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Finalized {len(records)} clips: {destination}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=("val", "test"), required=True)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--ids", nargs="*", default=None)
    parser.add_argument("--num-shards", type=int, default=1)
    parser.add_argument("--shard-index", type=int, default=0)
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--finalize", action="store_true")
    args = parser.parse_args()

    if args.finalize:
        finalize(args.split, args.out)
        return
    if args.num_shards < 1 or not 0 <= args.shard_index < args.num_shards:
        raise ValueError("Require num_shards >= 1 and 0 <= shard_index < num_shards")

    requested = args.ids if args.ids is not None else split_ids(args.split)
    assigned = requested[args.shard_index :: args.num_shards]
    motion_index = build_motion_index()
    absent = sorted(set(assigned) - set(motion_index))
    if absent:
        raise FileNotFoundError(f"Missing {len(absent)} source motions; first={absent[:10]}")

    output_dir = args.out / args.split
    records, failures = render_many(assigned, output_dir, motion_index, args.overwrite)
    shard_manifest = output_dir / (
        f"manifest_shard_{args.shard_index:04d}_of_{args.num_shards:04d}.json"
    )
    shard_manifest.write_text(
        json.dumps(
            {
                "split": args.split,
                "shard_index": args.shard_index,
                "num_shards": args.num_shards,
                "requested": len(assigned),
                "rendered": len(records),
                "failed": len(failures),
                "params": IDENTITY_PARAMS,
                "streams": records,
                "failures": failures,
            },
            indent=2,
        )
        + "\n"
    )
    if failures:
        raise RuntimeError(f"{len(failures)} clips failed; see {shard_manifest}")
    print(f"Shard complete: {len(records)} clips -> {shard_manifest}")


if __name__ == "__main__":
    main()
