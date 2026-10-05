import os
import warnings
import numpy as np
import pandas as pd
from tqdm import tqdm

from NeuroMotion.MSKlib.pose_params import RANGE_DOF


class MSKModel:
    def __init__(self, model_path=None, model_name='Hand_Wrist_Model_for_development.osim', default_pose_path=None):
        # Set default paths relative to this file's location
        if model_path is None:
            model_path = os.path.join(os.path.dirname(__file__), 'models', 'ARMS_Wrist_Hand_Model_4.3')
        if default_pose_path is None:
            default_pose_path = os.path.join(os.path.dirname(__file__), 'models', 'poses.csv')

        self.mov = []
        self.model = None
        self.all_ms_labels = []
        self.opensim_available = False
        self.opensim_error = None

        self._init_msk_model(os.path.join(model_path, model_name))
        self._init_pose(default_pose_path)

    def _init_msk_model(self, model_path):
        try:
            try:
                import pyopensim as osim
            except ImportError:
                import opensim as osim
            self.model = osim.Model(model_path)
            self.all_ms_labels = []
            for ms in self.model.getMuscles():
                self.all_ms_labels.append(ms.getName())
            self.opensim_available = True
        except Exception as exc:
            self.model = None
            self.all_ms_labels = []
            self.opensim_available = False
            self.opensim_error = f"{type(exc).__name__}: {exc}"
            warnings.warn(
                "pyopensim/OpenSim unavailable; sim_mov still produces "
                "joint-angle trajectories from poses.csv, but mov2len will use "
                f"identity fibre-length changes. ({self.opensim_error})"
            )

    def _init_pose(self, pose_path):
        self.pose_basis = pd.read_csv(pose_path)

    def _check_range(self):
        if len(self.mov) > 0:
            for k, v in RANGE_DOF.items():
                if k in self.mov.keys():
                    if k == 'deviation' or k == 'flexion':
                        dof = self.mov[k] * np.pi / 180
                    else:
                        dof = self.mov[k]
                    assert np.all(dof >= v[0]) and np.all(dof <= v[1]), 'DoF ' + k + ' out of range!'
        else:
            print('mov has not been initialised!')

    def load_mov(self, angles):
        """
        angles: np.array or dataframe of the joint angles
        Requires: 
        if angles is np.array, the first column of angles should be the time in seconds. The second to the 25th columns are the angles of the 24 DoFs, in the same sequence with pose_basis
        if angles is pd.dataframe, the columns should be 'time' and the DoFs in pose_basis
        """
        num_columns = len(self.pose_basis) + 1
        if isinstance(angles, np.ndarray):
            assert angles.shape[1] == num_columns, f'input angle with {angles.shape[1]} columns, required {num_columns} columns'
            self.mov = pd.DataFrame(data=angles, columns=['time', *self.pose_basis.iloc[:, 0].tolist()])
        elif isinstance(angles, pd.DataFrame):
            assert len(angles.columns) == num_columns, f'input angle with {len(angles.columns)} columns, required {num_columns} columns'
            self.mov = angles
        else:
            raise NotImplementedError('Not implemented angle type. Should be np.array or pd.dataframe.')

        self._check_range()

    def update_mov(self, mov):
        self.mov = mov
        self._check_range()

    def sim_mov(self, fs, poses, durations):
        """
        pose_basis: df, joint angles of six predefined poses - open, grasp, flex, ext, rdev, udev
        poses: List(str), e.g., ['default', 'default+flex', 'default', 'default+ext', 'default'] denotes a flexion and extension movement
        durations: List(double), e.g., [2.0] * 5
        fs: frequency of joint angles in Hz
        """

        assert len(poses) - 1 == len(durations), 'number of poses not match number of durations'
        fs = float(fs)
        if fs <= 0:
            raise ValueError(f"movement sampling rate must be positive, got {fs}")

        segments = []
        times = []
        cursor = 0.0
        for i, duration in enumerate(durations):
            n = int(round(float(duration) * fs))
            if n < 1:
                raise ValueError(
                    f"duration {duration} s at {fs} Hz produces no movement samples"
                )
            cur_ang = self._compose_pose(poses[i])
            nxt_ang = self._compose_pose(poses[i + 1])
            # Half-open interval: sample i is the pose at t=i/fs and the segment
            # reaches the next pose at its exclusive endpoint.
            alpha = np.arange(n, dtype=np.float64) / n
            segments.append((1.0 - alpha)[:, None] * cur_ang + alpha[:, None] * nxt_ang)
            times.append(cursor + np.arange(n, dtype=np.float64) / fs)
            cursor += n / fs

        mov = np.concatenate(
            (np.concatenate(times)[:, None], np.concatenate(segments, axis=0)),
            axis=1,
        )
        mov = pd.DataFrame(data=mov, columns=['time', *self.pose_basis.iloc[:, 0].tolist()])

        self.mov = mov
        self._check_range()

        return mov

    def _compose_pose(self, pose):
        parts = str(pose).replace('default', 'open').split('+')
        ang = np.zeros(len(self.pose_basis), dtype=np.float64)
        for part in parts:
            if part not in self.pose_basis.columns:
                raise ValueError(f"Unknown pose atom '{part}'")
            ang += self.pose_basis.loc[:, part].to_numpy(dtype=np.float64)
        return ang

    def write_mov(self, res_path):
        mov_fl = self.mov.copy(deep=True)
        # Only these two DoFs should be converted to radian
        mov_fl.loc[:, 'deviation'] = mov_fl.loc[:, 'deviation'] * np.pi / 180
        mov_fl.loc[:, 'flexion'] = mov_fl.loc[:, 'flexion'] * np.pi / 180
        mov_fl.to_csv(res_path, sep='\t', index=False)
        header = 'motionfile\n' + 'version=1\n' + 'nRows={}\n'.format(mov_fl.shape[0]) + 'nColumns={}\n'.format(mov_fl.shape[1]) + 'inDegrees=yes\n' + 'endheader\n' + '\n'
        with open(res_path, 'r+') as f:
            content = f.read()
            f.seek(0, 0)
            f.write(header + content)

    def mov2len(self, ms_labels, normalise=True):
        if not self.opensim_available or self.model is None:
            if len(self.mov) == 0:
                raise RuntimeError("mov has not been initialised; call sim_mov() first.")
            times = self.mov.iloc[:, 0].to_numpy()
            identity = {label: np.ones(len(times), dtype=np.float64) for label in ms_labels}
            self.ms_lens = pd.DataFrame({"time": times, **identity})
            return self.ms_lens

        state = self.model.initSystem()

        # Get default muscle length for normalisation
        default_pose_label = 'open'
        default_pose = self.pose_basis.loc[:, default_pose_label]
        ms_len_default = {}
        for dof_id, deg in enumerate(default_pose):
            coordinate = np.radians(deg)
            dof = self.pose_basis.iloc[dof_id, 0]
            self.model.updCoordinateSet().get(dof).setValue(state, coordinate, False)
        self.model.assemble(state)
        self.model.equilibrateMuscles(state)
        for ms in ms_labels:
            ms_len_default[ms] = float(self.model.getMuscles().get(ms).getFiberLength(state))

        # Run with time steps
        rows_list = []
        for t_id, t in enumerate(tqdm(self.mov.iloc[:, 0], desc='Extracting muscle lengths during movement of MSK model...')):
            for dof_id, dof in enumerate(self.mov.columns[1:]):
                coordinate = np.radians(self.mov.iloc[t_id, dof_id + 1])
                self.model.updCoordinateSet().get(dof).setValue(state, coordinate)
                self.model.realizePosition(state)
            self.model.equilibrateMuscles(state)
            cur = {'time': t}
            for ms in ms_labels:
                cur[ms] = float(self.model.getMuscles().get(ms).getFiberLength(state))
            rows_list.append(cur)
        # Build from the numeric rows directly. An empty frame is object-typed,
        # and concatenating it turns OpenSim lengths into object columns.
        ms_lens = pd.DataFrame(rows_list, columns=["time", *ms_labels])
        for ms in ms_labels:
            ms_lens[ms] = ms_lens[ms].to_numpy(dtype=np.float64)

        if normalise:
            for ms in ms_labels:
                ms_lens[ms] = ms_lens[ms].to_numpy(dtype=np.float64) / ms_len_default[ms]

        self.ms_lens = ms_lens

        return ms_lens

    def len2params(self):
        # Assumption: constant volume
        # If lens change by s, correspondingly depths will change by 1/sqrt(s) and cvs will change by 1/s.
        # The outputs are in normalised scales
        # Use it with a predefined absolute value between 0.5 and 1.0

        depths = self.ms_lens.copy(deep=True)
        for col in depths.columns[1:]:
            values = depths[col].to_numpy(dtype=np.float64)
            depths.loc[:, col] = 1 / (np.sqrt(values) + 1e-8)
        cvs = self.ms_lens.copy(deep=True)
        for col in cvs.columns[1:]:
            values = cvs[col].to_numpy(dtype=np.float64)
            cvs.loc[:, col] = 1 / (values + 1e-8)

        param_changes = {
            'depth': depths,
            'cv': cvs,
            'len': self.ms_lens,
            'steps': len(depths),
        }
        self.param_changes = param_changes

        return param_changes


if __name__ == '__main__':

    # test pose to mov
    msk = MSKModel()

    poses = ['default', 'default+flex', 'default', 'default+ext', 'default']
    durations = [2] * 4
    fs = 5
    ms_labels = ['ECRB', 'ECRL', 'PL', 'FCU', 'ECU', 'EDCI', 'FDSI']

    msk.sim_mov(fs, poses, durations)
    msk.write_mov('./res/mov.mot')
    ms_lens = msk.mov2len(ms_labels=ms_labels)
    changes = msk.len2params()
