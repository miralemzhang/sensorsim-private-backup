#!/usr/bin/env python3
"""
Pulse Engine Multi-Signal Physiology Simulator

This module provides multi-signal physiological simulation using the Pulse
Physiology Engine. It supports 8 core biosignal channels with configurable
channel selection.

Supported Channels:
    - ECG (Lead II)
    - Heart Rate
    - Systolic Blood Pressure
    - Diastolic Blood Pressure
    - Oxygen Saturation (SpO2)
    - Respiration Rate
    - Tidal Volume
    - Core Temperature

Author: SensorSim Project
"""

import os
import sys
import time
import warnings
import json
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional, Dict, List, Any, Union
from enum import Enum

import numpy as np

# Import from existing module
from .pulse_ecg_simulator import (
    setup_pulse_environment,
    check_pulse_available,
    PulsePatientConfig,
    Sex,
    PULSE_INSTALL_BIN,
)

# Setup environment
setup_pulse_environment()


# ============================================================================
# Signal Channel Definitions
# ============================================================================

class SignalChannel(Enum):
    """可用的生理信号通道"""
    ECG_LEAD3 = "ecg_lead3"  # Pulse Engine only supports Lead3 for ECG output
    HEART_RATE = "heart_rate"
    SYSTOLIC_BP = "systolic_bp"
    DIASTOLIC_BP = "diastolic_bp"
    SPO2 = "spo2"
    RESPIRATION_RATE = "respiration_rate"
    TIDAL_VOLUME = "tidal_volume"
    CORE_TEMPERATURE = "core_temperature"


# 信号元数据
SIGNAL_METADATA = {
    SignalChannel.ECG_LEAD3: {
        "property": "Lead3ElectricPotential",
        "request_type": "ecg",
        "unit_class": "ElectricPotentialUnit",
        "unit_value": "mV",
        "description": "ECG Lead III",
        "description_cn": "心电图 III 导联",
        "typical_range": (-0.5, 1.5),  # mV
    },
    SignalChannel.HEART_RATE: {
        "property": "HeartRate",
        "request_type": "physiology",
        "unit_class": "FrequencyUnit",
        "unit_value": "Per_min",
        "description": "Heart Rate",
        "description_cn": "心率",
        "typical_range": (40, 180),  # bpm
    },
    SignalChannel.SYSTOLIC_BP: {
        "property": "SystolicArterialPressure",
        "request_type": "physiology",
        "unit_class": "PressureUnit",
        "unit_value": "mmHg",
        "description": "Systolic Blood Pressure",
        "description_cn": "收缩压",
        "typical_range": (70, 200),  # mmHg
    },
    SignalChannel.DIASTOLIC_BP: {
        "property": "DiastolicArterialPressure",
        "request_type": "physiology",
        "unit_class": "PressureUnit",
        "unit_value": "mmHg",
        "description": "Diastolic Blood Pressure",
        "description_cn": "舒张压",
        "typical_range": (40, 120),  # mmHg
    },
    SignalChannel.SPO2: {
        "property": "OxygenSaturation",
        "request_type": "physiology",
        "unit_class": None,
        "unit_value": None,
        "description": "Oxygen Saturation",
        "description_cn": "血氧饱和度",
        "typical_range": (0.7, 1.0),  # fraction
    },
    SignalChannel.RESPIRATION_RATE: {
        "property": "RespirationRate",
        "request_type": "physiology",
        "unit_class": "FrequencyUnit",
        "unit_value": "Per_min",
        "description": "Respiration Rate",
        "description_cn": "呼吸频率",
        "typical_range": (8, 40),  # breaths/min
    },
    SignalChannel.TIDAL_VOLUME: {
        "property": "TidalVolume",
        "request_type": "physiology",
        "unit_class": "VolumeUnit",
        "unit_value": "mL",
        "description": "Tidal Volume",
        "description_cn": "潮气量",
        "typical_range": (200, 800),  # mL
    },
    SignalChannel.CORE_TEMPERATURE: {
        "property": "CoreTemperature",
        "request_type": "physiology",
        "unit_class": "TemperatureUnit",
        "unit_value": "C",
        "description": "Core Temperature",
        "description_cn": "核心体温",
        "typical_range": (35, 40),  # Celsius
    },
}

# 默认启用全部通道
DEFAULT_CHANNELS = list(SignalChannel)


# ============================================================================
# Result Data Class
# ============================================================================

@dataclass
class PhysiologyResult:
    """多信号生理模拟结果"""
    time_s: np.ndarray
    signals: Dict[str, np.ndarray]
    sampling_rate_hz: float
    patient_config: PulsePatientConfig
    enabled_channels: List[SignalChannel]
    metadata: Dict[str, Any] = field(default_factory=dict)

    def get_signal(self, channel: SignalChannel) -> Optional[np.ndarray]:
        """获取指定通道的信号"""
        return self.signals.get(channel.value)

    def get_ecg(self) -> Optional[np.ndarray]:
        return self.get_signal(SignalChannel.ECG_LEAD3)

    def get_heart_rate(self) -> Optional[np.ndarray]:
        return self.get_signal(SignalChannel.HEART_RATE)

    def get_systolic_bp(self) -> Optional[np.ndarray]:
        return self.get_signal(SignalChannel.SYSTOLIC_BP)

    def get_diastolic_bp(self) -> Optional[np.ndarray]:
        return self.get_signal(SignalChannel.DIASTOLIC_BP)

    def get_spo2(self) -> Optional[np.ndarray]:
        return self.get_signal(SignalChannel.SPO2)

    def get_respiration_rate(self) -> Optional[np.ndarray]:
        return self.get_signal(SignalChannel.RESPIRATION_RATE)

    def get_tidal_volume(self) -> Optional[np.ndarray]:
        return self.get_signal(SignalChannel.TIDAL_VOLUME)

    def get_core_temperature(self) -> Optional[np.ndarray]:
        return self.get_signal(SignalChannel.CORE_TEMPERATURE)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "time_s": self.time_s.tolist(),
            "signals": {k: v.tolist() for k, v in self.signals.items()},
            "sampling_rate_hz": self.sampling_rate_hz,
            "patient_config": self.patient_config.to_dict(),
            "enabled_channels": [ch.value for ch in self.enabled_channels],
            "metadata": self.metadata,
        }

    def save(self, filepath: Union[str, Path]) -> None:
        """保存结果到 JSON 文件"""
        filepath = Path(filepath)
        filepath.parent.mkdir(parents=True, exist_ok=True)
        with open(filepath, 'w') as f:
            json.dump(self.to_dict(), f, indent=2)

    @classmethod
    def load(cls, filepath: Union[str, Path]) -> "PhysiologyResult":
        """从 JSON 文件加载结果"""
        filepath = Path(filepath)
        with open(filepath, 'r') as f:
            data = json.load(f)

        # 转换 enabled_channels 字符串回 SignalChannel 枚举
        enabled_channels = []
        for ch_value in data.get("enabled_channels", []):
            for ch in SignalChannel:
                if ch.value == ch_value:
                    enabled_channels.append(ch)
                    break

        return cls(
            time_s=np.array(data["time_s"]),
            signals={k: np.array(v) for k, v in data["signals"].items()},
            sampling_rate_hz=data["sampling_rate_hz"],
            patient_config=PulsePatientConfig.from_dict(data.get("patient_config", {})),
            enabled_channels=enabled_channels,
            metadata=data.get("metadata", {}),
        )

    def to_dataframe(self):
        """转换为 pandas DataFrame"""
        import pandas as pd
        data = {"time_s": self.time_s}
        data.update(self.signals)
        return pd.DataFrame(data)

    def summary(self) -> str:
        """生成结果摘要"""
        lines = [
            "=" * 60,
            "Physiology Simulation Result Summary",
            "=" * 60,
            f"Duration: {self.time_s[-1]:.2f} s",
            f"Sampling Rate: {self.sampling_rate_hz} Hz",
            f"Total Samples: {len(self.time_s)}",
            f"Enabled Channels: {len(self.enabled_channels)}",
            "",
            "Signal Statistics:",
        ]
        for ch in self.enabled_channels:
            if ch.value in self.signals:
                data = self.signals[ch.value]
                meta = SIGNAL_METADATA[ch]
                lines.append(f"  {meta['description']} ({meta['description_cn']}):")
                lines.append(f"    Min={data.min():.4f}, Max={data.max():.4f}, Mean={data.mean():.4f}")
        lines.append("=" * 60)
        return "\n".join(lines)


# ============================================================================
# Configuration Class
# ============================================================================

@dataclass
class PhysiologySimConfig:
    """多信号生理模拟配置"""
    # 患者配置
    patient: PulsePatientConfig = field(default_factory=PulsePatientConfig)

    # 模拟参数
    duration_s: float = 10.0
    output_sampling_rate_hz: float = 50.0  # Pulse 原生 50Hz，可上采样

    # 通道选择 (None = 全部启用)
    enabled_channels: Optional[List[SignalChannel]] = None

    # 状态文件
    state_file: Optional[str] = None
    working_dir: str = PULSE_INSTALL_BIN

    # 稳定化设置
    stabilization_time_s: float = 120.0
    save_stabilized_state: bool = False
    stabilized_state_output_path: Optional[str] = None

    # 条件和动作
    conditions: List[Any] = field(default_factory=list)
    timed_actions: List[Any] = field(default_factory=list)

    # 日志
    log_file: Optional[str] = None
    log_to_console: bool = False


# ============================================================================
# Main Simulator Class
# ============================================================================

class PulsePhysiologySimulator:
    """
    Pulse 多信号生理模拟器

    支持同时模拟 8 个核心生理信号，所有信号在时间上同步且生理上耦合。

    Example:
        >>> config = PhysiologySimConfig(
        ...     duration_s=30.0,
        ...     state_file="StandardMale@0s.json",
        ...     enabled_channels=[SignalChannel.ECG_LEAD2, SignalChannel.HEART_RATE, SignalChannel.SPO2]
        ... )
        >>> simulator = PulsePhysiologySimulator(config)
        >>> result = simulator.simulate()
        >>> print(result.summary())
    """

    def __init__(self, config: Optional[PhysiologySimConfig] = None):
        if not check_pulse_available():
            raise ImportError(
                "Pulse Engine is not available. Please ensure:\n"
                "1. Pulse Engine is compiled with Python support\n"
                "2. PYTHONPATH includes the required paths\n"
                "3. You are running from the correct working directory"
            )

        self.config = config or PhysiologySimConfig()
        self._engine = None
        self._is_initialized = False
        self._data_req_mgr = None

        # 解析启用的通道
        self._enabled_channels = (
            self.config.enabled_channels
            if self.config.enabled_channels is not None
            else DEFAULT_CHANNELS
        )

    def _get_unit(self, channel: SignalChannel):
        """获取信号通道对应的 Pulse 单位对象"""
        from pulse.cdm.scalars import (
            FrequencyUnit, PressureUnit, ElectricPotentialUnit,
            VolumeUnit, TemperatureUnit
        )

        meta = SIGNAL_METADATA[channel]
        unit_class = meta["unit_class"]
        unit_value = meta["unit_value"]

        if unit_class is None:
            return None

        unit_map = {
            "FrequencyUnit": FrequencyUnit,
            "PressureUnit": PressureUnit,
            "ElectricPotentialUnit": ElectricPotentialUnit,
            "VolumeUnit": VolumeUnit,
            "TemperatureUnit": TemperatureUnit,
        }

        cls = unit_map.get(unit_class)
        if cls is None:
            return None

        return getattr(cls, unit_value, None)

    def _build_data_requests(self) -> list:
        """构建 Pulse 数据请求列表"""
        from pulse.cdm.engine import SEDataRequest

        requests = []
        for channel in self._enabled_channels:
            meta = SIGNAL_METADATA[channel]
            unit = self._get_unit(channel)

            if meta["request_type"] == "physiology":
                req = SEDataRequest.create_physiology_request(
                    meta["property"], unit=unit
                )
            elif meta["request_type"] == "ecg":
                req = SEDataRequest.create_ecg_request(
                    meta["property"], unit=unit
                )
            else:
                raise ValueError(f"Unknown request type: {meta['request_type']}")

            requests.append(req)

        return requests

    def _create_engine(self):
        """创建并初始化 Pulse Engine"""
        from pulse.engine.PulseEngine import PulseEngine
        from pulse.cdm.engine import SEDataRequestManager

        # 切换工作目录
        original_dir = os.getcwd()
        os.chdir(self.config.working_dir)

        try:
            self._engine = PulseEngine()

            if self.config.log_file:
                self._engine.set_log_filename(self.config.log_file)
            self._engine.log_to_console(self.config.log_to_console)

            # 构建数据请求
            data_requests = self._build_data_requests()
            self._data_req_mgr = SEDataRequestManager(data_requests)

            # 从状态文件或患者配置初始化
            if self.config.state_file:
                state_path = self.config.state_file
                if not os.path.isabs(state_path):
                    state_path = f"./states/{state_path}"

                success = self._engine.serialize_from_file(state_path, self._data_req_mgr)
                if not success:
                    raise RuntimeError(f"Failed to load state file: {state_path}")
            else:
                self._initialize_from_patient_config()

            self._is_initialized = True

        finally:
            os.chdir(original_dir)

    def _initialize_from_patient_config(self):
        """从患者配置初始化 (包含稳定化)"""
        print(f"Initializing custom patient '{self.config.patient.name}'...")
        print(f"  This will take ~{self.config.stabilization_time_s:.0f} seconds for stabilization.")

        start_time = time.time()

        pc = self.config.patient.to_pulse_config()
        pc.set_data_root_dir("./")

        # 应用条件
        if self.config.conditions:
            print(f"  Applying {len(self.config.conditions)} condition(s)...")
            for condition in self.config.conditions:
                condition.to_pulse(pc.get_conditions())
                print(f"    - {condition.__class__.__name__}")

        success = self._engine.initialize_engine(pc, self._data_req_mgr)
        if not success:
            p = self.config.patient
            cond_summary = ", ".join(
                f"{c.__class__.__name__}(severity={getattr(c, 'severity', '?')})"
                for c in (self.config.conditions or [])
            ) or "none"
            raise RuntimeError(
                f"Pulse rejected patient configuration "
                f"(name={p.name!r}, sex={p.sex}, age_yr={p.age_yr}, "
                f"weight_kg={p.weight_kg}, height_cm={p.height_cm}, "
                f"body_fat={p.body_fat_fraction}; conditions=[{cond_summary}])"
            )

        # 稳定化
        print(f"  Running stabilization...")
        pulse_dt = 0.02
        stabilization_steps = int(self.config.stabilization_time_s / pulse_dt)

        for i in range(stabilization_steps):
            self._engine.advance_time()
            if (i + 1) % 500 == 0:
                elapsed = (i + 1) * pulse_dt
                print(f"    Progress: {elapsed:.0f}s / {self.config.stabilization_time_s:.0f}s")

        print(f"  Stabilization complete in {time.time() - start_time:.1f}s")

        # 保存稳定状态
        if self.config.save_stabilized_state:
            output_path = self.config.stabilized_state_output_path
            if output_path is None:
                output_path = f"./states/{self.config.patient.name}@0s.json"

            # Ensure directory exists
            output_dir = os.path.dirname(output_path)
            if output_dir and not os.path.exists(output_dir):
                os.makedirs(output_dir)

            success = self._engine.serialize_to_file(output_path)
            if success:
                print(f"  Saved stabilized state to: {output_path}")
            else:
                warnings.warn(f"Failed to save stabilized state to: {output_path}")

    def simulate(self) -> PhysiologyResult:
        """运行多信号模拟"""
        if not self._is_initialized:
            self._create_engine()

        original_dir = os.getcwd()
        os.chdir(self.config.working_dir)

        try:
            pulse_dt = 0.02  # 50 Hz
            num_steps = int(self.config.duration_s / pulse_dt)

            # 处理定时动作
            pending_actions = []
            for ta in self.config.timed_actions:
                if hasattr(ta, 'time_s'):
                    pending_actions.append((ta.time_s, ta.action))
                elif isinstance(ta, tuple) and len(ta) == 2:
                    pending_actions.append(ta)
            pending_actions.sort(key=lambda x: x[0])
            action_index = 0

            # 初始化数据存储
            time_data = []
            signal_data = {ch.value: [] for ch in self._enabled_channels}

            for i in range(num_steps):
                current_time = i * pulse_dt

                # 应用定时动作
                while action_index < len(pending_actions) and pending_actions[action_index][0] <= current_time:
                    action_time, action = pending_actions[action_index]
                    pulse_action = action.to_pulse()
                    self._engine.process_action(pulse_action)
                    print(f"  Applied action at t={action_time:.2f}s: {action.__class__.__name__}")
                    action_index += 1

                self._engine.advance_time()
                results = self._engine.pull_data()

                # results[0] = 时间, results[1:] = 请求的数据 (按顺序)
                time_data.append(results[0])
                for idx, channel in enumerate(self._enabled_channels):
                    signal_data[channel.value].append(results[idx + 1])

            # 转换为 numpy 数组
            time_array = np.array(time_data)
            signals = {name: np.array(data) for name, data in signal_data.items()}

            # 上采样 (如果需要)
            if self.config.output_sampling_rate_hz != 50.0:
                num_output_samples = int(self.config.duration_s * self.config.output_sampling_rate_hz)
                time_output = np.linspace(0, self.config.duration_s, num_output_samples)
                signals_output = {}
                for name, data in signals.items():
                    signals_output[name] = np.interp(time_output, time_array, data)
                time_array = time_output
                signals = signals_output

            return PhysiologyResult(
                time_s=time_array,
                signals=signals,
                sampling_rate_hz=self.config.output_sampling_rate_hz,
                patient_config=self.config.patient,
                enabled_channels=self._enabled_channels,
                metadata={
                    "engine": "pulse",
                    "state_file": self.config.state_file,
                    "pulse_sampling_rate_hz": 50.0,
                    "num_channels": len(self._enabled_channels),
                },
            )

        finally:
            os.chdir(original_dir)

    def close(self):
        """释放引擎资源"""
        if self._engine:
            self._engine.clear()
            self._engine = None
            self._is_initialized = False


# ============================================================================
# Convenience Functions
# ============================================================================

def simulate_physiology(
    duration_s: float = 10.0,
    state_file: str = "StandardMale@0s.json",
    enabled_channels: Optional[List[SignalChannel]] = None,
    output_sampling_rate_hz: float = 50.0,
) -> PhysiologyResult:
    """
    快速多信号生理模拟

    Args:
        duration_s: 模拟时长 (秒)
        state_file: 预生成状态文件名
        enabled_channels: 启用的通道 (None = 全部)
        output_sampling_rate_hz: 输出采样率

    Returns:
        PhysiologyResult 包含所有启用通道的数据
    """
    config = PhysiologySimConfig(
        duration_s=duration_s,
        state_file=state_file,
        enabled_channels=enabled_channels,
        output_sampling_rate_hz=output_sampling_rate_hz,
    )

    simulator = PulsePhysiologySimulator(config)
    try:
        return simulator.simulate()
    finally:
        simulator.close()


def get_available_channels() -> List[SignalChannel]:
    """获取所有可用的信号通道"""
    return list(SignalChannel)


def get_channel_info(channel: SignalChannel) -> Dict[str, Any]:
    """获取通道详细信息"""
    return SIGNAL_METADATA[channel].copy()


# ============================================================================
# Module Test
# ============================================================================

if __name__ == "__main__":
    print("Pulse Multi-Signal Physiology Simulator")
    print("=" * 60)

    if not check_pulse_available():
        print("ERROR: Pulse Engine not available!")
        sys.exit(1)

    print("Pulse Engine: Available")
    print(f"Available channels: {len(get_available_channels())}")
    for ch in get_available_channels():
        info = get_channel_info(ch)
        print(f"  - {ch.value}: {info['description']}")

    print("\nRunning quick test...")
    result = simulate_physiology(duration_s=2.0)
    print(result.summary())
