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

# ============================================================================
# Label Encoders for Non-Integer Label Datasets
# ============================================================================
# Maps string labels to contiguous integers [0, num_classes-1] for CrossEntropyLoss

LABEL_ENCODERS = {
    'wisdm': {
        'A': 0, 'B': 1, 'C': 2, 'D': 3, 'E': 4, 'F': 5, 'G': 6, 'H': 7,
        'I': 8, 'J': 9, 'K': 10, 'L': 11, 'M': 12, 'O': 13, 'P': 14, 'Q': 15,
        'R': 16, 'S': 17,
    },
    'har70plus': {
        '1': 0, '3': 1, '4': 2, '5': 3, '6': 4, '7': 5, '8': 6,
    },
    'HHAR': {
        # Activity labels: stand, sit, stairsdown, stairsup, bike, walk
        '0': 0,   # stand
        '1': 1,   # sit
        '2': 2,   # stairsdown
        '3': 3,   # stairsup
        '4': 4,   # bike
        '5': 5,   # walk
        '-1': 6,  # null/transition (no activity)
        '-2': 7,  # unknown/edge case
        '6': 7,   # unknown/edge case (maps to same as -2)
        '7': 7,   # another unknown label found in data
    },
    'wear_dataset': {
        'bench-dips': 0, 'burpees': 1, 'jogging': 2, 'jogging (butt-kicks)': 3,
        'jogging (rotating arms)': 4, 'jogging (sidesteps)': 5, 'jogging (skipping)': 6,
        'lunges': 7, 'lunges (complex)': 8, 'push-ups': 9, 'push-ups (complex)': 10,
        'sit-ups': 11, 'sit-ups (complex)': 12, 'stretching (hamstrings)': 13,
        'stretching (lumbar rotation)': 14, 'stretching (lunging)': 15,
        'stretching (shoulders)': 16, 'stretching (triceps)': 17,
        'nan': 18,  # Unlabeled/missing data mapped to dedicated class
    },
    'Recofit': {
        '<Initial Activity>': 0, 'Alternating Dumbbell Curl': 1, 'Arm Band Adjustment': 2,
        'Arm straight up': 3, 'Band Pull-Down Row': 4, 'Bicep Curl': 5,
        'Biceps Curl (band)': 6, 'Box Jump (on bench)': 7, 'Burpee': 8,
        'Butterfly Sit-up': 9, 'Chest Press (rack)': 10, 'Crunch': 11,
        'Device on Table': 12, 'Dip': 13, 'Dumbbell Deadlift Row': 14,
        'Dumbbell Row (knee on bench) (label spans both arms)': 15,
        'Dumbbell Row (knee on bench) (left arm)': 16,
        'Dumbbell Row (knee on bench) (right arm)': 17,
        'Dumbbell Squat (hands at side)': 18, 'Dynamic Stretch (at your own pace)': 19,
        'Elliptical machine': 20, 'Fast Alternating Punches': 21, 'Invalid': 22,
        'Jump Rope': 23, 'Jumping Jacks': 24, 'Kettlebell Swing': 25,
        'Lateral Raise': 26, 'Lawnmower (label spans both arms)': 27,
        'Lawnmower (left arm)': 28, 'Lawnmower (right arm)': 29,
        'Lunge (alternating both legs, weight optional)': 30, 'Medicine Ball Slam': 31,
        'Non-Exercise': 32, 'Note': 33, 'Overhead Triceps Extension': 34,
        'Overhead Triceps Extension (label spans both arms)': 35, 'Plank': 36,
        'Power Boat pose': 37, 'Pushup (knee or foot variation)': 38, 'Pushups': 39,
        'Repetitive Stretching': 40, 'Rest': 41, 'Rowing machine': 42,
        'Running (treadmill)': 43, 'Russian Twist': 44, 'Seated Back Fly': 45,
        'Shoulder Press (dumbbell)': 46, 'Side Plank Left side': 47,
        'Side Plank Right side': 48, 'Sit-up (hands positioned behind head)': 49,
        'Sit-ups': 50, 'Squat': 51, 'Squat (arms in front of body, parallel to ground)': 52,
        'Squat (hands behind head)': 53, 'Squat (kettlebell / goblet)': 54,
        'Squat Jump': 55, 'Squat Rack Shoulder Press': 56,
        'Static Stretch (at your own pace)': 57, 'Static stretch': 58,
        'Tap IMU Device': 59, 'Triceps Kickback (knee on bench) (label spans both arms)': 60,
        'Triceps Kickback (knee on bench) (left arm)': 61,
        'Triceps Kickback (knee on bench) (right arm)': 62,
        'Triceps extension (lying down)': 63, 'Triceps extension (lying down) (left arm)': 64,
        'Triceps extension (lying down) (right arm)': 65,
        'Two-arm Dumbbell Curl (both arms, not alternating)': 66, 'Unlisted Exercise': 67,
        'V-up': 68, 'Walk': 69, 'Walking lunge': 70, 'Wall Ball': 71, 'Wall Squat': 72,
    },
    'SamosaTrainingDataset': {
        'All_Other': 0, 'Bathroom_Brushing_hair': 1, 'Bathroom_Hair_dryer_in_use': 2,
        'Bathroom_Shaver_in_use': 3, 'Bathroom_Toilet_flushing': 4,
        'Bathroom_Toothbrushing': 5, 'Bathroom_Washing_hands': 6,
        'Kitchen_Blender_in_use': 7, 'Kitchen_Chopping': 8, 'Kitchen_Grating': 9,
        'Kitchen_Microwave': 10, 'Kitchen_Pouring_pitcher': 11, 'Kitchen_Twisting_jar': 12,
        'Kitchen_Washing_Utensils': 13, 'Kitchen_Wiping_with_rag': 14, 'Misc_Alarm_clock': 15,
        'Misc_Clapping': 16, 'Misc_Coughing': 17, 'Misc_Drinking': 18, 'Misc_Knocking': 19,
        'Misc_Laughing': 20, 'Misc_Scratching': 21, 'Other_Other': 22,
        'Workshop_Drill in use': 23, 'Workshop_Hammering': 24, 'Workshop_Sanding': 25,
        'Workshop_Screwing': 26, 'Workshop_Vacuum in use': 27,
    },
    'OpportunityUCIDataset': {
        # Locomotion labels from Opportunity dataset (from label_legend.txt)
        '0': 0,   # null/unlabeled
        '1': 1,   # stand
        '2': 2,   # walk
        '3': 3,   # unknown (not in locomotion legend)
        '4': 4,   # sit
        '5': 5,   # lie
        '6': 6,   # unknown (not in locomotion legend)
        '-1': 7,  # null/missing
    },
    'MHEALTHDATASET': {
        # MHEALTH activity labels (0 = null/unlabeled)
        '0': 0,   # null/rest
        '1': 1,   # standing
        '2': 2,   # sitting
        '3': 3,   # lying down
        '4': 4,   # walking
        '5': 5,   # climbing stairs
        '6': 6,   # waist bends forward
        '7': 7,   # frontal elevation of arms
        '8': 8,   # knees bending
        '9': 9,   # cycling
        '10': 10,  # jogging
        '11': 11,  # running
        '12': 12,  # jump front & back
    },
}

# Create reverse mappings (idx -> label) for each dataset
LABEL_DECODERS = {
    dataset: {v: k for k, v in encoder.items()}
    for dataset, encoder in LABEL_ENCODERS.items()
}

# Unwanted labels for each dataset - these get mapped to -1 and windows with
# majority -1 are dropped during iteration. Raw label values (as strings).
UNWANTED_LABELS = {
    'HHAR': ['-1', '-2', '6', '7'],  # null/transition and unknown
    'OpportunityUCIDataset': ['0', '-1', '3', '6'],  # null and missing
    'MHEALTHDATASET': ['0'],  # null/rest
    'daphnet_fog': ['0'],
    'har70plus': [],  # keep all
    'harth': [],  # keep all
    'wisdm': [],  # keep all
    'wear_dataset': ['nan'],  # unlabeled
    'Recofit': ['Non-Exercise', 'Device on Table', '<Initial Activity>', 'Invalid', 
                'Note', 'Tap IMU Device', 'Arm Band Adjustment'],  # non-activity labels
    'SamosaTrainingDataset': ['All_Other', 'Other_Other'],  # catch-all categories
    'PAMAP2_Dataset': ['0'],  # null/transient
    'USC-HAD': [],  # keep all
}

TOP_K_LABELS = {
    'daphnet_fog': None,       # 3 classes (freeze of gait detection)
    'har70plus': 4,         # 7 classes
    'harth': 7,             # 12 classes
    'HHAR': None,              # 6 classes
    'MHEALTHDATASET': None,    # 12 classes
    'OpportunityUCIDataset': None,  # Many gesture classes, keep top 5
    'PAMAP2_Dataset': None,    # 12 classes
    'Recofit': 20,             # 73 classes, keep top 10
    'SamosaTrainingDataset': 10,  # 28 classes, keep top 10
    'USC-HAD': None,           # 12 classes
    'wear_dataset': None,        # 18 classes, keep top 10
    'wisdm': None,             # 18 classes
}

PRIORITY_LABELS = {
    'daphnet_fog': [('2', 0.05)],  # Freezing of gait
}

# Label frequencies for each dataset (sorted by count descending)
# Used for top_k_labels feature
# Note: Integer labels are stored as strings for consistency
LABEL_FREQUENCIES = {
    # String-labeled datasets
    'wisdm': ['K', 'A', 'M', 'P', 'H', 'G', 'E', 'O', 'R', 'B', 'S', 'D', 'L', 'I', 'Q', 'C', 'J', 'F'],
    'har70plus': ['1', '7', '6', '8', '3', '5', '4'],
    # Integer-labeled datasets (stored as strings)
    'daphnet_fog': ['1', '0', '2'],
    'HHAR': ['5', '1', '0', '4', '3', '2', '-1', '-2', '6', '7'],  # walk, sit, stand, bike, stairsup, stairsdown, null, unknown
    'MHEALTHDATASET': ['0', '5', '1', '2', '3', '4', '9', '10', '11', '7', '8', '6', '12'],
    'harth': ['7', '1', '6', '8', '13', '2', '3', '4', '5', '14', '130', '140', '131', '129', '12'],
    'PAMAP2_Dataset': ['0', '4', '17', '1', '3', '7', '2', '16', '6', '12', '13', '5', '24'],
    'OpportunityUCIDataset': ['1', '2', '0', '4', '5', '3', '6', '-1'],
    'wear_dataset': ['nan', 'jogging', 'jogging (sidesteps)', 'stretching (lunging)', 'lunges (complex)',
                     'sit-ups (complex)', 'sit-ups', 'lunges', 'burpees', 'stretching (triceps)',
                     'stretching (lumbar rotation)', 'push-ups (complex)', 'stretching (hamstrings)',
                     'jogging (skipping)', 'stretching (shoulders)', 'jogging (rotating arms)',
                     'push-ups', 'jogging (butt-kicks)', 'bench-dips'],
    'Recofit': ['Non-Exercise', 'Device on Table', 'Walk', 'Static stretch', 'Running (treadmill)',
                'Elliptical machine', 'Static Stretch (at your own pace)', 'Rowing machine',
                'Dynamic Stretch (at your own pace)', '<Initial Activity>', 'Jump Rope', 'Plank',
                'Butterfly Sit-up', 'Lunge (alternating both legs, weight optional)', 'Repetitive Stretching',
                'Wall Squat', 'Squat (arms in front of body, parallel to ground)', 'Burpee',
                'Triceps Kickback (knee on bench) (label spans both arms)',
                'Two-arm Dumbbell Curl (both arms, not alternating)',
                'Dumbbell Row (knee on bench) (label spans both arms)', 'Sit-up (hands positioned behind head)',
                'V-up', 'Sit-ups', 'Russian Twist', 'Dumbbell Squat (hands at side)', 'Walking lunge',
                'Rest', 'Crunch', 'Squat Rack Shoulder Press', 'Dumbbell Deadlift Row', 'Bicep Curl',
                'Overhead Triceps Extension', 'Shoulder Press (dumbbell)', 'Squat', 'Dip',
                'Fast Alternating Punches', 'Triceps extension (lying down)', 'Seated Back Fly',
                'Medicine Ball Slam', 'Kettlebell Swing', 'Lateral Raise', 'Chest Press (rack)',
                'Pushup (knee or foot variation)', 'Biceps Curl (band)', 'Squat (kettlebell / goblet)',
                'Band Pull-Down Row', 'Squat (hands behind head)', 'Side Plank Left side', 'Power Boat pose',
                'Side Plank Right side', 'Squat Jump', 'Wall Ball', 'Lawnmower (right arm)',
                'Lawnmower (left arm)', 'Arm Band Adjustment', 'Pushups', 'Jumping Jacks', 'Unlisted Exercise',
                'Triceps Kickback (knee on bench) (right arm)', 'Dumbbell Row (knee on bench) (right arm)',
                'Dumbbell Row (knee on bench) (left arm)', 'Triceps Kickback (knee on bench) (left arm)',
                'Note', 'Box Jump (on bench)', 'Lawnmower (label spans both arms)',
                'Overhead Triceps Extension (label spans both arms)', 'Invalid', 'Alternating Dumbbell Curl',
                'Triceps extension (lying down) (left arm)', 'Triceps extension (lying down) (right arm)',
                'Arm straight up', 'Tap IMU Device'],
    'SamosaTrainingDataset': ['Kitchen_Microwave', 'Other_Other', 'Misc_Alarm_clock', 'All_Other',
                              'Kitchen_Wiping_with_rag', 'Workshop_Vacuum in use', 'Bathroom_Hair_dryer_in_use',
                              'Bathroom_Toothbrushing', 'Bathroom_Shaver_in_use', 'Bathroom_Washing_hands',
                              'Kitchen_Washing_Utensils', 'Bathroom_Brushing_hair', 'Workshop_Screwing',
                              'Kitchen_Chopping', 'Kitchen_Grating', 'Workshop_Sanding', 'Kitchen_Blender_in_use',
                              'Workshop_Hammering', 'Misc_Scratching', 'Misc_Clapping', 'Misc_Laughing',
                              'Kitchen_Pouring_pitcher', 'Misc_Coughing', 'Bathroom_Toilet_flushing',
                              'Misc_Drinking', 'Workshop_Drill in use', 'Kitchen_Twisting_jar', 'Misc_Knocking'],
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
    # 'OpportunityUCIDataset': DatasetConfig(
    #     name='Opportunity',
    #     format_type='standard',
    #     has_separate_labels=True,
    #     available_sensors=['accelerometer'],
    #     sensor_patterns={'accelerometer': ['acc']},
    #     placement_patterns=['BACK', 'HIP', 'LH', 'LUA', 'LWR', 'RH', 'RKN', 'RUA', 'RWR'],
    # ),
    # 'PAMAP2_Dataset': DatasetConfig(
    #     name='PAMAP2',
    #     format_type='standard',
    #     has_separate_labels=True,
    #     available_sensors=['accelerometer', 'gyroscope', 'magnetometer'],
    #     sensor_patterns={
    #         'accelerometer': ['acc1', 'acc2'],
    #         'gyroscope': ['gyro'],
    #         'magnetometer': ['mag'],
    #     },
    #     placement_patterns=['ankle', 'chest', 'hand'],
    # ),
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
    # 'SamosaTrainingDataset': DatasetConfig(
    #     name='SAMoSA',
    #     format_type='samosa_imu',
    #     has_separate_labels=False,  # Label is in filename
    #     available_sensors=['accelerometer', 'gyroscope', 'magnetometer'],
    #     sensor_patterns={
    #         'accelerometer': ['imu'],  # SAMoSA uses 'imu' which contains all sensors
    #         'gyroscope': ['imu'],
    #         'magnetometer': ['imu'],
    #     },
    #     default_sensor='accelerometer',  # Default to accelerometer for matching
    #     label_type='single',  # Activity is from filename
    # ),
    # 'USC-HAD': DatasetConfig(
    #     name='USCHAD',
    #     format_type='embedded_label',
    #     has_separate_labels=False,
    #     available_sensors=['accelerometer', 'gyroscope'],
    #     sensor_patterns={
    #         'accelerometer': ['Accelerometer'],
    #         'gyroscope': ['Gyroscope'],
    #     },
    #     placement_patterns=['waist'],
    # ),
    # 'wear_dataset': DatasetConfig(
    #     name='WEAR',
    #     format_type='standard',
    #     has_separate_labels=True,
    #     available_sensors=['accelerometer'],
    #     sensor_patterns={'accelerometer': []},
    #     default_sensor='accelerometer',
    #     placement_patterns=['left_arm', 'right_arm', 'left_leg', 'right_leg'],
    # ),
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


def get_placement_from_filename(filename: str, dataset_name: str) -> Optional[str]:
    """Extract body placement from filename based on dataset config.
    
    Returns the matched placement pattern or None if no match found.
    """
    config = DATASET_CONFIGS.get(dataset_name)
    if not config or not config.placement_patterns:
        return None
    
    filename_lower = filename.lower()
    
    for placement in config.placement_patterns:
        if placement.lower() in filename_lower:
            return placement.lower()
    
    return None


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
    elif dataset_name == 'MHEALTHDATASET':
        # MHEALTH: label file is MHEALTH_mHealth_{subject}_labels.parquet
        # Signal file: MHEALTH_mHealth_subject10_chest_acc_20Hz_1966.05s.parquet
        # Extract subject identifier (e.g., subject10)
        match = re.search(r'_(subject\d+)_', basename)
        if match:
            subject = match.group(1)
            label_name = f'MHEALTH_mHealth_{subject}_labels.parquet'
            label_path = os.path.join(processed_dir, label_name)
            if os.path.exists(label_path):
                return label_path
    elif dataset_name == 'OpportunityUCIDataset':
        # Opportunity: label file is Opportunity_{session}_labels.parquet
        # Signal file: Opportunity_S1-ADL1_BACK_acc_20Hz_1703.85s.parquet
        # Extract session identifier (e.g., S1-ADL1 or S3-Drill)
        match = re.search(r'_(S\d+-[A-Za-z]+\d*)_', basename)
        if match:
            session = match.group(1)
            label_name = f'Opportunity_{session}_labels.parquet'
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

def normalize_label_to_string(label) -> str:
    """Convert any label type to consistent string for lookup.
    
    Handles: int, float, np.int*, np.float*, str
    Always returns string representation that matches LABEL_FREQUENCIES format.
    """
    if pd.isna(label):
        return 'nan'
    
    if isinstance(label, (int, np.integer)):
        return str(int(label))
    elif isinstance(label, (float, np.floating)):
        # Check if it's actually an integer value
        if label == int(label):
            return str(int(label))
        return str(label)
    elif isinstance(label, str):
        # Try to parse and normalize numeric strings
        try:
            val = float(label)
            if val == int(val):
                return str(int(val))
            return label
        except ValueError:
            return label
    else:
        return str(label)

# ============================================================================
# Main Dataset Class
# ============================================================================

class MotionDataset(Dataset):
    """
    Unified Motion Dataset for downstream tasks.
    
    Modes:
        - 'nonoverlap': Non-overlapping windows (stride = window_size). Use for evaluation.
        - 'overlap': Overlapping windows (stride = 1). Use for training with shuffle=True.
          Naturally duration-weighted since longer recordings have more valid positions.
    
    Label Encoding:
        For datasets with string labels (wisdm, har70plus, wear_dataset, Recofit, 
        SamosaTrainingDataset), labels are automatically encoded to integers [0, num_classes-1]
        for compatibility with CrossEntropyLoss. Access the mappings via:
        - self.label_to_idx: dict mapping label string -> integer index
        - self.idx_to_label: dict mapping integer index -> label string
        - self.num_classes: number of classes
    
    Preloading:
        Set preload=True to load all recordings into memory at initialization.
        This significantly speeds up training by avoiding disk I/O on every sample.
        Memory usage scales with dataset size (check with get_memory_usage()).
    
    Args:
        data_root: Root directory containing all datasets
        dataset_name: Name of the dataset (must be in DATASET_CONFIGS)
        sampling_rate: Target sampling rate (must be <= 20 Hz)
        window_size: Window size in number of samples at target sampling rate
        sensor_types: List of sensor types to load ['accelerometer', 'gyroscope', 'magnetometer']
        axial_mode: 'triaxial' for (x,y,z) or 'uniaxial' for magnitude
        placement: Optional filter for body placement (e.g., 'wrist', 'ankle')
        label_column: Name of the label column to use (for multi-label datasets)
        top_k_labels: If set, only keep the top K most frequent labels and map all 
                      others (including 'nan') to an 'other' class. This reduces 
                      num_classes to K+1 (K main classes + 1 'other' class).
        preload: If True, load all recordings into memory at initialization.
                 Dramatically speeds up training. Default False.
        mode: 'nonoverlap' for evaluation (non-overlapping windows), 
              'overlap' for training (stride=1, naturally duration-weighted).
        return_majority_label: If True, return a single majority label per window 
                               instead of dense labels. Useful for classification 
                               tasks with CrossEntropyLoss. Default False.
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
        preload: bool = False,
        mode: Literal['overlap', 'nonoverlap'] = 'nonoverlap',
        return_majority_label: bool = True,
        max_files_per_dataset: Optional[int] = None,  # NEW
        max_windows: Optional[int] = None,  # NEW
        subsample_ratio: Optional[float] = None,  # NEW
    ):
        self.data_root = data_root
        self.dataset_name = dataset_name
        self.sampling_rate = sampling_rate
        self.window_size = window_size
        self.axial_mode = axial_mode
        self.placement = placement
        self.label_column = label_column
        self.preload = preload
        self.mode = mode
        self.return_majority_label = return_majority_label
        self.max_files_per_dataset = max_files_per_dataset
        self.max_windows = max_windows
        self.subsample_ratio = subsample_ratio
        
        # Store priority labels for this dataset
        self.priority_labels = PRIORITY_LABELS.get(dataset_name, [])
        self.top_k_labels = TOP_K_LABELS.get(dataset_name, None)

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
        
        # Discover samples (but don't build index yet)
        self.samples = self._discover_samples()
        
        # Compute number of channels
        self.num_channels = self._compute_num_channels()
        
        # Set up label encoding BEFORE building sample index
        # (needed for filtering unwanted labels)
        if self.top_k_labels is not None and dataset_name in LABEL_FREQUENCIES:
            # Use top K labels + 'other' class (works for both string and integer labels)
            self._setup_top_k_encoding(self.top_k_labels)
        elif dataset_name in LABEL_ENCODERS:
            # String-labeled dataset: use full label encoding
            self.label_to_idx = LABEL_ENCODERS[dataset_name].copy()
            self.idx_to_label = LABEL_DECODERS[dataset_name].copy()
            self.num_classes = max(v for v in self.label_to_idx.values() if v >= 0) + 1
        else:
            # Integer-labeled dataset without top_k: no encoding needed
            self.label_to_idx = None
            self.idx_to_label = None
            self.num_classes = None  # Will need to be inferred from data
        
        # Initialize sample cache BEFORE building index
        # (index building may use cache for label filtering)
        self._sample_cache: Dict[int, Tuple[np.ndarray, np.ndarray]] = {}
        
        # Calculate number of windows per sample and build index
        # This filters out windows with majority unwanted labels
        self._build_sample_index()
        
        # Preload all samples into memory if requested
        if preload:
            self._preload_all_samples()
    
    def _setup_top_k_encoding(self, k: int):
        """Set up label encoding using only top K most frequent labels.
        
        FIXED: Properly handles label type normalization.
        """
        freq_list = LABEL_FREQUENCIES[self.dataset_name]
        
        # Get unwanted labels (already strings)
        unwanted = set(UNWANTED_LABELS.get(self.dataset_name, []))
        
        # Filter unwanted from frequency list
        freq_list_filtered = [l for l in freq_list if l not in unwanted]
        
        # Get top K labels
        top_k = freq_list_filtered[:k]
        
        # Debug output
        print(f"\n=== Top-K Label Setup for {self.dataset_name} ===")
        print(f"Top {k} labels selected: {top_k}")
        print(f"Unwanted labels: {unwanted}")
        
        # Create encoding: top K labels get indices 0 to K-1
        self.label_to_idx = {}
        self.idx_to_label = {}
        
        for i, label in enumerate(top_k):
            self.label_to_idx[label] = i
            self.idx_to_label[i] = label
        
        # Store for fast lookup
        self._top_k_set = set(top_k)
        self._unwanted_set = unwanted
        
        self.num_classes = k
        
        print(f"Number of classes: {self.num_classes}")
        print(f"Label encoding: {self.label_to_idx}")
    
    def _preload_all_samples(self):
        """Preload all recordings into memory for faster access during training.
        
        This loads all sample data once and stores it in self._sample_cache.
        Subsequent calls to _get_sample_data will return cached data directly.
        """
        import sys
        
        total_samples = len(self.samples)
        total_bytes = 0
        
        print(f"Preloading {total_samples} recordings into memory...")
        
        for i, sample in enumerate(self.samples):
            signal, labels = self._load_sample_data(sample)
            self._sample_cache[i] = (signal, labels)
            
            # Track memory usage
            total_bytes += signal.nbytes + labels.nbytes
            
            # Progress indicator every 10% or every 50 samples
            if (i + 1) % max(1, total_samples // 10) == 0 or (i + 1) == total_samples:
                mb_used = total_bytes / (1024 * 1024)
                print(f"  Loaded {i + 1}/{total_samples} samples ({mb_used:.1f} MB)")
        
        mb_total = total_bytes / (1024 * 1024)
        print(f"Preload complete: {total_samples} samples, {mb_total:.1f} MB in memory")
    
    def _get_sample_data(self, sample_idx: int) -> Tuple[np.ndarray, np.ndarray]:
        """Get sample data, using cache if available (only when preload=True).
        
        Args:
            sample_idx: Index into self.samples list
            
        Returns:
            signal: numpy array of shape (num_timesteps, num_channels)
            labels: numpy array of shape (num_timesteps,)
        """
        # Check cache first (only populated when preload=True)
        if sample_idx in self._sample_cache:
            return self._sample_cache[sample_idx]
        
        # Load from disk
        sample = self.samples[sample_idx]
        signal, labels = self._load_sample_data(sample)
        
        return signal, labels
    
    def clear_cache(self):
        """Clear the sample cache to free memory."""
        self._sample_cache.clear()
    
    def get_memory_usage(self) -> float:
        """Get current cache memory usage in MB."""
        total_bytes = 0
        for signal, labels in self._sample_cache.values():
            total_bytes += signal.nbytes + labels.nbytes
        return total_bytes / (1024 * 1024)
    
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
            
            # Extract placement for multi-sensor matching
            placement_tag = get_placement_from_filename(f, self.dataset_name)
            
            key = (subject_id, sensor_type)
            if key not in subject_files:
                subject_files[key] = []
            subject_files[key].append({
                'filename': f,
                'filepath': os.path.join(self.processed_dir, f),
                'subject_id': subject_id,
                'sensor_type': sensor_type,
                'duration': duration,
                'placement': placement_tag,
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
            if len(self.sensor_types) == 1:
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
                # Multiple sensor types - need to match by duration AND placement
                # Use flexible matching: allow larger duration difference for some datasets
                duration_tolerance = 0.1  # Default: strict matching
                if self.dataset_name in ['wisdm', 'HHAR']:
                    duration_tolerance = 100.0  # More lenient for datasets with variable sensor durations
                
                primary_files = available_sensors[self.sensor_types[0]]
                for pf in primary_files:
                    matched_files = {self.sensor_types[0]: pf}
                    all_matched = True
                    primary_placement = pf.get('placement')
                    
                    for st in self.sensor_types[1:]:
                        matched = None
                        best_match_diff = float('inf')
                        for sf in available_sensors[st]:
                            # Check placement match first (if placements are available)
                            sf_placement = sf.get('placement')
                            if primary_placement is not None and sf_placement is not None:
                                if primary_placement != sf_placement:
                                    continue  # Skip files from different placements
                            
                            # Then check duration match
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
        
         # APPLY max_files_per_dataset LIMIT
        if self.max_files_per_dataset is not None and len(samples) > self.max_files_per_dataset:
            print(f"  Limiting to {self.max_files_per_dataset} files (from {len(samples)} discovered)")
            samples = samples[:self.max_files_per_dataset]

        return samples
    
    def _build_sample_index(self):
        """Build index for window sampling and track labels efficiently."""
        self.valid_windows = []
        self.valid_random_starts = []
        self.total_windows = 0
        self.total_windows_before_filter = 0
        
        # Track labels if return_majority_label is True
        window_labels_list = [] if self.return_majority_label else None
        
        for sample_idx, sample in enumerate(self.samples):
            resampled_length = int(sample['duration'] * self.sampling_rate)
            num_windows = resampled_length // self.window_size
            sample['num_windows'] = num_windows
            self.total_windows_before_filter += num_windows
            
            # Load labels
            _, encoded_labels = self._get_sample_data(sample_idx)
            
            if encoded_labels is not None:
                # Resample to target rate
                if len(encoded_labels) != resampled_length:
                    indices = np.linspace(0, len(encoded_labels) - 1, resampled_length).astype(int)
                    encoded_labels = encoded_labels[indices]
                
                # Pre-compute for efficient checking
                is_unwanted = (encoded_labels == -1).astype(np.int32)
                cumsum = np.concatenate([[0], np.cumsum(is_unwanted)])
                threshold = self.window_size // 4
                
                # Check non-overlapping windows
                for window_offset in range(num_windows):
                    start = window_offset * self.window_size
                    end = start + self.window_size
                    num_unwanted = cumsum[end] - cumsum[start]
                    
                    if num_unwanted <= threshold:
                        self.valid_windows.append((sample_idx, window_offset))
                        
                        # Compute and store window label if needed
                        if window_labels_list is not None:
                            label_window = encoded_labels[start:end]
                            window_label = self._get_window_label(label_window)
                            window_labels_list.append(window_label)
                
                # Handle random starts for overlap mode
                max_start = resampled_length - self.window_size
                if max_start > 0:
                    all_starts = np.arange(max_start + 1)
                    all_ends = all_starts + self.window_size
                    all_num_unwanted = cumsum[all_ends] - cumsum[all_starts]
                    valid_mask = all_num_unwanted <= threshold
                    valid_starts = all_starts[valid_mask]
                    
                    for start in valid_starts:
                        self.valid_random_starts.append((sample_idx, int(start)))
            else:
                # No labels - keep all windows
                for window_offset in range(num_windows):
                    self.valid_windows.append((sample_idx, window_offset))
                    if window_labels_list is not None:
                        window_labels_list.append(0)  # Dummy label
                
                max_start = resampled_length - self.window_size
                if max_start > 0:
                    for start in range(max_start + 1):
                        self.valid_random_starts.append((sample_idx, start))
        
        # Convert to numpy array for fast access
        if window_labels_list is not None:
            self.window_labels = np.array(window_labels_list, dtype=np.int64)
            
            # Compute label distribution
            valid_labels = self.window_labels[self.window_labels != -1]
            unique, counts = np.unique(valid_labels, return_counts=True)
            self.label_distribution = dict(zip(unique.tolist(), counts.tolist()))
            
            print(f"\n{'='*60}")
            print(f"Label Distribution in Valid Windows")
            print(f"{'='*60}")
            for lbl in sorted(self.label_distribution.keys()):
                if hasattr(self, 'idx_to_label') and self.idx_to_label:
                    label_name = self.idx_to_label.get(lbl, f"Label_{lbl}")
                    print(f"  {lbl} ({label_name}): {self.label_distribution[lbl]:,} windows")
                else:
                    print(f"  {lbl}: {self.label_distribution[lbl]:,} windows")
            print(f"{'='*60}\n")
        
        # Report filtering stats
        windows_after_filter = len(self.valid_windows)
        if self.total_windows_before_filter > 0:
            drop_rate = 1.0 - windows_after_filter / self.total_windows_before_filter
            print(f"\n=== Window Filtering Stats ===")
            print(f"Windows before filtering: {self.total_windows_before_filter:,}")
            print(f"Windows after filtering: {windows_after_filter:,}")
            print(f"Dropped: {self.total_windows_before_filter - windows_after_filter:,} ({drop_rate*100:.1f}%)")
        
        # STEP 2: Apply max_windows limit (hard cap on total windows)
        if self.max_windows is not None and len(self.valid_windows) > self.max_windows:
            print(f"  Limiting to {self.max_windows} windows (from {len(self.valid_windows)} valid)")
            self.valid_windows = self.valid_windows[:self.max_windows]
            if window_labels_list is not None:
                self.window_labels = self.window_labels[:self.max_windows]
            # Also limit random starts proportionally
            if len(self.valid_random_starts) > 0:
                ratio = self.max_windows / windows_after_filter
                limit_random = int(len(self.valid_random_starts) * ratio)
                self.valid_random_starts = self.valid_random_starts[:limit_random]
        
        # STEP 3: Apply subsample_ratio (random sampling of windows)
        if self.subsample_ratio is not None and self.subsample_ratio < 1.0:
            import random
            n_keep = int(len(self.valid_windows) * self.subsample_ratio)
            print(f"  Subsampling {self.subsample_ratio*100:.1f}% of windows: "
                f"{len(self.valid_windows)} → {n_keep}")
            
            # Shuffle and keep first n_keep windows
            indices = list(range(len(self.valid_windows)))
            random.shuffle(indices)
            self.valid_windows = [self.valid_windows[i] for i in indices[:n_keep]]

            if window_labels_list is not None:
                self.window_labels = self.window_labels[indices[:n_keep]]
            
            # Also subsample random starts
            if len(self.valid_random_starts) > 0:
                n_keep_random = int(len(self.valid_random_starts) * self.subsample_ratio)
                indices_random = list(range(len(self.valid_random_starts)))
                random.shuffle(indices_random)
                self.valid_random_starts = [self.valid_random_starts[i] for i in indices_random[:n_keep_random]]
        
        self.total_windows = len(self.valid_windows)
        self.total_random_positions = len(self.valid_random_starts)
        
        print(f"  Final dataset size: {self.total_windows} windows")
    
    def _compute_num_channels(self) -> int:
        """Compute number of output channels based on sensor types and axial mode."""
        channels_per_sensor = 1 if self.axial_mode == 'uniaxial' else 3
        return len(self.sensor_types) * channels_per_sensor
    
    def __len__(self) -> int:
        if self.mode == 'overlap':
            return len(self.valid_random_starts)
        else:
            return len(self.valid_windows)
    
    def _find_sample_for_index(self, idx: int) -> Tuple[int, int]:
        """Find which sample and window offset for a given index.
        
        Uses the pre-computed valid_windows list that excludes windows
        with majority unwanted labels.
        """
        if idx < 0 or idx >= len(self.valid_windows):
            raise IndexError(f"Index {idx} out of range [0, {len(self.valid_windows)})")
        return self.valid_windows[idx]
    
    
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
        """Load and process data for a sample.
        
        FIXED: Only encode labels ONCE at the very end.
        """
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
                    labels = df['label'].values  # RAW labels, not encoded yet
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
        
        # Truncate all channels to same length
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
            filename = list(sample['files'].values())[0]['filename']
            parts = filename.split('_')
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
            labels = np.zeros(len(signal), dtype=np.int64)
        
        # Ensure labels match signal length BEFORE encoding
        if len(labels) != len(signal):
            if len(labels) > len(signal):
                labels = labels[:len(signal)]
            else:
                # Extend with last value
                last_val = labels[-1] if len(labels) > 0 else 0
                labels = np.concatenate([
                    labels,
                    np.full(len(signal) - len(labels), last_val)
                ])
        
        # ===== ENCODE LABELS ONLY ONCE, AT THE END =====
        labels = self._encode_labels(labels)
        
        return signal, labels
    
    def _encode_labels(self, labels: np.ndarray) -> np.ndarray:
        """Encode labels to integers with FIXED type handling.
        
        Returns:
            Array of integer labels where:
            - Valid labels: 0 to num_classes-1
            - Invalid labels (unwanted/not in top-k): -1
        """
        encoded = np.zeros(len(labels), dtype=np.int64)
        
        # Get unwanted labels (already as strings)
        unwanted = set(UNWANTED_LABELS.get(self.dataset_name, []))
        
        # Top K mode
        if self.top_k_labels is not None and hasattr(self, '_top_k_set'):
            for i, label in enumerate(labels):
                # CRITICAL: Normalize label to string
                label_str = normalize_label_to_string(label)
                
                # Check unwanted first
                if label_str in unwanted:
                    encoded[i] = -1
                # Then check if in top-K
                elif label_str in self._top_k_set:
                    encoded[i] = self.label_to_idx[label_str]
                else:
                    # Not in top-K and not unwanted -> still filter as -1
                    encoded[i] = -1
        
        # Full encoding mode (with label encoder)
        elif self.label_to_idx is not None:
            for i, label in enumerate(labels):
                label_str = normalize_label_to_string(label)
                
                # Check unwanted first
                if label_str in unwanted:
                    encoded[i] = -1
                elif label_str in self.label_to_idx:
                    encoded[i] = self.label_to_idx[label_str]
                else:
                    # Unknown label -> treat as unwanted
                    encoded[i] = -1
        
        # Integer-labeled dataset without encoder
        else:
            for i, label in enumerate(labels):
                label_str = normalize_label_to_string(label)
                
                if label_str in unwanted:
                    encoded[i] = -1
                else:
                    # Keep original integer value
                    try:
                        encoded[i] = int(float(label))
                    except (ValueError, TypeError):
                        encoded[i] = -1
        
        return encoded
    
    def __getitem__(self, idx: int) -> Tuple[torch.Tensor, torch.Tensor]:
        """Get a window of data.
        
        In 'nonoverlap' mode: Returns non-overlapping windows (stride = window_size).
        In 'overlap' mode: Returns overlapping windows (stride = 1).
        
        Both modes filter out windows with majority unwanted labels.
        """
        if self.mode == 'overlap':
            # Overlap mode: index into valid_random_starts
            if idx < 0 or idx >= len(self.valid_random_starts):
                raise IndexError(f"Index {idx} out of range [0, {len(self.valid_random_starts)})")
            sample_idx, start = self.valid_random_starts[idx]
        else:
            # Nonoverlap mode: index into valid_windows
            sample_idx, window_offset = self._find_sample_for_index(idx)
            start = window_offset * self.window_size
        
        # Load full sample data (uses cache if preloaded)
        signal, labels = self._get_sample_data(sample_idx)
        
        end = start + self.window_size
        
        # Extract window
        signal_window = signal[start:end]
        label_window = labels[start:end]
        
        # Pad if necessary (shouldn't happen with valid positions, but safety check)
        if len(signal_window) < self.window_size:
            pad_len = self.window_size - len(signal_window)
            signal_window = np.pad(signal_window, ((0, pad_len), (0, 0)), mode='constant')
            label_window = np.pad(label_window, (0, pad_len), mode='constant', constant_values=label_window[-1] if len(label_window) > 0 else 0)
        
        # Convert to tensors
        # Shape: (num_channels, window_size)
        signal_tensor = torch.from_numpy(signal_window.T).float()
        
        # Handle labels - return as tensor if numeric, numpy array if strings
        if label_window.dtype == object or (len(label_window) > 0 and isinstance(label_window[0], str)):
            # String labels: return as numpy array
            if self.return_majority_label:
                majority_label = self._get_window_label(label_window)
                return signal_tensor, majority_label
            return signal_tensor, label_window
        else:
            # Numeric labels
            if self.return_majority_label:
                majority_label = self._get_window_label(label_window)
                return signal_tensor, torch.tensor(majority_label, dtype=torch.long)
            label_tensor = torch.from_numpy(label_window).long()
            return signal_tensor, label_tensor
    
    def _get_window_label(self, label_window: np.ndarray) -> int:
        """Get the label for a window.
        
        Priority logic:
        1. If dataset has priority labels with thresholds, check if threshold is met
           - If yes, return that priority label
           - Threshold is the minimum fraction of window with that label
        2. Otherwise, return majority label, excluding -1 (unwanted)
        3. If all labels are -1, return -1
        
        Args:
            label_window: Array of encoded labels in the window
            
        Returns:
            Single integer label for the window
        """
        window_size = len(label_window)
        
        # Check for priority labels first
        if self.priority_labels:
            for priority_label_str, threshold in self.priority_labels:
                priority_label_int = int(priority_label_str)
                
                # Count occurrences of this priority label
                count = np.sum(label_window == priority_label_int)
                fraction = count / window_size if window_size > 0 else 0.0
                
                # Check if threshold is met
                if fraction >= threshold:
                    return priority_label_int
        
        # No priority label threshold met - use majority voting, excluding -1 (unwanted)
        valid_mask = label_window != -1
        if valid_mask.any():
            valid_labels = label_window[valid_mask]
            unique, counts = np.unique(valid_labels, return_counts=True)
            majority_label = unique[np.argmax(counts)]
            return int(majority_label)
        else:
            # All labels are unwanted
            return -1
        
    def get_all_labels(self) -> np.ndarray:
        """Get all window labels efficiently.
        
        Returns array of labels corresponding to each window.
        Only works when return_majority_label=True.
        """
        if not self.return_majority_label:
            raise ValueError("get_all_labels() only works with return_majority_label=True")
        
        if self.window_labels is None:
            raise RuntimeError("Window labels not computed during initialization")
        
        return self.window_labels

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
    preload: bool = False,
    mode: Literal['overlap', 'nonoverlap'] = 'nonoverlap',
    return_majority_label: bool = True,
    max_files_per_dataset: Optional[int] = None,
    max_windows: Optional[int] = None,
    subsample_ratio: Optional[float] = None,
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
        preload: If True, load all recordings into memory at initialization
        mode: 'nonoverlap' for evaluation (non-overlapping windows),
              'overlap' for training (stride=1, naturally duration-weighted)
        return_majority_label: If True, return single majority label per window
        max_files_per_dataset: Limit number of recording files to load
        max_windows: Hard cap on total number of windows
        subsample_ratio: Keep only this fraction of windows (e.g., 0.1 for 10%)
        shuffle: Whether to shuffle (recommended True for mode='overlap')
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
        mode=mode,
        preload=preload,
        return_majority_label=return_majority_label,
        max_files_per_dataset=max_files_per_dataset,
        max_windows=max_windows,
        subsample_ratio=subsample_ratio,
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