from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Dict

from ts_ssl.run import apply_preset, infer_preset_name_from_paths, load_configs
from ts_ssl.eval.motion_supervised_baseline import run_motion_supervised_baseline


def main() -> None:
    p = argparse.ArgumentParser("ts_ssl.eval.run_motion_supervised_baseline_cli", add_help=True)
    p.add_argument(
        "--config",
        action="append",
        default=[str(Path(__file__).resolve().parents[1] / "config" / "default.yaml")],
        help=(
            "Path(s) to YAML config. Can be provided multiple times; later files override earlier ones. "
            "Defaults to ts_ssl/config/default.yaml."
        ),
    )
    p.add_argument(
        "--model",
        required=True,
        choices=["cnn", "vit"],
        help="Which supervised baseline model to train (cnn|vit).",
    )
    p.add_argument(
        "--out-dir",
        default=None,
        help="Output directory for results (overrides checkpointing.run_dir).",
    )
    p.add_argument(
        "overrides",
        nargs="*",
        help="Dotlist overrides like eval_motion.data_root=/... eval_motion.supervised.epochs=20",
    )
    args = p.parse_args()

    cfg: Dict[str, Any] = load_configs(args.config, overrides=list(args.overrides))

    preset_name = infer_preset_name_from_paths(args.config)
    if preset_name is not None:
        cfg["preset_name"] = preset_name
    cfg = apply_preset(cfg)

    run_motion_supervised_baseline(cfg, model_name=args.model, out_dir=args.out_dir)


if __name__ == "__main__":
    main()
