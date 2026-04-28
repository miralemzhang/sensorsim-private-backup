from __future__ import annotations

import os
import gc
import importlib.util
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd
import torch
from torch import nn
from torch.utils.data import DataLoader, Subset

try:
    from sklearn.metrics import (
        accuracy_score,
        balanced_accuracy_score,
        f1_score,
        precision_score,
        recall_score,
        roc_auc_score,
        average_precision_score,
        confusion_matrix,
    )

    HAS_SKLEARN = True
except Exception:
    HAS_SKLEARN = False

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    HAS_MATPLOTLIB = True
except ImportError:
    HAS_MATPLOTLIB = False

from ts_ssl.eval.baseline_models import BaselineModelName, build_baseline_classifier


def _infer_shard_from_env(cfg: Dict[str, Any]) -> Tuple[int, int]:
    """Infer (shard_idx, num_shards) for dataset-level parallelism.

    Priority:
      1) torchrun-style env vars: LOCAL_RANK / WORLD_SIZE
      2) cfg.eval_motion.supervised.{shard_idx,num_shards}
      3) fallback: (0, 1)

    This is intentionally *not* using DDP; each rank runs independently on a disjoint
    subset of datasets.
    """
    # torchrun environment
    try:
        local_rank = int(os.environ.get("LOCAL_RANK", ""))
        world_size = int(os.environ.get("WORLD_SIZE", ""))
        if world_size >= 1 and 0 <= local_rank < world_size:
            return local_rank, world_size
    except Exception:
        pass

    scfg = ((cfg.get("eval_motion", {}) or {}).get("supervised", {}) or {})
    try:
        shard_idx = int(scfg.get("shard_idx", 0))
        num_shards = int(scfg.get("num_shards", 1))
        if num_shards < 1:
            num_shards = 1
        shard_idx = shard_idx % num_shards
        return shard_idx, num_shards
    except Exception:
        return 0, 1


def _infer_device_from_env() -> torch.device:
    """Prefer cuda:<LOCAL_RANK> when available (torchrun)."""
    if not torch.cuda.is_available():
        return torch.device("cpu")
    try:
        local_rank = int(os.environ.get("LOCAL_RANK", ""))
        if 0 <= local_rank < torch.cuda.device_count():
            return torch.device(f"cuda:{local_rank}")
    except Exception:
        pass
    return torch.device("cuda")


def _safe_mean(xs: List[float]) -> float:
    xs = [float(x) for x in xs if x is not None and np.isfinite(x)]
    return float(np.mean(xs)) if xs else float("nan")


def _specificity_sensitivity_from_cm(cm: np.ndarray) -> Dict[str, float]:
    """Compute macro sensitivity (recall) and macro specificity from a multiclass confusion matrix."""
    cm = np.asarray(cm)
    if cm.ndim != 2 or cm.shape[0] != cm.shape[1] or cm.size == 0:
        return {"sensitivity_macro": float("nan"), "specificity_macro": float("nan")}

    total = float(cm.sum())
    sens: List[float] = []
    spec: List[float] = []
    for i in range(cm.shape[0]):
        tp = float(cm[i, i])
        fn = float(cm[i, :].sum() - tp)
        fp = float(cm[:, i].sum() - tp)
        tn = total - tp - fn - fp

        sens_i = tp / (tp + fn) if (tp + fn) > 0 else float("nan")
        spec_i = tn / (tn + fp) if (tn + fp) > 0 else float("nan")
        sens.append(sens_i)
        spec.append(spec_i)

    return {
        "sensitivity_macro": _safe_mean(sens),
        "specificity_macro": _safe_mean(spec),
    }


def _compute_metrics(y_true: np.ndarray, y_pred: np.ndarray, y_prob: np.ndarray | None, num_classes: int) -> Dict[str, float]:
    """Compute classification metrics (parity with motion_linear_probe + added specificity/sensitivity)."""
    y_true = np.asarray(y_true)
    y_pred = np.asarray(y_pred)

    out: Dict[str, float] = {"acc": float((y_true == y_pred).mean())}

    if not HAS_SKLEARN:
        return out

    out["balanced_acc"] = float(balanced_accuracy_score(y_true, y_pred))
    out["f1_macro"] = float(f1_score(y_true, y_pred, average="macro"))
    out["f1_weighted"] = float(f1_score(y_true, y_pred, average="weighted"))
    out["precision_macro"] = float(precision_score(y_true, y_pred, average="macro", zero_division=0))
    out["recall_macro"] = float(recall_score(y_true, y_pred, average="macro", zero_division=0))

    try:
        cm = confusion_matrix(y_true, y_pred, labels=list(range(num_classes)))
        out.update(_specificity_sensitivity_from_cm(cm))
    except Exception:
        out["sensitivity_macro"] = float("nan")
        out["specificity_macro"] = float("nan")

    if y_prob is not None:
        y_prob = np.asarray(y_prob)

        # Always include AUC keys for consistent downstream parsing.
        out.setdefault("auc_roc", float("nan"))
        out.setdefault("auc_pr", float("nan"))
        out.setdefault("auc_roc_ovr_macro", float("nan"))
        out.setdefault("auc_pr_macro", float("nan"))

        try:
            if int(num_classes) == 2:
                if y_prob.ndim == 2 and y_prob.shape[1] >= 2 and len(np.unique(y_true)) >= 2:
                    pos = y_prob[:, 1]
                    try:
                        out["auc_roc"] = float(roc_auc_score(y_true, pos))
                    except Exception:
                        out["auc_roc"] = float("nan")
                    try:
                        out["auc_pr"] = float(average_precision_score(y_true, pos))
                    except Exception:
                        out["auc_pr"] = float("nan")
            else:
                # Multiclass AUCs can fail when some classes are missing from y_true
                # (common for smaller splits), because sklearn expects y_prob columns
                # to match the inferred label set.
                present = np.unique(y_true.astype(int))
                if present.size >= 2 and y_prob.ndim == 2 and y_prob.shape[1] >= int(num_classes):
                    aucs = []
                    aps = []
                    for c in np.sort(present).astype(int).tolist():
                        if c < 0 or c >= y_prob.shape[1]:
                            continue
                        y_c = (y_true.astype(int) == int(c)).astype(int)
                        if len(np.unique(y_c)) < 2:
                            continue
                        try:
                            aucs.append(float(roc_auc_score(y_c, y_prob[:, int(c)])))
                        except Exception:
                            pass
                        try:
                            aps.append(float(average_precision_score(y_c, y_prob[:, int(c)])))
                        except Exception:
                            pass
                    out["auc_roc_ovr_macro"] = float(np.mean(aucs)) if aucs else float("nan")
                    out["auc_pr_macro"] = float(np.mean(aps)) if aps else float("nan")

                    # For multiclass datasets, downstream code typically expects AUROC/AUPRC in
                    # auc_roc/auc_pr columns. If the binary AUC slots are unset (nan), surface
                    # the multiclass OVR-macro values there.
                    if not np.isfinite(out.get("auc_roc", float("nan"))) and np.isfinite(
                        out.get("auc_roc_ovr_macro", float("nan"))
                    ):
                        out["auc_roc"] = float(out["auc_roc_ovr_macro"])
                    if not np.isfinite(out.get("auc_pr", float("nan"))) and np.isfinite(
                        out.get("auc_pr_macro", float("nan"))
                    ):
                        out["auc_pr"] = float(out["auc_pr_macro"])
        except Exception:
            # Keep nan defaults.
            pass

    return out


def _plot_confusion(cm: np.ndarray, class_names: List[str] | None, title: str, out_path: Path):
    if not HAS_MATPLOTLIB:
        return
    fig = plt.figure(figsize=(6, 5))
    ax = plt.gca()
    im = ax.imshow(cm, interpolation="nearest", cmap="Blues")
    plt.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    ax.set_title(title)
    ax.set_xlabel("Predicted")
    ax.set_ylabel("True")

    if class_names is None:
        class_names = [str(i) for i in range(cm.shape[0])]
    ax.set_xticks(range(len(class_names)))
    ax.set_xticklabels(class_names, rotation=45, ha="right")
    ax.set_yticks(range(len(class_names)))
    ax.set_yticklabels(class_names)

    thresh = cm.max() / 2.0 if cm.size else 0
    for i in range(cm.shape[0]):
        for j in range(cm.shape[1]):
            ax.text(
                j,
                i,
                str(cm[i, j]),
                ha="center",
                va="center",
                color="white" if cm[i, j] > thresh else "black",
                fontsize=8,
            )

    plt.tight_layout()
    plt.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close()


@torch.no_grad()
def _predict_test_outputs(model: nn.Module, dl: DataLoader, device: torch.device) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (y_true, y_pred, y_prob) for the dataloader."""
    model.eval()
    y_true_list: List[torch.Tensor] = []
    prob_list: List[torch.Tensor] = []

    for batch in dl:
        x, y = batch[0], batch[1]
        x = x.to(device, non_blocking=True).float()
        y = y.to(device, non_blocking=True).long()

        logits = model(x)
        probs = torch.softmax(logits, dim=1)
        # Ignore invalid/unmapped targets (e.g. y=-1)
        mask = (y != -1)
        if int(mask.sum().item()) > 0:
            y_true_list.append(y[mask].detach().cpu())
            prob_list.append(probs[mask].detach().cpu())

        del x, y, logits, probs

    y_true = torch.cat(y_true_list, dim=0).numpy() if y_true_list else np.asarray([], dtype=int)
    y_prob = torch.cat(prob_list, dim=0).numpy() if prob_list else np.asarray([], dtype=float)
    y_pred = y_prob.argmax(axis=1) if y_prob.size else np.asarray([], dtype=int)
    return y_true, y_pred, y_prob


def _load_frozen_split_json(split_path: Path) -> Dict[str, List[int]]:
    with open(split_path, "r") as f:
        payload = json.load(f)
    splits = payload.get("splits", {}) or {}
    return {
        "train": list(splits.get("train", [])),
        "val": list(splits.get("val", [])),
        "test": list(splits.get("test", [])),
    }


def _load_frozen_split_payload(split_path: Path) -> Dict[str, Any]:
    with open(split_path, "r") as f:
        payload = json.load(f)
    if not isinstance(payload, dict):
        raise ValueError(f"Invalid split JSON (expected object): {split_path}")
    payload.setdefault("splits", {})
    return payload


def _get_model_info(model: nn.Module, cfg: Dict[str, Any], model_name: str) -> Dict[str, Any]:
    """Extract model information (parity with motion_linear_probe metadata)."""
    info: Dict[str, Any] = {
        "method": "supervised_baseline",
        "baseline_model": model_name,
        "timestamp": datetime.now().isoformat(),
    }

    try:
        total_params = sum(p.numel() for p in model.parameters())
        trainable_params = sum(p.numel() for p in model.parameters() if p.requires_grad)
        info["total_params"] = int(total_params)
        info["trainable_params"] = int(trainable_params)
    except Exception:
        pass

    supervised_cfg = ((cfg.get("eval_motion", {}) or {}).get("supervised", {}) or {})
    if supervised_cfg:
        info["supervised_config"] = {
            k: v
            for k, v in supervised_cfg.items()
            if isinstance(v, (int, float, str, bool))
        }

    return info


def _load_motion_module(py_path: str):
    py_path = str(py_path)
    spec = importlib.util.spec_from_file_location("motion_dataloader", py_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to load motion dataloader module from {py_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _infer_axial_mode(cfg: Dict[str, Any]) -> str:
    axes = int((cfg.get("data", {}) or {}).get("axes", 3))
    return "uniaxial" if axes == 1 else "triaxial"


def _infer_hz_and_window(cfg: Dict[str, Any]) -> Tuple[float, int]:
    ecfg = (cfg.get("eval_motion", {}) or {})
    dcfg = (cfg.get("data", {}) or {})
    hz = float(ecfg.get("sampling_rate") or dcfg.get("hz", 20))
    window_sec = int(ecfg.get("window_sec") or dcfg.get("window_sec", 60))
    return hz, window_sec


def _stratified_split(labels: np.ndarray, seed: int, train_frac: float, val_frac: float):
    # Reuse the exact strategy from motion_linear_probe for comparability.
    rng = np.random.default_rng(seed)
    n = len(labels)
    idx = np.arange(n)

    train_idx, val_idx, test_idx = [], [], []
    unique_labels = np.unique(labels)

    min_samples_per_class = min(np.sum(labels == c) for c in unique_labels)
    if min_samples_per_class < 3:
        rng.shuffle(idx)
        n_train = max(1, int(train_frac * n))
        n_val = max(0, int(val_frac * n))
        return idx[:n_train].tolist(), idx[n_train:n_train + n_val].tolist(), idx[n_train + n_val:].tolist()

    for c in unique_labels:
        c_idx = idx[labels == c]
        rng.shuffle(c_idx)
        n_c = len(c_idx)
        n_train = max(1, int(round(train_frac * n_c)))
        n_val = max(0, int(round(val_frac * n_c)))
        n_train = min(n_train, n_c - 1)
        n_val = min(n_val, n_c - n_train - 1)

        train_idx.append(c_idx[:n_train])
        val_idx.append(c_idx[n_train:n_train + n_val])
        test_idx.append(c_idx[n_train + n_val:])

    train_idx = np.concatenate(train_idx) if train_idx else np.array([], dtype=int)
    val_idx = np.concatenate(val_idx) if val_idx else np.array([], dtype=int)
    test_idx = np.concatenate(test_idx) if test_idx else np.array([], dtype=int)

    rng.shuffle(train_idx)
    rng.shuffle(val_idx)
    rng.shuffle(test_idx)
    return train_idx.tolist(), val_idx.tolist(), test_idx.tolist()


def _compute_class_weights(
    y_train: torch.Tensor, num_classes: int, scheme: str = "inv_freq"
) -> torch.Tensor:
    """Per-class weights for CrossEntropyLoss, matching motion_linear_probe."""
    counts = torch.bincount(y_train.long(), minlength=num_classes).float()
    counts = counts.clamp(min=1.0)
    n = counts.sum()
    s = (scheme or "inv_freq").lower()
    if s == "inv_freq":
        w = n / (float(num_classes) * counts)
    elif s == "inv_sqrt":
        w = torch.sqrt(n / counts)
    else:
        raise ValueError(f"Unknown class_weight scheme={scheme!r}")
    w = w * (float(num_classes) / w.sum())
    return w


def _save_metadata(metadata: Dict[str, Any], save_dir: Path, prefix: str):
    json_path = save_dir / f"{prefix}_metadata.json"
    with open(json_path, "w") as f:
        json.dump(metadata, f, indent=2)
    print(f"✓ Saved metadata to {json_path}")


def _save_results_table(results: Dict[str, Any], save_dir: Path, prefix: str) -> pd.DataFrame:
    cols = [
        "dataset",
        "accuracy",
        "balanced_accuracy",
        "f1_macro",
        "f1_weighted",
        "precision_macro",
        "recall_macro",
        "sensitivity_macro",
        "specificity_macro",
        "auc_roc",
        "auc_pr",
        "n_samples",
        "n_classes",
        "train_n",
        "val_n",
        "test_n",
        "split_source",
        "error",
    ]

    rows: List[Dict[str, Any]] = []
    per_ds = results.get(prefix, {}) or {}
    for dataset_name, res in per_ds.items():
        auc_roc = res.get("auc_roc", float("nan"))
        auc_pr = res.get("auc_pr", float("nan"))
        if not np.isfinite(float(auc_roc)):
            auc_roc = res.get("auc_roc_ovr_macro", float("nan"))
        if not np.isfinite(float(auc_pr)):
            auc_pr = res.get("auc_pr_macro", float("nan"))
        rows.append(
            {
                "dataset": dataset_name,
                "accuracy": res.get("acc", float("nan")),
                "balanced_accuracy": res.get("balanced_acc", float("nan")),
                "f1_macro": res.get("f1_macro", float("nan")),
                "f1_weighted": res.get("f1_weighted", float("nan")),
                "precision_macro": res.get("precision_macro", float("nan")),
                "recall_macro": res.get("recall_macro", float("nan")),
                "sensitivity_macro": res.get("sensitivity_macro", float("nan")),
                "specificity_macro": res.get("specificity_macro", float("nan")),
                "auc_roc": auc_roc,
                "auc_pr": auc_pr,
                "n_samples": res.get("n", 0),
                "n_classes": res.get("num_classes", 0),
                "train_n": res.get("train_n", 0),
                "val_n": res.get("val_n", 0),
                "test_n": res.get("test_n", 0),
                "split_source": res.get("split_source", ""),
                "error": res.get("error", ""),
            }
        )

    # Ensure expected columns exist even when there are no finished datasets yet.
    df = pd.DataFrame(rows, columns=cols)
    if len(df) > 0:
        df_valid = df[df["error"] == ""].copy()
        df_error = df[df["error"] != ""].copy()
        df_valid = df_valid.sort_values("accuracy", ascending=False)
        df = pd.concat([df_valid, df_error], ignore_index=True)

    csv_path = save_dir / f"{prefix}_results.csv"
    df.to_csv(csv_path, index=False)
    print(f"\n✓ Saved results table to {csv_path}")

    txt_path = save_dir / f"{prefix}_results.txt"
    with open(txt_path, "w") as f:
        f.write("=" * 80 + "\n")
        f.write(f"{prefix.upper()} EVALUATION RESULTS\n")
        f.write("=" * 80 + "\n\n")
        f.write(f"Sampling Rate: {results['hz']} Hz\n")
        f.write(f"Window Duration: {results['window_sec']} seconds\n")
        f.write(f"Axial Mode: {results['axial_mode']}\n")
        f.write(f"Timestamp: {results.get('timestamp', 'unknown')}\n")
        f.write("\n" + "-" * 80 + "\n\n")

        f.write(f"{'Dataset':<25} {'Accuracy':>10} {'Samples':>10} {'Classes':>10} {'Status':>15}\n")
        f.write("-" * 80 + "\n")

        for _, row in df.iterrows():
            dataset = row["dataset"]
            if row["error"]:
                f.write(
                    f"{dataset:<25} {'N/A':>10} {int(row['n_samples']):>10} {int(row['n_classes']):>10} {'ERROR':>15}\n"
                )
            else:
                acc = row["accuracy"]
                f.write(
                    f"{dataset:<25} {acc:>10.4f} {int(row['n_samples']):>10} {int(row['n_classes']):>10} {'✓':>15}\n"
                )

        f.write("\n" + "-" * 80 + "\n\n")

        valid_accs = df[df["error"] == ""]["accuracy"] if "error" in df.columns else pd.Series([], dtype=float)
        if len(valid_accs) > 0:
            f.write("SUMMARY STATISTICS\n")
            f.write("-" * 80 + "\n")
            f.write(f"Mean Accuracy:   {valid_accs.mean():.4f}\n")
            f.write(f"Median Accuracy: {valid_accs.median():.4f}\n")
            f.write(f"Std Accuracy:    {valid_accs.std():.4f}\n")
            f.write(f"Min Accuracy:    {valid_accs.min():.4f}\n")
            f.write(f"Max Accuracy:    {valid_accs.max():.4f}\n")
            f.write(f"\nSuccessful Datasets: {len(valid_accs)} / {len(df)}\n")

        f.write("\n" + "=" * 80 + "\n")

    print(f"✓ Saved formatted table to {txt_path}")
    return df


def _plot_results(df: pd.DataFrame, save_dir: Path, prefix: str, title: str):
    if not HAS_MATPLOTLIB:
        print("⚠ Matplotlib not available, skipping plots")
        return

    df_valid = df[df["error"] == ""].copy()
    if len(df_valid) == 0:
        print("⚠ No valid results to plot")
        return

    fig = plt.figure(figsize=(16, 10))

    ax1 = plt.subplot(2, 2, 1)
    df_valid_sorted = df_valid.sort_values("accuracy", ascending=True)
    colors = plt.cm.viridis(np.linspace(0.3, 0.9, len(df_valid_sorted)))
    ax1.barh(range(len(df_valid_sorted)), df_valid_sorted["accuracy"], color=colors)
    ax1.set_yticks(range(len(df_valid_sorted)))
    ax1.set_yticklabels(df_valid_sorted["dataset"], fontsize=8)
    ax1.set_xlabel("Accuracy")
    ax1.set_title(f"{title} by Dataset")
    ax1.grid(axis="x", alpha=0.3)
    ax1.axvline(df_valid["accuracy"].mean(), color="red", linestyle="--", label=f"Mean: {df_valid['accuracy'].mean():.3f}")
    ax1.legend()

    ax2 = plt.subplot(2, 2, 2)
    ax2.hist(df_valid["accuracy"], bins=20, color="steelblue", edgecolor="black", alpha=0.7)
    ax2.axvline(df_valid["accuracy"].mean(), color="red", linestyle="--", linewidth=2, label="Mean")
    ax2.axvline(df_valid["accuracy"].median(), color="orange", linestyle="--", linewidth=2, label="Median")
    ax2.set_xlabel("Accuracy")
    ax2.set_ylabel("Count")
    ax2.set_title("Accuracy Distribution")
    ax2.legend()
    ax2.grid(alpha=0.3)

    ax3 = plt.subplot(2, 2, 3)
    scatter = ax3.scatter(
        df_valid["n_samples"],
        df_valid["accuracy"],
        c=df_valid["n_classes"],
        s=100,
        alpha=0.6,
        cmap="plasma",
    )
    ax3.set_xlabel("Number of Samples")
    ax3.set_ylabel("Accuracy")
    ax3.set_title("Accuracy vs Dataset Size")
    ax3.grid(alpha=0.3)
    cbar = plt.colorbar(scatter, ax=ax3)
    cbar.set_label("Number of Classes")

    # Add dataset labels for outliers (parity with motion_linear_probe)
    for _, row in df_valid.iterrows():
        if row["accuracy"] > 0.9 or row["accuracy"] < 0.5:
            ax3.annotate(
                row["dataset"],
                (row["n_samples"], row["accuracy"]),
                fontsize=7,
                alpha=0.7,
                xytext=(5, 5),
                textcoords="offset points",
            )

    ax4 = plt.subplot(2, 2, 4)
    scatter2 = ax4.scatter(
        df_valid["n_classes"],
        df_valid["accuracy"],
        s=np.clip(df_valid["n_samples"] / 10, 10, 500),
        alpha=0.6,
        c=df_valid["accuracy"],
        cmap="RdYlGn",
    )
    ax4.set_xlabel("Number of Classes")
    ax4.set_ylabel("Accuracy")
    ax4.set_title("Accuracy vs Number of Classes")
    ax4.grid(alpha=0.3)
    cbar2 = plt.colorbar(scatter2, ax=ax4)
    cbar2.set_label("Accuracy")

    plt.tight_layout()
    plot_path = save_dir / f"{prefix}_plots.png"
    plt.savefig(plot_path, dpi=150, bbox_inches="tight")
    plt.close()
    print(f"✓ Saved plots to {plot_path}")


def _plot_training_curves(dataset_histories: Dict[str, Tuple[List[float], List[float]]], save_dir: Path, prefix: str):
    if not HAS_MATPLOTLIB or not dataset_histories:
        return

    datasets_to_plot = list(dataset_histories.keys())[:12]
    if not datasets_to_plot:
        return

    n_datasets = len(datasets_to_plot)
    n_cols = 3
    n_rows = (n_datasets + n_cols - 1) // n_cols

    fig, axes = plt.subplots(n_rows, n_cols, figsize=(15, 4 * n_rows))
    if n_rows == 1 and n_cols == 1:
        axes = np.array([[axes]])
    elif n_rows == 1 or n_cols == 1:
        axes = axes.reshape(n_rows, n_cols)

    for idx, dataset_name in enumerate(datasets_to_plot):
        row = idx // n_cols
        col = idx % n_cols
        ax = axes[row, col]

        train_hist, val_hist = dataset_histories[dataset_name]
        epochs = range(1, len(train_hist) + 1)

        ax.plot(epochs, train_hist, label="Train Loss", marker="o", markersize=3)
        ax.plot(epochs, val_hist, label="Val Loss", marker="s", markersize=3)
        ax.set_xlabel("Epoch")
        ax.set_ylabel("Loss")
        ax.set_title(dataset_name, fontsize=10)
        ax.legend(fontsize=8)
        ax.grid(alpha=0.3)

    for idx in range(n_datasets, n_rows * n_cols):
        row = idx // n_cols
        col = idx % n_cols
        axes[row, col].axis("off")

    plt.tight_layout()
    curves_path = save_dir / f"{prefix}_training_curves.png"
    plt.savefig(curves_path, dpi=150, bbox_inches="tight")
    plt.close()
    print(f"✓ Saved training curves to {curves_path}")


def _train_one_epoch(
    model: nn.Module,
    dl: DataLoader,
    opt: torch.optim.Optimizer,
    device: torch.device,
    loss_fn: nn.Module,
    max_grad_norm: float | None = 1.0,
) -> float:
    model.train()
    total = 0.0
    n = 0
    for batch in dl:
        x, y = batch[0], batch[1]
        x = x.to(device, non_blocking=True).float()
        y = y.to(device, non_blocking=True).long()

        # Skip batches that contain only ignored targets.
        if int((y != -1).sum().item()) == 0:
            del x, y
            continue

        logits = model(x)
        loss = loss_fn(logits, y)

        opt.zero_grad(set_to_none=True)
        loss.backward()
        if max_grad_norm is not None:
            torch.nn.utils.clip_grad_norm_(model.parameters(), float(max_grad_norm))
        opt.step()

        total += float(loss.item())
        n += 1

        del x, y, logits, loss

    return total / max(1, n)


@torch.no_grad()
def _eval_loss(model: nn.Module, dl: DataLoader, device: torch.device, loss_fn: nn.Module) -> float:
    model.eval()
    total = 0.0
    n = 0
    for batch in dl:
        x, y = batch[0], batch[1]
        x = x.to(device, non_blocking=True).float()
        y = y.to(device, non_blocking=True).long()

        if int((y != -1).sum().item()) == 0:
            del x, y
            continue

        logits = model(x)
        loss = loss_fn(logits, y)

        total += float(loss.item())
        n += 1

        del x, y, logits, loss

    return total / max(1, n)


@torch.no_grad()
def _eval_accuracy(model: nn.Module, dl: DataLoader, device: torch.device) -> float:
    model.eval()
    correct = 0
    total = 0

    for batch in dl:
        x, y = batch[0], batch[1]
        x = x.to(device, non_blocking=True).float()
        y = y.to(device, non_blocking=True).long()

        logits = model(x)
        preds = logits.argmax(dim=1)
        mask = (y != -1)
        correct += int(((preds == y) & mask).sum().item())
        total += int(mask.sum().item())

        del x, y, logits, preds

    return float(correct / max(1, total))


def run_motion_supervised_baseline(cfg: Dict[str, Any], model_name: BaselineModelName, out_dir: str | None = None) -> Dict[str, Any]:
    """Train supervised-from-scratch baseline per dataset and report test accuracy.

    This mirrors the window-level split/protocol used in `run_motion_linear_probe` so
    outputs (tables/plots) are comparable.
    """

    ecfg = (cfg.get("eval_motion", {}) or {})
    scfg = (ecfg.get("supervised", {}) or {})

    # When launching with torchrun, env vars set num_shards>1 automatically.
    # If the user is manually assigning datasets via only_datasets (e.g., one command per GPU),
    # they may want per-GPU output files without *additional* modulo sharding.
    enable_dataset_sharding = bool(scfg.get("enable_dataset_sharding", True))

    shard_idx, num_shards = _infer_shard_from_env(cfg)
    shard_suffix = f"gpu{shard_idx}" if num_shards > 1 else ""

    prefix = f"supervised_{model_name}" + (f"_{shard_suffix}" if shard_suffix else "")

    if out_dir is None:
        out_dir = cfg.get("checkpointing", {}).get("run_dir", "outputs/eval")
    save_dir = Path(out_dir)
    save_dir.mkdir(parents=True, exist_ok=True)

    print(f"\n{'='*80}")
    print(f"Saving supervised baseline results to: {save_dir}")
    print(f"Model: {model_name}")
    if num_shards > 1:
        if enable_dataset_sharding:
            print(f"Shard: {shard_idx}/{num_shards} (dataset-level sharding)")
        else:
            print(f"Shard: {shard_idx}/{num_shards} (NO dataset sharding; per-GPU outputs only)")
    print(f"{'='*80}\n")

    py_path = ecfg.get("dataloader_py", "motion_dataloader.py")
    motion = _load_motion_module(py_path)

    data_root = ecfg["data_root"]
    hz, window_sec = _infer_hz_and_window(cfg)
    window_size = int(hz * window_sec)
    axial_mode = _infer_axial_mode(cfg)

    seed = int(scfg.get("seed", 0))
    train_frac = float(scfg.get("train_frac", 0.7))
    val_frac = float(scfg.get("val_frac", 0.15))

    use_frozen_splits = bool(scfg.get("use_frozen_splits", False))
    frozen_splits_dir = (
        scfg.get("frozen_splits_dir", None)
        or ecfg.get("split_path_or_dir", None)
        or ecfg.get("frozen_splits_dir", None)
    )
    split_path_template = scfg.get("split_path_template", None) or ecfg.get("split_path_template", None)
    allow_oob_frozen_splits = bool(
        scfg.get("allow_oob_frozen_splits", ecfg.get("allow_oob_splits", False))
    )

    epochs = int(scfg.get("epochs", 200))
    lr = float(scfg.get("lr", 1e-3))
    wd = float(scfg.get("weight_decay", 0.0))
    max_grad_norm = scfg.get("max_grad_norm", 1.0)
    class_balanced = bool(scfg.get("class_balanced_loss", True))
    class_weight_scheme = str(scfg.get("class_weight_scheme", "inv_sqrt"))

    es_cfg = (scfg.get("early_stopping", {}) or {})
    es_enabled = bool(es_cfg.get("enabled", True))
    es_patience = es_cfg.get("patience", 20)
    es_min_delta = float(es_cfg.get("min_delta", 0.0))
    es_warmup = int(es_cfg.get("warmup_epochs", 30))
    es_min_epochs = int(es_cfg.get("min_epochs", 50))

    save_after_each_dataset = bool(scfg.get("save_after_each_dataset", False))

    bs = int(scfg.get("batch_size", 256))
    preload = bool(ecfg.get("preload", False))
    num_workers = int(scfg.get("num_workers", (ecfg.get("linear_probe", {}) or {}).get("num_workers", 4)))
    pin_memory = bool(scfg.get("pin_memory", (ecfg.get("linear_probe", {}) or {}).get("pin_memory", True)))
    persistent_workers = bool(scfg.get("persistent_workers", num_workers > 0))
    prefetch_factor_cfg = scfg.get("prefetch_factor", (ecfg.get("linear_probe", {}) or {}).get("prefetch_factor", None))
    prefetch_factor = int(prefetch_factor_cfg) if (prefetch_factor_cfg is not None and num_workers > 0) else None
    print(
        f"DataLoader: preload={preload} num_workers={num_workers} "
        f"pin_memory={pin_memory} persistent_workers={persistent_workers if num_workers > 0 else False} "
        f"prefetch_factor={prefetch_factor}"
    )
    if use_frozen_splits:
        print(f"Frozen splits: {frozen_splits_dir}")

    def _loader_kwargs(*, shuffle: bool) -> Dict[str, Any]:
        kw: Dict[str, Any] = dict(
            batch_size=bs,
            shuffle=shuffle,
            num_workers=num_workers,
            pin_memory=pin_memory,
            persistent_workers=persistent_workers if num_workers > 0 else False,
        )
        if prefetch_factor is not None and num_workers > 0:
            kw["prefetch_factor"] = prefetch_factor
        return kw

    device = _infer_device_from_env()

    # Dataset limiting knobs.
    # IMPORTANT: frozen split JSONs store indices into the *window list*; any change that alters
    # window indexing (e.g., subsample_ratio/max_windows/max_files_per_dataset) will invalidate them.
    # When use_frozen_splits=True, we therefore only apply these limits if explicitly set under
    # eval_motion.supervised.*, not inherited from eval_motion.* defaults.
    if use_frozen_splits:
        max_files_per_dataset = scfg.get("max_files_per_dataset", None)
        max_windows = scfg.get("max_windows", None)
        subsample_ratio = scfg.get("subsample_ratio", None)
    else:
        max_files_per_dataset = scfg.get("max_files_per_dataset", None) or ecfg.get("max_files_per_dataset", None)
        max_windows = scfg.get("max_windows", None) or ecfg.get("max_windows", None)
        subsample_ratio = scfg.get("subsample_ratio", None)
        if subsample_ratio is None:
            subsample_ratio = ecfg.get("subsample_ratio", None)

    only_datasets = (
        scfg.get("only_datasets", None)
        or ecfg.get("datasets", None)
        or ecfg.get("dataset_keys", None)
    )
    dataset_keys = list(getattr(motion, "DATASET_CONFIGS").keys())
    if isinstance(only_datasets, (list, tuple)) and len(only_datasets) > 0:
        dataset_keys = [k for k in dataset_keys if k in set(only_datasets)]

    if num_shards > 1 and enable_dataset_sharding:
        dataset_keys = [k for i, k in enumerate(dataset_keys) if (i % num_shards) == shard_idx]

    # Build a temporary model to capture model info (param counts, config) in metadata.
    # Use a small/typical input shape; the exact shape doesn't affect parameter counts.
    try:
        _meta_model = build_baseline_classifier(model_name, in_channels=3, seq_len=window_size, num_classes=2, cfg=cfg)
    except Exception:
        _meta_model = None

    metadata = {
        "timestamp": datetime.now().isoformat(),
        "model_info": _get_model_info(_meta_model, cfg, str(model_name)) if _meta_model is not None else {
            "method": "supervised_baseline",
            "baseline_model": str(model_name),
            "timestamp": datetime.now().isoformat(),
        },
        "supervised_config": {
            "model": model_name,
            "epochs": epochs,
            "lr": lr,
            "weight_decay": wd,
            "max_grad_norm": max_grad_norm,
            "batch_size": bs,
            "seed": seed,
            "train_frac": train_frac,
            "val_frac": val_frac,
            "use_frozen_splits": use_frozen_splits,
            "frozen_splits_dir": frozen_splits_dir,
            "split_path_template": split_path_template,
            "allow_oob_frozen_splits": allow_oob_frozen_splits,
            "class_balanced_loss": class_balanced,
            "class_weight_scheme": class_weight_scheme,
            "early_stopping": {
                "enabled": es_enabled,
                "patience": es_patience,
                "min_delta": es_min_delta,
                "warmup_epochs": es_warmup,
                "min_epochs": es_min_epochs,
            },
            "enable_dataset_sharding": enable_dataset_sharding,
        },
        "data_config": {
            "hz": hz,
            "window_sec": window_sec,
            "window_size": window_size,
            "axial_mode": axial_mode,
            "sensor_types": ecfg.get("sensor_types", "accelerometer"),
            "placement": ecfg.get("placement", None),
            "top_k_labels": ecfg.get("top_k_labels", None),
            "mode": ecfg.get("mode", "nonoverlap"),
            "max_unwanted_frac": ecfg.get("max_unwanted_frac", 0.5),
        },
        "dataset_limits": {
            "max_files_per_dataset": max_files_per_dataset,
            "max_windows": max_windows,
            "subsample_ratio": subsample_ratio,
        },
        "sharding": {
            "shard_idx": int(shard_idx),
            "num_shards": int(num_shards),
            "device": str(device),
            "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES", None),
        },
    }

    del _meta_model

    results: Dict[str, Any] = {
        "timestamp": metadata["timestamp"],
        "hz": hz,
        "window_sec": window_sec,
        "axial_mode": axial_mode,
        prefix: {},
    }

    dataset_histories: Dict[str, Tuple[List[float], List[float]]] = {}

    def _fmt(x: Any) -> str:
        try:
            xf = float(x)
            return f"{xf:.4f}" if np.isfinite(xf) else "nan"
        except Exception:
            return "nan"

    def _print_dataset_report(dataset_name: str, res: Dict[str, Any]) -> None:
        """Print per-dataset metrics immediately after processing a dataset."""
        err = str(res.get("error", ""))
        if err:
            print(f"  → {dataset_name}: ERROR - {err}")
            return

        auc_roc = res.get("auc_roc", float("nan"))
        auc_pr = res.get("auc_pr", float("nan"))
        if not np.isfinite(float(auc_roc)):
            auc_roc = res.get("auc_roc_ovr_macro", float("nan"))
        if not np.isfinite(float(auc_pr)):
            auc_pr = res.get("auc_pr_macro", float("nan"))

        parts = [
            f"acc={_fmt(res.get('acc'))}",
            f"balanced_acc={_fmt(res.get('balanced_acc'))}",
            f"f1_macro={_fmt(res.get('f1_macro'))}",
            f"f1_weighted={_fmt(res.get('f1_weighted'))}",
            f"precision_macro={_fmt(res.get('precision_macro'))}",
            f"recall_macro={_fmt(res.get('recall_macro'))}",
            f"sensitivity_macro={_fmt(res.get('sensitivity_macro'))}",
            f"specificity_macro={_fmt(res.get('specificity_macro'))}",
            f"auc_roc={_fmt(auc_roc)}",
            f"auc_pr={_fmt(auc_pr)}",
        ]

        split_source = res.get("split_source", "")
        if split_source:
            parts.append(f"split={split_source}")
        parts.append(f"n={int(res.get('n', 0))}")
        parts.append(f"classes={int(res.get('num_classes', 0))}")
        parts.append(f"train/val/test={int(res.get('train_n', 0))}/{int(res.get('val_n', 0))}/{int(res.get('test_n', 0))}")

        print(f"  → {dataset_name}: " + " | ".join(parts))

    def _maybe_save_intermediate() -> None:
        if not save_after_each_dataset:
            return
        _save_metadata(metadata, save_dir, prefix)
        df_local = _save_results_table(results, save_dir, prefix)
        _plot_results(df_local, save_dir, prefix, title=f"Supervised {model_name.upper()} Accuracy")
        _plot_training_curves(dataset_histories, save_dir, prefix)

    for ds_idx, key in enumerate(dataset_keys):
        print(f"\n{'='*60}")
        print(f"[{ds_idx+1}/{len(dataset_keys)}] Supervised baseline on {key}")
        print(f"{'='*60}")

        # Resolve frozen split path early so we can decide how to handle placement.
        split_path: Path | None = None
        split_dir: Path | None = None
        if use_frozen_splits:
            if isinstance(split_path_template, str) and "{dataset}" in split_path_template:
                split_path = Path(split_path_template.format(dataset=key))
            elif isinstance(frozen_splits_dir, str) and frozen_splits_dir:
                frozen_path = Path(frozen_splits_dir)
                split_path = frozen_path if frozen_path.is_file() else frozen_path / f"{key}_splits.json"
            if split_path is None:
                print("  ERROR resolving frozen split: use_frozen_splits=True but neither split_path_template nor frozen_splits_dir is set")
                results[prefix][key] = {"acc": float("nan"), "n": 0, "error": "split_path_missing"}
                _print_dataset_report(key, results[prefix][key])
                _maybe_save_intermediate()
                continue
            if not split_path.exists():
                print(f"  ERROR: Frozen split file not found: {split_path}")
                results[prefix][key] = {"acc": float("nan"), "n": 0, "error": f"split_not_found: {str(split_path)}"}
                _print_dataset_report(key, results[prefix][key])
                _maybe_save_intermediate()
                continue
            split_dir = split_path.parent

        requested_placement = ecfg.get("placement", None)
        placement_for_split = None
        ds_placement = requested_placement
        dataset_mode = str(ecfg.get("mode", "nonoverlap"))
        dataset_overlap_stride = int(ecfg.get("overlap_stride_samples", 1))

        if str(key) == "capture24_willetts" and split_path is not None and split_path.is_file():
            try:
                split_payload_hint = json.loads(split_path.read_text(encoding="utf-8"))
                split_dataset = str(split_payload_hint.get("dataset", key))
                if split_dataset == str(key):
                    split_meta_hint = split_payload_hint.get("metadata", {}) or {}
                    stride_hint = split_meta_hint.get(
                        "stride_samples",
                        split_payload_hint.get("stride_samples", None),
                    )
                    if stride_hint is not None:
                        dataset_mode = "nonoverlap"
                        dataset_overlap_stride = int(stride_hint)
                        print(
                            "  capture24_willetts frozen split overrides dataset indexing: "
                            f"mode={dataset_mode}, stride_samples={dataset_overlap_stride}"
                        )
            except Exception as e:
                print(f"  Warning: failed to inspect capture24_willetts split file metadata: {e}")

        # If placement is not explicitly set, but we're using frozen splits, we can still
        # enforce a per-dataset default placement *via the split indices* (legacy split dirs).
        if use_frozen_splits and requested_placement is None and split_dir is not None:
            try:
                defaults_path = split_dir / "default_arm_placements.json"
                if defaults_path.exists():
                    payload = json.loads(defaults_path.read_text(encoding="utf-8"))
                    defaults = payload.get("defaults", {}) if isinstance(payload, dict) else {}
                    if isinstance(defaults, dict) and key in defaults:
                        requested_placement = defaults.get(key)
                        if requested_placement is not None:
                            print(f"  Default placement from frozen splits: {key} -> {requested_placement}")
            except Exception as e:
                print(f"  Warning: failed to load default placements from frozen splits: {e}")
            ds_placement = requested_placement

        # Decide whether frozen split indices are defined against an unfiltered dataset window list
        # (legacy behavior) or a placement-filtered dataset (default-placement-only splits).
        if use_frozen_splits and requested_placement is not None and split_dir is not None:
            try:
                has_defaults = (split_dir / "default_arm_placements.json").exists()
                has_by_place = (split_dir / f"{key}_splits_by_placement.json").exists()
                has_only = False
                if isinstance(requested_placement, str) and requested_placement.strip():
                    ptag = requested_placement.strip().lower()
                    has_only = (split_dir / f"{key}_{ptag}_only_splits.json").exists()
                split_is_unfiltered_indexed = bool(has_defaults or has_by_place or has_only)
            except Exception:
                split_is_unfiltered_indexed = False

            if split_is_unfiltered_indexed:
                # Explicitly disable placement filtering in MotionDataset.
                # (placement=None now defaults to config.default_placement for some datasets.)
                ds_placement = []
                placement_for_split = requested_placement

        try:
            ds = motion.MotionDataset(
                data_root=data_root,
                dataset_name=key,
                sampling_rate=float(hz),
                window_size=int(window_size),
                sensor_types=ecfg.get("sensor_types", "accelerometer"),
                axial_mode=axial_mode,
                placement=ds_placement,
                label_column=ecfg.get("label_column", None),
                # Use MotionDataset defaults (matches frozen split generation);
                # Recofit default is enforced to top-7 in motion_dataloader.py.
                top_k_labels=ecfg.get("top_k_labels", None),
                mode=dataset_mode,
                overlap_stride_samples=dataset_overlap_stride,
                preload=preload,
                return_majority_label=bool(ecfg.get("return_majority_label", True)),
                max_unwanted_frac=float(ecfg.get("max_unwanted_frac", 0.5)),
                max_files_per_dataset=max_files_per_dataset,
                max_windows=max_windows,
                subsample_ratio=subsample_ratio,
            )
        except Exception as e:
            print(f"  ERROR creating dataset: {e}")
            results[prefix][key] = {"acc": float("nan"), "n": 0, "error": f"dataset_creation: {str(e)}"}
            _print_dataset_report(key, results[prefix][key])
            _maybe_save_intermediate()
            continue

        if len(ds) == 0:
            print(f"  Skipping {key}: no valid windows after filtering")
            results[prefix][key] = {"acc": float("nan"), "n": 0, "num_classes": 0, "error": "no_valid_windows"}
            _print_dataset_report(key, results[prefix][key])
            _maybe_save_intermediate()
            continue

        try:
            ys = ds.get_all_labels() if hasattr(ds, "get_all_labels") else np.asarray([int(ds[i][1]) for i in range(len(ds))], dtype=int)
        except Exception as e:
            print(f"  ERROR collecting labels: {e}")
            results[prefix][key] = {"acc": float("nan"), "n": len(ds), "error": f"label_collection: {str(e)}"}
            _print_dataset_report(key, results[prefix][key])
            if hasattr(ds, "clear_cache"):
                ds.clear_cache()
            del ds
            gc.collect()
            _maybe_save_intermediate()
            continue

        unique_labels = np.unique(ys)
        num_classes = len(unique_labels)

        print(f"  Dataset size: {len(ds)} windows")
        print(f"  Num classes: {num_classes}")

        if num_classes <= 1:
            results[prefix][key] = {"acc": float("nan"), "n": len(ds), "num_classes": num_classes, "error": "insufficient_classes"}
            _print_dataset_report(key, results[prefix][key])
            if hasattr(ds, "clear_cache"):
                ds.clear_cache()
            del ds
            gc.collect()
            _maybe_save_intermediate()
            continue

        try:
            split_source = "stratified"
            if use_frozen_splits:
                if split_path is None:
                    raise ValueError("Internal error: split_path was not resolved")

                if hasattr(motion, "get_split_indices_for_dataset"):
                    splits, payload = motion.get_split_indices_for_dataset(
                        ds,
                        split_path,
                        allow_oob=bool(allow_oob_frozen_splits),
                        placement=placement_for_split,
                    )
                else:
                    payload = _load_frozen_split_payload(split_path)
                    splits = payload.get("splits", {}) or {}

                train_idx = list(splits.get("train", []))
                val_idx = list(splits.get("val", []))
                test_idx = list(splits.get("test", []))
                split_source = str(split_path)
            else:
                train_idx, val_idx, test_idx = _stratified_split(ys, seed=seed, train_frac=train_frac, val_frac=val_frac)
        except Exception as e:
            print(f"  ERROR during split: {e}")
            results[prefix][key] = {"acc": float("nan"), "n": len(ds), "error": f"split: {str(e)}"}
            _print_dataset_report(key, results[prefix][key])
            if hasattr(ds, "clear_cache"):
                ds.clear_cache()
            del ds
            gc.collect()
            _maybe_save_intermediate()
            continue

        if len(train_idx) == 0 or len(test_idx) == 0:
            results[prefix][key] = {"acc": float("nan"), "n": len(ds), "num_classes": num_classes, "error": "insufficient_split"}
            _print_dataset_report(key, results[prefix][key])
            if hasattr(ds, "clear_cache"):
                ds.clear_cache()
            del ds
            gc.collect()
            _maybe_save_intermediate()
            continue

        label_map = {int(old): int(new) for new, old in enumerate(unique_labels)}

        class _MappedSubset(torch.utils.data.Dataset):
            def __init__(self, base, indices, mapping):
                self.base = base
                self.indices = indices
                self.mapping = mapping

            def __len__(self):
                return len(self.indices)

            def __getitem__(self, i):
                x, y = self.base[self.indices[i]]
                y_int = int(y)
                if y_int not in self.mapping:
                    return x, torch.tensor(-1, dtype=torch.long)
                return x, torch.tensor(self.mapping[y_int], dtype=torch.long)

        train_set = _MappedSubset(ds, train_idx, label_map)
        val_set = _MappedSubset(ds, val_idx, label_map)
        test_set = _MappedSubset(ds, test_idx, label_map)

        try:
            dtrain = DataLoader(train_set, **_loader_kwargs(shuffle=True))
            dval = DataLoader(val_set, **_loader_kwargs(shuffle=False))
            dtest = DataLoader(test_set, **_loader_kwargs(shuffle=False))
        except Exception as e:
            print(f"  ERROR creating dataloaders: {e}")
            results[prefix][key] = {"acc": float("nan"), "n": len(ds), "error": f"dataloader: {str(e)}"}
            _print_dataset_report(key, results[prefix][key])
            if hasattr(ds, "clear_cache"):
                ds.clear_cache()
            del ds
            gc.collect()
            _maybe_save_intermediate()
            continue

        channels = int(getattr(ds, "num_channels", 3))

        model = build_baseline_classifier(model_name, in_channels=channels, seq_len=window_size, num_classes=num_classes, cfg=cfg)
        model = model.to(device)

        opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=wd)

        train_labels_for_weights = torch.as_tensor(
            np.asarray([label_map[int(v)] for v in ys[np.asarray(train_idx, dtype=np.int64)]], dtype=np.int64)
        )
        cls_weights = None
        if class_balanced:
            cls_weights = _compute_class_weights(
                train_labels_for_weights, num_classes, scheme=class_weight_scheme
            ).to(device)
            print(
                f"    class_balanced_loss=True scheme={class_weight_scheme} "
                f"weights[min/mean/max]={cls_weights.min().item():.3f}/"
                f"{cls_weights.mean().item():.3f}/{cls_weights.max().item():.3f}"
            )
        loss_fn = nn.CrossEntropyLoss(weight=cls_weights, ignore_index=-1)

        best_val = float("inf")
        best_state = None
        best_epoch: int | None = None
        bad_epochs = 0
        train_hist: List[float] = []
        val_hist: List[float] = []

        print(f"  Training {model_name} from scratch...")
        for epoch in range(epochs):
            tr_loss = _train_one_epoch(
                model,
                dtrain,
                opt,
                device,
                loss_fn,
                max_grad_norm=max_grad_norm,
            )
            va_loss = _eval_loss(model, dval, device, loss_fn)
            train_hist.append(tr_loss)
            val_hist.append(va_loss)

            if va_loss < (best_val - es_min_delta):
                best_val = va_loss
                best_epoch = epoch
                bad_epochs = 0
                best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
            else:
                bad_epochs += 1

            if (epoch + 1) == 1 or (epoch + 1) % 5 == 0 or (epoch + 1) == epochs:
                print(f"    Epoch {epoch+1}/{epochs}: train_loss={tr_loss:.4f}, val_loss={va_loss:.4f}")

            if (
                es_enabled
                and (epoch + 1) > es_warmup
                and (epoch + 1) >= es_min_epochs
                and bad_epochs >= int(es_patience)
            ):
                print(
                    f"    EarlyStopping: stop at epoch {epoch+1}/{epochs} "
                    f"(monitor=val_loss, best={best_val:.6f}, patience={int(es_patience)}, "
                    f"min_delta={es_min_delta}, warmup={es_warmup}, min_epochs={es_min_epochs})"
                )
                break

        if best_state is not None:
            model.load_state_dict(best_state)

        y_true, y_pred, y_prob = _predict_test_outputs(model, dtest, device)
        metrics = _compute_metrics(y_true=y_true, y_pred=y_pred, y_prob=y_prob if y_prob.size else None, num_classes=num_classes)
        test_acc = float(metrics.get("acc", float("nan")))
        print(f"  Test accuracy: {test_acc:.4f}")

        # Confusion matrix plot (parity with motion_linear_probe)
        try:
            if HAS_SKLEARN and HAS_MATPLOTLIB and num_classes <= 50 and y_true.size:
                cm = confusion_matrix(y_true, y_pred, labels=list(range(num_classes)))
                ds_dir = save_dir / "per_dataset" / key.replace("/", "__")
                ds_dir.mkdir(parents=True, exist_ok=True)
                _plot_confusion(cm, None, f"{key} confusion matrix", ds_dir / "confusion_matrix.png")
        except Exception:
            pass

        dataset_histories[key] = (train_hist, val_hist)

        results[prefix][key] = {
            **metrics,
            "n": int(len(ds)),
            "num_classes": int(num_classes),
            "train_n": int(len(train_set)),
            "val_n": int(len(val_set)),
            "test_n": int(len(test_set)),
            "split_source": split_source,
            "fit": {
                "monitor": "val_loss",
                "best_epoch": (int(best_epoch) + 1) if best_epoch is not None else None,
                "best_val_loss": float(best_val),
                "epochs_ran": int(len(train_hist)),
                "early_stopping": {
                    "enabled": bool(es_enabled),
                    "patience": int(es_patience) if es_enabled else None,
                    "min_delta": float(es_min_delta),
                    "warmup_epochs": int(es_warmup),
                    "min_epochs": int(es_min_epochs),
                },
            },
            "error": "",
        }

        _print_dataset_report(key, results[prefix][key])

        _maybe_save_intermediate()

        # Cleanup
        del model, opt, dtrain, dval, dtest, train_set, val_set, test_set
        if hasattr(ds, "clear_cache"):
            ds.clear_cache()
        del ds
        gc.collect()
        torch.cuda.empty_cache()

    _save_metadata(metadata, save_dir, prefix)
    df = _save_results_table(results, save_dir, prefix)
    _plot_results(df, save_dir, prefix, title=f"Supervised {model_name.upper()} Accuracy")
    _plot_training_curves(dataset_histories, save_dir, prefix)

    # Aggregate (mean across successful datasets)
    try:
        df_valid = df[df["error"] == ""].copy()
        if len(df_valid) > 0:
            metric_cols = [
                "accuracy",
                "balanced_accuracy",
                "f1_macro",
                "f1_weighted",
                "precision_macro",
                "recall_macro",
                "sensitivity_macro",
                "specificity_macro",
                "auc_roc",
                "auc_pr",
            ]
            agg = {k: float(df_valid[k].mean(skipna=True)) for k in metric_cols if k in df_valid.columns}
            results["aggregate_mean"] = {
                **agg,
                "n_datasets": int(len(df_valid)),
            }
            agg_path = save_dir / f"{prefix}_aggregate_mean.json"
            with open(agg_path, "w") as f:
                json.dump(results["aggregate_mean"], f, indent=2)
            print(f"✓ Saved aggregate mean metrics to {agg_path}")
    except Exception:
        pass

    # Print summary (parity with motion_linear_probe)
    print(f"\n{'='*80}")
    print("EVALUATION SUMMARY")
    print(f"{'='*80}")
    for key, res in results[prefix].items():
        if res.get("error"):
            print(f"{key:25s}: ERROR - {res['error']}")
        else:
            print(f"{key:25s}: {res['acc']:.4f} (n={res['n']}, classes={res['num_classes']})")

    valid_accs = [res["acc"] for res in results[prefix].values() if not res.get("error")]
    if valid_accs:
        print(f"\n{'='*80}")
        print(f"Mean Accuracy: {np.mean(valid_accs):.4f} ± {np.std(valid_accs):.4f}")
        print(f"Median Accuracy: {np.median(valid_accs):.4f}")
        print(f"Successful: {len(valid_accs)} / {len(results[prefix])} datasets")
        print(f"{'='*80}\n")

    return results
