"""NeuroMotionEngine -- BaseEngine wrapper for sEMG simulation via NeuroMotion pipeline."""

import os
import sys
import warnings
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
        muscles_to_extract = params.get("muscles_to_extract",
                                        ["ECRB", "ECRL", "PL", "FCU", "ECU", "EDCI", "FDSI"])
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

        # Resolve model path relative to engine dir
        if not os.path.isabs(model_path):
            model_path = str(ENGINE_DIR / model_path)
        if not os.path.isabs(muap_file):
            muap_file = str(ENGINE_DIR / muap_file)
        if not os.path.isabs(cfg_file):
            cfg_file = str(ENGINE_DIR / cfg_file)

        # ===== PART 1: MSK Model =====
        msk = MSKModel()
        msk.sim_mov(fs_mov, poses, durations)
        ms_lens = msk.mov2len(ms_labels=muscles_to_extract)
        changes = msk.len2params()
        steps = changes["steps"]
        duration = float(np.sum(durations))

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

            if not morph_mode:
                zi = torch.randn(num_mus, cfg.Model.Generator.Latent)
                if device == "cuda":
                    zi = zi.cuda()
            else:
                if device == "cuda":
                    base_muaps = base_muaps.cuda()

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

        # Build time axis
        total_length = emg.shape[-1]
        time_arr = np.linspace(0, duration, total_length)

        # Build result signals — extract representative 1D channels from 3D grid
        signals: dict[str, np.ndarray] = {}

        n_row, n_col, n_time = emg.shape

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

        if include_intermediates:
            # spike_trains are ragged list-of-lists — store in metadata, not signals
            signals["excitation"] = ext

        # Metadata for intermediates
        intermediates_meta: dict[str, Any] = {}
        if include_intermediates:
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
                "signal_description": {
                    "emg_rms": "Global RMS envelope across all electrodes",
                    "emg_sd_rowNN_rms": "Per-row RMS after single differential (N=0..{})".format(sd.shape[0] - 1),
                    "emg_center": "Raw signal from center electrode",
                    "emg_center_sd": "Single differential signal from center electrode",
                },
                **intermediates_meta,
            },
            simulation_config={
                "duration_s": duration,
                "sampling_rate_hz": fs,
                "poses": poses,
                "durations": durations,
                "muscle": muscle,
            },
            parameters_used=params,
            engine_name=self.name,
            engine_version=self.version,
        )
