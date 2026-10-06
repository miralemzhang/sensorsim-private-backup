import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

import argparse
import os
import random
import clip
import wandb
import datetime
import json
import torch.optim as optim
import torch.distributed as dist
from torch.nn.parallel import DistributedDataParallel as DDP
from torch.utils.data.distributed import DistributedSampler

from collections import Counter

from data import CLIPDataset
from utils import augment_data
from contrastive import ContrastiveModule


def _save_last_and_resume(save_path, core, optimizer, scheduler, epoch_done,
                          global_step, best, best_loss):
    """last.pth stays a raw ST-GCN/CLIP state_dict (eval scripts load it).
    resume.pth is the full trainer snapshot for a later --resume."""
    torch.save(core.model.state_dict(), os.path.join(save_path, 'last.pth'))
    torch.save({
        'model': core.model.state_dict(),
        'optimizer': optimizer.state_dict(),
        'scheduler': None if scheduler is None else scheduler.state_dict(),
        'epoch_done': int(epoch_done),
        'global_step': int(global_step),
        'best': dict(best),
        'best_loss': float(best_loss),
    }, os.path.join(save_path, 'resume.pth'))


def _best_from_history(history):
    best = {'auroc': -1.0, 'map': -1.0, 'r1': -1.0, 'r10': -1.0}
    best_loss = float('inf')
    for rec in history:
        for k in best:
            if rec[k] > best[k]:
                best[k] = rec[k]
        if rec['val_loss'] < best_loss:
            best_loss = rec['val_loss']
    return best, best_loss


def _completed_epoch(history, steps_per_epoch):
    """Last 1-based epoch that has a full steps_per_epoch of logs.
    A TIMEOUT mid-epoch leaves a partial epoch in history.json; last.pth is
    the previous completed epoch, so we must not resume from the partial."""
    counts = Counter(rec['epoch'] for rec in history)
    done = 0
    for epoch in sorted(counts):
        if counts[epoch] >= steps_per_epoch:
            done = epoch
    return done


def _maybe_resume(args, core, optimizer, scheduler, save_path, steps_per_epoch,
                  is_main):
    """Minimal-impact continue from last.pth / resume.pth.

    Restores: weights, cosine position (same lr), epoch, global_step, best_*,
    history. Optimizer momentum is restored only if resume.pth exists (written
    from this patch onward). The current last.pth files are weights-only, so
    the first continue after the 24h TIMEOUT rebuilds AdamW moments.
    """
    start_epoch = 0
    global_step = 0
    best = {'auroc': -1.0, 'map': -1.0, 'r1': -1.0, 'r10': -1.0}
    best_loss = float('inf')
    history = []
    if not args.resume:
        return start_epoch, global_step, best, best_loss, history

    resume_path = os.path.join(save_path, 'resume.pth')
    last_path = os.path.join(save_path, 'last.pth')
    hist_path = os.path.join(save_path, 'history.json')
    opt_loaded = False
    sched_loaded = False
    if os.path.isfile(resume_path):
        blob = torch.load(resume_path, map_location='cpu', weights_only=False)
        core.model.load_state_dict(blob['model'])
        optimizer.load_state_dict(blob['optimizer'])
        opt_loaded = True
        if scheduler is not None and blob.get('scheduler') is not None:
            scheduler.load_state_dict(blob['scheduler'])
            sched_loaded = True
        start_epoch = int(blob['epoch_done'])
        global_step = int(blob['global_step'])
        best = dict(blob['best'])
        best_loss = float(blob['best_loss'])
    elif os.path.isfile(last_path):
        sd = torch.load(last_path, map_location='cpu', weights_only=False)
        if isinstance(sd, dict) and 'model' in sd and 'global_step' in sd:
            core.model.load_state_dict(sd['model'])
            if 'optimizer' in sd:
                optimizer.load_state_dict(sd['optimizer'])
                opt_loaded = True
            if scheduler is not None and sd.get('scheduler') is not None:
                scheduler.load_state_dict(sd['scheduler'])
                sched_loaded = True
            start_epoch = int(sd['epoch_done'])
            global_step = int(sd['global_step'])
            best = dict(sd['best'])
            best_loss = float(sd['best_loss'])
        else:
            core.model.load_state_dict(sd)
    else:
        raise FileNotFoundError(
            f'--resume set but neither {resume_path} nor {last_path} exists')

    if os.path.isfile(hist_path):
        with open(hist_path) as f:
            history = json.load(f)
        done = _completed_epoch(history, steps_per_epoch)
        if start_epoch == 0 and done > 0:
            start_epoch = done
            global_step = done * steps_per_epoch
        # Always take the running max from history so a killed mid-epoch's
        # best_*.pth (saved before TIMEOUT) cannot be overwritten by the
        # first noisy val batch of the resumed job.
        h_best, h_loss = _best_from_history(history)
        for k in best:
            if h_best[k] > best[k]:
                best[k] = h_best[k]
        if h_loss < best_loss:
            best_loss = h_loss
        history = [r for r in history if r['step'] <= global_step]

    if scheduler is not None and not sched_loaded:
        # Replay cosine to the completed step. Constructor already stepped to
        # last_epoch=0; N more step() calls match N training scheduler.step().
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            for _ in range(global_step):
                scheduler.step()

    if is_main:
        lr = optimizer.param_groups[0]['lr']
        print(f'[resume] tag={args.run_tag} next_epoch={start_epoch + 1} '
              f'step={global_step} lr={lr:.6e} optimizer='
              f'{"restored" if opt_loaded else "fresh-AdamW"} '
              f'best_loss={best_loss:.4f} auroc={best["auroc"]:.4f} '
              f'map={best["map"]:.4f} r1={best["r1"]:.4f} r10={best["r10"]:.4f} '
              f'history={len(history)}', flush=True)
        if global_step % steps_per_epoch != 0:
            print(f'[resume][warn] step {global_step} is not a multiple of '
                  f'steps/epoch {steps_per_epoch}', flush=True)
    return start_epoch, global_step, best, best_loss, history


def _step(fwd_module, batch, args, training):
    """One forward + contrastive loss. Mirrors the original single-GPU logic:
    mask -> (train-only) rotation aug -> optional gyro drop / stft -> reshape to
    19 joints -> in-batch InfoNCE. Returns (loss, batch_size)."""
    inputs_imu = batch['imu'].float().cuda(non_blocking=True)
    inputs_text = clip.tokenize(batch['text'], truncate=True).cuda(non_blocking=True)
    mask = batch['mask'].float().cuda(non_blocking=True)

    input = inputs_imu * mask

    # rotation-invariant augmentation is a TRAIN-time transform only, so the val
    # loss stays a stable, deterministic-ish alignment metric.
    if training and args.aug:
        input = augment_data(input)

    if not args.gyro:
        b, t, c = input.shape
        indices = np.array([range(i, i + 3) for i in range(0, c, 6)]).flatten()
        input = input[:, :, indices]

    b, t, c = input.shape
    if args.stft:
        input_stft = input.permute(0, 2, 1).reshape(b * c, t)
        input_stft = torch.abs(torch.stft(input_stft, n_fft=25, hop_length=28, onesided=False, center=True, return_complex=True))
        input_stft = input_stft.reshape(b, c, input_stft.shape[-2], input_stft.shape[-1]).reshape(b, c, t).permute(0, 2, 1)
        input = torch.cat((input, input_stft), dim=-1)

    input = input.reshape(b, t, 22, -1).permute(0, 3, 1, 2).unsqueeze(-1)

    logits_per_imu, logits_per_text = fwd_module(input, inputs_text)
    labels = torch.arange(len(batch['imu'])).cuda()
    loss = F.cross_entropy(logits_per_imu / args.temperature, labels, reduction="mean")
    return loss, len(batch['imu']), logits_per_imu


def _cycle(loader):
    """Infinite iterator over a DataLoader (for per-step validation sampling)."""
    while True:
        for b in loader:
            yield b


def _retrieval_metrics(logits):
    """imu->text in-batch retrieval metrics from a scaled similarity matrix
    S=logits (row = imu query, col = text, diagonal = positive). Direction is
    imu->text ONLY, matching the downstream zero-shot task (input = IMU signal,
    output = the matching text/label). logit_scale is a positive constant and
    does not change ranking or AUROC.

    Each query has exactly one positive, so with
      rank_i = 1 + #{texts scored strictly above the true text}:
      recall@1  = mean(rank == 1)
      recall@10 = mean(rank <= 10)
      mAP       = mean(1 / rank)              (single positive => AP == MRR)
      AUROC     = mean((B - rank) / (B - 1))  (per-query: frac. of negatives
                                               ranked below the positive)"""
    S = logits.detach().float()
    B = S.shape[0]
    idx = torch.arange(B, device=S.device)
    pos = S[idx, idx].unsqueeze(1)
    rank = 1 + (S > pos).sum(dim=1)                  # imu->text rank of the true text
    rankf = rank.float()
    return {
        'auroc': ((B - rankf) / (B - 1)).mean().item(),
        'map':   (1.0 / rankf).mean().item(),
        'r1':    (rank == 1).float().mean().item(),
        'r10':   (rank <= 10).float().mean().item(),
    }


@torch.no_grad()
def _val_batch_metrics(core, batch, args):
    """One val batch (size = UniMTS batch, 64) -> (val_loss, metrics dict).
    Uses the unwrapped module in eval mode with no augmentation, then restores
    the previous train/eval state so DDP training continues unaffected."""
    was_training = core.training
    core.eval()
    loss, _, logits = _step(core, batch, args, training=False)
    m = _retrieval_metrics(logits)
    if was_training:
        core.train()
    return loss.item(), m


@torch.no_grad()
def _full_val_metrics(core, val_loader, args):
    """Average val_loss + per-batch retrieval metrics over the ENTIRE val set
    (val_mode='epoch'). Each batch keeps the same in-batch (64-negative) metric
    definition as the per-step path, then we mean over batches -> a low-variance
    selector that is largely immune to the per-step single-batch + random-text
    noise. Restores the prior train/eval state."""
    was_training = core.training
    core.eval()
    tot_loss = 0.0
    agg = {'auroc': 0.0, 'map': 0.0, 'r1': 0.0, 'r10': 0.0}
    nb = 0
    for vb in val_loader:
        loss, _, logits = _step(core, vb, args, training=False)
        m = _retrieval_metrics(logits)
        tot_loss += loss.item()
        for k in agg:
            agg[k] += m[k]
        nb += 1
    if was_training:
        core.train()
    nb = max(1, nb)
    return tot_loss / nb, {k: agg[k] / nb for k in agg}


def main(args):

    # ---- DDP setup (falls back to single-GPU when not launched via torchrun) ----
    world_size = int(os.environ.get('WORLD_SIZE', 1))
    local_rank = int(os.environ.get('LOCAL_RANK', 0))
    distributed = world_size > 1
    if distributed:
        dist.init_process_group(backend='nccl')
        torch.cuda.set_device(local_rank)
    rank = dist.get_rank() if distributed else 0
    is_main = rank == 0

    # ---- data: clip-level 8:1:1 split, background already excluded ----
    args.split = 'train'
    train_dataset = CLIPDataset(args)
    args.split = 'val'
    val_dataset = CLIPDataset(args)

    # val fix: the split file lists val idx grouped by clip (30 consecutive draws
    # per clip), so an unshuffled val batch of 64 holds only ~3 clips -> ~3 unique
    # captions -> in-batch InfoNCE collides (identical text columns) and the loss
    # is structurally inflated and not comparable to the shuffled train loss.
    # Pre-shuffle val ONCE with a fixed seed: batches now hold ~64 distinct clips
    # (same scale as train) and the composition is identical every epoch, so the
    # val curve reflects only the model. Sampler stays shuffle=False (it shards
    # this already-diverse order); drop_last keeps every batch the same size.
    random.Random(1234).shuffle(val_dataset.paths)

    train_sampler = DistributedSampler(train_dataset, shuffle=True) if distributed else None
    train_loader = torch.utils.data.DataLoader(
        train_dataset, batch_size=args.batch_size, sampler=train_sampler,
        shuffle=(train_sampler is None), num_workers=8, pin_memory=True, drop_last=True)

    # per-step validation runs on rank0 only, cycling over the FULL pre-shuffled
    # val set (no DDP sharding). val batch_size = args.batch_size (=64, matches
    # UniMTS), drop_last keeps every batch at 64 so metrics are comparable.
    val_loader = None
    val_iter = None
    if is_main:
        val_loader = torch.utils.data.DataLoader(
            val_dataset, batch_size=args.batch_size, sampler=None,
            shuffle=False, num_workers=4, pin_memory=True, drop_last=True)
        # step mode: cycle one 64-batch per train step. epoch mode: iterate the
        # FULL val_loader once at each epoch end (see below), so no cycle needed.
        if args.val_mode == 'step':
            val_iter = _cycle(val_loader)

    if is_main:
        print(f"[data] train={len(train_dataset)} val={len(val_dataset)} "
              f"| world_size={world_size} batch/gpu={args.batch_size} "
              f"| text_mode={args.text_mode} mmfit_wrist_only={args.mmfit_wrist_only} "
              f"expand={args.expand_rephrases} random_one_draw={args.random_one_draw} "
              f"split_file={os.path.basename(args.split_file)}", flush=True)
        date = datetime.datetime.now().strftime("%d-%m-%y_%H:%M")
        wandb.init(project='UniMTS', name=f"{args.run_tag}_{args.stage}_{date}")

    # ---- model ----
    model = ContrastiveModule(args).cuda()
    if distributed:
        model = DDP(model, device_ids=[local_rank], find_unused_parameters=True)
    core = model.module if distributed else model

    # optimizer: AdamW (decoupled weight decay) when --weight_decay>0 as an
    # explicit regularizer against the observed early overfitting; otherwise the
    # original plain Adam (backward-compatible with the 5-exp runs).
    if args.weight_decay > 0:
        optimizer = optim.AdamW(model.parameters(), lr=1e-4, weight_decay=args.weight_decay)
    else:
        optimizer = optim.Adam(model.parameters(), lr=1e-4)

    # lr schedule: linear warmup -> cosine decay to 0 over the full planned
    # horizon (num_epochs * steps/epoch). This is the standard CLIP/contrastive
    # recipe. len(train_loader) is the PER-GPU step count (drop_last + sharded),
    # matching how scheduler.step() is called once per optimizer step on every rank.
    scheduler = None
    steps_per_epoch = len(train_loader)
    if args.scheduler == 'cosine':
        import math
        total_steps = max(1, args.num_epochs * steps_per_epoch)
        warmup_steps = int(args.warmup_ratio * total_steps)

        def _lr_lambda(step):
            if step < warmup_steps:
                return (step + 1) / max(1, warmup_steps)
            progress = (step - warmup_steps) / max(1, total_steps - warmup_steps)
            return 0.5 * (1.0 + math.cos(math.pi * min(1.0, progress)))

        scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, _lr_lambda)
        if is_main:
            print(f"[sched] cosine w/ warmup | wd={args.weight_decay} "
                  f"total_steps={total_steps} warmup_steps={warmup_steps} "
                  f"steps/epoch={steps_per_epoch}", flush=True)

    save_path = './checkpoint/%s/' % args.run_tag
    if is_main and not os.path.exists(save_path):
        os.makedirs(save_path)

    # per-step validation: each retrieval metric keeps its own best ckpt (raw,
    # no smoothing). val_loss is still computed/logged for later curves and kept
    # as best_loss.pth for comparison with the metric-selected checkpoints.
    start_epoch, global_step, best, best_loss, history = _maybe_resume(
        args, core, optimizer, scheduler, save_path, steps_per_epoch, is_main)
    if distributed:
        dist.barrier()

    for epoch in range(start_epoch, args.num_epochs):
        if distributed:
            train_sampler.set_epoch(epoch)

        model.train()
        for batch in train_loader:
            loss, n, _ = _step(model, batch, args, training=True)
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
            if scheduler is not None:
                scheduler.step()
            global_step += 1

            # ---- per-step validation on rank0 (one 64-sample val batch) ----
            if is_main and args.val_mode == 'step':
                vb = next(val_iter)
                val_loss, m = _val_batch_metrics(core, vb, args)
                train_loss = loss.item()

                rec = {'step': global_step, 'epoch': epoch + 1,
                       'train_loss': train_loss, 'val_loss': val_loss,
                       'lr': optimizer.param_groups[0]['lr'],
                       'auroc': m['auroc'], 'map': m['map'],
                       'r1': m['r1'], 'r10': m['r10']}
                history.append(rec)
                wandb.log(rec)

                # each metric selects its own best ckpt (higher is better)
                for k in best:
                    if m[k] > best[k]:
                        best[k] = m[k]
                        torch.save(core.model.state_dict(),
                                   os.path.join(save_path, f'best_{k}.pth'))
                if val_loss < best_loss:
                    best_loss = val_loss
                    torch.save(core.model.state_dict(),
                               os.path.join(save_path, 'best_loss.pth'))

                if global_step % 50 == 0:
                    print(f'[e{epoch+1} s{global_step}] train={train_loss:.4f} '
                          f'val={val_loss:.4f} auroc={m["auroc"]:.4f} '
                          f'map={m["map"]:.4f} r1={m["r1"]:.4f} r10={m["r10"]:.4f}',
                          flush=True)
                if global_step % 200 == 0:
                    with open(os.path.join(save_path, 'history.json'), 'w') as f:
                        json.dump(history, f)

        # ---- end of epoch (rank0): epoch-val + last + periodic ckpt + flush ----
        if is_main:
            # val_mode='epoch': best-ckpt selection on FULL-val averaged metrics
            # (one selection point per epoch -> denoised, low max-selection bias).
            if args.val_mode == 'epoch':
                val_loss, m = _full_val_metrics(core, val_loader, args)
                rec = {'step': global_step, 'epoch': epoch + 1,
                       'train_loss': loss.item(), 'val_loss': val_loss,
                       'lr': optimizer.param_groups[0]['lr'],
                       'auroc': m['auroc'], 'map': m['map'],
                       'r1': m['r1'], 'r10': m['r10']}
                history.append(rec)
                wandb.log(rec)
                for k in best:
                    if m[k] > best[k]:
                        best[k] = m[k]
                        torch.save(core.model.state_dict(),
                                   os.path.join(save_path, f'best_{k}.pth'))
                if val_loss < best_loss:
                    best_loss = val_loss
                    torch.save(core.model.state_dict(),
                               os.path.join(save_path, 'best_loss.pth'))
                print(f'[epoch {epoch+1} full-val] val={val_loss:.4f} '
                      f'auroc={m["auroc"]:.4f} map={m["map"]:.4f} '
                      f'r1={m["r1"]:.4f} r10={m["r10"]:.4f}', flush=True)

            _save_last_and_resume(
                save_path, core, optimizer, scheduler, epoch + 1,
                global_step, best, best_loss)
            if (epoch + 1) % args.log == 0:
                torch.save(core.model.state_dict(), os.path.join(save_path, f'epoch_{epoch+1}.pth'))
            with open(os.path.join(save_path, 'history.json'), 'w') as f:
                json.dump(history, f)
            print(f'[epoch {epoch+1}/{args.num_epochs} done] '
                  f'best auroc={best["auroc"]:.4f} map={best["map"]:.4f} '
                  f'r1={best["r1"]:.4f} r10={best["r10"]:.4f} '
                  f'loss={best_loss:.4f}', flush=True)

    if is_main:
        torch.save(core.model.state_dict(), os.path.join(save_path, f'epoch_{args.num_epochs}.pth'))
        with open(os.path.join(save_path, 'history.json'), 'w') as f:
            json.dump(history, f)
        print(f'[done] best auroc={best["auroc"]:.4f} map={best["map"]:.4f} '
              f'r1={best["r1"]:.4f} r10={best["r10"]:.4f} loss={best_loss:.4f}', flush=True)

    if distributed:
        dist.destroy_process_group()


if __name__ == "__main__":

    parser = argparse.ArgumentParser(description='Unified Pre-trained Motion Time Series Model')

    # data
    parser.add_argument('--padding_size', type=int, default='200', help='padding size (default: 200)')
    parser.add_argument('--sample', type=float, default='1', help='pre-training down-sample ratio (default: 1)')
    parser.add_argument('--data_path', type=str, default='./data/', help='/path/to/data/')
    parser.add_argument('--split_file', type=str, default='', help='splits json (train/val/test stream idx); enables split mode')
    parser.add_argument('--text_mode', type=str, default='full', choices=['full', 'seed', 'label'],
                        help="training text source: full=seed+3 rephrases (random line), "
                             "seed=first line only (no rephrase), label=activity_name from manifest")
    parser.add_argument('--expand_rephrases', type=int, default=0,
                        help="full mode only: 1=emit every caption line (seed+3 rephrases) as a "
                             "separate training sample (~4x=808k), 0=one random line per clip (202k)")
    parser.add_argument('--random_one_draw', type=int, default=0,
                        help="1=collapse 30 IMU streams to one clip sample; each "
                             "__getitem__ random.choice 1 of 30 draws AND 1 caption. "
                             "Applies to train and val. Incompatible with expand_rephrases=1.")
    parser.add_argument('--mmfit_wrist_only', type=int, default=1,
                        help="1=mmfit samples only expose the two wrist nodes (8,12); "
                             "realdisp/realworld expose all 19 (advisor spec)")
    parser.add_argument('--val_mode', type=str, default='step', choices=['step', 'epoch'],
                        help="best-ckpt selection: step=per-step single 64-val-batch "
                             "(current/exp0/exp1); epoch=per-epoch FULL-val averaged "
                             "metrics (denoised selector, less max-selection bias)")

    # training
    parser.add_argument('--run_tag', type=str, default='exp0', help='logging tag')
    parser.add_argument('--stage', type=str, default='pretrain', help='training stage')
    parser.add_argument('--num_epochs', type=int, default=100, help='number of pre-training epochs')
    parser.add_argument('--gyro', type=int, default=0, help='using gyro or not')
    parser.add_argument('--stft', type=int, default=0, help='using stft or not')
    parser.add_argument('--aug', type=int, default=1, help='using augmentation or not')
    parser.add_argument('--batch_size', type=int, default=64, help='batch size (per GPU); also = # in-batch InfoNCE negatives (loss is local per-GPU)')
    parser.add_argument('--temperature', type=float, default=0.1, help='temperature')
    parser.add_argument('--log', type=int, default=10, help='periodic checkpoint interval (epochs)')
    parser.add_argument('--weight_decay', type=float, default=0.0, help='AdamW decoupled weight decay; 0=plain Adam (backward-compat)')
    parser.add_argument('--scheduler', type=str, default='none', choices=['none', 'cosine'],
                        help="lr schedule: none=constant 1e-4; cosine=linear warmup then cosine decay to 0")
    parser.add_argument('--warmup_ratio', type=float, default=0.05, help='cosine scheduler: fraction of total steps used for linear warmup')
    parser.add_argument('--resume', type=int, default=0,
                        help='1=continue from checkpoint/<run_tag>/{resume,last}.pth '
                             '+ history.json (cosine position + best_* restored; '
                             'AdamW moments restored only if resume.pth exists)')

    args = parser.parse_args()

    main(args)
