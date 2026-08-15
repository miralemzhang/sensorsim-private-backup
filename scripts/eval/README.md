# Motion Downstream Evaluation Pipeline

Single-GPU, single-script evaluation of pretrained backbones on the 12-dataset
motion benchmark, in either **linear probe (LP)** or **full finetune (FF)**
mode.

## Multi-stream joint full finetuning

The multi-stream path is independent of the single-stream LP/FF path above. It
loads one wrist-pretrained checkpoint, makes one trainable encoder per sensor
placement, concatenates all stream embeddings, and jointly finetunes the
encoders plus one linear HAR head.

The dataset adapter is deliberately project-owned. Configure it as
`module.path:function_name`; the function receives the complete resolved config
and returns a mapping (or object with equivalent attributes):

```python
def build_multistream_loaders(cfg):
    return {
        "train": train_loader,  # every batch is (x: [B,K,3,200], y: [B])
        "val": val_loader,
        "test": test_loader,
        "stream_names": ["left_wrist", "waist", "ankle"],
        "num_classes": 8,
        "class_names": ["walk", "run", "sit", "..."],  # optional
    }
```

The factory owns subject/session-disjoint splits, label mapping, missing-stream
handling, and DataLoader batch size. Before training, the runner scans all three
splits and rejects inconsistent stream counts/order, channels, window lengths,
or labels outside `[0, num_classes-1]`. The downstream length lives under
`multistream.window_sec`; `multistream.pretrained.window_sec` remains 30 so the
checkpoint architecture is reconstructed before shorter positional prefixes
are used.

Run one method directly:

```bash
python -m ts_ssl.scripts.run_multistream_full_finetune \
  --config ts_ssl/config/methods/simclr.yaml \
  --config ts_ssl/config/presets/small.yaml \
  --config ts_ssl/config/multistream_full_finetune.yaml \
  --config path/to/your_dataset.yaml \
  --checkpoint /path/to/simclr/last.ckpt \
  --dataset-factory your_package.multistream_data:build_multistream_loaders
```

Submit one or all six canonical methods:

```bash
scripts/eval/submit_multistream_eval.sh simclr /path/to/last.ckpt \
  your_package.multistream_data:build_multistream_loaders path/to/dataset.yaml v1

scripts/eval/submit_all_multistream.sh \
  your_package.multistream_data:build_multistream_loaders path/to/dataset.yaml v1
```

Each run writes `best_joint_model.pt`, `metadata.json`, `metadata.csv`,
`metrics.csv`, `training_history.csv`, `training_curves.png`, and both PNG/CSV
versions of the confusion matrix.
The checkpoint contains all K encoders, the fusion head, optimizer/scheduler
states at the best epoch, stream ordering, source checkpoint, and resolved
configuration. It can be reconstructed for inference with
`ts_ssl.eval.multistream_full_finetune.load_joint_model(...)`.

The same code path handles every supported method (`simclr`, `dino`,
`ar_transformer`, `ar_gru`, `patchtst`, `relcon`) — there is no per-model branching, no
per-dataset branching, no per-precision branching. If you find yourself adding
a `if method == ...` here, you're probably wrong; fix the per-method
`encode()` instead.

---

## TL;DR

```bash
# One method × one mode × all 12 datasets
scripts/eval/submit_eval.sh ar_transformer linear_probe \
    /work/hdd/bgbj/motion_checkpoints/ar_transformer/last.ckpt v1

scripts/eval/submit_eval.sh ar_transformer full_finetune \
    /work/hdd/bgbj/motion_checkpoints/ar_transformer/last.ckpt v1 \
    FT_LR=2e-5 FT_WD=0.1

# Everything (6 methods × 2 modes = 12 jobs) using canonical checkpoints
scripts/eval/submit_all.sh v1
```

Outputs land in
`logs/motion_eval__<METHOD>__<MODE>__<SLURM_JOB_ID>/` with these key files:

| File | Contents |
|---|---|
| `linear_probe_results.txt` | Human-readable per-dataset metrics + summary stats (used for both LP and FF runs — name is historical) |
| `linear_probe_results.csv` | Same data, machine-readable |
| `linear_probe_metadata.json` | Full hydra config snapshot, ckpt path, split path, dataset list |
| `linear_probe_plots.png` | Per-dataset metric bars |
| `finetune_loss_curves__<MODE>.png` | Train/val loss curves per dataset |
| `stdout.log` / `stderr.log` | Raw program output |
| `run_meta.txt` | Quick `ckpt:`, `split:`, `method:`, `mode:` provenance |

---

## Pipeline architecture

```
submit_all.sh                     # batch wrapper: METHOD × MODE matrix
└── submit_eval.sh                # convenience submitter for one job
    └── eval_motion.sbatch        # the only SLURM script (single-GPU, 2 hr wall)
        └── python -m ts_ssl.run  # hydra entrypoint → motion_linear_probe.py
```

* `eval_motion.sbatch` is the source of truth for SLURM resources, env vars,
  and Hydra overrides. All tuning knobs are env vars at the top of that file.
* `submit_eval.sh` is a thin wrapper that just builds `--export=...` and calls
  `sbatch`. It already handles the common gotcha of SLURM splitting
  `--export` on commas (e.g. `DATASETS=[a,b,c]`) — see comment in the script.
* `submit_all.sh` is a one-shot for the canonical methods.

### SLURM resources

```
--gres=gpu:1          # single GH200
--cpus-per-task=8     # enough for 8 dataloader workers + main thread
--mem=128G            # GH200 unified memory; we no longer need the old 700G
                      # workaround that DataParallel forced
--time=2:00:00        # ghx4-interactive wall
--partition=ghx4-interactive
--account=bftf-dtai-gh
```

If a single FF job for a given method blows the 2 hr wall, switch to
**per-dataset** submission (one job per dataset) — the wrapper accepts
`DATASETS='[harth]'` etc.

---

## Required env vars

| Var | Example | Notes |
|---|---|---|
| `METHOD` | `ar_transformer` | One of `simclr`, `dino`, `ar_transformer`, `ar_gru`, `patchtst`, `relcon` |
| `MODE` | `linear_probe` or `full_finetune` | |
| `CKPT_PATH` | `/work/hdd/bgbj/motion_checkpoints/ar_transformer/last.ckpt` | Symlinks are fine |

`submit_eval.sh` takes them positionally; `eval_motion.sbatch` reads them as
env vars.

## Optional env vars (most-tuned first)

| Var | Default | Purpose |
|---|---|---|
| `BATCH_SIZE` | `2048` | LP batch size |
| `FT_BATCH_SIZE` | `1024` | FF batch size (smaller — autograd graph in GPU) |
| `FT_LR` | `1e-4` | FF learning rate. **Use `2e-5` if you see overfitting** (val_loss climbing while train_loss falls). |
| `FT_WD` | `0.05` | FF weight decay. **Use `0.1` together with the lower LR**. |
| `FT_EPOCHS` | `200` | FF max epochs (early stopping usually kicks in well before this) |
| `LP_EPOCHS` | `200` | LP max epochs |
| `FT_ES_PATIENCE` | `20` | FF early-stop patience |
| `FT_ES_WARMUP` | `30` | FF early-stop warmup |
| `FT_ES_MIN_EPOCHS` | `50` | FF early-stop min-epochs floor |
| `LP_ES_PATIENCE` | _unset_ | If set, enables LP early stopping (off by default) |
| `LP_ES_WARMUP` | `0` | LP early-stop warmup, only used when LP early stopping is enabled |
| `LP_ES_MIN_EPOCHS` | `0` | LP early-stop min-epochs floor, only used when LP early stopping is enabled |
| `LP_CB_SCHEME` | `inv_sqrt` | LP class-weighted CE scheme (`inv_sqrt` or `inv_freq`) |
| `FT_CB_SCHEME` | `inv_sqrt` | FF class-weighted CE scheme (`inv_sqrt` or `inv_freq`) |
| `PRECISION` | `32-true` | Trainer precision. LP embedding extraction always runs in fp32 regardless (precision-critical). |
| `DATASETS` | all 12 | Comma-separated, **must** be wrapped in `[]`, e.g. `[harth,wisdm]` |
| `SPLIT_DIR` | `ts_ssl/eval/splits_30s_stride1s` | Frozen split directory |
| `EXTRA_ARGS` | _empty_ | Free-form Hydra overrides, space-separated |

`submit_eval.sh` forwards any `KEY=VALUE` arg after `JOB_TAG` into the env, so
this is the canonical way to override:

```bash
scripts/eval/submit_eval.sh ar_transformer full_finetune \
    /work/hdd/bgbj/motion_checkpoints/ar_transformer/last.ckpt overfit_fix \
    FT_LR=2e-5 FT_WD=0.1 FT_ES_WARMUP=50 FT_ES_MIN_EPOCHS=80
```

To restrict to a subset of datasets:

```bash
scripts/eval/submit_eval.sh simclr full_finetune \
    /work/hdd/bgbj/motion_checkpoints/simclr/last.ckpt smoke \
    DATASETS='[HHAR,harth]'
```

(The wrapper detects values containing commas and exports them in the parent
shell rather than via `--export`, because SLURM splits `--export` on commas.)

---

## What the pipeline does, end-to-end

1. **Backbone load.** `module = build_method(METHOD); module.load_state_dict(ckpt, strict=...)`.
   `strict=True` for DINO, SimCLR, PatchTST, and SSL-Wearables; controlled by
   `_should_strict_load_backbone`. RelCon intentionally uses non-strict loading
   because the downstream adapter keeps only the ResNet1D backbone and ignores
   pretraining-only MotifDist keys. **If you swap in a new pretraining repo and
   the backbone keys don't match, fix the architecture, don't relax strictness.**
2. **Per-dataset loop** over `DATASETS`. For each dataset:
   * Load frozen split from `SPLIT_DIR/<dataset>/...` (overlap stride 20
     samples, i.e. 1 s at 20 Hz — same stride used by `splits_30s_stride1s`).
   * **LP path:** `module.encode(x)` → cache fp32 embeddings for
     train/val/test → train a single `nn.Linear` on top with
     class-weighted cross-entropy → evaluate on test set.
   * **FF path:** wrap `module.encode` + new linear head as a single trainable
     module → train end-to-end with class-weighted CE, AdamW, early stopping
     → evaluate on test set.
3. **Metrics computed** per dataset: `accuracy`, `balanced_accuracy`,
   `f1_macro`, `f1_weighted`, `auc_roc` (one-vs-rest), `auc_pr`, plus the
   epoch at which validation loss bottomed (`BestEp`).
4. **Aggregate** mean/median/min/max/std across datasets.
5. **Persist** results table (txt + csv), plots, and full metadata.

---

## Special notices / footguns

These are the things that have actually bitten us. Read before debugging.

1. **Backbone exposes `encode()`, not `forward()`.**
   Every method module must implement `encode(x: [B,C,T]) -> [B,D]` returning
   the **pre-head, pooled** representation. SimCLR returns the encoder output
   (no projection). DINO returns the student backbone output (no DINO head).
   PatchTST returns the pretrained PatchTST backbone output, mean-pooled over
   patches, with no reconstruction head or masking. RelCon returns the pooled
   ResNet1D backbone embedding, without MotifDist. AR-Transformer / AR-GRU return their pooled patch embedding under their
   `encode_mode` (default `mean_causal` for AR-Transformer, matching causal
   training). LP/FF both call `module.encode(x)` exclusively — `forward()` is
   only used during pretraining.
   * If you add a new method, add an `encode()`. Do **not** plumb a
     `forward()` shortcut into the eval pipeline.
   * If you change `encode_mode` in a method module, the LP/FF numbers will
     move — that's expected.

2. **`eval_motion.window_sec` defaults to `null`.**
   Older configs hardcoded `eval_motion.window_sec=10`, which silently picked
   the 10-second split directory even when `data.window_sec=30` was
   overridden. We now set it to `null` in `default.yaml` and explicitly pass
   `eval_motion.window_sec=30` from the sbatch. **Don't put a number back
   into `default.yaml`.**

3. **bf16 evaluation needs explicit `.float()` before `.numpy()`.**
   `torch.amp.autocast` casts logits to bf16; calling `.cpu().numpy()` on
   bf16 throws `TypeError: Got unsupported ScalarType BFloat16`. We cast with
   `softmax(logits.float(), dim=1)` at three sites in
   `motion_linear_probe.py` (LP eval, FF aggregate eval, FF test loop). If
   you add a new eval site, do the same.

4. **LP embedding extraction runs in fp32.**
   We removed the autocast wrapper around `_encode_dataset`. This used to be
   masked by DataParallel's thread-local autocast behavior. The single-GPU
   path now defaults to `PRECISION=32-true` for FF as well, so LP and FF are
   both fp32 unless you explicitly override `PRECISION`. Keeping LP embeddings
   fp32 is intentional to avoid distorting the linear probe signal.

5. **No DataParallel anywhere.**
   We deleted the `_make_parallel_encoder` / `nn.DataParallel` wrapping
   throughout `motion_linear_probe.py`. The unified pipeline assumes one GPU
   per job. If you re-introduce DP, you also need to (a) re-introduce
   per-precision workarounds for the bf16-numpy bug, and (b) eat the host-RAM
   accumulation that historically OOMed AR-Transformer FF on harth/wisdm.
   Don't.

6. **DataLoader settings are unified across LP and FF.**
   `_loader_kwargs(batch_size=...)` is the only loader builder. There is no
   separate FF loader path with `ft_num_workers` etc.; all of those env vars
   were removed from the sbatch. Tune `BATCH_SIZE` / `FT_BATCH_SIZE` only.

7. **Class-weighted CE is on for both LP and FF on every dataset.**
   Weights are computed from the train split, using `inv_sqrt` by default
   (`LP_CB_SCHEME` / `FT_CB_SCHEME`). `inv_freq` is still available for
   ablations, but it is no longer the default because it can over-amplify rare
   classes. The sbatch does not currently expose a flag to disable weighting;
   if you need an unweighted comparison, override via `EXTRA_ARGS`:
   ```
   EXTRA_ARGS="eval_motion.linear_probe.class_balanced_loss=false eval_motion.finetune.class_balanced_loss=false"
   ```

8. **HHAR LP is structurally noisy.**
   With ~10 recordings and a subject-disjoint frozen split, expect ~0.25 acc
   from any backbone. This isn't a regression — it's the dataset/split
   combination. Verified by running the same pipeline against the previous
   `ar_transformer` checkpoint (identical ~0.25). Don't chase it as a bug.

9. **Wall-time budget.**
   * LP for one method × all 12 datasets: ~12–17 min total.
   * FF for one method × all 12 datasets: ~90–110 min, dominated by `harth`
     (~30 min), `Recofit` (~15–20 min), and `wisdm` (~15–25 min). Cuts close
     to the 2 hr `ghx4-interactive` wall. If a job hits the wall, fall back
     to per-dataset submission.

10. **Symlinked checkpoints are fine.** `_load_backbone_from_path` resolves
    them via `torch.load`. Just make sure the symlink target is on a node-
    accessible filesystem (`/work/hdd/bgbj/...` works).

---

## Adding a new method

1. Implement `ts_ssl/methods/<method>.py` with a `<Method>Module` exposing:
   * `__init__(cfg)` (consumed by `build_method`)
   * `encode(x: [B,C,T]) -> [B,D]` returning the pooled, pre-head embedding
2. Add `ts_ssl/config/methods/<method>.yaml`.
3. Verify checkpoint loads strictly: temporarily set
   `_should_strict_load_backbone` to return `True` for your method and run
   one LP smoke job — any missing/unexpected keys will fail loudly. Fix the
   architecture, then keep `strict=True` permanently.
4. Add the canonical checkpoint path to `submit_all.sh`'s `CKPTS` map.

That's it — no changes to `eval_motion.sbatch` or `motion_linear_probe.py`
should be needed.

---

## Adding a new dataset

1. Generate a frozen split under `ts_ssl/eval/splits_30s_stride1s/<dataset>/`
   with the same metadata schema (`placement`, `seed`, `strategy`,
   `stride_duration_s`, `stride_samples`, `train_frac`, `val_frac`, plus
   per-recording assignments).
2. Append the dataset name to the `DATASETS` default in
   `eval_motion.sbatch`.
3. Re-run; the loader will auto-discover.

---

## Quick monitoring recipes

```bash
# All my running/queued jobs
squeue -u $USER -o "%i %j %T %M %l %R"

# Recent finished jobs with timing
sacct -u $USER --starttime=$(date -d '6 hours ago' +%FT%H:%M) \
      --format=JobID,JobName%50,State,Elapsed -P \
  | grep -v "\.batch\|\.extern"

# Live FF dataset progress for job <JID>
grep -E "Evaluating|EarlyStopping|Test accuracy" \
     logs/motion_eval__*__full_finetune__<JID>/stdout.log | tail
```

---

## Where things live

| Path | What |
|---|---|
| `scripts/eval/eval_motion.sbatch` | The SLURM script (resources, env vars, Hydra overrides) |
| `scripts/eval/submit_eval.sh` | Single-job wrapper |
| `scripts/eval/submit_all.sh` | All-methods × both-modes wrapper |
| `ts_ssl/eval/motion_linear_probe.py` | Core LP + FF logic, per-dataset loop, metrics, plotting |
| `ts_ssl/eval/splits_30s_stride1s/` | Frozen evaluation splits |
| `ts_ssl/methods/*.py` | Backbone Lightning modules; each must expose `encode()` |
| `ts_ssl/config/default.yaml` | Hydra defaults (don't put `eval_motion.window_sec=10` back) |
| `ts_ssl/config/methods/*.yaml` | Per-method method/model config |
| `/work/hdd/bgbj/motion_checkpoints/` | Canonical pretrained checkpoints |
| `logs/motion_eval__<METHOD>__<MODE>__<JID>/` | Per-job outputs |
