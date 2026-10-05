"""Leave-one-subject-out gesture pretraining for FlexWear-HD and Hyser PR.

The full corpora are 13 FlexWear subjects (initial and recalibration) and 20
Hyser subjects (session 1 and session 2). Windows stay 250 ms and do not
overlap. The default schedule is 25 epochs, matching the EMGBench training
entry. Pass --train to fit; --check-data only indexes the files on disk.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from torch.utils.data import DataLoader, Dataset

sys.path.insert(0, str(Path(__file__).resolve().parent))

from data import (  # noqa: E402
    FLEX_SUBJECTS,
    HYSER_SUBJECTS,
    WindowRef,
    channel_stats,
    index_flexwear,
    index_hyser,
    load_window,
    present_subjects,
    require_full,
)

DEFAULT_FLEX = Path("/work/hdd/bijv/miralemzhang/emg_eval/data/flexwear_hd")
DEFAULT_HYSER = Path("/work/hdd/bijv/miralemzhang/emg_eval/data/hyser")
DEFAULT_OUT = Path("/work/hdd/bijv/miralemzhang/emg_eval/runs/gesture_pretrain")


class GestureDataset(Dataset):
    def __init__(self, refs: list[WindowRef], mean: np.ndarray, std: np.ndarray):
        self.refs = refs
        self.mean = mean.astype(np.float32)
        self.std = std.astype(np.float32)

    def __len__(self) -> int:
        return len(self.refs)

    def __getitem__(self, index: int):
        ref = self.refs[index]
        window = (load_window(ref) - self.mean[:, None]) / self.std[:, None]
        image = torch.from_numpy(np.ascontiguousarray(window))[None, None]
        image = F.interpolate(image, size=(224, 224), mode="bilinear", align_corners=False)
        image = image[0].repeat(3, 1, 1)
        return image, ref.label


def build_model(num_classes: int = 10) -> torch.nn.Module:
    from torchvision.models import resnet18

    model = resnet18(weights=None)
    model.fc = torch.nn.Linear(model.fc.in_features, num_classes)
    return model


def train_fold(
    refs: list[WindowRef],
    held_out: int,
    epochs: int,
    batch_size: int,
    max_steps: int,
    device: torch.device,
    out_dir: Path,
) -> dict:
    train_refs = [ref for ref in refs if ref.subject != held_out]
    test_refs = [ref for ref in refs if ref.subject == held_out]
    if not train_refs or not test_refs:
        raise SystemExit(f"held-out subject {held_out} does not form a train and test split")
    mean, std = channel_stats(train_refs)
    train_set = GestureDataset(train_refs, mean, std)
    test_set = GestureDataset(test_refs, mean, std)
    loader = DataLoader(train_set, batch_size=batch_size, shuffle=True)
    torch.manual_seed(0)
    model = build_model().to(device)
    opt = torch.optim.Adam(model.parameters(), lr=1e-3)
    model.train()
    steps = 0
    for _ in range(epochs):
        for batch_x, batch_y in loader:
            opt.zero_grad(set_to_none=True)
            loss = F.cross_entropy(model(batch_x.to(device)), batch_y.to(device))
            loss.backward()
            opt.step()
            steps += 1
            if max_steps and steps >= max_steps:
                break
        if max_steps and steps >= max_steps:
            break
    model.eval()
    correct = 0
    total = 0
    with torch.no_grad():
        for batch_x, batch_y in DataLoader(test_set, batch_size=batch_size):
            pred = model(batch_x.to(device)).argmax(dim=1).cpu()
            correct += int((pred == batch_y).sum())
            total += int(batch_y.shape[0])
            if max_steps:
                break
    out_dir.mkdir(parents=True, exist_ok=True)
    torch.save(
        {"state_dict": model.state_dict(), "mean": mean, "std": std, "held_out": held_out},
        out_dir / "model.pt",
    )
    metrics = {
        "held_out_subject": held_out,
        "epochs": epochs,
        "steps": steps,
        "train_windows": len(train_refs),
        "test_windows": len(test_refs),
        "test_accuracy": correct / total if total else None,
    }
    (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    return metrics


def summarize(name: str, refs: list[WindowRef]) -> dict:
    found = {subject: sorted(sessions) for subject, sessions in sorted(present_subjects(refs).items())}
    return {
        "dataset": name,
        "windows": len(refs),
        "subjects": found,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--flexwear-root", type=Path, default=DEFAULT_FLEX)
    parser.add_argument("--hyser-root", type=Path, default=DEFAULT_HYSER)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--dataset", choices=("flexwear", "hyser", "both"), default="both")
    parser.add_argument("--epochs", type=int, default=25)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--held-out", type=int, action="append", default=None)
    parser.add_argument("--all-folds", action="store_true")
    parser.add_argument("--require-full", action="store_true")
    parser.add_argument("--check-data", action="store_true")
    parser.add_argument("--train", action="store_true")
    parser.add_argument("--max-steps", type=int, default=0)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    selected = ("flexwear", "hyser") if args.dataset == "both" else (args.dataset,)
    indexed = {}
    if "flexwear" in selected:
        indexed["flexwear"] = index_flexwear(args.flexwear_root)
    if "hyser" in selected:
        indexed["hyser"] = index_hyser(args.hyser_root)
    for name, refs in indexed.items():
        if not refs:
            raise SystemExit(f"{name}: no windows under the given root")
        if args.require_full:
            require_full(name, refs)
    report = {name: summarize(name, refs) for name, refs in indexed.items()}
    print(json.dumps(report, indent=2), flush=True)
    if args.check_data or not args.train:
        return
    if not args.all_folds and not args.held_out:
        raise SystemExit("pass --all-folds or one or more --held-out subjects")
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"device {device}", flush=True)
    for name, refs in indexed.items():
        subjects = sorted(present_subjects(refs))
        held_out = subjects if args.all_folds else args.held_out
        expected = set(FLEX_SUBJECTS if name == "flexwear" else HYSER_SUBJECTS)
        unknown = sorted(set(held_out).difference(subjects))
        if unknown:
            raise SystemExit(f"{name}: held-out subjects not in the index: {unknown}")
        if args.all_folds and args.require_full and set(subjects) != expected:
            raise SystemExit(f"{name}: indexed subjects {subjects} differ from the full subject list")
        for subject in held_out:
            metrics = train_fold(
                refs,
                subject,
                args.epochs,
                args.batch_size,
                args.max_steps,
                device,
                args.output / name / f"heldout_{subject:02d}",
            )
            print(json.dumps({"dataset": name, **metrics}), flush=True)


if __name__ == "__main__":
    main()
