# EMG simulation and pretraining

Wrist and hand EMG is simulated in SensorSim, then used for joint-angle regression and gesture classification. Simulation code is in `engines/neuromotion`. Dataset generation and the two training tasks are in `emg_eval`.

## Layout

| Path | Role |
|---|---|
| `engines/neuromotion/engine.py` | Multi-muscle EMG synthesis |
| `engines/neuromotion/PARAMETERS.json` | Seeds, muscle list, OpenSim requirement |
| `engines/neuromotion/NeuroMotion/MSKlib` | OpenSim hand–wrist model and pose sampling |
| `engines/neuromotion/NeuroMotion/MNPoollib` | Fuglevand motor-unit pool and EMG summation |
| `engines/neuromotion/ckp` | BioMime generator weights |
| `engines/base.py` | Writes the HD grid to a sibling `.arrays.npz` |
| `agents/post_processor/agent/tools/data_loader.py` | Reads those `.arrays.npz` references |
| `emg_eval/datagen/default_mu_corpus.py` | Six-gesture corpus, four trials each |
| `emg_eval/datagen/gesture_taxonomy.json` | Pose and per-muscle excitation table |
| `emg_eval/datagen/sbatch_default_mu_corpus.sh` | CPU launch for that corpus |
| `emg_eval/pretrain/angle/train_angle.py` | NeuroPose and vemg2pose training entry |
| `emg_eval/pretrain/angle/sbatch_train_angle.sh` | GPU launch for angle training |
| `emg_eval/pretrain/gesture/data.py` | FlexWear-HD and Hyser PR window index |
| `emg_eval/pretrain/gesture/train_gesture.py` | Leave-one-subject-out gesture training entry |
| `emg_eval/pretrain/gesture/sbatch_train_gesture.sh` | GPU launch for gesture training |

## Data generation

One trial is one virtual subject performing one gesture for 2.0 s. `subject_seed` fixes motor-unit geometry and BioMime latents. `trial_seed` changes only spike timing.

`gesture_taxonomy.json` binds each gesture to a pose pair and to per-muscle excitation. The six gestures are rest, grasp, wrist flexion, wrist extension, radial deviation, and ulnar deviation. Each gesture drives three forearm muscles. Motor-unit counts stay at the engine defaults: FDSI 158, FCU 422, ECRB 186, ECRL 204, ECU 180. Fibre density is 200 fibres/mm².

The pipeline is:

1. OpenSim samples muscle length, depth, and conduction velocity from the Hand–Wrist model at 8 Hz. Generation fails if OpenSim is unavailable.
2. The Fuglevand pool turns each muscle's excitation into spike trains.
3. BioMime generates a motor-unit action potential for every motor unit at each movement frame.
4. Action potentials are convolved with the spikes and summed across muscles.

The exported signals are a 10×32 electrode grid at 2048 Hz (4096 samples) and 23 joint angles in degrees on that same time base. Runs use CPU.

## Pretraining

### Angle

`pretrain/angle/train_angle.py` calls the [emg2pose](https://github.com/facebookresearch/emg2pose) trainer. The experiments are `regression_neuropose` and `regression_vemg2pose`. Input is a window of multi-channel EMG and the target is 20 joint angles. NeuroPose uses 4000-sample windows. vemg2pose uses 11790-sample windows and left context. The default schedule is 500 epochs.

`--split full_split` reads `${data_location}/metadata.csv` and requires every listed session HDF5 in that directory. `--check-data` checks those files without fitting. `--train` runs both experiments. The training interpreter needs pytorch-lightning.

### Gesture

`pretrain/gesture/train_gesture.py` trains a ResNet18 from random initialization. Each raw high-density window is resampled to a 3×224×224 image. The split is leave-one-subject-out, and channel normalization is fit on the training subjects only. The default schedule is 25 epochs. `--all-folds` holds out every subject in turn. `--check-data` indexes the files without fitting. `--require-full` stops unless the complete subject and session set is present.

FlexWear-HD is 13 subjects, initial and recalibration sessions, 64 channels at 4000 Hz, 10 gestures, and non-overlapping 1000-sample windows. Hyser PR is 20 subjects, two sessions, 256 channels at 2048 Hz, 10 dynamic gestures, and non-overlapping 512-sample windows.
