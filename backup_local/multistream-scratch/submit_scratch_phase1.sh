#!/bin/bash
# Phase-1 from-scratch multi-stream matrix (5 models x {opp_g, mhealth}).
# Mirrors scripts/eval/submit_hml3d_multistream.sh but drives the from-scratch
# runner (run_scratch_finetune.sbatch): no pretrained checkpoint, early fusion.
#
# Scope (user-confirmed): align=OFF only, full DA set.
#   per (model x dataset):
#     real_only @ {1.0,0.1,0.2,0.5}                              = 4
#     sim_only  @ 100% (joint PPDA+HML pool, align off)          = 1
#     mix: real_frac{0.1,0.2,0.5} x sim_ratio{1,2,4}
#          x DA{none,coral10,coral100,dann1}  (align off)        = 36
#   -> 41 configs x 3 seeds = 123 jobs / (model x dataset)
#   x 5 models x 2 datasets = 1230 jobs.
#
# Joint sim pool is ALWAYS active for sim_only/mix via sim_root_hml (PPDA+HML).
# Frame alignment is OFF here (no rotation applied); PPDA and HML both contribute
# raw SMPL-frame accel, matching the confirmed "align=off" arm.
#
# Env knobs: MODELS DATASETS SEEDS DA_SET REALONLY_FRACS REAL_FRACS SIM_RATIOS
#            ACCT PART TIME OUT_ROOT LOG_DIR DRY_RUN(default 1)
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
SBATCH="$PKG_DIR/run_scratch_finetune.sbatch"
HML="${HML:-/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled}"

OUT_ROOT="${OUT_ROOT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out/phase1}"
LOG_DIR="${LOG_DIR:-/work/hdd/bgbj/miralemzhang/multistream_logs}"
ACCT="${ACCT:-bgdz-dtai-gh}"
PART="${PART:-ghx4}"
TIME="${TIME:-01:00:00}"
mkdir -p "$OUT_ROOT" "$LOG_DIR"

MODELS="${MODELS:-tinyhar attend deepconvlstm cnn1d transformer}"
DATASETS="${DATASETS:-opp_g mhealth}"
SEEDS="${SEEDS:-0 1 2}"
DA_SET="${DA_SET:-none coral10 coral100 dann1}"
REALONLY_FRACS="${REALONLY_FRACS:-1.0 0.1 0.2 0.5}"
REAL_FRACS="${REAL_FRACS:-0.1 0.2 0.5}"
SIM_RATIOS="${SIM_RATIOS:-1.0 2.0 4.0}"
DRY_RUN="${DRY_RUN:-1}"
# Few-shot real subsampling regime. Empty => code default (stratified) = v1.
# Set REAL_SAMPLE=random for the v2 'both-random' batch (use a distinct OUT_ROOT
# and NAME_PFX so it never collides with the v1 outputs / squeue names).
REAL_SAMPLE="${REAL_SAMPLE:-}"
NAME_PFX="${NAME_PFX:-}"

[[ -f "$SBATCH" ]] || { echo "missing sbatch $SBATCH" >&2; exit 1; }
[[ -d "$HML" ]]    || { echo "missing HML pool $HML" >&2; exit 1; }

hml_src="multistream.dataset.sim_root_hml=$HML"
rs_arg=""; [[ -n "$REAL_SAMPLE" ]] && rs_arg="multistream.dataset.real_sample=$REAL_SAMPLE"

da_args() {
  case "$1" in
    none)     echo "" ;;
    coral10)  echo "multistream.dataset.return_domain=true multistream.training.coral_lambda=10" ;;
    coral100) echo "multistream.dataset.return_domain=true multistream.training.coral_lambda=100" ;;
    dann1)    echo "multistream.dataset.return_domain=true multistream.training.dann_lambda=1" ;;
    *) echo "bad DA $1" >&2; exit 2 ;;
  esac
}

n=0
submit_one() {  # $1=model $2=dataset $3=label $4=extra
  local model="$1" ds="$2" label="$3" extra="$4" cfg seed tag out
  cfg="$REPO_ROOT/ts_ssl/config/datasets/${ds}.yaml"
  [[ -f "$cfg" ]] || { echo "missing cfg $cfg" >&2; exit 1; }
  for seed in $SEEDS; do
    tag="${NAME_PFX}scr_${ds}_${model}_${label}_s${seed}"
    out="$OUT_ROOT/$tag"
    local sx="$extra $rs_arg multistream.dataset.seed=$seed multistream.training.seed=$seed"
    n=$((n+1))
    if [[ "$DRY_RUN" == "1" ]]; then
      printf '%4d  %-9s %-12s %-30s s%s\n' "$n" "$ds" "$model" "$label" "$seed"
    else
      sbatch \
        --account="$ACCT" --partition="$PART" --time="$TIME" \
        --job-name="$tag" \
        --output="$LOG_DIR/%x_%j.out" \
        --export="ALL,SCRATCH_MODEL=$model,DATASET_CONFIG=$cfg,OUT_DIR=$out,EXTRA_ARGS=$sx" \
        "$SBATCH" >/dev/null
    fi
  done
}

for model in $MODELS; do
  for ds in $DATASETS; do
    # real_only @ fracs (no sim, no align)
    for rf in $REALONLY_FRACS; do
      submit_one "$model" "$ds" "realonly_f${rf}" \
        "multistream.dataset.mode=real_only multistream.dataset.real_frac=$rf"
    done
    # sim_only @ 100% (joint pool, align off)
    submit_one "$model" "$ds" "simonly_aloff" \
      "multistream.dataset.mode=sim_only $hml_src"
    # mix grid (joint pool, align off)
    for rf in $REAL_FRACS; do
      for sr in $SIM_RATIOS; do
        for da in $DA_SET; do
          submit_one "$model" "$ds" "mix_r${rf}_s${sr}_${da}_aloff" \
            "multistream.dataset.mode=real_plus_sim multistream.dataset.real_frac=$rf multistream.dataset.sim_ratio=$sr $hml_src $(da_args "$da")"
        done
      done
    done
  done
done
echo "TOTAL JOBS: $n  (DRY_RUN=$DRY_RUN, MODELS=[$MODELS], DATASETS=[$DATASETS], DA=[$DA_SET])"
