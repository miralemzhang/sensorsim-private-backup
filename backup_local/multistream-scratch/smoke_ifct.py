"""Smoke: attempt IF-ConvTransformer on OUR real 3-axis-accel batch.

IF-ConvTransformer's IMU_Fusion_Block hard-requires 9 channels per IMU
(gravity[0:3] + gyro[3:6] + accel[6:9]); IMU_num = input_channel // 9.
Our data is accel-only (3 ch) -> 3//9 == 0 -> no fusion block runs.

The TSF repo's `utils` package pulls a heavy dataset-loading dependency chain
(thop/statsmodels/...) that the model class does NOT need, so we stub it out and
load the model file directly to test the architecture against our real data.
"""
import importlib.util
import sys
import types

import numpy as np
import torch

# --- stub out the unused-but-imported `utils.utils` chain ---
_u = types.ModuleType("utils"); _u.__path__ = []
_uu = types.ModuleType("utils.utils")
sys.modules["utils"] = _u
sys.modules["utils.utils"] = _uu

MODEL_FILE = (
    "/work/hdd/bgbj/miralemzhang/multistream-scratch/TSF-TPAMI2026/"
    "src/classifiers/comparison_methods/IF_ConvTransformer_WearableDevice_torch.py"
)
spec = importlib.util.spec_from_file_location("ifct_wd", MODEL_FILE)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
IF_ConvTransformer_WearableDevice = mod.IF_ConvTransformer_WearableDevice

dev = "cuda" if torch.cuda.is_available() else "cpu"
d = np.load("/work/hdd/bgbj/miralemzhang/multistream-scratch/smoke_batch.npz", allow_pickle=True)
x = torch.from_numpy(d["x"]).to(dev)          # [B, K, 3, T]
num_classes = int(d["num_classes"])
B, K, C, T = x.shape
print(f"[ifct] batch x={tuple(x.shape)} num_classes={num_classes} dev={dev}", flush=True)


def build(input_channel):
    return IF_ConvTransformer_WearableDevice(
        input_2Dfeature_channel=1, input_channel=input_channel, feature_channel=64,
        kernel_size=5, kernel_size_grav=3, scale_num=3, feature_channel_out=128,
        multiheads=8, drop_rate=0.2, dataset_name="smoke", data_length=T,
        num_class=num_classes,
    ).to(dev)


# (1) OUR real per-stream accel: input_channel = 3
xa = x[:, 0].unsqueeze(1).contiguous()  # [B,1,3,T]
print(f"[ifct] OUR data: input_channel={C}, IMU_num = C//9 = {C // 9}", flush=True)
try:
    out, z = build(C)(xa)
    print(f"[ifct] UNEXPECTED PASS out={tuple(out.shape)}", flush=True)
except Exception as e:
    print(f"[ifct] EXPECTED FAILURE on {C}-ch accel: {type(e).__name__}: {e}", flush=True)

# (2) sanity: the architecture only runs when fed 9 ch/IMU (grav+gyro+acc).
#     We fabricate a 9-ch tensor purely to prove the requirement (NOT our data).
x9 = torch.randn(B, 1, 9, T, device=dev)
try:
    out, z = build(9)(x9)
    print(f"[ifct] with fabricated 9-ch/IMU input -> out={tuple(out.shape)} (arch OK, "
          f"but needs grav+gyro+acc we do NOT have)", flush=True)
except Exception as e:
    print(f"[ifct] even 9-ch failed: {type(e).__name__}: {e}", flush=True)

print("[ifct] CONCLUSION: needs 9 ch/IMU (grav+gyro+acc); NOT applicable to accel-only data", flush=True)
