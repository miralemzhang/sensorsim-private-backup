"""Debug: verify q_local[c]=q_glob[parent]^-1 * q_glob[c] round-trips."""
import numpy as np, torch
import pytorch3d.transforms.rotation_conversions as rc
from .loader import load, list_members
from dataset_configs.realdisp import consts as realdisp

qmul = rc.quaternion_multiply
qinv = rc.quaternion_invert
std = rc.standardize_quaternion

def sign_err(a, b):
    a = std(a); b = std(b)
    return min(float((a-b).abs().max()), float((a+b).abs().max()))

# (A) pure algebraic identity on random unit quats
torch.manual_seed(0)
qp = torch.nn.functional.normalize(torch.randn(50,4), dim=1)
ql = torch.nn.functional.normalize(torch.randn(50,4), dim=1)
gc = std(qmul(qp, ql))
rl = std(qmul(qinv(qp), gc))
print(f"[A] random identity round-trip err = {sign_err(rl, ql):.3e}")

# (B) on real clip, using topologically-ordered traversal
pp = load(list_members("realworld")[0])
T = min(50, pp.n_samples)
# normalize to unit quats (HumanML3D rotations are unit; PPDA fits can drift,
# and quaternion_invert is conjugate-only so it needs unit norm)
local = {j: torch.nn.functional.normalize(q[:T].detach().float(), dim=1)
         for j, q in pp.D.orientation.items()}
cpp = realdisp.JOINT_CHILD_PARENT_PAIRS
print(f"[B] pp.joints({len(local)})={sorted(local)}")
print(f"    cpp pairs({len(cpp)})={cpp}")
names_ok = all(c in local and (p == 'BASE' or p in local) for c, p in cpp)
print(f"    all cpp names present in D: {names_ok}")

# topological forward: repeat until all resolved
glob = {"BASE": local["BASE"].clone()}
for _ in range(len(cpp) + 1):
    for child, parent in cpp:
        if child in local and parent in glob and child not in glob:
            glob[child] = std(qmul(glob[parent], local[child]))
print(f"    resolved global joints: {len(glob)}/{len(local)}")

maxerr = 0.0; worst = None
for child, parent in cpp:
    if child in glob and parent in glob:
        rl = std(qmul(qinv(glob[parent]), glob[child]))
        e = sign_err(rl, local[child])
        if e > maxerr: maxerr, worst = e, (child, parent)
print(f"[B] max round-trip err = {maxerr:.3e} (worst={worst})")
print("=> EXACT" if maxerr < 1e-4 else "=> MISMATCH")
