"""NeuroMotionEngine -- BaseEngine wrapper for sEMG simulation via NeuroMotion pipeline."""

import os
import sys
import warnings
import zlib
from typing import Any
from pathlib import Path

import numpy as np

from engines.base import BaseEngine, SimulationResult
from engines.registry import EngineRegistry

ENGINE_DIR = Path(__file__).resolve().parent
CKP_DIR = ENGINE_DIR / "ckp"


def _preload_openblas():
    """Ensure libopenblas.so.0 is discoverable by pyopensim's native libs.

    pyopensim ships SimTK shared libraries that depend on libopenblas.so.0,
    but the library is vendored under ``<repo>/.local/lib/`` and the SimTK
    ``.so`` files have no RPATH.  ``LD_LIBRARY_PATH`` is baked in at process
    start so setting ``os.environ`` later has no effect on ``dlopen``, and
    ``ctypes.CDLL(..., RTLD_GLOBAL)`` does not help with transitive deps.

    The reliable fix is to place a symlink inside pyopensim's own ``lib/``
    directory (the same directory pyopensim.__init__ searches with ctypes).
    The symlink is created once and persists across runs.
    """
    openblas_src = ENGINE_DIR.parent.parent / ".local" / "lib" / "libopenblas.so.0"
    if not openblas_src.exists():
        return

    # Find pyopensim's lib dir WITHOUT importing pyopensim (which would
    # trigger the failing SimTK loads before the symlink exists).
    import importlib.util
    spec = importlib.util.find_spec("pyopensim")
    if spec is None or spec.origin is None:
        return
    pyopensim_lib = Path(spec.origin).parent / "lib"
    if not pyopensim_lib.is_dir():
        return

    target = pyopensim_lib / "libopenblas.so.0"
    if target.exists():
        return  # already present (real file or symlink)

    try:
        target.symlink_to(openblas_src.resolve())
    except OSError:
        warnings.warn(
            f"Could not symlink {openblas_src} -> {target}; "
            "set LD_LIBRARY_PATH manually if pyopensim fails to load."
        )


def _opensim_muscle_name(muscle: str) -> str:
    if muscle in ("FCU_u", "FCU_h"):
        return "FCU"
    return muscle


def _mix_seed(base: int, label: str) -> int:
    return int(zlib.crc32(f"{int(base)}:{label}".encode()) & 0x7FFFFFFF)


def _resolve_seed(params: dict[str, Any], key: str) -> int:
    value = params.get(key, None)
    if value is None:
        value = params.get("random_seed", 0)
    if value is None:
        value = 0
    return int(value)


def _excitation_from_profile(profile, n_samples: int) -> np.ndarray:
    profile = list(profile)
    if len(profile) == 1:
        return np.full(n_samples, float(profile[0]), dtype=np.float64)
    return np.interp(
        np.linspace(0, 1, n_samples),
        np.linspace(0, 1, len(profile)),
        np.asarray(profile, dtype=np.float64),
    )


def _synthesize_component(
    *,
    muscle: str,
    excitation_profile,
    changes: dict,
    steps: int,
    duration: float,
    fs: int,
    device: str,
    fibre_density: float,
    mn_settings: dict,
    generator,
    latent_dim: int,
    filter_ba: tuple,
    component_seed: int,
    spike_seed: int,
) -> tuple[np.ndarray, dict]:
    """One muscle's HD-EMG. Properties and latent follow component_seed; spikes follow spike_seed."""
    import torch
    from scipy.signal import filtfilt

    from NeuroMotion.MNPoollib.MNPool import MotoneuronPool
    from NeuroMotion.MNPoollib.mn_utils import generate_emg_mu
    from NeuroMotion.MNPoollib.mn_params import DEPTH, ANGLE, MS_AREA, NUM_MUS
    from easydict import EasyDict as edict

    if muscle not in NUM_MUS:
        raise ValueError(f"Unknown muscle '{muscle}'. Known: {sorted(NUM_MUS)}")

    np.random.seed(component_seed)
    torch.manual_seed(component_seed)

    num_mus = int(NUM_MUS[muscle])
    prop_config = edict({
        "num_fb": np.round(MS_AREA[muscle] * fibre_density),
        "depth": DEPTH[muscle],
        "angle": ANGLE[muscle],
        "iz": [0.5, 0.1],
        "len": [1.0, 0.05],
        "cv": [4, 0.3],
    })
    pool_settings = dict(mn_settings)
    pool_settings["fibre_density"] = fibre_density
    mn_pool = MotoneuronPool(num_mus, muscle, **pool_settings)
    properties = mn_pool.assign_properties(prop_config, normalise=True)
    num = torch.from_numpy(properties["num"]).reshape(num_mus, 1).repeat(1, steps)
    depth = torch.from_numpy(properties["depth"]).reshape(num_mus, 1).repeat(1, steps)
    angle = torch.from_numpy(properties["angle"]).reshape(num_mus, 1).repeat(1, steps)
    iz = torch.from_numpy(properties["iz"]).reshape(num_mus, 1).repeat(1, steps)
    cv = torch.from_numpy(properties["cv"]).reshape(num_mus, 1).repeat(1, steps)
    length = torch.from_numpy(properties["len"]).reshape(num_mus, 1).repeat(1, steps)

    n_samples = int(round(float(fs) * duration))
    ext = _excitation_from_profile(excitation_profile, n_samples)
    np.random.seed(spike_seed)
    mn_pool.init_twitches(fs)
    mn_pool.init_quisistatic_ef_model()
    _ext_new, spikes, _fr, _ipis = mn_pool.generate_spike_trains(ext, fit=False)

    osim_name = _opensim_muscle_name(muscle)
    for frame in (changes["len"], changes["depth"], changes["cv"]):
        if osim_name not in frame.columns:
            raise KeyError(
                f"OpenSim length table has no column '{osim_name}' for muscle '{muscle}'"
            )
    ch_depth = changes["depth"][osim_name].to_numpy(dtype=np.float64)
    ch_cv = changes["cv"][osim_name].to_numpy(dtype=np.float64)
    ch_len = changes["len"][osim_name].to_numpy(dtype=np.float64)

    torch.manual_seed(component_seed)
    zi = torch.randn(num_mus, latent_dim)
    if device == "cuda":
        zi = zi.cuda()

    b, a = filter_ba
    muaps = []
    for sp in range(steps):
        cond = torch.vstack((
            num[:, sp],
            depth[:, sp] * float(ch_depth[sp]),
            angle[:, sp],
            iz[:, sp],
            cv[:, sp] * float(ch_cv[sp]),
            length[:, sp] * float(ch_len[sp]),
        )).transpose(1, 0)
        if device == "cuda":
            cond = cond.cuda()
        sim = generator.sample(num_mus, cond.float(), cond.device, zi)
        sim = sim.permute(0, 2, 3, 1).cpu().detach().numpy()
        n_mu, n_row, n_col, n_time = sim.shape
        sim = filtfilt(b, a, sim.reshape(-1, n_time))
        muaps.append(sim.reshape(n_mu, n_row, n_col, n_time).astype(np.float32))

    muaps = np.transpose(np.array(muaps), (1, 0, 2, 3, 4))
    _n_mu, _steps, n_row, n_col, _muap_t = muaps.shape
    emg = np.zeros((n_row, n_col, n_samples + 96), dtype=np.float32)
    for mu in range(num_mus):
        emg = emg + generate_emg_mu(muaps[mu], spikes[mu], n_samples)
    if emg.shape[-1] < n_samples:
        raise RuntimeError(
            f"{muscle} EMG has {emg.shape[-1]} samples, expected at least {n_samples}"
        )
    emg = np.ascontiguousarray(emg[:, :, :n_samples])
    record = {
        "muscle": muscle,
        "opensim_muscle": osim_name,
        "excitation_profile": [float(v) for v in excitation_profile],
        "component_seed": int(component_seed),
        "spike_seed": int(spike_seed),
        "num_motor_units": num_mus,
    }
    return emg, record


def _run_multimuscle(
    *,
    params: dict[str, Any],
    components: list,
    changes: dict,
    steps: int,
    duration: float,
    fs: int,
    device: str,
    fibre_density: float,
    mn_settings: dict,
    cfg_file: str,
    model_path: str,
    cutoff: float,
    filter_order: int,
) -> tuple[np.ndarray, np.ndarray, list]:
    from scipy.signal import butter

    from BioMime.models.generator import Generator
    from BioMime.utils.basics import load_generator, update_config

    if not isinstance(components, list) or not components:
        raise ValueError("muscle_components must be a non-empty list")

    subject_seed = _resolve_seed(params, "subject_seed")
    trial_seed = _resolve_seed(params, "trial_seed")
    cfg = update_config(cfg_file)
    generator = Generator(cfg.Model.Generator)
    generator = load_generator(model_path, generator, device)
    generator.eval()
    nyq = 0.5 * fs
    filter_ba = butter(filter_order, cutoff / nyq, btype="low", analog=False)

    total = None
    records = []
    for comp in components:
        if not isinstance(comp, dict) or "muscle" not in comp or "excitation_profile" not in comp:
            raise ValueError(
                "each muscle component needs 'muscle' and 'excitation_profile'"
            )
        muscle = str(comp["muscle"])
        profile = comp["excitation_profile"]
        emg_i, record = _synthesize_component(
            muscle=muscle,
            excitation_profile=profile,
            changes=changes,
            steps=steps,
            duration=duration,
            fs=fs,
            device=device,
            fibre_density=fibre_density,
            mn_settings=mn_settings,
            generator=generator,
            latent_dim=int(cfg.Model.Generator.Latent),
            filter_ba=filter_ba,
            component_seed=_mix_seed(subject_seed, f"component:{muscle}"),
            spike_seed=_mix_seed(trial_seed, f"spikes:{muscle}"),
        )
        record["subject_seed"] = subject_seed
        record["trial_seed"] = trial_seed
        records.append(record)
        total = emg_i if total is None else total + emg_i

    n_emg = int(round(float(fs) * duration))
    time_arr = np.arange(n_emg, dtype=np.float64) / float(fs)
    return total, time_arr, records


def _ensure_neuromotion_imports():
    """Ensure NeuroMotion and BioMime are importable."""
    _preload_openblas()
    engine_parent = str(ENGINE_DIR)
    if engine_parent not in sys.path:
        sys.path.insert(0, engine_parent)


@EngineRegistry.register
class NeuroMotionEngine(BaseEngine):
    """NeuroMotion sEMG simulation engine.

    Wraps the 4-stage pipeline: MSK -> MN Pool -> BioMime GAN -> EMG synthesis.
    """

    @property
    def name(self) -> str:
        return "neuromotion"

    @property
    def version(self) -> str:
        return "1.0.0"

    @property
    def modality(self) -> str:
        return "emg"

    @property
    def description(self) -> str:
        return "NeuroMotion -- physiologically-grounded sEMG simulation from movement"

    def simulate(self, params: dict[str, Any]) -> SimulationResult:
        """Run the full NeuroMotion pipeline with given parameters."""
        _ensure_neuromotion_imports()

        import torch
        from scipy.signal import butter, filtfilt
        from easydict import EasyDict as edict

        from NeuroMotion.MSKlib.MSKpose import MSKModel
        from NeuroMotion.MNPoollib.MNPool import MotoneuronPool
        from NeuroMotion.MNPoollib.mn_utils import generate_emg_mu, normalise_properties
        from NeuroMotion.MNPoollib.mn_params import DEPTH, ANGLE, MS_AREA, NUM_MUS
        from BioMime.models.generator import Generator
        from BioMime.utils.basics import update_config, load_generator

        mn_model = params.get("mn_model", "fuglevand")
        if mn_model == "lif":
            from NeuroMotion.MNPoollib.MNPoolAC import MotoneuronPoolAC

        # Extract parameters
        poses = params.get("poses", ["default", "default+flex", "default", "default+ext", "default"])
        durations = params.get("durations", [1.5, 1.5, 1.5, 1.5])
        fs_mov = params.get("fs_mov", 5)
        muscle = params.get("muscle", "FDSI")
        muscles_to_extract = list(params.get(
            "muscles_to_extract",
            ["ECRB", "ECRL", "PL", "FCU", "ECU", "EDCI", "FDSI"],
        ))
        for comp in params.get("muscle_components") or []:
            if isinstance(comp, dict) and comp.get("muscle"):
                osim_name = _opensim_muscle_name(str(comp["muscle"]))
                if osim_name not in muscles_to_extract:
                    muscles_to_extract.append(osim_name)
        fs = params.get("fs", 2048)
        device = params.get("device", "cuda")
        morph_mode = params.get("morph_mode", False)
        model_path = params.get("model_path", str(CKP_DIR / "model_linear.pth"))
        muap_file = params.get("muap_file", str(CKP_DIR / "muap_example.pkl"))
        cfg_file = params.get("cfg_file", str(CKP_DIR / "config.yaml"))
        fibre_density = params.get("fibre_density", 200)
        include_intermediates = params.get("include_intermediates", False)

        # MN Pool parameters
        mn_settings = {
            "rr": params.get("recruitment_range", 50),
            "rm": params.get("recruitment_max", 0.75),
            "rp": params.get("force_range", 100),
            "pfr1": params.get("peak_firing_rate_first", 40),
            "pfrd": params.get("peak_firing_rate_diff", 10),
            "mfr1": params.get("min_firing_rate_first", 10),
            "mfrd": params.get("min_firing_rate_diff", 5),
            "gain": params.get("firing_rate_gain", 30),
            "c_ipi": params.get("ipi_variability", 0.1),
            "frs1": params.get("firing_rate_slope_first", 50),
            "frsd": params.get("firing_rate_slope_diff", 20),
            "fibre_density": fibre_density,
        }

        # Excitation profile
        excitation_profile = params.get("excitation_profile", [0.0, 0.8, 0.0])

        # Filter parameters
        cutoff = params.get("cutoff", 800)
        filter_order = params.get("filter_order", 4)

        # Physiology parameters
        depth_range = params.get("depth_range", DEPTH.get(muscle, [0.01, 0.02]))
        angle_range = params.get("angle_range", ANGLE.get(muscle, [0.1, 0.5]))
        innervation_zone = params.get("innervation_zone", [0.5, 0.1])
        fiber_length = params.get("fiber_length", [1.0, 0.05])
        conduction_velocity = params.get("conduction_velocity", [4, 0.3])

        # Check device availability
        if device == "cuda" and not torch.cuda.is_available():
            warnings.warn("CUDA not available, falling back to CPU")
            device = "cpu"

        random_seed = params.get("random_seed", None)
        if random_seed is not None:
            random_seed = int(random_seed)
            np.random.seed(random_seed)
            torch.manual_seed(random_seed)
            if torch.cuda.is_available():
                torch.cuda.manual_seed_all(random_seed)

        # Resolve model path relative to engine dir
        if not os.path.isabs(model_path):
            model_path = str(ENGINE_DIR / model_path)
        if not os.path.isabs(muap_file):
            muap_file = str(ENGINE_DIR / muap_file)
        if not os.path.isabs(cfg_file):
            cfg_file = str(ENGINE_DIR / cfg_file)

        # ===== PART 1: MSK Model =====
        msk = MSKModel()
        require_opensim = bool(params.get("require_opensim", False))
        if require_opensim and not msk.opensim_available:
            raise RuntimeError(
                "OpenSim is required for scientific NeuroMotion generation, "
                f"but it is unavailable ({msk.opensim_error})"
            )
        msk.sim_mov(fs_mov, poses, durations)
        ms_lens = msk.mov2len(ms_labels=muscles_to_extract)
        changes = msk.len2params()
        steps = changes["steps"]
        duration = float(np.sum(durations))
        joint_dof_names = [str(c) for c in msk.mov.columns[1:]]
        joint_angles_mov = msk.mov.iloc[:, 1:].to_numpy(dtype=np.float32)
        joint_angle_time = msk.mov.iloc[:, 0].to_numpy(dtype=np.float64)

        component_meta = None
        if params.get("muscle_components"):
            if mn_model == "lif" or morph_mode:
                raise NotImplementedError(
                    "muscle_components supports the default Fuglevand generator path only"
                )
            emg, time_arr, component_meta = _run_multimuscle(
                params=params,
                components=params["muscle_components"],
                changes=changes,
                steps=steps,
                duration=duration,
                fs=fs,
                device=device,
                fibre_density=fibre_density,
                mn_settings=mn_settings,
                cfg_file=cfg_file,
                model_path=model_path,
                cutoff=cutoff,
                filter_order=filter_order,
            )
            spikes = None
            ext = None
            num_mus = int(sum(record["num_motor_units"] for record in component_meta))

        if component_meta is None:
                # ===== PART 2: Motoneuron Pool =====
            import pickle
            if morph_mode:
                with open(muap_file, "rb") as fl:
                    db = pickle.load(fl)
                num_mus = len(db["iz"])
            else:
                num_mus = NUM_MUS[muscle]

            prop_config = edict({
                "num_fb": np.round(MS_AREA[muscle] * fibre_density),
                "depth": depth_range,
                "angle": angle_range,
                "iz": innervation_zone,
                "len": fiber_length,
                "cv": conduction_velocity,
            })

            # Build excitation signal from profile
            total_samples = round(fs * duration)
            if len(excitation_profile) == 1:
                ext = np.full(total_samples, excitation_profile[0])
            else:
                ext = np.interp(
                    np.linspace(0, 1, total_samples),
                    np.linspace(0, 1, len(excitation_profile)),
                    excitation_profile,
                )
            time_samples = len(ext)

            if mn_model == "lif":
                # ---- Caillet RC-LIF model ----
                mn_pool = MotoneuronPoolAC(num_mus, muscle)

                if morph_mode:
                    num, depth, angle, iz, cv, length, base_muaps = normalise_properties(
                        db, num_mus, steps
                    )
                else:
                    properties = mn_pool.assign_properties(prop_config, normalise=True)
                    num = torch.from_numpy(properties["num"]).reshape(num_mus, 1).repeat(1, steps)
                    depth = torch.from_numpy(properties["depth"]).reshape(num_mus, 1).repeat(1, steps)
                    angle = torch.from_numpy(properties["angle"]).reshape(num_mus, 1).repeat(1, steps)
                    iz = torch.from_numpy(properties["iz"]).reshape(num_mus, 1).repeat(1, steps)
                    cv = torch.from_numpy(properties["cv"]).reshape(num_mus, 1).repeat(1, steps)
                    length = torch.from_numpy(properties["len"]).reshape(num_mus, 1).repeat(1, steps)

                step_size = 1.0 / fs
                n_spike_trains, _firing_samples, _cst, _firing_times = mn_pool.get_binary_spikes(
                    ext, step_size, duration,
                )
                # Convert to per-MU spike-sample arrays matching Fuglevand's format
                spikes = []
                for mu_idx in range(num_mus):
                    spikes.append(np.nonzero(n_spike_trains[mu_idx])[0])
            else:
                # ---- Fuglevand empirical model (default) ----
                mn_pool = MotoneuronPool(num_mus, muscle, **mn_settings)

                if morph_mode:
                    num, depth, angle, iz, cv, length, base_muaps = normalise_properties(
                        db, num_mus, steps
                    )
                else:
                    properties = mn_pool.assign_properties(prop_config, normalise=True)
                    num = torch.from_numpy(properties["num"]).reshape(num_mus, 1).repeat(1, steps)
                    depth = torch.from_numpy(properties["depth"]).reshape(num_mus, 1).repeat(1, steps)
                    angle = torch.from_numpy(properties["angle"]).reshape(num_mus, 1).repeat(1, steps)
                    iz = torch.from_numpy(properties["iz"]).reshape(num_mus, 1).repeat(1, steps)
                    cv = torch.from_numpy(properties["cv"]).reshape(num_mus, 1).repeat(1, steps)
                    length = torch.from_numpy(properties["len"]).reshape(num_mus, 1).repeat(1, steps)

                mn_pool.init_twitches(fs)
                mn_pool.init_quisistatic_ef_model()
                _ext_new, spikes, _fr, _ipis = mn_pool.generate_spike_trains(ext, fit=False)

            # ===== PART 3: BioMime MUAP Simulation =====
            ms_label_for_biomime = muscle
            if muscle in ("FCU_u", "FCU_h"):
                ms_label_for_biomime = "FCU"
            tgt_ms_labels = [ms_label_for_biomime] * num_mus

            ch_depth = changes["depth"].loc[:, tgt_ms_labels]
            ch_cv = changes["cv"].loc[:, tgt_ms_labels]
            ch_len = changes["len"].loc[:, tgt_ms_labels]

            cfg = update_config(cfg_file)
            generator = Generator(cfg.Model.Generator)
            generator = load_generator(model_path, generator, device)
            generator.eval()

            # Filter setup
            nyq = 0.5 * fs
            normal_cutoff = cutoff / nyq
            b, a = butter(filter_order, normal_cutoff, btype="low", analog=False)
            time_length = 96  # BioMime output length
            # One latent per motor unit for the whole trial. Resampling it at every
            # movement step creates discontinuities unrelated to pose or excitation.
            zi = None
            if not morph_mode:
                zi = torch.randn(num_mus, cfg.Model.Generator.Latent)
                if device == "cuda":
                    zi = zi.cuda()
            elif device == "cuda":
                base_muaps = base_muaps.cuda()

            muaps = []
            for sp in range(steps):
                cond = torch.vstack((
                    num[:, sp],
                    depth[:, sp] * ch_depth.iloc[sp, :].values,
                    angle[:, sp],
                    iz[:, sp],
                    cv[:, sp] * ch_cv.iloc[sp, :].values,
                    length[:, sp] * ch_len.iloc[sp, :].values,
                )).transpose(1, 0)

                if device == "cuda":
                    cond = cond.cuda()

                if morph_mode:
                    sim = generator.generate(base_muaps, cond.float())
                else:
                    sim = generator.sample(num_mus, cond.float(), cond.device, zi)

                sim = sim.permute(0, 2, 3, 1).cpu().detach().numpy()
                num_mu_dim, n_row_dim, n_col_dim, n_time_dim = sim.shape
                sim = filtfilt(b, a, sim.reshape(-1, n_time_dim))
                muaps.append(sim.reshape(num_mu_dim, n_row_dim, n_col_dim, n_time_dim).astype(np.float32))

            muaps = np.array(muaps)
            muaps = np.transpose(muaps, (1, 0, 2, 3, 4))

            # ===== PART 4: EMG Synthesis =====
            _, _, n_row, n_col, _ = muaps.shape
            emg = np.zeros((n_row, n_col, time_samples + time_length))
            for mu in np.arange(num_mus):
                emg = emg + generate_emg_mu(muaps[mu], spikes[mu], time_samples)

            # Keep a strict duration * fs axis. The convolution buffer is longer by
            # one MUAP, but samples beyond the requested duration are not exported.
            n_emg = int(round(float(fs) * duration))
            if emg.shape[-1] < n_emg:
                raise RuntimeError(
                    f"synthesized EMG has {emg.shape[-1]} samples, expected at least {n_emg}"
                )
            emg = np.ascontiguousarray(emg[:, :, :n_emg])
            time_arr = np.arange(n_emg, dtype=np.float64) / float(fs)

        # Build result signals — keep 1D summaries for the post-processor,
        # and always export the raw HD grid plus the 23-DoF joint angles so
        # joint-angle regression / gesture classification can use (X, y).
        signals: dict[str, np.ndarray] = {}

        n_row, n_col, n_time = emg.shape
        emg = emg.astype(np.float32, copy=False)

        signals["emg_grid"] = emg  # (n_row, n_col, n_time), typically 10x32xT
        signals["emg_grid_flat"] = emg.reshape(n_row * n_col, n_time)

        # 1. Global RMS envelope — most common overview signal
        signals["emg_rms"] = np.sqrt(np.mean(emg ** 2, axis=(0, 1)))  # (n_time,)

        # 2. Single differential then per-row RMS — spatial distribution along fibre direction
        sd = np.diff(emg, axis=0)  # (n_row-1, n_col, n_time)
        for r in range(sd.shape[0]):
            signals[f"emg_sd_row{r:02d}_rms"] = np.sqrt(np.mean(sd[r] ** 2, axis=0))  # (n_time,)

        # 3. Centre electrode representative channels
        mid_r, mid_c = n_row // 2, n_col // 2
        signals["emg_center"] = emg[mid_r, mid_c, :]        # (n_time,) raw
        signals["emg_center_sd"] = sd[mid_r, mid_c, :]      # (n_time,) single diff

        signals["joint_angles"] = joint_angles_mov  # (T_mov, n_dof) at fs_mov; local poses.csv has 23 DoF
        signals["joint_angle_time"] = joint_angle_time
        if joint_angle_time.size >= 2:
            signals["joint_angles_interp"] = np.stack(
                [
                    np.interp(time_arr, joint_angle_time, joint_angles_mov[:, j])
                    for j in range(joint_angles_mov.shape[1])
                ],
                axis=1,
            ).astype(np.float32)
        else:
            signals["joint_angles_interp"] = np.repeat(
                joint_angles_mov[:1], repeats=n_time, axis=0
            ).astype(np.float32)

        if include_intermediates and ext is not None:
            # spike_trains are ragged list-of-lists — store in metadata, not signals
            signals["excitation"] = ext

        # Metadata for intermediates
        intermediates_meta: dict[str, Any] = {}
        if component_meta is not None:
            intermediates_meta["muscle_components"] = component_meta
            intermediates_meta["subject_seed"] = _resolve_seed(params, "subject_seed")
            intermediates_meta["trial_seed"] = _resolve_seed(params, "trial_seed")
        if include_intermediates and spikes is not None:
            intermediates_meta["spike_trains"] = [
                s.tolist() if hasattr(s, 'tolist') else list(s) for s in spikes
            ]

        return SimulationResult(
            signals=signals,
            time=time_arr,
            metadata={
                "muscle": muscle,
                "mn_model": mn_model,
                "num_motor_units": num_mus,
                "grid_shape": [n_row, n_col],
                "center_electrode": [mid_r, mid_c],
                "joint_dof_names": joint_dof_names,
                "joint_angle_units": "deg",
                "joint_angle_fs_hz": fs_mov,
                "random_seed": random_seed,
                "opensim_used": bool(getattr(msk, "opensim_available", False)),
                "opensim_error": getattr(msk, "opensim_error", None),
                "fibre_length_mode": (
                    "opensim" if getattr(msk, "opensim_available", False) else "identity_fallback"
                ),
                "signal_description": {
                    "emg_grid": "Raw HD-sEMG grid (n_row, n_col, T), typically 10x32",
                    "emg_grid_flat": "emg_grid reshaped to (n_row*n_col, T)",
                    "emg_rms": "Global RMS envelope across all electrodes",
                    "emg_sd_rowNN_rms": "Per-row RMS after single differential (N=0..{})".format(sd.shape[0] - 1),
                    "emg_center": "Raw signal from center electrode",
                    "emg_center_sd": "Single differential signal from center electrode",
                    "joint_angles": "Pose trajectory at fs_mov (T_mov, n_dof), degrees; local poses.csv is 23 DoF (paper 24 with PS not in atoms)",
                    "joint_angle_time": "Time axis for joint_angles (seconds)",
                    "joint_angles_interp": "DoF angles linearly interpolated onto the EMG time axis",
                },
                **intermediates_meta,
            },
            simulation_config={
                "duration_s": duration,
                "sampling_rate_hz": fs,
                "movement_sampling_rate_hz": fs_mov,
                "poses": poses,
                "durations": durations,
                "muscle": muscle,
                "joint_dof_names": joint_dof_names,
            },
            parameters_used=params,
            engine_name=self.name,
            engine_version=self.version,
        )
