"""Stage-8 replacement for the PPDA-D IMU pipeline: drive every surviving LLM
parameter set through :class:`ppda.generator.WIMUSimPPDAEngine` on real PPDA
Dynamics and persist the generated IMU streams.

This is the "execute" half of the yield/timing measurement the advisor asked
for (adapted from ``full-batch-fixpost.slurm``'s Step-1 generate). The LLM
Stages 1-7 (``run_agent``) produce ``latest.json`` with N finalized parameter
sets; here each surviving set is applied to **one representative native-rate
clip per dataset** (realdisp / realworld / mmfit) and the acc+gyro traces are
written to disk. Two things are reported:

  * per-dataset execute yield  (executed / attempted)
  * generation wall-clock + throughput (frames/s)

Combined pipeline yield = (LLM finalized / N) × (execute success rate).

Run (after run_agent wrote agent_runs/latest.json):
    cd engines/wimusim
    PYTHONPATH=<repo_root> python -m ppda.gen_from_params

Env:
    PPDA_PARAMS   path to latest.json (default node-local, then project copy)
    GEN_OUT_DIR   output root for .npz (default /tmp/ppda_gen)
    GEN_DATASETS  comma list (default realdisp,realworld,mmfit)
    MAX_PARAMS    cap number of param sets (default: all finalized)
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ppda.adapter import agent_params_to_generator
from ppda.clips import representative
from ppda.generator import WIMUSimPPDAEngine
from ppda.index import Segment

# Per-dataset params written by run_agent (latest_<ds>.json). PPDA_PARAMS, if set,
# forces a single explicit file for every dataset (legacy / manual override).
_PARAM_DIRS = [
    Path(os.environ.get("PPDA_PARAMS_DIR", "/tmp/ppda_agent_runs")),
    Path(__file__).resolve().parent / "agent_runs",
]
_PARAM_OVERRIDE = os.environ.get("PPDA_PARAMS")
OUT_ROOT = Path(os.environ.get("GEN_OUT_DIR", "/tmp/ppda_gen"))
PROJECT_OUT_ROOT = Path(__file__).resolve().parent / "generated"
DATASETS = tuple(
    d.strip() for d in os.environ.get("GEN_DATASETS", "realdisp,realworld,mmfit").split(",") if d.strip()
)


def _load_params_for(ds: str) -> dict | None:
    """Load the finalized param set for one dataset. Prefers per-dataset
    latest_<ds>.json (node-local then project), falls back to legacy latest.json,
    and honors an explicit PPDA_PARAMS single-file override."""
    paths: list[Path] = []
    if _PARAM_OVERRIDE:
        paths.append(Path(_PARAM_OVERRIDE))
    for d in _PARAM_DIRS:
        paths.append(d / f"latest_{ds}.json")
    for d in _PARAM_DIRS:  # legacy shared file (pre per-dataset runs)
        paths.append(d / "latest.json")
    for p in paths:
        try:
            if p.exists():
                return json.loads(p.read_text())
        except OSError:
            continue
    return None


def _save_npz(out_dir: Path, name: str, res, seg: Segment, mapped: dict) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    arrays = {k: np.asarray(v, dtype=np.float32) for k, v in res.signals.items()}
    arrays["time"] = np.asarray(res.time, dtype=np.float32)
    meta = {
        "dataset": seg.dataset, "member": seg.member, "clip_id": seg.clip_id,
        "activity_id": seg.activity_id, "label": seg.label,
        "sample_rate": seg.sample_rate, "n_frames": seg.n_frames,
        "body_scale": mapped.get("body_scale"),
        "loose_strap": mapped.get("loose_strap"),
        "placement_perturbation_m": mapped.get("placement_perturbation_m"),
        "placement_perturbation_deg": mapped.get("placement_perturbation_deg"),
    }
    out = out_dir / name
    for attempt in range(3):
        try:
            np.savez_compressed(out, meta=json.dumps(meta, default=str), **arrays)
            return out
        except OSError:
            if attempt == 2:
                raise
            time.sleep(0.8)
    return out


def _robust_copy(src: Path, dst: Path, attempts: int = 8) -> bool:
    """Copy one file to the (flaky) project mount, retrying on the intermittent
    Errno 5 / Errno 108 (ESHUTDOWN) this Lustre/NFS mount throws under load.
    Writes to a .part then atomically renames; verifies size."""
    for i in range(attempts):
        try:
            data = src.read_bytes()
            tmp = dst.with_suffix(dst.suffix + ".part")
            with open(tmp, "wb") as f:
                f.write(data); f.flush(); os.fsync(f.fileno())
            os.replace(tmp, dst)
            if dst.stat().st_size == len(data):
                return True
        except OSError:
            if i == attempts - 1:
                return False
            time.sleep(1.5)
    return False


def _mirror_to_project(summary: dict) -> None:
    """Persist scratch (/tmp) outputs to the project tree so nothing lives only
    on node-local /tmp. Runs AFTER generation (tight per-file retry is far more
    reliable than streaming 100s of MB straight onto the flaky mount mid-run)."""
    if OUT_ROOT.resolve() == PROJECT_OUT_ROOT.resolve():
        return
    print(f"\n[persist] mirroring {OUT_ROOT} -> {PROJECT_OUT_ROOT}", flush=True)
    PROJECT_OUT_ROOT.mkdir(parents=True, exist_ok=True)
    total = ok = 0
    for ds in DATASETS:
        src_dir = OUT_ROOT / ds
        if not src_dir.is_dir():
            continue
        dst_dir = PROJECT_OUT_ROOT / ds
        dst_dir.mkdir(parents=True, exist_ok=True)
        # Purge stale project npz so the mirror EXACTLY matches this run's params
        # (survivors keep sparse original indices, so a smaller run won't overwrite
        # every file from a previous larger run — stale clips would pollute HAR).
        src_names = {p.name for p in src_dir.glob("*.npz")}
        for old in dst_dir.glob("*.npz"):
            if old.name not in src_names:
                try:
                    old.unlink()
                except OSError:
                    pass
        for src in sorted(src_dir.glob("*.npz")):
            dst = dst_dir / src.name
            try:
                if dst.exists() and dst.stat().st_size == src.stat().st_size:
                    ok += 1; total += 1; continue
            except OSError:
                pass
            total += 1
            ok += 1 if _robust_copy(src, dst) else 0
        print(f"  {ds}: {ok}/{total} persisted so far", flush=True)
    for _ in range(6):
        if _robust_copy(OUT_ROOT / "gen_summary.json",
                        PROJECT_OUT_ROOT / "gen_summary.json"):
            break
    print(f"[persist] done: {ok}/{total} npz in {PROJECT_OUT_ROOT}", flush=True)


def main() -> int:
    cap = int(os.environ.get("MAX_PARAMS", "0"))
    eng = WIMUSimPPDAEngine(device="cpu")
    OUT_ROOT.mkdir(parents=True, exist_ok=True)

    per_ds: dict[str, dict] = {}
    grand_streams = grand_frames = 0
    grand_ok = grand_fail = 0
    n_applied_max = 0
    t_all0 = time.perf_counter()

    for ds in DATASETS:
        print(f"\n[{ds}]", flush=True)
        payload = _load_params_for(ds)
        if payload is None:
            print(f"  skip {ds}: no params (run `python -m ppda.run_agent` first)", flush=True)
            continue
        cands = payload.get("finalized_candidates", [])
        if cap > 0:
            cands = cands[:cap]
        if not cands:
            print(f"  skip {ds}: no finalized candidates in params file", flush=True)
            continue
        print(f"  loaded {len(cands)} param sets from run {payload.get('run_id')} "
              f"(source={cands[0].get('source')})", flush=True)

        # SAME fixed clip the agent reviewed (shared selector = single source of truth).
        try:
            pp, seg, _meta = representative(ds)
        except Exception as exc:  # noqa: BLE001
            print(f"  skip {ds}: {exc}", flush=True)
            continue
        out_dir = OUT_ROOT / ds
        # Fresh dir so the scratch set matches this run's params exactly.
        if out_dir.is_dir():
            for old in out_dir.glob("*.npz"):
                try:
                    old.unlink()
                except OSError:
                    pass
        ok = fail = frames = 0
        t0 = time.perf_counter()
        for c in cands:
            fp = dict(c["final_params"])
            idx = c.get("index", 0)
            mapped = agent_params_to_generator(fp, ds)
            try:
                res = eng.generate(pp, seg, seed=idx, params=mapped)
                _save_npz(out_dir, f"cand{idx:03d}.npz", res, seg, mapped)
                ok += 1
                frames += seg.n_frames
            except Exception as exc:  # noqa: BLE001 - keep going, this is yield
                fail += 1
                print(f"    ERROR cand {idx}: {exc}", flush=True)
        dt = time.perf_counter() - t0
        fps = frames / dt if dt > 0 else 0.0
        per_ds[ds] = {
            "attempted": len(cands), "executed": ok, "failed": fail,
            "clip": f"{seg.member}#{seg.clip_id} ({seg.label}, {seg.n_frames}f @ {seg.sample_rate:.0f}Hz)",
            "gen_s": round(dt, 2), "frames_per_s": round(fps, 0),
        }
        print(f"  clip: {per_ds[ds]['clip']}", flush=True)
        print(f"  executed {ok}/{len(cands)} (failed {fail})  gen={dt:.2f}s  "
              f"{fps:,.0f} frames/s -> {out_dir}", flush=True)
        grand_streams += ok
        grand_frames += frames
        grand_ok += ok
        grand_fail += fail
        n_applied_max = max(n_applied_max, len(cands))

    if not per_ds:
        print("\nno datasets generated (no params found)", flush=True)
        return 1

    total_gen = time.perf_counter() - t_all0
    print("\n=== GENERATION SUMMARY ===", flush=True)
    print(f"  param sets applied : up to {n_applied_max} per dataset", flush=True)
    print(f"  datasets           : {', '.join(per_ds.keys())} "
          f"(1 representative clip each)", flush=True)
    print(f"  streams written    : {grand_streams}  (executed {grand_ok}, failed {grand_fail})", flush=True)
    print(f"  frames generated   : {grand_frames:,}", flush=True)
    print(f"  generation wall    : {total_gen:.2f}s "
          f"({grand_frames/total_gen:,.0f} frames/s overall)" if total_gen > 0 else "", flush=True)

    summary = {
        "n_param_sets": n_applied_max,
        "per_dataset": per_ds,
        "streams_written": grand_streams,
        "executed": grand_ok, "failed": grand_fail,
        "frames": grand_frames,
        "generation_wall_s": round(total_gen, 2),
    }
    out_json = OUT_ROOT / "gen_summary.json"
    try:
        out_json.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(f"\nsaved (scratch): {out_json}", flush=True)
    except OSError as exc:
        print(f"gen_summary write skipped: {exc}", flush=True)

    # Persist everything off node-local /tmp into the project tree.
    _mirror_to_project(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
