#!/bin/bash
# Interactive smoke: 3 epochs, double-random (1 of 30 IMU draws + 1 caption).
# Uses the FULL clip split (not splits_clip_smoke.json, which has duplicate idx).
# Does NOT submit the 100-epoch job.
set -euo pipefail
module load python/miniforge3_pytorch/2.12.0
export PYTHONPATH="/u/miralemzhang/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
export WANDB_MODE=offline
export OMP_NUM_THREADS=4
cd /work/nvme/besp/miralemzhang/joint_code
DATA=/work/nvme/besp/miralemzhang/joint_pool_22lk
SPLIT=$DATA/splits_clip.json
TAG=joint_d1rand_0904_smoke
mkdir -p logs checkpoint

echo "=== node=$(hostname) gpu=$(nvidia-smi --query-gpu=name --format=csv,noheader | head -1) ==="
python -c "import torch,clip; print('torch', torch.__version__, 'cuda', torch.cuda.is_available(), torch.cuda.get_device_name(0))"
python -c "import data, os; print('data.py', os.path.realpath(data.__file__))"

python - <<'PY'
from types import SimpleNamespace
from data import CLIPDataset
kw=dict(data_path='/work/nvme/besp/miralemzhang/joint_pool_22lk',
        split_file='/work/nvme/besp/miralemzhang/joint_pool_22lk/splits_clip.json',
        sample=1, padding_size=200, text_mode='full', expand_rephrases=0,
        mmfit_wrist_only=1, random_one_draw=1)
tr=CLIPDataset(SimpleNamespace(split='train', **kw))
va=CLIPDataset(SimpleNamespace(split='val', **kw))
assert len(tr)==30119 and len(va)==2303, (len(tr), len(va))
b=tr[0]
assert b['imu'].shape[0]==200 and isinstance(b['text'], str)
print(f'[probe] train={len(tr)} val={len(va)} imu={b["imu"].shape} text={b["text"][:80]!r}')
print('[probe] lengths and one sample ok')
PY

echo "========== $TAG random_one_draw=1 expand=0 =========="
python pretrain.py \
  --run_tag "$TAG" \
  --data_path "$DATA" \
  --split_file "$SPLIT" \
  --text_mode full \
  --expand_rephrases 0 \
  --random_one_draw 1 \
  --val_mode step \
  --sample 1 \
  --num_epochs 3 --log 999 \
  --padding_size 200 --batch_size 64 --temperature 0.1 \
  --weight_decay 0.2 --scheduler cosine --warmup_ratio 0.05 \
  --aug 1 --gyro 0 --stft 0 \
  --mmfit_wrist_only 1 \
  --resume 0

python - <<PY
import json
from pathlib import Path
tag='$TAG'
p=Path('checkpoint')/tag/'history.json'
h=json.loads(p.read_text())
print(f'[{tag}] n_logged={len(h)} first train={h[0]["train_loss"]:.4f} val={h[0]["val_loss"]:.4f}')
print(f'[{tag}] last  train={h[-1]["train_loss"]:.4f} val={h[-1]["val_loss"]:.4f}')
ck=sorted(x.name for x in (Path('checkpoint')/tag).glob('*.pth'))
print(f'[{tag}] ckpts', ck)
need={'last.pth','resume.pth','best_loss.pth','best_map.pth','best_auroc.pth','best_r1.pth','best_r10.pth'}
missing=need-set(ck)
assert not missing, missing
assert h[0]['epoch']==1 and h[-1]['epoch']==3, (h[0]['epoch'], h[-1]['epoch'])
print('[smoke] 3 epochs + last/resume/best_* present')
PY
echo "=== d1rand interactive smoke done; NOT submitting 100-epoch job ==="
