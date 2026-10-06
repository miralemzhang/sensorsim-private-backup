#!/bin/bash
# Submit the full tinyhar real-sim ratio sweep on opp_g (single seed, align=off).
set -euo pipefail

REPO_ROOT=/projects/besp/miralemzhang/SensorSim-multistream
PKG_DIR=/work/hdd/bgbj/miralemzhang/multistream-scratch
DS=$REPO_ROOT/ts_ssl/config/datasets/opp_g.yaml
LOG_DIR=/work/hdd/bgbj/miralemzhang/multistream_logs
OUT_ROOT=/work/hdd/bgbj/miralemzhang/multistream_scratch_out/tinyhar_sweep
ACCT=${ACCT:-bhmm-dtai-gh}
mkdir -p "$LOG_DIR" "$OUT_ROOT"

export SCRATCH_MODEL=tinyhar
export DATASET_CONFIG="$DS"

# tag | dotlist
CONFIGS=(
  "real100|multistream.dataset.mode=real_only multistream.dataset.real_frac=1.0"
  "sim_only|multistream.dataset.mode=sim_only"
  "r100_s100|multistream.dataset.mode=real_plus_sim multistream.dataset.real_frac=1.0 multistream.dataset.sim_ratio=1.0"
  "r100_s200|multistream.dataset.mode=real_plus_sim multistream.dataset.real_frac=1.0 multistream.dataset.sim_ratio=2.0"
  "r100_s400|multistream.dataset.mode=real_plus_sim multistream.dataset.real_frac=1.0 multistream.dataset.sim_ratio=4.0"
  "r10_only|multistream.dataset.mode=real_only multistream.dataset.real_frac=0.1"
  "r20_only|multistream.dataset.mode=real_only multistream.dataset.real_frac=0.2"
  "r50_only|multistream.dataset.mode=real_only multistream.dataset.real_frac=0.5"
  "r10_s100|multistream.dataset.mode=real_plus_sim multistream.dataset.real_frac=0.1 multistream.dataset.sim_ratio=1.0"
  "r10_s200|multistream.dataset.mode=real_plus_sim multistream.dataset.real_frac=0.1 multistream.dataset.sim_ratio=2.0"
  "r10_s400|multistream.dataset.mode=real_plus_sim multistream.dataset.real_frac=0.1 multistream.dataset.sim_ratio=4.0"
  "r20_s100|multistream.dataset.mode=real_plus_sim multistream.dataset.real_frac=0.2 multistream.dataset.sim_ratio=1.0"
  "r20_s200|multistream.dataset.mode=real_plus_sim multistream.dataset.real_frac=0.2 multistream.dataset.sim_ratio=2.0"
  "r20_s400|multistream.dataset.mode=real_plus_sim multistream.dataset.real_frac=0.2 multistream.dataset.sim_ratio=4.0"
  "r50_s100|multistream.dataset.mode=real_plus_sim multistream.dataset.real_frac=0.5 multistream.dataset.sim_ratio=1.0"
  "r50_s200|multistream.dataset.mode=real_plus_sim multistream.dataset.real_frac=0.5 multistream.dataset.sim_ratio=2.0"
  "r50_s400|multistream.dataset.mode=real_plus_sim multistream.dataset.real_frac=0.5 multistream.dataset.sim_ratio=4.0"
)

for entry in "${CONFIGS[@]}"; do
  tag="${entry%%|*}"
  dotlist="${entry#*|}"
  export EXTRA_ARGS="$dotlist"
  export OUT_DIR="$OUT_ROOT/tinyhar_${tag}"
  jid=$(sbatch --parsable \
    --account="$ACCT" --partition=ghx4 --time=01:00:00 \
    --job-name="scr_th_${tag}" \
    --output="$LOG_DIR/%x_%j.out" \
    --export=ALL \
    "$PKG_DIR/run_scratch_finetune.sbatch")
  echo "submitted $tag -> job $jid"
done
