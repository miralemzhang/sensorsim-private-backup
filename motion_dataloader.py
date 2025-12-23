"""
Unified Motion Dataset Dataloader for MotionFM downstream tasks.

This dataloader supports multiple datasets with different file formats and sensor types.
"""

import os
import re
import glob
import numpy as np
import pandas as pd
from typing import List, Optional, Tuple, Dict, Union, Literal
from dataclasses import dataclass, field
import torch
from torch.utils.data import Dataset, DataLoader
import warnings


# ============================================================================
# Dataset Configuration
# ============================================================================

@dataclass
class DatasetConfig:
    """Configuration for each dataset's file naming and structure."""
    name: str
    # File format type: 'standard', 'embedded_label', 'samosa_imu'
    format_type: str
    # Whether the dataset has separate label files
    has_separate_labels: bool
    # Sensor types available in this dataset
    available_sensors: List[str]
    # Mapping from canonical sensor names to dataset-specific patterns
    sensor_patterns: Dict[str, List[str]]
    # Default sensor if not specified in filename (for accelerometer-only datasets)
    default_sensor: Optional[str] = None
    # Label file postfix pattern (regex)
    label_postfix_pattern: str = r'_labels\.parquet$'
    # Whether label is per-sample (single value) or dense (per-timestep)
    label_type: str = 'dense'  # 'dense' or 'single'
    # Body placement patterns
    placement_patterns: List[str] = field(default_factory=list)


# Sensor name mappings - canonical name -> dataset-specific patterns
SENSOR_MAPPINGS = {
    'accelerometer': ['accelerometer', 'Accelerometer', 'acc', 'accel', 'acc1', 'acc2'],
    'gyroscope': ['gyroscope', 'Gyroscope', 'gyro'],
    'magnetometer': ['magnetometer', 'mag'],
}

# Dataset configurations
DATASET_CONFIGS = {
    'daphnet_fog': DatasetConfig(
        name='DaphnetFOG',
        format_type='standard',
        has_separate_labels=True,
        available_sensors=['accelerometer'],
        sensor_patterns={'accelerometer': []},  # No explicit sensor in filename
        default_sensor='accelerometer',
        placement_patterns=['ankle', 'thigh', 'trunk'],
    ),
    'har70plus': DatasetConfig(
        name='HAR70Plus',
        format_type='standard',
        has_separate_labels=True,
        available_sensors=['accelerometer'],
        sensor_patterns={'accelerometer': []},
        default_sensor='accelerometer',
        placement_patterns=['back', 'thigh'],
    ),
    'harth': DatasetConfig(
        name='HARTH',
        format_type='standard',
        has_separate_labels=True,
        available_sensors=['accelerometer'],
        sensor_patterns={'accelerometer': []},
        default_sensor='accelerometer',
        placement_patterns=['back', 'thigh'],
    ),
    'HHAR': DatasetConfig(
        name='HHAR',
        format_type='standard',
        has_separate_labels=True,
        available_sensors=['accelerometer', 'gyroscope'],
        sensor_patterns={
            'accelerometer': ['accelerometer'],
            'gyroscope': ['gyroscope'],
        },
        label_postfix_pattern=r'_labels\.parquet$',
        placement_patterns=['phones', 'watch'],
    ),
    'MHEALTHDATASET': DatasetConfig(
        name='MHEALTH',
        format_type='standard',
        has_separate_labels=True,
        available_sensors=['accelerometer', 'gyroscope', 'magnetometer'],
        sensor_patterns={
            'accelerometer': ['acc'],
            'gyroscope': ['gyro'],
            'magnetometer': ['mag'],
        },
        placement_patterns=['chest', 'lankle', 'rarm'],
    ),
    'OpportunityUCIDataset': DatasetConfig(
        name='Opportunity',
        format_type='standard',
        has_separate_labels=True,
        available_sensors=['accelerometer'],
        sensor_patterns={'accelerometer': ['acc']},
        placement_patterns=['BACK', 'HIP', 'LH', 'LUA', 'LWR', 'RH', 'RKN', 'RUA', 'RWR'],
    ),
    'PAMAP2_Dataset': DatasetConfig(
        name='PAMAP2',
        format_type='standard',
        has_separate_labels=True,
        available_sensors=['accelerometer', 'gyroscope', 'magnetometer'],
        sensor_patterns={
            'accelerometer': ['acc1', 'acc2'],
            'gyroscope': ['gyro'],
            'magnetometer': ['mag'],
        },
        placement_patterns=['ankle', 'chest', 'hand'],
    ),
    'Recofit': DatasetConfig(
        name='Recofit',
        format_type='embedded_label',
        has_separate_labels=False,
        available_sensors=['accelerometer', 'gyroscope'],
        sensor_patterns={
            'accelerometer': ['Accelerometer'],
            'gyroscope': ['Gyroscope'],
        },
        placement_patterns=['rightarm'],
    ),
    'SamosaTrainingDataset': DatasetConfig(
        name='SAMoSA',
        format_type='samosa_imu',
        has_separate_labels=False,  # Label is in filename
        available_sensors=['accelerometer', 'gyroscope', 'magnetometer'],
        sensor_patterns={
            'accelerometer': ['imu'],  # SAMoSA uses 'imu' which contains all sensors
            'gyroscope': ['imu'],
            'magnetometer': ['imu'],
        },
        default_sensor='accelerometer',  # Default to accelerometer for matching
        label_type='single',  # Activity is from filename
    ),
    'USC-HAD': DatasetConfig(
        name='USCHAD',
        format_type='embedded_label',
        has_separate_labels=False,
        available_sensors=['accelerometer', 'gyroscope'],
        sensor_patterns={
            'accelerometer': ['Accelerometer'],
            'gyroscope': ['Gyroscope'],
        },
        placement_patterns=['waist'],
    ),
    'wear_dataset': DatasetConfig(
        name='WEAR',
        format_type='standard',
        has_separate_labels=True,
        available_sensors=['accelerometer'],
        sensor_patterns={'accelerometer': []},
        default_sensor='accelerometer',
        placement_patterns=['left_arm', 'right_arm', 'left_leg', 'right_leg'],
    ),
    'wisdm': DatasetConfig(
        name='WISDM',
        format_type='standard',
        has_separate_labels=True,
        available_sensors=['accelerometer', 'gyroscope'],
        sensor_patterns={
            'accelerometer': ['accel'],
            'gyroscope': ['gyro'],
        },
        label_postfix_pattern=r'_labels\.parquet$',
        placement_patterns=['phone'],
    ),
}


# ============================================================================
# File Parsing Utilities
# ============================================================================

def parse_duration_from_filename(filename: str, dataset_name: str = None) -> Optional[float]:
    """Extract duration in seconds from filename."""
    # Standard pattern: _XXXXs.parquet or _XXXX.XXs.parquet
    match = re.search(r'_(\d+\.?\d*)s\.parquet$', filename)
    if match:
        return float(match.group(1))
    
    # USC-HAD and Recofit: duration is in the filename but without 's' suffix
    # Format: USCHAD_Accelerometer_waist_{duration}_{subject}.parquet
    # Format: Recofit_Accelerometer_rightarm_{duration}_{subject}.parquet
    if dataset_name in ['USC-HAD', 'Recofit']:
        parts = filename.replace('.parquet', '').split('_')
        # Duration is the 4th element (0-indexed: 3)
        if len(parts) >= 5:
            try:
                return float(parts[3])
            except ValueError:
                pass
    
    return None


def parse_subject_id(filename: str, dataset_name: str) -> Optional[str]:
    """Extract subject ID from filename based on dataset format."""
    config = DATASET_CONFIGS.get(dataset_name)
    if not config:
        return None
    
    basename = os.path.basename(filename).replace('.parquet', '')
    
    if dataset_name in ['USC-HAD', 'Recofit']:
        # Format: {dataset}_{sensor}_{placement}_{duration}_{subject_id}
        # e.g., USCHAD_Accelerometer_waist_10_s004
        match = re.search(r'_s(\d+v?\d*)', basename)
        if match:
            return match.group(1)
    elif dataset_name == 'SamosaTrainingDataset':
        # Format: SAMoSA_P007_...
        match = re.search(r'_P(\d+)_', basename)
        if match:
            return f'P{match.group(1)}'
    elif dataset_name == 'OpportunityUCIDataset':
        # Format: Opportunity_S1-ADL1_...
        match = re.search(r'_(S\d+-\w+)_', basename)
        if match:
            return match.group(1)
    else:
        # Standard format: {dataset}_{subject_id}_...
        parts = basename.split('_')
        if len(parts) >= 2:
            return parts[1]
    
    return None


def get_sensor_type_from_filename(filename: str, dataset_name: str) -> Optional[str]:
    """Extract sensor type from filename."""
    config = DATASET_CONFIGS.get(dataset_name)
    if not config:
        return None
    
    # Special case for SAMoSA - imu files contain all sensors
    if dataset_name == 'SamosaTrainingDataset':
        if '_imu_' in filename.lower():
            return 'accelerometer'  # Return accelerometer as the primary sensor
        return None
    
    # If dataset has default sensor (accelerometer-only), return that
    if config.default_sensor and not config.sensor_patterns.get(config.default_sensor):
        return config.default_sensor
    
    filename_lower = filename.lower()
    
    for canonical_name, patterns in config.sensor_patterns.items():
        for pattern in patterns:
            if pattern.lower() in filename_lower:
                return canonical_name
    
    return config.default_sensor


def get_label_file_for_data_file(data_file: str, dataset_name: str, processed_dir: str) -> Optional[str]:
    """Find the corresponding label file for a data file."""
    config = DATASET_CONFIGS.get(dataset_name)
    if not config or not config.has_separate_labels:
        return None
    
    basename = os.path.basename(data_file)
    subject_id = parse_subject_id(data_file, dataset_name)
    
    if dataset_name == 'wisdm':
        # WISDM: label file has same name + _labels
        label_name = basename.replace('.parquet', '_labels.parquet')
        label_path = os.path.join(processed_dir, label_name)
        if os.path.exists(label_path):
            return label_path
    elif dataset_name == 'HHAR':
        # HHAR: label file has same name + _labels
        label_name = basename.replace('.parquet', '_labels.parquet')
        label_path = os.path.join(processed_dir, label_name)
        if os.path.exists(label_path):
            return label_path
    else:
        # Standard: {dataset_name}_{subject_id}_labels.parquet
        if subject_id:
            # Search for matching label file
            pattern = os.path.join(processed_dir, f'{config.name}_{subject_id}_labels*.parquet')
            matches = glob.glob(pattern)
            if matches:
                return matches[0]
    
    return None


# ============================================================================
# Main Dataset Class
# ============================================================================

class MotionDataset(Dataset):
    """
    Unified Motion Dataset for downstream tasks.
    
    Args:
        data_root: Root directory containing all datasets
        dataset_name: Name of the dataset (must be in DATASET_CONFIGS)
        sampling_rate: Target sampling rate (must be <= 20 Hz)
        window_size: Window size in number of samples at target sampling rate
        sensor_types: List of sensor types to load ['accelerometer', 'gyroscope', 'magnetometer']
        axial_mode: 'triaxial' for (x,y,z) or 'uniaxial' for magnitude
        placement: Optional filter for body placement (e.g., 'wrist', 'ankle')
        label_column: Name of the label column to use (for multi-label datasets)
    """
    
    def __init__(
        self,
        data_root: str,
        dataset_name: str,
        sampling_rate: float = 20.0,
        window_size: int = 200,
        sensor_types: Union[str, List[str]] = 'accelerometer',
        axial_mode: Literal['triaxial', 'uniaxial'] = 'triaxial',
        placement: Optional[str] = None,
        label_column: Optional[str] = None,
    ):
        self.data_root = data_root
        self.dataset_name = dataset_name
        self.sampling_rate = sampling_rate
        self.window_size = window_size
        self.axial_mode = axial_mode
        self.placement = placement
        self.label_column = label_column
        
        # Validate sampling rate
        if sampling_rate > 20.0:
            raise ValueError(f"Sampling rate must be <= 20 Hz, got {sampling_rate}")
        
        # Normalize sensor_types to list
        if isinstance(sensor_types, str):
            self.sensor_types = [sensor_types]
        else:
            self.sensor_types = list(sensor_types)
        
        # Get dataset config
        if dataset_name not in DATASET_CONFIGS:
            raise ValueError(f"Unknown dataset: {dataset_name}. Available: {list(DATASET_CONFIGS.keys())}")
        self.config = DATASET_CONFIGS[dataset_name]
        
        # Validate sensor types
        for st in self.sensor_types:
            if st not in self.config.available_sensors:
                raise ValueError(
                    f"Sensor type '{st}' not available in {dataset_name}. "
                    f"Available: {self.config.available_sensors}"
                )
        
        # Set up paths
        self.processed_dir = os.path.join(data_root, dataset_name, 'processed')
        if not os.path.exists(self.processed_dir):
            raise ValueError(f"Processed directory not found: {self.processed_dir}")
        
        # Discover and index samples
        self.samples = self._discover_samples()
        
        # Calculate number of windows per sample and build index
        self._build_sample_index()
        
        # Compute number of channels
        self.num_channels = self._compute_num_channels()
    
    def _discover_samples(self) -> List[Dict]:
        """Discover all valid samples in the dataset."""
        samples = []
        
        all_files = [f for f in os.listdir(self.processed_dir) if f.endswith('.parquet')]
        
        if self.config.format_type == 'samosa_imu':
            # SAMoSA: filter for IMU files only
            data_files = [f for f in all_files if '_imu_' in f]
        else:
            # Filter out label files
            data_files = [f for f in all_files if 'labels' not in f.lower()]
        
        # Group files by subject
        subject_files = {}
        for f in data_files:
            subject_id = parse_subject_id(f, self.dataset_name)
            sensor_type = get_sensor_type_from_filename(f, self.dataset_name)
            
            if subject_id is None:
                continue
            
            # Filter by placement if specified
            if self.placement and self.placement.lower() not in f.lower():
                continue
            
            # For SAMoSA, the IMU file contains all sensors, so we don't filter by sensor type
            if self.config.format_type == 'samosa_imu':
                sensor_type = 'accelerometer'  # Use as primary key
            elif sensor_type not in self.sensor_types:
                continue
            
            # Get duration
            duration = parse_duration_from_filename(f, self.dataset_name)
            if duration is None:
                # Try to infer from file if embedded label format
                if self.config.format_type == 'embedded_label':
                    try:
                        filepath = os.path.join(self.processed_dir, f)
                        df = pd.read_parquet(filepath)
                        if 'time_s' in df.columns:
                            duration = df['time_s'].max() - df['time_s'].min()
                        else:
                            duration = len(df) / 20.0  # Assume 20Hz
                    except:
                        continue
                else:
                    continue
            
            # Calculate window duration at original 20Hz
            window_duration_s = self.window_size / self.sampling_rate
            
            # Check if sample is long enough
            if duration < window_duration_s:
                continue
            
            key = (subject_id, sensor_type)
            if key not in subject_files:
                subject_files[key] = []
            subject_files[key].append({
                'filename': f,
                'filepath': os.path.join(self.processed_dir, f),
                'subject_id': subject_id,
                'sensor_type': sensor_type,
                'duration': duration,
            })
        
        # For each subject, group sensors together
        # We need all requested sensor types to be available
        subjects = set(sid for sid, _ in subject_files.keys())
        
        for subject_id in subjects:
            # Special case for SAMoSA - all sensors in one file
            if self.config.format_type == 'samosa_imu':
                key = (subject_id, 'accelerometer')  # We stored all IMU files under 'accelerometer'
                if key in subject_files:
                    for file_info in subject_files[key]:
                        # Create a files dict with all requested sensors pointing to the same file
                        files_dict = {st: file_info for st in self.sensor_types}
                        samples.append({
                            'subject_id': subject_id,
                            'files': files_dict,
                            'duration': file_info['duration'],
                            'label_file': None,  # Label from filename
                        })
                continue
            
            # Check if all required sensor types are available
            available_sensors = {}
            for st in self.sensor_types:
                key = (subject_id, st)
                if key in subject_files:
                    available_sensors[st] = subject_files[key]
            
            # Skip if not all sensors available
            if len(available_sensors) != len(self.sensor_types):
                continue
            
            # For standard datasets, we might have multiple placements
            # We need to match files by placement/duration
            if self.config.format_type == 'samosa_imu':
                # SAMoSA: each file contains all sensors (handled above)
                pass
            elif len(self.sensor_types) == 1:
                # Single sensor type - add each file as a sample
                for file_info in available_sensors[self.sensor_types[0]]:
                    label_file = get_label_file_for_data_file(
                        file_info['filepath'], self.dataset_name, self.processed_dir
                    )
                    samples.append({
                        'subject_id': subject_id,
                        'files': {self.sensor_types[0]: file_info},
                        'duration': file_info['duration'],
                        'label_file': label_file,
                    })
            else:
                # Multiple sensor types - need to match by duration/placement
                # Use flexible matching: allow larger duration difference for some datasets
                duration_tolerance = 0.1  # Default: strict matching
                if self.dataset_name in ['wisdm', 'HHAR']:
                    duration_tolerance = 100.0  # More lenient for datasets with variable sensor durations
                
                primary_files = available_sensors[self.sensor_types[0]]
                for pf in primary_files:
                    matched_files = {self.sensor_types[0]: pf}
                    all_matched = True
                    
                    for st in self.sensor_types[1:]:
                        matched = None
                        best_match_diff = float('inf')
                        for sf in available_sensors[st]:
                            diff = abs(sf['duration'] - pf['duration'])
                            if diff < duration_tolerance and diff < best_match_diff:
                                matched = sf
                                best_match_diff = diff
                        if matched:
                            matched_files[st] = matched
                        else:
                            all_matched = False
                            break
                    
                    if all_matched:
                        # Use the minimum duration across all matched sensors
                        min_duration = min(f['duration'] for f in matched_files.values())
                        
                        # Label comes from primary sensor's file
                        label_file = get_label_file_for_data_file(
                            pf['filepath'], self.dataset_name, self.processed_dir
                        )
                        samples.append({
                            'subject_id': subject_id,
                            'files': matched_files,
                            'duration': min_duration,
                            'label_file': label_file,
                        })
        
        return samples
    
    def _build_sample_index(self):
        """Build index for window-based sampling with duration weighting."""
        self.sample_weights = []
        self.cumulative_windows = []
        self.total_windows = 0
        
        window_duration_s = self.window_size / self.sampling_rate
        
        for sample in self.samples:
            # Number of windows that fit in this sample
            num_windows = int(sample['duration'] / window_duration_s)
            sample['num_windows'] = num_windows
            
            self.sample_weights.append(sample['duration'])
            self.total_windows += num_windows
            self.cumulative_windows.append(self.total_windows)
        
        # Normalize weights
        total_duration = sum(self.sample_weights)
        if total_duration > 0:
            self.sample_weights = [w / total_duration for w in self.sample_weights]
    
    def _compute_num_channels(self) -> int:
        """Compute number of output channels based on sensor types and axial mode."""
        channels_per_sensor = 1 if self.axial_mode == 'uniaxial' else 3
        return len(self.sensor_types) * channels_per_sensor
    
    def __len__(self) -> int:
        return self.total_windows
    
    def _find_sample_for_index(self, idx: int) -> Tuple[int, int]:
        """Find which sample and window offset for a given index."""
        for i, cum in enumerate(self.cumulative_windows):
            if idx < cum:
                prev_cum = self.cumulative_windows[i-1] if i > 0 else 0
                window_offset = idx - prev_cum
                return i, window_offset
        return len(self.samples) - 1, 0
    
    def _load_and_resample(self, filepath: str, original_rate: float = 20.0) -> np.ndarray:
        """Load data and resample to target rate using linear interpolation."""
        df = pd.read_parquet(filepath)
        
        # Handle different column naming conventions
        if 'x' in df.columns:
            data = df[['x', 'y', 'z']].values
        elif 'acc_x' in df.columns:
            # SAMoSA format - will be handled separately
            pass
        else:
            data = df.iloc[:, :3].values
        
        # Handle embedded label format (USC-HAD, Recofit)
        if self.config.format_type == 'embedded_label':
            label = df['label'].values
            data = df[['x', 'y', 'z']].values
            return data, label
        
        return data, None
    
    def _resample_data(self, data: np.ndarray, original_rate: float = 20.0) -> np.ndarray:
        """Resample data to target sampling rate using linear interpolation."""
        if self.sampling_rate == original_rate:
            return data
        
        original_len = len(data)
        original_time = np.arange(original_len) / original_rate
        
        # New time points
        new_duration = original_time[-1]
        new_len = int(new_duration * self.sampling_rate)
        new_time = np.arange(new_len) / self.sampling_rate
        
        # Interpolate each channel
        new_data = np.zeros((new_len, data.shape[1]))
        for i in range(data.shape[1]):
            new_data[:, i] = np.interp(new_time, original_time, data[:, i])
        
        return new_data
    
    def _resample_labels(self, labels: np.ndarray, original_rate: float = 20.0) -> np.ndarray:
        """Resample labels to target sampling rate using nearest neighbor."""
        if self.sampling_rate == original_rate:
            return labels
        
        original_len = len(labels)
        original_time = np.arange(original_len) / original_rate
        
        new_duration = original_time[-1]
        new_len = int(new_duration * self.sampling_rate)
        new_time = np.arange(new_len) / self.sampling_rate
        
        # Use nearest neighbor for labels
        indices = np.searchsorted(original_time, new_time)
        indices = np.clip(indices, 0, original_len - 1)
        
        return labels[indices]
    
    def _load_sample_data(self, sample: Dict) -> Tuple[np.ndarray, np.ndarray]:
        """Load and process data for a sample."""
        all_channels = []
        labels = None
        
        # Fixed order for sensor types
        sensor_order = ['accelerometer', 'gyroscope', 'magnetometer']
        
        for sensor_type in sensor_order:
            if sensor_type not in self.sensor_types:
                continue
            
            file_info = sample['files'].get(sensor_type)
            if file_info is None:
                continue
            
            filepath = file_info['filepath']
            
            if self.config.format_type == 'samosa_imu':
                # SAMoSA: load specific columns
                df = pd.read_parquet(filepath)
                if sensor_type == 'accelerometer':
                    data = df[['acc_x', 'acc_y', 'acc_z']].values
                elif sensor_type == 'gyroscope':
                    data = df[['gyro_x', 'gyro_y', 'gyro_z']].values
                elif sensor_type == 'magnetometer':
                    data = df[['mag_x', 'mag_y', 'mag_z']].values
            elif self.config.format_type == 'embedded_label':
                df = pd.read_parquet(filepath)
                data = df[['x', 'y', 'z']].values
                if labels is None:
                    labels = df['label'].values
            else:
                df = pd.read_parquet(filepath)
                if 'x' in df.columns:
                    data = df[['x', 'y', 'z']].values
                else:
                    data = df.iloc[:, :3].values
            
            # Resample data
            data = self._resample_data(data)
            
            # Apply uniaxial aggregation if needed
            if self.axial_mode == 'uniaxial':
                magnitude = np.sqrt(np.sum(data ** 2, axis=1, keepdims=True))
                all_channels.append(magnitude)
            else:
                all_channels.append(data)
        
        # Truncate all channels to the same length (minimum across all sensors)
        min_len = min(ch.shape[0] for ch in all_channels)
        all_channels = [ch[:min_len] for ch in all_channels]
        
        # Stack all channels
        signal = np.concatenate(all_channels, axis=1)
        
        # Load labels if not embedded
        if labels is None and sample['label_file'] is not None:
            label_df = pd.read_parquet(sample['label_file'])
            
            # Find the label column
            if self.label_column and self.label_column in label_df.columns:
                labels = label_df[self.label_column].values
            elif 'label' in label_df.columns:
                labels = label_df['label'].values
            elif 'activity' in label_df.columns:
                labels = label_df['activity'].values
            elif 'activityID' in label_df.columns:
                labels = label_df['activityID'].values
            else:
                # Use first non-timestamp column
                for col in label_df.columns:
                    if col not in ['timestamp', 'timestamp_s', 'timestamp_sec', 'time_s', 'subject_id']:
                        labels = label_df[col].values
                        break
            
            if labels is not None:
                labels = self._resample_labels(labels)
        
        # Handle SAMoSA labels from filename
        if labels is None and self.config.format_type == 'samosa_imu':
            # Extract activity from filename
            filename = list(sample['files'].values())[0]['filename']
            # Parse: SAMoSA_P007_Kitchen_Wiping_with_rag_03_imu_20Hz_19.35s.parquet
            parts = filename.split('_')
            # Activity is between P### and _##_imu
            activity_parts = []
            started = False
            for p in parts:
                if p.startswith('P') and p[1:].isdigit():
                    started = True
                    continue
                if started and p.isdigit() and len(p) <= 2:
                    break
                if started:
                    activity_parts.append(p)
            activity = '_'.join(activity_parts)
            labels = np.full(len(signal), activity)
        
        # If still no labels, create dummy labels
        if labels is None:
            labels = np.zeros(len(signal))
        
        # Ensure labels match signal length
        if len(labels) != len(signal):
            # Truncate or extend
            if len(labels) > len(signal):
                labels = labels[:len(signal)]
            else:
                # Extend with last value
                labels = np.concatenate([
                    labels,
                    np.full(len(signal) - len(labels), labels[-1] if len(labels) > 0 else 0)
                ])
        
        return signal, labels
    
    def __getitem__(self, idx: int) -> Tuple[torch.Tensor, torch.Tensor]:
        """Get a window of data."""
        # Find which sample this index belongs to
        sample_idx, window_offset = self._find_sample_for_index(idx)
        sample = self.samples[sample_idx]
        
        # Load full sample data
        signal, labels = self._load_sample_data(sample)
        
        # Calculate start position for this window
        window_duration_s = self.window_size / self.sampling_rate
        max_start = len(signal) - self.window_size
        
        if max_start <= 0:
            start = 0
        else:
            # Use window_offset to get a deterministic but varied position
            start = (window_offset * self.window_size) % (max_start + 1)
        
        end = start + self.window_size
        
        # Extract window
        signal_window = signal[start:end]
        label_window = labels[start:end]
        
        # Pad if necessary
        if len(signal_window) < self.window_size:
            pad_len = self.window_size - len(signal_window)
            signal_window = np.pad(signal_window, ((0, pad_len), (0, 0)), mode='constant')
            label_window = np.pad(label_window, (0, pad_len), mode='constant', constant_values=label_window[-1] if len(label_window) > 0 else 0)
        
        # Convert to tensors
        # Shape: (num_channels, window_size)
        signal_tensor = torch.from_numpy(signal_window.T).float()
        
        # Handle non-numeric labels
        if label_window.dtype == object or isinstance(label_window[0], str):
            # Convert string labels to integers using a hash
            label_window = np.array([hash(str(l)) % 1000 for l in label_window])
        
        label_tensor = torch.from_numpy(label_window).long()
        
        return signal_tensor, label_tensor
    
    def get_random_window(self) -> Tuple[torch.Tensor, torch.Tensor]:
        """Get a random window using duration-weighted sampling."""
        # Sample a sample based on duration weights
        sample_idx = np.random.choice(len(self.samples), p=self.sample_weights)
        sample = self.samples[sample_idx]
        
        # Load full sample data
        signal, labels = self._load_sample_data(sample)
        
        # Random start position
        max_start = len(signal) - self.window_size
        if max_start <= 0:
            start = 0
        else:
            start = np.random.randint(0, max_start + 1)
        
        end = start + self.window_size
        
        # Extract window
        signal_window = signal[start:end]
        label_window = labels[start:end]
        
        # Pad if necessary
        if len(signal_window) < self.window_size:
            pad_len = self.window_size - len(signal_window)
            signal_window = np.pad(signal_window, ((0, pad_len), (0, 0)), mode='constant')
            label_window = np.pad(label_window, (0, pad_len), mode='constant', constant_values=label_window[-1] if len(label_window) > 0 else 0)
        
        # Convert to tensors
        signal_tensor = torch.from_numpy(signal_window.T).float()
        
        if label_window.dtype == object or isinstance(label_window[0], str):
            label_window = np.array([hash(str(l)) % 1000 for l in label_window])
        
        label_tensor = torch.from_numpy(label_window).long()
        
        return signal_tensor, label_tensor


def create_motion_dataloader(
    data_root: str,
    dataset_name: str,
    batch_size: int = 32,
    sampling_rate: float = 20.0,
    window_size: int = 200,
    sensor_types: Union[str, List[str]] = 'accelerometer',
    axial_mode: Literal['triaxial', 'uniaxial'] = 'triaxial',
    placement: Optional[str] = None,
    label_column: Optional[str] = None,
    shuffle: bool = True,
    num_workers: int = 0,
    **kwargs
) -> DataLoader:
    """
    Create a DataLoader for motion data.
    
    Args:
        data_root: Root directory containing all datasets
        dataset_name: Name of the dataset
        batch_size: Batch size
        sampling_rate: Target sampling rate (<= 20 Hz)
        window_size: Window size in samples at target rate
        sensor_types: Sensor types to load
        axial_mode: 'triaxial' or 'uniaxial'
        placement: Body placement filter
        label_column: Label column name
        shuffle: Whether to shuffle
        num_workers: Number of worker processes
        **kwargs: Additional arguments for DataLoader
    
    Returns:
        DataLoader instance
    """
    dataset = MotionDataset(
        data_root=data_root,
        dataset_name=dataset_name,
        sampling_rate=sampling_rate,
        window_size=window_size,
        sensor_types=sensor_types,
        axial_mode=axial_mode,
        placement=placement,
        label_column=label_column,
    )
    
    return DataLoader(
        dataset,
        batch_size=batch_size,
        shuffle=shuffle,
        num_workers=num_workers,
        **kwargs
    )


# ============================================================================
# Utility Functions
# ============================================================================

def list_available_datasets() -> List[str]:
    """List all available datasets."""
    return list(DATASET_CONFIGS.keys())


def get_dataset_info(dataset_name: str) -> Dict:
    """Get information about a dataset."""
    if dataset_name not in DATASET_CONFIGS:
        raise ValueError(f"Unknown dataset: {dataset_name}")
    
    config = DATASET_CONFIGS[dataset_name]
    return {
        'name': config.name,
        'available_sensors': config.available_sensors,
        'has_separate_labels': config.has_separate_labels,
        'placements': config.placement_patterns,
        'format_type': config.format_type,
    }


if __name__ == '__main__':
    # Test the dataloader
    data_root = '/scratch/besp/shared_data/MotionFM_full_data'
    
    print("Available datasets:", list_available_datasets())
    
    # Test with DaphnetFOG
    print("\n=== Testing DaphnetFOG ===")
    try:
        dataset = MotionDataset(
            data_root=data_root,
            dataset_name='daphnet_fog',
            sampling_rate=20.0,
            window_size=200,
            sensor_types='accelerometer',
            axial_mode='triaxial',
        )
        print(f"Dataset length: {len(dataset)}")
        print(f"Num channels: {dataset.num_channels}")
        print(f"Num samples: {len(dataset.samples)}")
        
        if len(dataset) > 0:
            signal, label = dataset[0]
            print(f"Signal shape: {signal.shape}")
            print(f"Label shape: {label.shape}")
    except Exception as e:
        print(f"Error: {e}")
    
    # Test with USC-HAD (embedded labels)
    print("\n=== Testing USC-HAD ===")
    try:
        dataset = MotionDataset(
            data_root=data_root,
            dataset_name='USC-HAD',
            sampling_rate=10.0,  # Test resampling
            window_size=100,
            sensor_types='accelerometer',
            axial_mode='uniaxial',
        )
        print(f"Dataset length: {len(dataset)}")
        print(f"Num channels: {dataset.num_channels}")
        
        if len(dataset) > 0:
            signal, label = dataset[0]
            print(f"Signal shape: {signal.shape}")
            print(f"Label shape: {label.shape}")
    except Exception as e:
        print(f"Error: {e}")
    
    # Test with MHEALTH (multiple sensors)
    print("\n=== Testing MHEALTH with multiple sensors ===")
    try:
        dataset = MotionDataset(
            data_root=data_root,
            dataset_name='MHEALTHDATASET',
            sampling_rate=20.0,
            window_size=200,
            sensor_types=['accelerometer', 'gyroscope'],
            axial_mode='triaxial',
        )
        print(f"Dataset length: {len(dataset)}")
        print(f"Num channels: {dataset.num_channels}")
        
        if len(dataset) > 0:
            signal, label = dataset[0]
            print(f"Signal shape: {signal.shape}")
            print(f"Label shape: {label.shape}")
    except Exception as e:
        print(f"Error: {e}")

