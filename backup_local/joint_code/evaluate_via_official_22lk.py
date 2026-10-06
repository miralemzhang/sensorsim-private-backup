"""Zero-shot eval of our HumanML3D->22lk (SMPL-order) checkpoints on ANY UniMTS
downstream dataset, by REUSING the official loader and only remapping node order.

Why: the official `data.load()` already encodes each dataset's exact sensor->joint
mapping, unit scaling, resample(->20Hz) and wrap-pad(->200) in UniMTS's OWN 22-joint
order. Re-implementing per dataset is error-prone, so we call it verbatim and then
permute the 22 nodes from UniMTS order -> our parts_22lk (standard SMPL) order.

UniMTS joint order (decoded from UniMTS_code/model.py get_edge tree):
  0 pelvis | L-leg 1hip 2knee 3ankle 4foot | R-leg 5hip 6knee 7ankle 8foot |
  spine 9,10,11(chest) | 12 neck 13 head | L-arm 14collar 15sh 16elbow 17wrist |
  R-arm 18collar 19sh 20elbow 21wrist
Our parts_22lk order (model.py Graph):
  0 BASE 1 L_HIP 2 R_HIP 3 SPINE1 4 L_KNEE 5 R_KNEE 6 SPINE2 7 L_ANKLE 8 R_ANKLE
  9 SPINE3 10 L_FOOT 11 R_FOOT 12 NECK 13 L_COLLAR 14 R_COLLAR 15 HEAD
  16 L_SHOULDER 17 R_SHOULDER 18 L_ELBOW 19 R_ELBOW 20 L_WRIST 21 R_WRIST

UNI2OURS[u] = our index for UniMTS node u. VALIDATED against DSADS:
  UniMTS DSADS = torso->11, RA->21, LA->17, RL->6, LL->2
  -> ours          9(SPINE3), 21(R_WRIST), 20(L_WRIST), 5(R_KNEE), 4(L_KNEE)  (correct)
"""
import argparse, importlib.util, os, sys, types
import numpy as np
import torch
from sklearn.metrics import f1_score, precision_score, recall_score, accuracy_score

from contrastive import ContrastiveModule  # OUR 22-node (SMPL-order) model

UNI2OURS = {0:0, 1:1, 2:4, 3:7, 4:10, 5:2, 6:5, 7:8, 8:11, 9:3, 10:6, 11:9,
            12:12, 13:15, 14:13, 15:16, 16:18, 17:20, 18:14, 19:17, 20:19, 21:21}
# permutation vector P (len 22): ours_nodes[:, P] == uni order placed at our idx.
# We fill ours[:, :, UNI2OURS[u], :] = uni[:, :, u, :].
NUM_NODE = 22

OFFICIAL_DIR = "/projects/besp/miralemzhang/UniMTS_orig_eval"
OFFICIAL_DATA = os.path.join(OFFICIAL_DIR, "UniMTS_data")


def _load_official_data_module():
    spec = importlib.util.spec_from_file_location("official_data", os.path.join(OFFICIAL_DIR, "data.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def permute_uni_to_ours(inputs):
    """inputs (N,T,132) in UniMTS node order -> (N,T,132) in our parts_22lk order."""
    N, T, C = inputs.shape
    uni = inputs.reshape(N, T, NUM_NODE, 6)
    ours = torch.zeros_like(uni)
    for u, o in UNI2OURS.items():
        ours[:, :, o, :] = uni[:, :, u, :]
    return ours.reshape(N, T, NUM_NODE * 6)


def rank_metrics(logits, labels):
    order = np.argsort(-logits, axis=1)
    ranks = np.argmax(order == labels[:, None], axis=1)
    rat = {k: float(np.mean(ranks < k)) for k in range(1, 6)}
    mrr = float(np.mean(1.0 / (ranks + 1)))
    return rat, mrr


def evaluate_ckpt(model, ckpt_path, inputs, labels, all_text, device, gyro, bs=128):
    model.model.load_state_dict(torch.load(ckpt_path, map_location=device))
    model.eval()
    y = labels.numpy() if torch.is_tensor(labels) else np.asarray(labels)
    all_text = all_text.to(device)
    logits_all = []
    with torch.no_grad():
        for i in range(0, len(inputs), bs):
            x = inputs[i:i + bs].to(device)
            b, t, c = x.shape
            if not gyro:
                idx = np.array([range(j, j + 3) for j in range(0, c, 6)]).flatten()
                x = x[:, :, idx]
            x = x.reshape(b, t, NUM_NODE, -1).permute(0, 3, 1, 2).unsqueeze(-1)
            logits_per_imu, _ = model(x, all_text)
            logits_all.append(logits_per_imu.detach().cpu().numpy())
    logits = np.concatenate(logits_all, 0)
    pred = logits.argmax(1)
    rat, mrr = rank_metrics(logits, y)
    return dict(acc=accuracy_score(y, pred), f1=f1_score(y, pred, average="macro"),
                prec=precision_score(y, pred, average="macro", zero_division=0),
                rec=recall_score(y, pred, average="macro", zero_division=0),
                rat=rat, mrr=mrr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--datasets", nargs="+", default=["Opp_g", "realworld"])
    ap.add_argument("--ckpt_root", default="checkpoint")
    ap.add_argument("--tags", nargs="+", default=["hml_exp0_d1"])
    ap.add_argument("--which", nargs="+", default=["best_map", "best_auroc", "best_r1", "best_r10", "best_loss"])
    ap.add_argument("--padding_size", type=int, default=200)
    ap.add_argument("--gyro", type=int, default=0)
    args = ap.parse_args()

    device = "cuda" if torch.cuda.is_available() else "cpu"
    od = _load_official_data_module()
    a = types.SimpleNamespace(gyro=args.gyro, stft=0, stage="pretrain")
    model = ContrastiveModule(a).to(device); model.eval()

    for ds in args.datasets:
        try:
            real_inputs, real_masks, real_labels, label_list, all_text, num_classes = od.load(
                ds, args.padding_size, OFFICIAL_DATA, split="test")
        except Exception as e:
            print(f"\n################ {ds}: [SKIP] load failed: {e} ################", flush=True)
            continue
        inputs = permute_uni_to_ours(real_inputs.cpu())
        print(f"\n################ {ds}: inputs={tuple(inputs.shape)} classes={num_classes} ################", flush=True)
        rows = {}
        for which in args.which:
            for tag in args.tags:
                ckpt = os.path.join(args.ckpt_root, tag, f"{which}.pth")
                if not os.path.exists(ckpt):
                    print(f"[skip] {tag}/{which}", flush=True); continue
                r = evaluate_ckpt(model, ckpt, inputs, real_labels, all_text, device, args.gyro)
                rows[f"{tag}/{which}"] = r
        print(f"{'tag/which':28s} {'acc':>7s} {'mF1':>7s} {'R@1':>7s} {'R@3':>7s} {'MRR':>7s}", flush=True)
        for k, r in rows.items():
            print(f"{k:28s} {r['acc']:7.4f} {r['f1']:7.4f} {r['rat'][1]:7.4f} {r['rat'][3]:7.4f} {r['mrr']:7.4f}", flush=True)


if __name__ == "__main__":
    main()
