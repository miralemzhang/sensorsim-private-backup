"""Index FlexWear-HD and Hyser PR trials for leave-one-subject-out training.

A subject contributes every session that is present. Windows are 250 ms and do
not overlap. The expected full corpora are 13 FlexWear subjects with the
initial and recalibration sessions, and 20 Hyser subjects with both sessions.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import h5py
import numpy as np

FLEX_GESTURES = (
    "abduct_p1",
    "adduct_p1",
    "extend_p1",
    "grip_p1",
    "pronate_p1",
    "rest_p1",
    "supinate_p1",
    "tripod_p1",
    "wextend_p1",
    "wflex_p1",
)
FLEX_SUBJECTS = tuple(range(1, 14))
FLEX_SESSIONS = ("initial", "recalibration")
FLEX_CHANNELS = 64
FLEX_FS_HZ = 4000
FLEX_WINDOW = 1000

HYSER_LABELS = {
    "6": 0,
    "7": 1,
    "8": 2,
    "9": 3,
    "10": 4,
    "11": 5,
    "30": 6,
    "31": 7,
    "32": 8,
    "34": 9,
}
HYSER_SUBJECTS = tuple(range(1, 21))
HYSER_SESSIONS = (1, 2)
HYSER_CHANNELS = 256
HYSER_FS_HZ = 2048
HYSER_WINDOW = 512


@dataclass(frozen=True)
class WindowRef:
    dataset: str
    subject: int
    session: str
    label: int
    path: str
    trial: int
    start: int
    channels: int
    window: int


def _window_starts(length: int, window: int, hop: int) -> range:
    if length < window:
        return range(0)
    return range(0, length - window + 1, hop)


def index_flexwear(
    root: Path,
    subjects: tuple[int, ...] = FLEX_SUBJECTS,
    sessions: tuple[str, ...] = FLEX_SESSIONS,
    window: int = FLEX_WINDOW,
    hop: int = FLEX_WINDOW,
) -> list[WindowRef]:
    refs: list[WindowRef] = []
    for subject in subjects:
        folder = root / f"p{subject:03d}"
        for session in sessions:
            path = folder / f"data_allchannels_{session}.h5"
            if not path.is_file():
                continue
            with h5py.File(path, "r") as handle:
                for label, name in enumerate(FLEX_GESTURES):
                    if name not in handle:
                        raise ValueError(f"{path} is missing gesture {name}")
                    shape = handle[name].shape
                    if len(shape) != 3 or shape[1] != FLEX_CHANNELS:
                        raise ValueError(f"{path} {name} shape {shape}")
                    for trial in range(shape[0]):
                        for start in _window_starts(int(shape[2]), window, hop):
                            refs.append(
                                WindowRef(
                                    "flexwear",
                                    subject,
                                    session,
                                    label,
                                    str(path),
                                    trial,
                                    start,
                                    FLEX_CHANNELS,
                                    window,
                                )
                            )
    return refs


def _hyser_length(path: Path) -> int:
    count = path.stat().st_size // np.dtype(np.int16).itemsize
    if count % HYSER_CHANNELS != 0:
        raise ValueError(f"{path} is not {HYSER_CHANNELS} int16 channels")
    return count // HYSER_CHANNELS


def index_hyser(
    root: Path,
    subjects: tuple[int, ...] = HYSER_SUBJECTS,
    sessions: tuple[int, ...] = HYSER_SESSIONS,
    window: int = HYSER_WINDOW,
    hop: int = HYSER_WINDOW,
) -> list[WindowRef]:
    refs: list[WindowRef] = []
    for subject in subjects:
        for session in sessions:
            folder = root / f"subject{subject:02d}_session{session}"
            label_path = folder / "label_dynamic.txt"
            if not label_path.is_file():
                continue
            labels = label_path.read_text(encoding="utf-8").strip().split(",")
            for index, label in enumerate(labels, start=1):
                if label not in HYSER_LABELS:
                    continue
                dat = folder / f"dynamic_raw_sample{index}.dat"
                hea = folder / f"dynamic_raw_sample{index}.hea"
                if not dat.is_file() or not hea.is_file():
                    raise ValueError(f"missing Hyser record {dat}")
                for start in _window_starts(_hyser_length(dat), window, hop):
                    refs.append(
                        WindowRef(
                            "hyser",
                            subject,
                            str(session),
                            HYSER_LABELS[label],
                            str(dat),
                            index,
                            start,
                            HYSER_CHANNELS,
                            window,
                        )
                    )
    return refs


def present_subjects(refs: list[WindowRef]) -> dict[int, set[str]]:
    found: dict[int, set[str]] = {}
    for ref in refs:
        found.setdefault(ref.subject, set()).add(ref.session)
    return found


def require_full(dataset: str, refs: list[WindowRef]) -> None:
    found = present_subjects(refs)
    if dataset == "flexwear":
        expected = {str(subject): set(FLEX_SESSIONS) for subject in FLEX_SUBJECTS}
    elif dataset == "hyser":
        expected = {str(subject): {str(session) for session in HYSER_SESSIONS} for subject in HYSER_SUBJECTS}
    else:
        raise ValueError(dataset)
    missing = []
    for subject, sessions in expected.items():
        have = found.get(int(subject), set())
        absent = sorted(sessions.difference(have))
        if absent:
            missing.append(f"{dataset} subject {subject} missing {', '.join(absent)}")
    if missing:
        raise SystemExit("full corpus is incomplete:\n" + "\n".join(missing))


def load_window(ref: WindowRef) -> np.ndarray:
    if ref.dataset == "flexwear":
        with h5py.File(ref.path, "r") as handle:
            name = FLEX_GESTURES[ref.label]
            window = np.asarray(
                handle[name][ref.trial, :, ref.start : ref.start + ref.window],
                dtype=np.float32,
            )
        if window.shape != (ref.channels, ref.window):
            raise ValueError(f"{ref.path} trial {ref.trial} window {window.shape}")
        return window
    raw = np.fromfile(ref.path, dtype=np.int16).reshape(ref.channels, -1)
    sample = raw[:, ref.start : ref.start + ref.window].astype(np.float32)
    lines = Path(ref.path).with_suffix(".hea").read_text(encoding="utf-8").splitlines()[1:]
    if len(lines) != ref.channels:
        raise ValueError(f"{ref.path} header has {len(lines)} channels")
    for channel, line in enumerate(lines):
        gain, baseline = line.split()[2].split("(")
        sample[channel] = (sample[channel] - float(baseline.split(")")[0])) / float(gain)
    return sample


def channel_stats(refs: list[WindowRef]) -> tuple[np.ndarray, np.ndarray]:
    if not refs:
        raise ValueError("cannot normalize an empty split")
    channels = refs[0].channels
    total = np.zeros(channels, dtype=np.float64)
    squares = np.zeros(channels, dtype=np.float64)
    count = 0
    for ref in refs:
        if ref.channels != channels:
            raise ValueError("mixed channel counts in one split")
        window = load_window(ref).astype(np.float64)
        total += window.sum(axis=1)
        squares += np.square(window).sum(axis=1)
        count += window.shape[1]
    mean = total / count
    variance = squares / count - np.square(mean)
    std = np.sqrt(np.maximum(variance, 1e-12))
    return mean.astype(np.float32), std.astype(np.float32)
