# /scratch/besp/chuntungzhuang/SelfPAB_2/leoCode/run_upstream_resumable.py
# Modified version with step-based checkpointing for resume support
import os, argparse, torch, numpy as np, random, pytorch_lightning as pl
import src.config, src.datasets, src.models
from pytorch_lightning.loggers import WandbLogger
from pytorch_lightning.callbacks import ModelCheckpoint, EarlyStopping

def main(cfg_path, data_path=None):
    cfg = src.config.UpstreamConfig(cfg_path)

    # seeds
    torch.manual_seed(cfg.SEED); np.random.seed(cfg.SEED); random.seed(cfg.SEED)
    torch.backends.cudnn.benchmark = False
    torch.backends.cudnn.deterministic = True

    ds_root = data_path or cfg.TRAIN_DATA

    # build datasets (hours/splits are controlled by DATASET_ARGS)
    valid_ds = src.datasets.get_dataset(cfg.DATASET, cfg.DATASET_ARGS, ds_root, cfg.CONFIG_PATH, valid_mode=True)
    test_ds  = src.datasets.get_dataset(cfg.DATASET, cfg.DATASET_ARGS, ds_root, cfg.CONFIG_PATH, test_mode=True,  skip_files=getattr(valid_ds, "used_files", []))
    skip = list(getattr(valid_ds, "used_files", [])) + list(getattr(test_ds, "used_files", []))
    train_ds = src.datasets.get_dataset(cfg.DATASET, cfg.DATASET_ARGS, ds_root, cfg.CONFIG_PATH, skip_files=skip)

    # dataloaders
    collate = getattr(train_ds, "collate_fn", None)
    train_dl = torch.utils.data.DataLoader(train_ds, batch_size=cfg.ALGORITHM_ARGS["batch_size"], shuffle=True,  num_workers=cfg.NUM_WORKERS, collate_fn=collate)
    valid_dl = torch.utils.data.DataLoader(valid_ds, batch_size=cfg.ALGORITHM_ARGS["batch_size"], shuffle=False, num_workers=cfg.NUM_WORKERS, collate_fn=collate)
    test_dl  = torch.utils.data.DataLoader(test_ds,  batch_size=cfg.ALGORITHM_ARGS["batch_size"], shuffle=False, num_workers=1,               collate_fn=collate)

    # training schedule
    epochs = cfg.ALGORITHM_ARGS["epochs"]
    total_steps = max(1, len(train_dl)) * epochs
    # validate ~4x per epoch if possible
    val_check_interval = 0.25 if len(train_dl) > 0 else 1.0
    check_val_every_n_epoch = 1

    # wire shapes into model args
    args = dict(cfg.ALGORITHM_ARGS)
    args.update({
        "input_dim":  train_ds.input_shape,
        "output_dim": train_ds.output_shapes,
        "total_step_count": total_steps,
        "sequence_length": getattr(train_ds, "seq_length", None),
    })

    model = src.models.get_model(cfg.ALGORITHM, args)

    # logging/callbacks
    loggers = []
    if getattr(cfg, "WANDB", False) and os.environ.get("WANDB_MODE") != "disabled":
        proj = f"harth_plus_dl_upstream_{cfg.PROJ_NAME}"
        wandb_logger = WandbLogger(project=proj)
        wandb_logger.watch(model, log_graph=False)
        loggers.append(wandb_logger)

    ckpt_dir = cfg.CONFIG_PATH

    # Checkpoint callback for best model (based on val_loss)
    ckpt_best = ModelCheckpoint(
        monitor="val_loss",
        dirpath=ckpt_dir,
        filename="upstream-{epoch:02d}-{val_loss:.4f}",
        save_top_k=1,
        mode="min",
    )

    # Checkpoint callback for step-based saving (every 500 steps) + always save last
    ckpt_step = ModelCheckpoint(
        dirpath=ckpt_dir,
        filename="upstream-step-{step:06d}",
        every_n_train_steps=500,  # Save every 500 training steps
        save_top_k=-1,            # Keep all step checkpoints (no monitor needed)
        save_last=True,           # Always save 'last.ckpt'
    )

    es_cb = EarlyStopping(monitor="val_loss", patience=max(10, total_steps//10), mode="min", verbose=True)

    # Check for existing checkpoint to resume from
    last_ckpt = os.path.join(ckpt_dir, "last.ckpt")
    resume_ckpt = last_ckpt if os.path.exists(last_ckpt) else None
    if resume_ckpt:
        print(f"[RESUME] Found checkpoint: {resume_ckpt}")
    else:
        print("[RESUME] No checkpoint found, starting fresh")

    trainer = pl.Trainer(
        accelerator="gpu",
        devices=cfg.NUM_GPUS if getattr(cfg, "NUM_GPUS", 1) else 1,
        strategy="ddp" if getattr(cfg, "NUM_GPUS", 1) > 1 else "auto",
        logger=loggers if loggers else None,
        callbacks=[ckpt_best, ckpt_step, es_cb],
        max_epochs=epochs,
        num_sanity_val_steps=1,
        log_every_n_steps=1,
        check_val_every_n_epoch=check_val_every_n_epoch,
        val_check_interval=val_check_interval,
    )

    trainer.fit(model, train_dl, valid_dl, ckpt_path=resume_ckpt)

    if len(test_ds) > 0 and ckpt_best.best_model_path:
        best = type(model).load_from_checkpoint(ckpt_best.best_model_path)
        best.eval()
        trainer.test(best, dataloaders=test_dl)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-p", "--params_path", required=True)
    ap.add_argument("-d", "--dataset_path", required=False, default=None)
    a = ap.parse_args()
    main(a.params_path, a.dataset_path)
