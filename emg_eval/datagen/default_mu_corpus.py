"""Six-gesture default-motor-unit corpus. Does not mutate NUM_MUS.

Six gestures, four trials each, 2.0 s. One virtual subject. Trial seeds
change spike timing only.
"""

from __future__ import annotations

import importlib
import json
import platform
import re
import sys
import types
from pathlib import Path

import numpy as np

REPO = Path("/projects/besp/miralemzhang/SensorSim")
NM_ROOT = REPO / "engines" / "neuromotion"
TAXONOMY_PATH = Path(__file__).resolve().parent / "gesture_taxonomy.json"
OUT = Path("/work/hdd/bijv/miralemzhang/emg_eval/simdata/default_mu")

EXPECTED_MU = {
    "FDSI": 158,
    "FCU": 422,
    "ECRB": 186,
    "ECRL": 204,
    "ECU": 180,
}
# component:{muscle} mixed with subject_seed 11.
EXPECTED_COMPONENT_SEEDS = {
    "FCU": 835553262,
    "FDSI": 1226089794,
    "ECRB": 1344795872,
}
FS = 2048
FS_MOV = 8
DURATION = 2.0
N_TIME = int(round(FS * DURATION))
N_MOV = int(round(FS_MOV * DURATION))
SUBJECT_SEED = 11
FIBRE_DENSITY = 200
GESTURE_SEEDS = (
    ("rest", (1100, 1101, 1102, 1103)),
    ("grasp", (1200, 1201, 1202, 1203)),
    ("wrist_flexion", (1300, 1301, 1302, 1303)),
    ("wrist_extension", (1400, 1401, 1402, 1403)),
    ("radial_deviation", (1500, 1501, 1502, 1503)),
    ("ulnar_deviation", (1600, 1601, 1602, 1603)),
)


def bootstrap() -> None:
    sys.path.insert(0, str(REPO))
    sys.path.insert(0, str(NM_ROOT))
    if "engines" not in sys.modules:
        engines_pkg = types.ModuleType("engines")
        engines_pkg.__path__ = [str(REPO / "engines")]
        engines_pkg.__package__ = "engines"
        sys.modules["engines"] = engines_pkg
    importlib.import_module("engines.base")
    importlib.import_module("engines.registry")
    importlib.import_module("engines.neuromotion")


def assert_static() -> tuple[dict, dict]:
    if platform.machine() != "x86_64":
        raise SystemExit(f"need x86_64, got {platform.machine()}")
    source = Path(__file__).read_text(encoding="utf-8")
    if re.search(r"NUM_MUS\s*\[.*?\]\s*=", source):
        raise AssertionError("this script must not assign NUM_MUS")
    if "simdata/pilot" in str(OUT) or OUT.name != "default_mu":
        raise AssertionError(f"corpus output path is wrong: {OUT}")
    bootstrap()
    from NeuroMotion.MNPoollib.mn_params import MS_AREA, NUM_MUS, mn_default_settings
    from NeuroMotion.MSKlib.MSKpose import MSKModel

    live = {name: int(NUM_MUS[name]) for name in EXPECTED_MU}
    if live != EXPECTED_MU:
        raise AssertionError(f"motor-unit table changed: {live}")
    taxonomy = json.loads(TAXONOMY_PATH.read_text(encoding="utf-8"))
    if list(taxonomy) != [name for name, _seeds in GESTURE_SEEDS]:
        raise AssertionError(f"taxonomy keys {list(taxonomy)}")
    expected_bindings = {
        "rest": [("FDSI", [0.02]), ("FCU", [0.02]), ("ECRB", [0.02])],
        "grasp": [("FDSI", [0.05, 0.6]), ("FCU", [0.05]), ("ECRB", [0.05])],
        "wrist_flexion": [("FCU", [0.05, 0.6]), ("FDSI", [0.05]), ("ECRB", [0.02])],
        "wrist_extension": [
            ("ECRB", [0.05, 0.6]),
            ("ECU", [0.05, 0.3]),
            ("FCU", [0.02]),
        ],
        "radial_deviation": [
            ("ECRL", [0.05, 0.6]),
            ("ECRB", [0.05, 0.3]),
            ("FCU", [0.02]),
        ],
        "ulnar_deviation": [
            ("ECU", [0.05, 0.6]),
            ("FCU", [0.05, 0.3]),
            ("ECRB", [0.02]),
        ],
    }
    for name, muscles in expected_bindings.items():
        got = [
            (row["muscle"], row["excitation_profile"])
            for row in taxonomy[name]["muscle_components"]
        ]
        if got != muscles:
            raise AssertionError(f"{name} binding changed: {got}")
        poses = taxonomy[name]["poses"]
        if len(poses) != 2:
            raise AssertionError(f"{name} poses {poses}")
    seeds = [seed for _name, group in GESTURE_SEEDS for seed in group]
    if len(seeds) != 24 or len(set(seeds)) != 24:
        raise AssertionError(f"expected 24 unique trial seeds, got {seeds}")

    rp = float(mn_default_settings["rp"])
    for muscle in ("FDSI", "FCU", "ECRB", "ECRL", "ECU", "PL", "FCU_u", "FCU_h", "EDI"):
        count = int(NUM_MUS[muscle])
        total_fibres = np.round(MS_AREA[muscle] * FIBRE_DENSITY)
        peak = np.exp(np.log(rp) / count * np.arange(1, count + 1))
        fibres = np.round(total_fibres * peak / np.sum(peak))
        if int(fibres.min()) < 1:
            raise AssertionError(
                f"{muscle} has {int(np.sum(fibres == 0))} motor units with 0 fibres "
                f"at fibre_density={FIBRE_DENSITY}"
            )

    msk = MSKModel()
    if not msk.opensim_available:
        raise AssertionError(f"OpenSim unavailable: {msk.opensim_error}")
    needed = {"FDSI", "FCU", "ECRB", "ECRL", "ECU"}
    missing = sorted(needed.difference(msk.all_ms_labels))
    if missing:
        raise AssertionError(f"OpenSim model missing {missing}")
    trajectories = {}
    for name, _seeds in GESTURE_SEEDS:
        mov = msk.sim_mov(FS_MOV, taxonomy[name]["poses"], [DURATION])
        angles = mov.iloc[:, 1:].to_numpy(dtype=np.float64)
        if angles.shape != (N_MOV, 23):
            raise AssertionError(f"{name} movement angles {angles.shape}")
        if not np.isfinite(angles).all():
            raise AssertionError(f"{name} non-finite movement angles")
        trajectories[name] = angles
    return taxonomy, trajectories


def run_trial(tag: str, gesture: str, trial_seed: int, taxonomy: dict, trajectory: np.ndarray):
    from engines.registry import EngineRegistry

    spec = taxonomy[gesture]
    params = {
        "poses": spec["poses"],
        "durations": [DURATION],
        "muscle_components": spec["muscle_components"],
        "fs_mov": FS_MOV,
        "fs": FS,
        "device": "cpu",
        "include_intermediates": False,
        "require_opensim": True,
        "fibre_density": FIBRE_DENSITY,
        "subject_seed": SUBJECT_SEED,
        "trial_seed": trial_seed,
    }
    print(f"generate {tag} gesture={gesture} trial_seed={trial_seed}", flush=True)
    result = EngineRegistry.run("neuromotion", params, output_dir=OUT / tag)
    grid = np.asarray(result.signals["emg_grid"])
    time = np.asarray(result.time)
    recorded = result.metadata.get("muscle_components")
    if result.metadata.get("opensim_used") is not True:
        raise AssertionError(f"{tag}: OpenSim was not used")
    if result.metadata.get("fibre_length_mode") != "opensim":
        raise AssertionError(f"{tag}: fibre_length_mode={result.metadata.get('fibre_length_mode')}")
    if grid.shape != (10, 32, N_TIME):
        raise AssertionError(f"{tag}: grid {grid.shape}")
    if time.shape != (N_TIME,) or abs(float(time[-1]) - (N_TIME - 1) / FS) > 1e-12:
        raise AssertionError(f"{tag}: time end {time[-1] if time.size else None}")
    if not np.isfinite(grid).all():
        raise AssertionError(f"{tag}: non-finite EMG")
    expected = [(row["muscle"], EXPECTED_MU[row["muscle"]]) for row in spec["muscle_components"]]
    got = [(row["muscle"], int(row["num_motor_units"])) for row in recorded]
    if got != expected:
        raise AssertionError(f"{tag}: motor units {got}, expected {expected}")
    for row in recorded:
        muscle = row["muscle"]
        if muscle in EXPECTED_COMPONENT_SEEDS and int(row["component_seed"]) != EXPECTED_COMPONENT_SEEDS[muscle]:
            raise AssertionError(f"{tag}: {muscle} component seed {row['component_seed']}")
        if int(row["subject_seed"]) != SUBJECT_SEED or int(row["trial_seed"]) != trial_seed:
            raise AssertionError(f"{tag}: seed record {row}")
    angles = np.asarray(result.signals["joint_angles"])
    interp = np.asarray(result.signals["joint_angles_interp"])
    if angles.shape != (N_MOV, 23) or interp.shape != (N_TIME, 23):
        raise AssertionError(f"{tag}: angles {angles.shape} interp {interp.shape}")
    if not np.isfinite(angles).all() or not np.isfinite(interp).all():
        raise AssertionError(f"{tag}: non-finite angles")
    if not np.allclose(angles, trajectory, atol=1e-4):
        raise AssertionError(f"{tag}: joint angles do not match the pose trajectory")
    if not np.allclose(interp[0], trajectory[0], atol=1e-4):
        raise AssertionError(f"{tag}: interpolated start {interp[0, :4]}")
    if not np.allclose(interp[-1], trajectory[-1], atol=1e-4):
        raise AssertionError(f"{tag}: interpolated end {interp[-1, :4]}")
    arrays = sorted((OUT / tag).glob("*.arrays.npz"))
    if len(arrays) != 1:
        raise AssertionError(f"{tag}: expected one npz, found {len(arrays)}")
    return {
        "tag": tag,
        "gesture": gesture,
        "trial_seed": trial_seed,
        "output_path": result.output_path,
        "checksum": float(np.sum(grid, dtype=np.float64)),
        "grid": grid,
        "components": recorded,
        "opensim_used": True,
        "num_motor_units": got,
        "angle_end": [float(v) for v in trajectory[-1, :4]],
    }


def main() -> None:
    check_only = "--check-only" in sys.argv
    taxonomy, trajectories = assert_static()
    plan = [
        {"tag": f"{name}_t{index}", "gesture": name, "trial_seed": seed}
        for name, seeds in GESTURE_SEEDS
        for index, seed in enumerate(seeds)
    ]
    print(json.dumps({
        "static": "pass",
        "n_trials": len(plan),
        "n_time": N_TIME,
        "fibre_density": FIBRE_DENSITY,
        "angle_end": {
            name: [round(float(v), 6) for v in trajectories[name][-1, :4]]
            for name, _seeds in GESTURE_SEEDS
        },
    }), flush=True)
    existing = [item["tag"] for item in plan if any((OUT / item["tag"]).glob("*.arrays.npz"))]
    if existing:
        raise SystemExit(f"{OUT} already contains corpus arrays: {existing}")
    if check_only:
        return
    OUT.mkdir(parents=True, exist_ok=True)
    progress = OUT / "progress.jsonl"
    finished = []
    checksums = []
    for name, seeds in GESTURE_SEEDS:
        rows = [
            run_trial(f"{name}_t{index}", name, seed, taxonomy, trajectories[name])
            for index, seed in enumerate(seeds)
        ]
        for left in range(len(rows)):
            for right in range(left + 1, len(rows)):
                if np.array_equal(rows[left]["grid"], rows[right]["grid"]):
                    raise AssertionError(f"{name} trials {left} and {right} produced the same grid")
        muscles = [row["muscle"] for row in rows[0]["components"]]
        for muscle in muscles:
            component_seeds = {
                int(next(item["component_seed"] for item in row["components"] if item["muscle"] == muscle))
                for row in rows
            }
            spike_seeds = [
                int(next(item["spike_seed"] for item in row["components"] if item["muscle"] == muscle))
                for row in rows
            ]
            if len(component_seeds) != 1:
                raise AssertionError(f"{name} {muscle} component seeds changed across trials")
            if len(set(spike_seeds)) != len(rows):
                raise AssertionError(f"{name} {muscle} spike seeds are not unique")
        for row in rows:
            record = {key: value for key, value in row.items() if key != "grid"}
            finished.append(record)
            checksums.append(record["checksum"])
            with progress.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record) + "\n")
            print(f"checked {record['tag']} checksum {record['checksum']}", flush=True)
    if len(checksums) != 24 or len(set(checksums)) != 24:
        raise AssertionError("the 24 trial checksums are not unique")
    summary = {
        "status": "success",
        "fs_hz": FS,
        "fs_mov_hz": FS_MOV,
        "duration_s": DURATION,
        "n_time": N_TIME,
        "n_trials": 24,
        "fibre_density": FIBRE_DENSITY,
        "subject_seed": SUBJECT_SEED,
        "motor_unit_table": EXPECTED_MU,
        "trials": finished,
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps({"status": "success", "n_trials": 24}), flush=True)


if __name__ == "__main__":
    main()
