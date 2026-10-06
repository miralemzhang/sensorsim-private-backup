#!/bin/bash
# Interactive smoke: 3 epochs x 2 settings on splits_clip_smoke.json. Not a full job.
set -euo pipefail
module load python/miniforge3_pytorch/2.12.0
export PYTHONPATH="/u/miralemzhang/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
export WANDB_MODE=offline
export OMP_NUM_THREADS=4
cd /work/nvme/besp/miralemzhang/joint_code
DATA=/work/nvme/besp/miralemzhang/joint_pool_22lk
SPLIT=$DATA/splits_clip_smoke.json
mkdir -p logs checkpoint

echo "=== node=$(hostname) gpu=$(nvidia-smi --query-gpu=name --format=csv,noheader | head -1) ==="
python -c "import torch,clip; print('torch', torch.__version__, 'cuda', torch.cuda.is_available(), torch.cuda.get_device_name(0))"

python - <<'PY'
from types import SimpleNamespace
from data import CLIPDataset
args = SimpleNamespace(
    data_path='/work/nvme/besp/miralemzhang/joint_pool_22lk',
    split_file='/work/nvme/besp/miralemzhang/joint_pool_22lk/splits_clip_smoke.json',
    split='train', sample=1, padding_size=200, text_mode='full',
    expand_rephrases=0, mmfit_wrist_only=1)
ds = CLIPDataset(args)
args.expand_rephrases = 1
ds6 = CLIPDataset(args)
print(f'[probe] random len={len(ds)}  6x len={len(ds6)}  ratio={len(ds6)/len(ds):.2f}')
# 8 texts from random-mode dataset
import random
random.seed(0)
for i in [0, 1, 30, 150, 151, 299]:
    b = ds[i]
    src = 'hml' if ds.paths[i][2] >= 252990 else 'ppda'
    print(f'  [{src} idx={ds.paths[i][2]} ds={ds.paths[i][3]}] {b["text"]}')
    assert 'Sensors are worn' not in b['text']
print('[probe] texts look like short sentences (no sensor caption)')
PY

run_one () {
  local TAG=$1 EXPAND=$2
  echo "========== $TAG expand=$EXPAND =========="
  python pretrain.py \
    --run_tag "$TAG" \
    --data_path "$DATA" \
    --split_file "$SPLIT" \
    --text_mode full \
    --expand_rephrases "$EXPAND" \
    --val_mode step \
    --sample 1 \
    --num_epochs 3 --log 999 \
    --padding_size 200 --batch_size 64 --temperature 0.1 \
    --weight_decay 0.2 --scheduler cosine --warmup_ratio 0.05 \
    --aug 1 --gyro 0 --stft 0
  python - <<PY
import json
from pathlib import Path
p=Path('checkpoint/$TAG/history.json')
h=json.loads(p.read_text())
print(f'[$TAG] n_logged={len(h)} first train={h[0]["train_loss"]:.4f} val={h[0]["val_loss"]:.4f}')
print(f'[$TAG] last  train={h[-1]["train_loss"]:.4f} val={h[-1]["val_loss"]:.4f}')
print(f'[$TAG] ckpts', sorted(x.name for x in Path('checkpoint/$TAG').glob('*.pth')))
PY
}

run_one joint_random_0901_smoke 0
run_one joint_6x_0901_smoke 1
echo "=== interactive smoke done; NOT submitting 100-epoch jobs ==="
