"""CLI for synchronized multi-stream joint full finetuning."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

import yaml

from ts_ssl.eval.multistream_full_finetune import (
    SUPPORTED_METHODS,
    load_dataset_factory,
    load_pretrained_module,
    run_joint_full_finetune,
)
from ts_ssl.run import apply_preset, infer_preset_name_from_paths, load_configs


def main() -> None:
    pkg_root = Path(__file__).resolve().parents[1]  # ts_ssl/ (holds config/default.yaml)
    parser = argparse.ArgumentParser("ts_ssl.scripts.run_multistream_full_finetune")
    parser.add_argument(
        "--config", action="append", default=[str(pkg_root / "config" / "default.yaml")],
        help="YAML config(s), merged from left to right.",
    )
    parser.add_argument("--checkpoint", default=None, help="Wrist-pretrained Lightning checkpoint.")
    parser.add_argument(
        "--dataset-factory", default=None,
        help="Dataset factory in module.path:function_name form.",
    )
    parser.add_argument("--output-dir", default=None, help="Output directory for this run.")
    parser.add_argument("overrides", nargs="*", help="Dotlist overrides such as multistream.training.seed=1")
    args = parser.parse_args()

    cfg = load_configs(args.config, args.overrides)
    preset_name = infer_preset_name_from_paths(args.config)
    if preset_name is not None:
        cfg["preset_name"] = preset_name
    cfg = apply_preset(cfg)
    cfg.setdefault("data", {})["channels"] = 3
    cfg["data"]["axes"] = 3

    mcfg = cfg.setdefault("multistream", {})
    scratch_model = (mcfg.get("scratch", {}) or {}).get("model")
    method = str((cfg.get("method", {}) or {}).get("name", "")).lower()
    if not scratch_model and method not in SUPPORTED_METHODS:
        raise ValueError(
            f"method.name must be one of {sorted(SUPPORTED_METHODS)}, got {method!r}."
        )
    run_method = f"scratch_{str(scratch_model).lower()}" if scratch_model else method
    checkpoint = args.checkpoint or mcfg.get("checkpoint_path") or (cfg.get("run", {}) or {}).get("ckpt_path")
    if not scratch_model and not checkpoint:
        raise ValueError("Provide --checkpoint or set multistream.checkpoint_path.")
    factory_spec = args.dataset_factory or mcfg.get("dataset_factory")
    if not factory_spec:
        raise ValueError("Provide --dataset-factory or set multistream.dataset_factory.")
    if checkpoint:
        mcfg["checkpoint_path"] = str(checkpoint)
    mcfg["dataset_factory"] = str(factory_spec)

    output_dir = args.output_dir or mcfg.get("output_dir")
    if not output_dir:
        output_root = Path(mcfg.get("output_root", "outputs/multistream"))
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_dir = output_root / f"{run_method}__{timestamp}"
    mcfg["output_dir"] = str(output_dir)

    print("[multistream] resolved config:\n" + yaml.safe_dump(cfg, sort_keys=False), flush=True)
    print(f"[multistream] loading dataset factory {factory_spec}", flush=True)
    bundle = load_dataset_factory(str(factory_spec), cfg)
    print(
        f"[multistream] streams={bundle.stream_names}, classes={bundle.num_classes}",
        flush=True,
    )
    if scratch_model:
        print(f"[multistream] from-scratch model={scratch_model} (no pretrained checkpoint)", flush=True)
        module = None
    else:
        print(f"[multistream] loading {method} checkpoint {checkpoint}", flush=True)
        module = load_pretrained_module(cfg, checkpoint)
    metadata = run_joint_full_finetune(cfg, bundle, module, checkpoint, output_dir)
    print(
        f"[multistream] done: output={Path(output_dir).resolve()} metrics={metadata['metrics']}",
        flush=True,
    )


if __name__ == "__main__":
    main()
