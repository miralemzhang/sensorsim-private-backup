"""S1 -- unified loader for PPDA WIMUSim parameter pickles.

PPDA ships one fitted parameter set per recording, under
``PPDA/<dataset>/wimusim_params/*.pkl`` inside ``PPDA/PPDA.zip``. Two on-disk
layouts exist:

* realdisp / realworld: a plain ``dict`` with keys ``B, D, P, H`` (+ ``target``
  which for realdisp is the per-frame activity label 0-33).
* mmfit: a pickled ``Optimizer`` object whose ``.env`` attribute is a fully
  constructed ``WIMUSim`` (read ``.env.D/.B/.P/.H``). Its ``optimizer_dict``
  entries are torch optimizers, NOT tensors -- do not use them.

The tensors were saved on CUDA; we force a CPU map at load time (callers move
to their target device later). Loading the pickle needs the vendored
``wimusim.wimusim`` classes on ``sys.path``; that module imports ``pybullet``
at import time purely for the (unused-here) 3D visualization path, so we install
a lightweight stub before importing it. None of the pure-math ``simulate()``
code touches pybullet.
"""
from __future__ import annotations

import io
import pickle
import sys
import types
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
ENGINE_DIR = Path(__file__).resolve().parents[1]          # .../engines/wimusim
WORKSPACE = ENGINE_DIR.parents[2]                          # repo root (…/miralemzhang)
DEFAULT_ZIP = WORKSPACE / "PPDA" / "PPDA.zip"

DATASETS = ("realdisp", "realworld", "mmfit")

_IMPORT_GUARDS_INSTALLED = False


# ---------------------------------------------------------------------------
# Import guards: pybullet stub + CPU map_location for the vendored wimusim pkgs
# ---------------------------------------------------------------------------
class _PybulletStub(types.ModuleType):
    """Stand-in for pybullet so ``import wimusim.wimusim`` succeeds on nodes
    without pybullet. Any attribute resolves to a no-op callable; dunder
    lookups raise AttributeError so torch's ``inspect`` machinery stays happy.
    """

    __file__ = "<pybullet-stub>"
    __path__: list[str] = []

    def __getattr__(self, name: str):
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: None


def install_import_guards() -> None:
    """Idempotently install the pybullet stub, the CPU tensor map, and put the
    vendored wimusim package on ``sys.path``. Safe to call many times."""
    global _IMPORT_GUARDS_INSTALLED
    if _IMPORT_GUARDS_INSTALLED:
        return

    import torch
    import torch.storage as _ts

    # PPDA pickles embed CUDA storages; force them onto CPU regardless of the
    # current device so loading works on CPU-only login nodes.
    _orig = _ts._load_from_bytes

    def _cpu_load(b):  # noqa: ANN001
        return torch.load(io.BytesIO(b), weights_only=False, map_location="cpu")

    if getattr(_ts._load_from_bytes, "__name__", "") != "_cpu_load":
        _ts._load_from_bytes = _cpu_load  # type: ignore[assignment]
        _cpu_load._orig = _orig  # keep a handle, mostly for debugging

    for mod in ("pybullet", "pybullet_data"):
        if mod not in sys.modules:
            sys.modules[mod] = _PybulletStub(mod)

    p = str(ENGINE_DIR)
    if p not in sys.path:
        sys.path.insert(0, p)

    # Importing the submodule (not the package __init__, which pulls pybullet
    # eagerly) registers WIMUSim.{Dynamics,Body,Placement,Hardware} for unpickle.
    import wimusim.wimusim  # noqa: F401

    _IMPORT_GUARDS_INSTALLED = True


# ---------------------------------------------------------------------------
# Result container
# ---------------------------------------------------------------------------
@dataclass
class PPDAParams:
    """One PPDA recording's fitted WIMUSim parameters + provenance."""

    dataset: str
    member: str                 # path inside the zip
    D: Any                      # WIMUSim.Dynamics
    B: Any                      # WIMUSim.Body
    P: Any                      # WIMUSim.Placement
    H: Any                      # WIMUSim.Hardware
    target: np.ndarray | None   # realdisp: per-frame activity label; else None

    @property
    def sample_rate(self) -> float:
        return float(self.D.sample_rate)

    @property
    def n_samples(self) -> int:
        return int(self.D.n_samples)

    @property
    def joints(self) -> list[str]:
        return list(self.D.orientation.keys())

    @property
    def imu_names(self) -> list[str]:
        return list(self.P.imu_names)

    @property
    def joint_imu_pairs(self) -> list[tuple[str, str]]:
        return list(self.P.joint_imu_pairs)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------
def _dataset_of_member(member: str) -> str:
    parts = member.split("/")
    if "wimusim_params" in parts:
        return parts[parts.index("wimusim_params") - 1]
    return parts[1] if len(parts) > 1 else parts[0]


def list_members(dataset: str | None = None, zip_path: Path | str = DEFAULT_ZIP) -> list[str]:
    """List ``wimusim_params/*.pkl`` members, optionally filtered to one dataset."""
    with zipfile.ZipFile(zip_path) as z:
        members = [
            n for n in z.namelist()
            if "wimusim_params" in n and n.endswith(".pkl")
        ]
    if dataset is not None:
        members = [m for m in members if _dataset_of_member(m) == dataset]
    return sorted(members)


def load(member: str, zip_path: Path | str = DEFAULT_ZIP) -> PPDAParams:
    """Load one PPDA parameter pickle into a :class:`PPDAParams`.

    Handles both the dict layout (realdisp/realworld) and the Optimizer layout
    (mmfit, via ``obj.env``).
    """
    install_import_guards()
    dataset = _dataset_of_member(member)
    with zipfile.ZipFile(zip_path) as z:
        obj = pickle.load(io.BytesIO(z.read(member)))

    if isinstance(obj, dict):
        D, B, P, H = obj["D"], obj["B"], obj["P"], obj["H"]
        target = obj.get("target")
    else:
        # mmfit: Optimizer object -> its env is a constructed WIMUSim.
        env = getattr(obj, "env", None)
        if env is None:
            raise TypeError(
                f"Unsupported pickle layout for {member}: {type(obj).__name__} "
                "has no dict keys and no .env"
            )
        D, B, P, H = env.D, env.B, env.P, env.H
        target = None

    if target is not None:
        target = np.asarray(target)

    return PPDAParams(
        dataset=dataset, member=member, D=D, B=B, P=P, H=H, target=target
    )


def summarize(pp: PPDAParams) -> str:
    return (
        f"[{pp.dataset}] {Path(pp.member).name}\n"
        f"  sample_rate={pp.sample_rate} Hz  n_samples={pp.n_samples}\n"
        f"  D joints({len(pp.joints)})={pp.joints}\n"
        f"  IMUs({len(pp.imu_names)})={pp.imu_names}\n"
        f"  joint_imu_pairs={pp.joint_imu_pairs}\n"
        f"  target={'per-frame labels ' + str(pp.target.shape) if pp.target is not None else None}"
    )


if __name__ == "__main__":
    # Self-check S1: load one recording from each dataset and print a summary.
    for ds in DATASETS:
        members = list_members(ds)
        print(f"\n=== {ds}: {len(members)} members ===")
        pp = load(members[0])
        print(summarize(pp))
