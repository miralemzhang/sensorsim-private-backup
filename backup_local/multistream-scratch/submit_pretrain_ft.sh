#!/bin/bash
# Two-stage matrix: supervised sim-pretrain -> real k-shot finetune (+ LP), plus
# matched real_only@k from-scratch baselines. NO reuse of any prior run.
#
# Per (model x dataset) cell:
#   Stage-1 pretrain (sim_only, 1 seed):  sim_ratio{100,200,400}         = 3
#   Stage-2 ft (from pretrain init, 3 seeds):
#        sim_ratio{100,200,400} x kshot{1,2,5,10,20,full} x {fullft,lp}  = 3*6*2 = 36 (x3 seeds) = 108
#   Baseline real_only@k (from scratch, 3 seeds):
#        kshot{1,2,5,10,20,full}                                          = 6 (x3 seeds) = 18
#   -> 3 + 108 + 18 = 129 per cell.  x 5 models x 2 datasets = 1290 jobs.
#
# k-shot=full  => real_frac=1.0 (full real train).  k in {1,2,5,10,20} => real_shots=k
# (mhealth 'jump' has 6 samples -> min(k,6) auto). Real few-shot draw is k-shot per class
# and is shared (same seed) between real_only@k and the pretrain->k-shot ft, so they are
# a matched pair. Stage-1 uses seed=0 only. Stage-2/baselines use seed in {0,1,2}.
#
# Env knobs: MODELS DATASETS SEEDS SIM_RATIOS KSHOTS FT_MODES ACCT PART
#            PT_TIME FT_TIME OUT_ROOT LOG_DIR DRY_RUN(default 1)
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
SBATCH="$PKG_DIR/run_scratch_finetune.sbatch"
HML="${HML:-/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled}"

OUT_ROOT="${OUT_ROOT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft}"
LOG_DIR="${LOG_DIR:-/work/hdd/bgbj/miralemzhang/multistream_logs}"
ACCT="${ACCT:-bgdj-dtai-gh}"
PART="${PART:-ghx4}"
PT_TIME="${PT_TIME:-02:00:00}"   # sim pretrain (up to 400% x 200ep)
FT_TIME="${FT_TIME:-01:00:00}"   # k-shot / full-shot real finetune
mkdir -p "$OUT_ROOT" "$LOG_DIR"

MODELS="${MODELS:-tinyhar attend deepconvlstm cnn1d transformer}"
DATASETS="${DATASETS:-opp_g mhealth}"
SEEDS="${SEEDS:-0 1 2}"
SIM_RATIOS="${SIM_RATIOS:-100 200 400}"   # percent of real-train size (sim_max_train)
KSHOTS="${KSHOTS:-1 2 5 10 20 full}"
FT_MODES="${FT_MODES:-fullft lp}"
DRY_RUN="${DRY_RUN:-1}"

# real-train sizes = len(real_tr_y) after the stratified 0.1 val split (sim cap base).
# opp_g/mhealth from Phase-1 logs; the 5 new sets measured from the dataset factory.
declare -A NREAL=(
  [opp_g]=3683 [mhealth]=361
  [realworld]=4278 [ucihar]=6616 [whar]=478 [shoaib]=678 [har70plus]=2360
)

[[ -f "$SBATCH" ]] || { echo "missing sbatch $SBATCH" >&2; exit 1; }
[[ -d "$HML" ]]    || { echo "missing HML pool $HML" >&2; exit 1; }

n_pt=0; n_ft=0; n_ro=0
submit() {  # $1=tag $2=time $3=dep(""|jobid) $4=extra ; echoes jobid (or DRY)
  local tag="$1" tm="$2" dep="$3" extra="$4" ds_cfg out deparg=""
  out="$OUT_ROOT/$tag"
  [[ -n "$dep" ]] && deparg="--dependency=afterok:$dep --kill-on-invalid-dep=yes"
  if [[ "$DRY_RUN" == "1" ]]; then echo "DRY"; return 0; fi
  sbatch --parsable $deparg \
    --account="$ACCT" --partition="$PART" --time="$tm" \
    --job-name="$tag" --output="$LOG_DIR/%x_%j.out" \
    --export="ALL,SCRATCH_MODEL=$MODEL,DATASET_CONFIG=$CFG,OUT_DIR=$out,EXTRA_ARGS=$extra" \
    "$SBATCH"
}

for MODEL in $MODELS; do
  for ds in $DATASETS; do
    # repo configs (opp_g/mhealth/realworld/har70plus) first; new sets (ucihar/whar/
    # shoaib) live under $PKG_DIR/configs/datasets (/work, avoids /projects inode quota).
    CFG="$REPO_ROOT/ts_ssl/config/datasets/${ds}.yaml"
    [[ -f "$CFG" ]] || CFG="$PKG_DIR/configs/datasets/${ds}.yaml"
    [[ -f "$CFG" ]] || { echo "missing cfg for $ds (tried repo + $PKG_DIR/configs/datasets)" >&2; exit 1; }
    N="${NREAL[$ds]}"; [[ -n "$N" ]] || { echo "no NREAL[$ds]" >&2; exit 1; }

    for rp in $SIM_RATIOS; do
      cap=$(( N * rp / 100 ))
      pt_tag="pt_${ds}_${MODEL}_r${rp}"
      pt_extra="multistream.dataset.mode=sim_only multistream.dataset.sim_max_train=$cap multistream.dataset.sim_root_hml=$HML multistream.dataset.seed=0 multistream.training.seed=0"
      n_pt=$((n_pt+1))
      if [[ "$DRY_RUN" == "1" ]]; then
        printf 'PT  %-9s %-11s r%-3s cap=%s\n' "$ds" "$MODEL" "$rp" "$cap"; PTID="DRY"
      else
        PTID="$(submit "$pt_tag" "$PT_TIME" "" "$pt_extra")"
        echo "PT  $pt_tag -> $PTID (cap=$cap)"
      fi
      pt_ckpt="$OUT_ROOT/$pt_tag/best_joint_model.pt"

      for k in $KSHOTS; do
        if [[ "$k" == "full" ]]; then karg="multistream.dataset.real_frac=1.0"; else karg="multistream.dataset.real_shots=$k"; fi
        for ftm in $FT_MODES; do
          [[ "$ftm" == "lp" ]] && frz="true" || frz="false"
          for s in $SEEDS; do
            ft_tag="ft_${ds}_${MODEL}_r${rp}_k${k}_${ftm}_s${s}"
            ft_extra="multistream.dataset.mode=real_only $karg multistream.scratch.init_from=$pt_ckpt multistream.scratch.freeze_backbone=$frz multistream.dataset.seed=$s multistream.training.seed=$s"
            n_ft=$((n_ft+1))
            if [[ "$DRY_RUN" == "1" ]]; then
              printf 'FT  %-9s %-11s r%-3s k%-4s %-6s s%s\n' "$ds" "$MODEL" "$rp" "$k" "$ftm" "$s"
            else
              submit "$ft_tag" "$FT_TIME" "$PTID" "$ft_extra" >/dev/null
            fi
          done
        done
      done
    done

    # matched real_only@k baselines (from scratch, no pretrain)
    for k in $KSHOTS; do
      if [[ "$k" == "full" ]]; then karg="multistream.dataset.real_frac=1.0"; else karg="multistream.dataset.real_shots=$k"; fi
      for s in $SEEDS; do
        ro_tag="ro_${ds}_${MODEL}_k${k}_s${s}"
        ro_extra="multistream.dataset.mode=real_only $karg multistream.dataset.seed=$s multistream.training.seed=$s"
        n_ro=$((n_ro+1))
        if [[ "$DRY_RUN" == "1" ]]; then
          printf 'RO  %-9s %-11s k%-4s s%s\n' "$ds" "$MODEL" "$k" "$s"
        else
          submit "$ro_tag" "$FT_TIME" "" "$ro_extra" >/dev/null
        fi
      done
    done
  done
done
echo "-----"
echo "PRETRAIN=$n_pt  FT=$n_ft  REAL_ONLY=$n_ro  TOTAL=$((n_pt+n_ft+n_ro))  (DRY_RUN=$DRY_RUN)"
