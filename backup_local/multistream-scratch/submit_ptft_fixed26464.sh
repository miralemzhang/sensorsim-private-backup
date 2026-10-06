#!/bin/bash
# Official source-code sim pool, unified sim_only cap = 26464 (ucihar 400%).
# 6 HARs (skip ucihar) × 5 models × 1 PT + 6 k-shot full-ft × seed 0.
# No LP, no new real_only. Sampling is the same uniform random.sample as x%.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
SBATCH="$PKG_DIR/run_scratch_finetune.sbatch"
HML="${HML:-/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled}"
PPDA="${PPDA:-/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2}"

OUT_ROOT="${OUT_ROOT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_fixed26464}"
LOG_DIR="${LOG_DIR:-/work/hdd/bgbj/miralemzhang/multistream_logs/ptft_fixed26464}"
ACCT="${ACCT:-bijv-dtai-gh}"
PART="${PART:-ghx4}"
PT_TIME="${PT_TIME:-02:00:00}"
FT_TIME="${FT_TIME:-01:20:00}"
MEM="${MEM:-110G}"
CAP="${CAP:-26464}"
DRY_RUN="${DRY_RUN:-1}"

MODELS="${MODELS:-tinyhar attend deepconvlstm cnn1d transformer}"
DATASETS="${DATASETS:-opp_g mhealth realworld har70plus whar shoaib}"
KSHOTS="${KSHOTS:-1 2 5 10 20 full}"

mkdir -p "$OUT_ROOT" "$LOG_DIR"

cfg_for() {
  local ds="$1" cfg
  cfg="$REPO_ROOT/ts_ssl/config/datasets/${ds}.yaml"
  [[ -f "$cfg" ]] || cfg="$PKG_DIR/configs/datasets/${ds}.yaml"
  [[ -f "$cfg" ]] || { echo "missing yaml for $ds" >&2; return 1; }
  echo "$cfg"
}

preflight() {
  [[ -f "$SBATCH" ]] || { echo "missing $SBATCH" >&2; exit 1; }
  [[ -d "$HML" ]]    || { echo "missing HML $HML" >&2; exit 1; }
  [[ -d "$PPDA" ]]   || { echo "missing PPDA $PPDA" >&2; exit 1; }
  [[ -d "$PPDA/sim" ]] || { echo "missing $PPDA/sim" >&2; exit 1; }
  [[ -d "$HML/sim" ]]  || { echo "missing $HML/sim" >&2; exit 1; }
  for m in $MODELS; do
    [[ -f "$PKG_DIR/configs/scratch/${m}.yaml" ]] || { echo "missing scratch $m" >&2; exit 1; }
  done
  for ds in $DATASETS; do
    cfg_for "$ds" >/dev/null
  done
  echo "[preflight] ok  cap=$CAP  acct=$ACCT  part=$PART  out=$OUT_ROOT"
}

submit() {
  local tag="$1" tm="$2" dep="$3" extra="$4" out deparg=""
  out="$OUT_ROOT/$tag"
  [[ -n "$dep" ]] && deparg="--dependency=afterok:${dep} --kill-on-invalid-dep=yes"
  if [[ "$DRY_RUN" == "1" ]]; then
    echo "DRY"
    return 0
  fi
  sbatch --parsable $deparg \
    --account="$ACCT" --partition="$PART" --time="$tm" --mem="$MEM" \
    --job-name="$tag" --output="$LOG_DIR/%x_%j.out" \
    --export="ALL,SCRATCH_MODEL=${MODEL},DATASET_CONFIG=${CFG},OUT_DIR=${out},EXTRA_ARGS=${extra}" \
    "$SBATCH"
}

preflight

n_pt=0
n_ft=0
ids_file="$OUT_ROOT/submitted_jobids.txt"
: > "$ids_file"

for MODEL in $MODELS; do
  for ds in $DATASETS; do
    CFG="$(cfg_for "$ds")"
    pt_tag="pt_${ds}_${MODEL}_rfix"
    pt_extra="multistream.dataset.mode=sim_only multistream.dataset.sim_max_train=${CAP} multistream.dataset.sim_root_hml=${HML} multistream.dataset.seed=0 multistream.training.seed=0"
    n_pt=$((n_pt + 1))
    if [[ "$DRY_RUN" == "1" ]]; then
      printf 'PT  %-10s %-14s cap=%s\n' "$ds" "$MODEL" "$CAP"
      PTID="DRY"
    else
      PTID="$(submit "$pt_tag" "$PT_TIME" "" "$pt_extra")"
      echo "PT  $pt_tag -> $PTID"
      echo "PT $PTID $pt_tag" >> "$ids_file"
    fi
    pt_ckpt="$OUT_ROOT/$pt_tag/best_joint_model.pt"

    for k in $KSHOTS; do
      if [[ "$k" == "full" ]]; then
        karg="multistream.dataset.real_frac=1.0"
      else
        karg="multistream.dataset.real_shots=$k"
      fi
      ft_tag="ft_${ds}_${MODEL}_rfix_k${k}_fullft_s0"
      ft_extra="multistream.dataset.mode=real_only ${karg} multistream.scratch.init_from=${pt_ckpt} multistream.scratch.freeze_backbone=false multistream.dataset.seed=0 multistream.training.seed=0"
      n_ft=$((n_ft + 1))
      if [[ "$DRY_RUN" == "1" ]]; then
        printf 'FT  %-10s %-14s k%-4s s0\n' "$ds" "$MODEL" "$k"
      else
        FTID="$(submit "$ft_tag" "$FT_TIME" "$PTID" "$ft_extra")"
        echo "FT  $ft_tag -> $FTID (afterok:$PTID)"
        echo "FT $FTID $ft_tag dep=$PTID" >> "$ids_file"
      fi
    done
  done
done

echo "[summary] PT=$n_pt FT=$n_ft total=$((n_pt + n_ft)) DRY_RUN=$DRY_RUN CAP=$CAP"
echo "[summary] expected PT=30 FT=180 total=210"
