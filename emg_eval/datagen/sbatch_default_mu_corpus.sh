#!/bin/bash
#SBATCH --account=bijv-delta-cpu
#SBATCH --partition=cpu
#SBATCH --job-name=emg-mu-24
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=32g
#SBATCH --time=04:00:00
#SBATCH --output=/work/hdd/bijv/miralemzhang/emg_eval/simdata/default_mu/slurm-%j.out

set -euo pipefail
export PYTHONUNBUFFERED=1
export PYTHONDONTWRITEBYTECODE=1
export OMP_NUM_THREADS=8
export MKL_NUM_THREADS=8
export PYTHONPYCACHEPREFIX=/work/nvme/bijv/miralemzhang/emg_eval/cache/pyc
export LD_LIBRARY_PATH=/work/nvme/bijv/miralemzhang/emg_eval/envs/opensim-x86/lib:${LD_LIBRARY_PATH:-}
mkdir -p /work/hdd/bijv/miralemzhang/emg_eval/simdata/default_mu "$PYTHONPYCACHEPREFIX"
/work/nvme/bijv/miralemzhang/emg_eval/envs/opensim-x86/bin/python \
  /work/nvme/bijv/miralemzhang/emg_eval/datagen/default_mu_corpus.py
