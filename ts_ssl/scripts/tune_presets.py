from __future__ import annotations

import argparse
from pathlib import Path
from typing import Dict, Any, List, Tuple

import yaml

from ts_ssl.run import load_configs, apply_preset
from ts_ssl.methods.registry import build_experiment
from ts_ssl.utils.params import count_parameters


METHOD_CONFIGS = [
    "simclr.yaml",
    "dino.yaml",
    "patchtst.yaml",
    "selfpab.yaml",
    "melp.yaml",
    "ar_gru.yaml",
    "ar_transformer.yaml",
]

PRESETS = [
    "small.yaml",
    "medium.yaml",
    "large.yaml",
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", type=str, default=str(Path(__file__).parents[1] / "config" / "default.yaml"),
                    help="Base/shared config yaml.")
    ap.add_argument("--methods-dir", type=str, default=str(Path(__file__).parents[1] / "config" / "methods"))
    ap.add_argument("--presets-dir", type=str, default=str(Path(__file__).parents[1] / "config" / "presets"))
    ap.add_argument("--dry-run", action="store_true", help="Only instantiate modules and count params (default).")
    ap.add_argument("overrides", nargs="*", help="Dotlist overrides (e.g., data.window_sec=60 data.hz=10)")
    args = ap.parse_args()

    base = args.base
    methods_dir = Path(args.methods_dir)
    presets_dir = Path(args.presets_dir)

    rows: List[Tuple[str, str, int, int]] = []

    for mfile in METHOD_CONFIGS:
        mpath = methods_dir / mfile
        if not mpath.exists():
            continue
        for pfile in PRESETS:
            ppath = presets_dir / pfile
            if not ppath.exists():
                continue
            cfg = load_configs([base, str(mpath), str(ppath)], overrides=args.overrides)
            cfg = apply_preset(cfg)
            exp = build_experiment(cfg)
            total, trainable, _ = count_parameters(exp["module"], cfg)
            rows.append((mfile.replace(".yaml",""), pfile.replace(".yaml",""), total, trainable))

    # Print as a simple table
    if not rows:
        print("No rows produced. Check paths.")
        return

    # Determine column widths
    w_method = max(len(r[0]) for r in rows)
    w_preset = max(len(r[1]) for r in rows)
    print(f"{'method'.ljust(w_method)}  {'preset'.ljust(w_preset)}  total_params     trainable_params")
    print("-" * (w_method + w_preset + 2 + 2 + 13 + 5 + 15))
    for method, preset, total, trainable in rows:
        print(f"{method.ljust(w_method)}  {preset.ljust(w_preset)}  {total:12,d}  {trainable:15,d}")
    with open('sizes.txt', 'w') as f:
        for method, preset, total, trainable in rows:
            f.write(f"{method.ljust(w_method)}  {preset.ljust(w_preset)}  {total:12,d}  {trainable:15,d}\n")


if __name__ == "__main__":
    main()
