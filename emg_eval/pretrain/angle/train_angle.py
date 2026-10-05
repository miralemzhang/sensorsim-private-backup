"""Joint-angle pretraining through the official emg2pose trainer.

NeuroPose and vemg2pose are the repository's regression experiments. The full
corpus is selected with data_split=full_split, which reads
``${data_location}/metadata.csv`` and expects every listed session HDF5 beside
it. The default schedule is the repository's 500 epochs. This script only fits
when --train is set. pytorch-lightning is imported at that point.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from hydra import compose, initialize_config_dir
from hydra.core.global_hydra import GlobalHydra
from hydra.utils import instantiate
from omegaconf import OmegaConf

DEFAULT_REPO = Path("/work/hdd/bijv/miralemzhang/emgsurvey/joint_angle_repos/emg2pose")
DEFAULT_OUT = Path("/work/hdd/bijv/miralemzhang/emg_eval/runs/angle_pretrain")
EXPERIMENTS = ("regression_neuropose", "regression_vemg2pose")
WINDOWS = {"regression_neuropose": 4000, "regression_vemg2pose": 11790}


def compose_config(repo: Path, overrides: list[str]):
    GlobalHydra.instance().clear()
    with initialize_config_dir(config_dir=str(repo / "config"), version_base="1.1"):
        return compose(config_name="base", overrides=overrides)


def overrides_for(args: argparse.Namespace, experiment: str, output: Path) -> list[str]:
    return [
        f"experiment={experiment}",
        f"data_split={args.split}",
        f"data_location={args.data_location}",
        f"trainer.max_epochs={args.epochs}",
        f"batch_size={args.batch_size}",
        f"num_workers={args.num_workers}",
        f"seed={args.seed}",
        f"train={str(args.train).lower()}",
        f"eval={str(not args.no_eval).lower()}",
        f"hydra.run.dir={output}",
    ]


def load_splits(metadata_file: str, subsample: float = 1.0, random_seed: int = 0) -> dict[str, list[str]]:
    """Same contract as emg2pose.utils.load_splits.

    Current pandas drops the grouping column inside DataFrameGroupBy.apply, so
    the repository's second groupby can no longer see ``split``.
    """
    import pandas as pd

    frame = pd.read_csv(metadata_file)
    if "split" not in frame.columns or "filename" not in frame.columns:
        raise ValueError(f"{metadata_file} needs split and filename columns")
    chosen = [
        group.sample(frac=subsample, random_state=random_seed)
        for _, group in frame.groupby("split", sort=False)
    ]
    sampled = pd.concat(chosen, ignore_index=True)
    return {
        str(split): group.filename.astype(str).tolist()
        for split, group in sampled.groupby("split", sort=False)
    }


def session_paths(config, data_location: Path) -> dict[str, list[Path]]:
    node = config.data_split
    if OmegaConf.select(node, "_target_") is None:
        splits = OmegaConf.to_container(node, resolve=True)
    else:
        import emg2pose.utils as emg_utils

        emg_utils.load_splits = load_splits
        splits = instantiate(node)
    resolved = {}
    for name in ("train", "val", "test"):
        sessions = list(splits[name])
        resolved[name] = [data_location / f"{session}.hdf5" for session in sessions]
    return resolved


def check_sessions(paths: dict[str, list[Path]]) -> dict:
    missing = []
    counts = {}
    for name, files in paths.items():
        counts[name] = len(files)
        missing.extend(str(path) for path in files if not path.is_file())
    return {"sessions": counts, "missing": len(missing), "missing_examples": missing[:8]}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=DEFAULT_REPO)
    parser.add_argument("--data-location", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--experiment", choices=(*EXPERIMENTS, "both"), default="both")
    parser.add_argument("--split", choices=("full_split", "mini_split"), default="full_split")
    parser.add_argument("--epochs", type=int, default=500)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--num-workers", type=int, default=0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--train", action="store_true")
    parser.add_argument("--no-eval", action="store_true")
    parser.add_argument("--check-config", action="store_true")
    parser.add_argument("--check-data", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if not args.repo.joinpath("emg2pose", "train.py").is_file():
        raise SystemExit(f"emg2pose train.py is not at {args.repo}")
    experiments = EXPERIMENTS if args.experiment == "both" else (args.experiment,)
    sys.path.insert(0, str(args.repo))
    reports = []
    configs = []
    for experiment in experiments:
        output = args.output / experiment
        config = compose_config(args.repo, overrides_for(args, experiment, output))
        window = int(config.datamodule.window_length)
        if window != WINDOWS[experiment]:
            raise SystemExit(f"{experiment} window_length {window}, expected {WINDOWS[experiment]}")
        if int(config.trainer.max_epochs) != args.epochs:
            raise SystemExit(f"{experiment} max_epochs {config.trainer.max_epochs}")
        report = {
            "experiment": experiment,
            "split": args.split,
            "epochs": args.epochs,
            "window_length": window,
            "provide_initial_pos": bool(config.provide_initial_pos),
            "data_location": str(args.data_location),
        }
        if args.check_data or args.train:
            paths = session_paths(config, args.data_location)
            report.update(check_sessions(paths))
            if report["missing"]:
                print(json.dumps(report, indent=2), flush=True)
                raise SystemExit(f"{experiment}: {report['missing']} session files are missing")
        reports.append(report)
        configs.append(config)
        print(json.dumps(report, indent=2), flush=True)
    if args.check_config or args.check_data or not args.train:
        return
    try:
        import pytorch_lightning  # noqa: F401
    except ImportError as exc:
        raise SystemExit(
            "pytorch-lightning is required for angle training and is not installed "
            "in this interpreter"
        ) from exc
    import emg2pose.train as trainer
    import emg2pose.utils as emg_utils

    emg_utils.load_splits = load_splits
    for experiment, config in zip(experiments, configs):
        print(f"train {experiment}", flush=True)
        print(OmegaConf.to_yaml(config.trainer), flush=True)
        trainer.train(config)


if __name__ == "__main__":
    main()
