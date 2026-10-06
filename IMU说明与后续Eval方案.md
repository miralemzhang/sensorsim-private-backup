# SensorSim IMU / WIMUSim 说明与后续 Eval 方案

> 更新时间：2026-07-12  
> 代码基线：`main@0f83524`  
> 文档状态：已恢复并完成可读性检查。  
> 当前任务：先聚焦 IMU，完成代码上手、smoke test、相关工作调研，并为 setup-agnostic HAR 提出可执行计划。

## 0. 结论先行（明早 meeting 可直接汇报）

### 当前判断

1. **IMU 引擎主干已经存在且可执行**：`wimusim` 已接入统一 `EngineRegistry`，能够用 REALDISP clip 构造 B/D/P/H/E，并输出 9 个 IMU 的三轴加速度、三轴角速度和模长。
2. **Simulator 参数生成管线基本就绪**：`agents/simulator` 已有 8-stage batch pipeline，并对 WIMUSim 专门设计了 activity、placement、loose strap、body morphology 参数池。
3. **真正的研究缺口在 eval，而不只是“多生成一些数据”**：Master Table 只写了 “Setup-agnostic pretraining for HAR”，仓库内尚无 HAR 训练/评测代码、真实/合成 fidelity 指标或已有结果。
4. **当前数据链存在潜在闭环问题**：WIMUSim 的 D 并非来自独立 MoCap，而是从 REALDISP IMU 四元数反解得到。如果合成数据源 subject/clip 与真实 test split 重叠，会形成严重的数据泄漏；必须先按 subject/clip 划分再生成。
5. `**full-batch-fixpost.slurm` 不能直接用于 IMU 的第二阶段**：它当前只有 `mgipsim` fixed recipe。IMU 应先使用引擎内 H 噪声完成 baseline，不应为了套用 CGM 流程而先写一个没有证据支撑的后处理器。
6. **本次 smoke test 得到的是“核心执行成功 + 生产环境阻塞已定位”**：
  - 使用受控 synthetic Dynamics 成功执行 WIMUSim 核心，输出结构、复现性、placement 扰动均符合预期。
  - 当前账号无法读取师兄 manifest 指向的 `/work/nvme/bfsv/.../wimusim_clips`，也无 LLM key/`litellm`，所以真实 clip 和完整 Agent 端到端尚未完成。

### 建议的近期主线

**优先做一个最小但可信的 synthetic-to-real HAR 实验，而不是先扩展生成模型：**

1. 解锁 clip 与输出目录权限，完成真实 clip engine smoke 和 N=3 Agent smoke；
2. 固定 subject-disjoint 数据协议，建立 real-only HAR baseline；
3. 比较 `real-only`、`synthetic-only`、`real+synthetic`、`synthetic pretrain → real finetune`；
4. 重点做 P（placement）和 H（hardware）域随机化消融，并测 ideal → self / mutual 的性能下降；
5. 若初步结果表明 synthetic data 有用，再投入 fixed IMU post-processing、更多 D 来源或 text-to-motion。

---

## 1. 项目与 IMU 的位置

SensorSim 的目标是让 LLM 负责场景、参数多样性和筛选，让各物理/符号引擎负责真正的信号生成：

```mermaid
flowchart LR
    Query[用户自然语言需求] --> Simulator[SimulatorAgent]
    Simulator --> Params[参数与叙事]
    Params --> Registry[EngineRegistry]
    Registry --> WIMUSim[WIMUSimEngine]
    WIMUSim --> Raw[RawIMUSignals]
    Raw --> Post[PostProcessor可选]
    Raw --> Eval[HAR与真实性评测]
    Post --> Eval
```



五个引擎中，IMU 对应 `wimusim`：

- 路由：`imu / accelerometer / gyroscope / wearable / gait / har → wimusim`
- 目标信号：REALDISP 拓扑下 9 个 body-worn IMU 的 acc/gyro
- 当前 Master Table 任务：**Setup-agnostic pretraining for HAR**
- 当前成熟度：引擎和采样入口已有，eval 与 IMU 后处理仍处于早期

关键文件：

- `agents/simulator/orchestrator.py`：8-stage 总编排
- `agents/simulator/engine_resolver.py`：modality → engine
- `agents/simulator/sub_agents/bank_synth.py`：WIMUSim 参数池规则
- `agents/simulator/pipeline/sample.py`：机械采样与 placement pair 展开
- `engines/base.py`：统一验证、执行和 `SimulationResult`
- `engines/registry.py`：引擎注册与调用
- `engines/wimusim/engine.py`：SensorSim 的 WIMUSim adapter
- `engines/wimusim/PARAMETERS.json`：Agent 可见参数 schema
- `engines/wimusim/wimusim/`：上游 WIMUSim 内核
- `engines/wimusim/clips/manifest.json`：REALDISP clip 索引

---

## 2. Simulator 核心管线

CLI：

```bash
uv run python -m agents.simulator generate \
  --modality imu \
  --query "Diverse REALDISP activities with realistic placement variation for setup-agnostic HAR" \
  --n 3 \
  --seed 0 \
  --format json \
  --trace -v
```

端到端流程：

```mermaid
flowchart TD
    Resolve["1 Resolve: modality到engine"] -->
    Prime["2 PrimeKnowledge: LLM补领域记忆"] -->
    Bank["3 BankSynth: LLM合成参数池"] -->
    Sample["4 Sample: Python机械采样"] -->
    Prune["5 PruneLocal: 参数hash去重"] -->
    Filter["6 FilterRealism: LLM粗筛"] -->
    Finalize["7 Finalize: Critic/Reviser/Narrator"] -->
    Execute["8 Execute: Python调用EngineRegistry"]
```



### 各阶段边界


| Stage           | 执行者    | 主要输入                | 主要输出                     | 失败策略                |
| --------------- | ------ | ------------------- | ------------------------ | ------------------- |
| resolve         | Python | modality            | engine name              | 未知模态直接失败            |
| prime_knowledge | LLM    | query、memory、web    | 领域记忆                     | fail-open           |
| bank_synth      | LLM    | schema、query、memory | 参数 bank                  | fail-open           |
| sample          | Python | schema、bank、seed    | N 个候选                    | 无效参数标记 invalid      |
| prune_local     | Python | 候选、params history   | 去重候选                     | 确定性                 |
| filter_realism  | LLM    | 候选分块                | PASS/REJECT              | chunk 失败时 fail-open |
| finalize        | LLM    | 单候选                 | final params + narrative | 单候选失败               |
| execute         | Python | final params        | JSON/NPZ + history       | 默认 continue         |


### WIMUSim 特有采样设计

`bank_synth` 重点维护：

- `motion_activity_id`：默认由 path split 在 33 类之间尽量均匀分配；
- `loose_strap`：少数样本为 true，避免不现实的 50/50；
- `placement_perturbation_pair`：位置米制扰动与角度扰动成对采样；
- `custom_B_overrides`：仅在 query 明确要求非均匀体型多样性时使用。

执行产物：

```text
agents/simulator/workspace/runs/<run_id>/blackboard.json
<shared_output_root>/WIMUSim/simulator/raw_signal/*.json
<shared_output_root>/WIMUSim/simulator/params_history/*.json
```

即使 CLI 指定了 `--output-dir`，`params_history` 仍使用 `shared_output_root`。因此没有共享盘权限时，只改 `--output-dir` 不够，还要在 smoke config 的 `agents.simulator.shared_output_root` 中指定可写路径。

---

## 3. WIMUSim 引擎结构与物理含义

### 3.1 B/D/P/H/E


| 块               | 含义                             | 本仓库来源/控制                                          |
| --------------- | ------------------------------ | ------------------------------------------------- |
| B — Body        | 骨骼树与各 segment 长度               | REALDISP 默认体型；`body_scale` 或 `custom_B_overrides` |
| D — Dynamics    | 各关节随时间变化的局部四元数和根平移             | 从 REALDISP clip `.pt` 加载                          |
| P — Placement   | IMU 相对关节的位置与朝向                 | 默认 placement、loose strap、随机或自定义扰动                 |
| H — Hardware    | acc/gyro bias 与 Gaussian noise | 全局或 per-IMU override                              |
| E — Environment | 世界坐标系重力                        | 默认 `(0, 0, -9.8)`                                 |


原始 WIMUSim 论文通常称 B/D/P/H 四类参数；SensorSim adapter 也把重力环境 E 显式暴露。

### 3.2 前向运动学

对父节点世界位姿 `(p_parent, q_parent)` 和子节点局部位姿 `(r, q_local)`：

```text
p_child = R(q_parent) r + p_parent
q_child = q_parent ⊗ q_local
```

系统先从 BASE 沿 B 的骨骼树解析所有 joint，再沿 P 把各 IMU 放到对应 joint 上。

### 3.3 IMU 信号

加速度计输出的是局部坐标系 specific force：

```text
acc = R(q)^-1 d²p/dt² - R(q)^-1 g + b_acc + noise_acc
```

陀螺仪由相邻四元数差得到角速度，再变换到 IMU 局部坐标系：

```text
gyro = R(q)^-1 angular_velocity(q_t, q_t-1) + b_gyro + noise_gyro
```

`generate` 模式每次重新采样 H 的 Gaussian noise；`parameterise` 使用固定 noise tensor，主要用于可微参数辨识。

### 3.4 REALDISP 数据与 clip

当前 manifest：

- 1044 clips
- 33 activities
- 17 subjects
- 1,375,786 frames，约 27,515.72 秒
- `ideal`: 540 clips
- `self`: 504 clips
- `mutual`: 0 clips

默认 9 IMU：

```text
RLA, RUA, BACK, LUA, LLA, RC, RT, LT, LC
```

每个 IMU 输出：

```text
{imu}_acc_x/y/z
{imu}_gyro_x/y/z
{imu}_acc_mag
{imu}_gyro_mag
```

因此默认共 `9 × 8 = 72` 个 signal channels。

### 3.5 Clip 选择与长度

1. 用 `(motion_activity_id, random_seed)` 确定性选择具体 clip；
2. 目标长度短于 clip 时，用 `seed + 1` 选择窗口；
3. 目标长度长于 clip 时，重复 tile 后截断；
4. 采样率固定为 50 Hz。

### 3.6 重要限制

1. **根平移为零**：REALDISP 建库逻辑目前把 D 的 translation 置零。步行/跑步的全身平移加速度被省略，信号主要来自旋转链。
2. **tile 边界**：非周期动作重复时可能出现不连续伪迹。
3. **只支持 50 Hz REALDISP 路径**：其它上游 dataset config 尚未真正接入 SensorSim adapter。
4. **manifest 是绝对路径**：换账号/文件系统后不能自动迁移。
5. **建库脚本缺失**：代码注释提到 `download_realdisp.py` / `build_clip_library.py`，当前仓库没有这些脚本。
6. **mutual 缺失**：这恰好是 setup robustness 最有价值的极端位移场景。
7. **上游参数辨识/CPM 未接入 Agent 路径**：仓库保留 optimizer/dataset 类，但生产生成只使用手工/Agent 参数和预建 D。
8. `**pybullet` 被无条件 import**：即使不做可视化，缺 pybullet 也会阻塞核心 simulation import。
9. **时间轴小误差**：`np.linspace(0, duration_s, n_samples)` 包含终点。例如 6 秒、300 点的实际间隔是 0.0200669 秒，不是 0.02 秒。应考虑改为 `np.arange(n_samples) / sample_rate`。
10. **全局随机状态与线程**：`simulate()` 调用 `torch.manual_seed` / `np.random.seed`，而 Stage 8 可并发线程执行；大批量并行时需要验证复现性和线程间 RNG 干扰。

---

## 4. 参数说明与建议采样范围


| 参数组         | 主要参数                         | 当前范围        | Eval 建议                                |
| ----------- | ---------------------------- | ----------- | -------------------------------------- |
| simulation  | `duration_s`                 | 0.5–600 s   | HAR 先固定 5–10 s clip，再统一切窗              |
| simulation  | `sample_rate`                | 固定 50 Hz    | downstream 全部显式重采样到统一频率                |
| D/activity  | `motion_activity_id`         | 1–33        | 先保证类平衡，再谈 query-driven 分布              |
| B/body      | `body_scale`                 | 0.6–1.5     | baseline 用温和范围 0.85–1.20               |
| B/body      | `custom_B_overrides`         | 非均匀 segment | 单独做 morphology ablation                |
| P/placement | `loose_strap`                | bool，仅 RUA  | 比例从 0/10/20% 做消融                       |
| P/placement | `placement_perturbation_m`   | 0–0.1 m     | 从 0、轻度、重度分层，不要只采一个宽分布                  |
| P/placement | `placement_perturbation_deg` | 0–30°       | 同上；真实 self 可能有更大 orientation shift，需校准 |
| H/hardware  | `acc_sigma`, `gyro_sigma`    | 0–0.5       | 根据真实设备静止段估计，而非盲采上限                     |
| H/hardware  | `acc_bias`, `gyro_bias`      | -0.5–0.5    | 同样从真实静止段估计                             |
| output      | `imu_subset`                 | 9 个位置子集     | 用于 position/sensor-count holdout       |


关键原则：**参数范围应由真实数据或设备 specification 校准。更宽不等于更多样、更真实。**

---

## 5. 本次 Smoke Test

### 5.1 环境事实

执行主机：Delta login 节点 `gh-login02.delta.ncsa.illinois.edu`。

当前账号状态：

- 有 `/usr/bin/sbatch`；
- 仓库位于 `/projects/besp/miralemzhang/SensorSim`；
- 当前 base Python 为 3.13，无项目依赖；
- 可加载 `python/miniforge3_pytorch/2.12.0`，得到 Python 3.12.9、Torch 2.12、NumPy 1.26；
- 无 `uv`、`.venv`、`.env`；
- 无 Anthropic/OpenAI/AWS/GCP 凭据；
- 当前账号无法读取 `/work/nvme/bfsv/shared_data`，因为目录属于 `delta_bfsv`；
- 当前账号也无法进入 `/u/siruili3ucla/SensorSim`。

因此本次测试分成：

- **A. 受控 engine smoke**：用 synthetic Dynamics 替代不可读的真实 clip；
- **B. 完整 Agent 尝试**：运行到确定性阻塞点并保留 blackboard。

### 5.2 Engine smoke 方法

构造一个符合 clip schema 的临时 `.pt`：

- 50 Hz，400 frames；
- REALDISP joint keys；
- 根平移为 0；
- 给 R_ELBOW 或 R_SHOULDER 注入平滑正弦四元数运动；
- 临时 manifest 只在进程内替换，不修改仓库 manifest；
- 因 `pybullet` 只用于可视化但被无条件 import，本次在进程内 stub 该模块。

执行 5 组：

1. baseline seed=7；
2. 相同 baseline 再执行一次；
3. seed=8；
4. placement noise；
5. loose strap，并额外构造 R_SHOULDER active motion 检查目标位置效应。

输出位于（已被 `.gitignore` 忽略）：

```text
outputs/imu_smoke_engine/
├── baseline_a/
├── baseline_b/
├── different_seed/
├── placement_noise/
├── strap_baseline/
├── strap_loose/
├── smoke_summary.json
└── analysis.json
```

### 5.3 Engine smoke 结果


| 检查                             | 结果              | 判断                  |
| ------------------------------ | --------------- | ------------------- |
| engine / version               | wimusim / 0.2.0 | 正确                  |
| IMU 数                          | 9               | 正确                  |
| signal channels                | 72              | 正确                  |
| 6 秒样本数                         | 300             | 正确                  |
| 所有 channel 等长                  | 是               | 正确                  |
| NaN / Inf                      | 无               | 正确                  |
| 相同 seed 两次最大绝对差                | 0.0             | 单线程受控运行可复现          |
| 不同 seed 最大绝对差                  | 7.8449          | seed 能改变窗口/噪声       |
| placement noise 最大绝对差          | 5.0090          | P 扰动生效              |
| active RUA loose strap 最大绝对差   | 9.4634          | 目标 IMU 生效           |
| 同次 loose strap 对 RLA / LLA 最大差 | 0.0 / 0.0       | 未错误扩散到其它 IMU        |
| 实际 `time_s` 平均间隔               | 0.0200669 s     | 比 50 Hz 期望值大 0.334% |


受控波形范围：

- acc axis：`[-16.35, 16.37] m/s²`
- gyro axis：`[-7.30, 7.29] rad/s`
- acc magnitude：`[9.73, 19.09] m/s²`
- gyro magnitude：`[0.0014, 7.30] rad/s`

这些数值只说明计算链能产生有限且有运动响应的信号，**不能用于宣称 REALDISP fidelity**，因为 D 是本次人工构造的。

一个有用的细节：若 RUA 的 parent segment 静止，RUA 的位置偏移和绕重力轴旋转可能对 acc/gyro 不产生可观察差异；给 R_SHOULDER 加入运动后，loose strap 才明显改变 RUA。后续评测不能仅检查“参数是否非零”，而要检查它在当前动作下是否可辨识。

### 5.4 完整 Agent 尝试

运行：

```bash
python -m agents.simulator generate \
  --modality imu \
  --n 3 \
  --query "Diverse REALDISP activities with realistic placement variation for setup-agnostic HAR" \
  --output-dir outputs/imu_smoke_agent \
  --format json \
  --seed 0 --trace -v
```

实际进度：

- Stage 1：成功，`imu → wimusim`；
- Stage 2 Primer：因缺 `litellm` 未 commit，按设计 fail-open；
- Stage 3 BankSynth：同上，fail-open；
- Stage 4 Sample：成功生成 3 个候选，activity IDs 为 1/2/3；
- Stage 5 Prune：读取默认 `params_history` 时被共享盘权限阻塞；
- Stage 6–8：未执行。

blackboard：

```text
agents/simulator/workspace/runs/20260712_061115_5cb42c/blackboard.json
```

### 5.5 真实端到端复测的最短解锁清单

需要师兄或管理员完成：

1. 将当前账号加入可读 clip 的 group，或把 clips 放到双方可访问的项目目录；
2. 将 manifest 改为相对路径/可配置 data root，避免绑定 `/work/nvme/bfsv`；
3. 给当前账号一个可写 `shared_output_root`；
4. 安装项目 lockfile 环境并配置可用 LLM provider。

建议先创建独立 smoke config，把：

```yaml
agents:
  simulator:
    shared_output_root: /projects/besp/miralemzhang/SensorSim/outputs/shared
```

加入完整 `config.yaml` 副本，再运行 Layer A/Layer B。不要只依赖 `--output-dir`。

---

## 6. Eval 的核心科学问题

Master Table 的 “Setup-agnostic pretraining for HAR” 至少包含四种不同 shift：

1. **位置 shift**：wrist / arm / trunk / thigh / calf 等 body location；
2. **佩戴 shift**：同一位置的 translation、orientation、松紧；
3. **拓扑 shift**：训练与测试的 IMU 数量或可用位置不同；
4. **硬件/协议 shift**：noise、bias、sample rate、设备坐标系不同；
5. **人群与动作 shift**：subject morphology 和动作风格不同。

不能只报告一个随机 train/test split accuracy；那主要衡量同分布分类，不足以支撑 setup-agnostic。

---

## 7. 建议的分阶段 Eval

### Phase 0：数据与信号 QA

目标：确认生成器“工作正常”，不证明下游价值。

### 结构指标

- 文件数、失败率、候选 yield；
- activity / subject / scenario / clip 覆盖；
- 每类时长、窗口数、类平衡；
- 72 channels、长度、单位、NaN/Inf；
- seed 重复性与 duplicate hash。

### 物理与统计指标

- acc/gyro 每轴与 magnitude 的 mean/std/quantile；
- 静止段 `|acc|` 是否接近 1g；
- step/motion dominant frequency；
- jerk、spectral entropy、band power；
- 同一 limb acc/gyro coupling；
- 左右对称活动的 cross-correlation；
- tile 边界前后的一阶/二阶差分 jump；
- placement 参数变化与信号变化是否单调/可辨识。

### 覆盖率

按 `(activity, source_subject, source_scenario, body_bin, placement_bin, hardware_bin, imu_position)` 分层统计，而非只看总样本数。

验收门槛建议：

- 生成成功率 ≥95%（engine-only）；
- 0 NaN/Inf；
- 类别和关键 setup bin 无空桶；
- 相同 seed 单线程 bitwise 一致；
- 并发运行在固定 seed 下结果可解释且无重复噪声模式。

### Phase 1：Synthetic vs Real Fidelity

目标：判断 synthetic 与 real 的 domain gap，并找到 gap 来自哪里。

### 数据协议

- 真实 REALDISP：ideal / self / mutual；
- synthetic：按 B/P/H 条件分别生成；
- 所有信号统一单位、坐标约定、sample rate 和窗口长度；
- **必须 source-subject-disjoint**：生成 D 的 source subject 不得出现在 real test。

### 指标

1. 单通道/模长分布：Wasserstein distance、KS statistic；
2. 频域：PSD distance、dominant frequency error；
3. 多变量：MMD；
4. 表征距离：使用只在训练 split 学到的 encoder embedding，报告 class-conditional Fréchet/MMD；
5. 判别器 two-sample test：real-vs-synthetic AUC 越接近 0.5 越难区分；
6. label preservation：用 real-only HAR classifier 对 synthetic 的预测一致率。

所有指标按 activity、IMU location、scenario 分层，并报告 bootstrap 95% CI。

### Phase 2：Setup-agnostic HAR 主实验

### 推荐训练方案


| 编号  | 训练方案                                                | 用途                               |
| --- | --------------------------------------------------- | -------------------------------- |
| B0  | real-only                                           | 必须有的真实 baseline                  |
| B1  | real + standard signal augmentation                 | 与简单 jitter/rotation/time warp 比较 |
| S0  | synthetic-only                                      | 纯 sim-to-real 能力                 |
| S1  | real + synthetic                                    | 直接 augmentation                  |
| S2  | synthetic pretrain → real finetune                  | 主推荐方案                            |
| S3  | synthetic SSL pretrain → real linear probe/finetune | 若标签或 taxonomy 不一致                |


### 三类 split

1. **Subject holdout**：LOSO 或固定 subject-disjoint split；
2. **Scenario holdout**：
  - train ideal → test self；
  - train ideal → test mutual；
  - train ideal+self → test mutual；
3. **Position/topology holdout**：
  - 训练部分 IMU，测试未见位置；
  - 训练 9 IMU，测试随机缺失或固定 subset；
  - single-IMU wrist/thigh/back 等分别评估。

若 mutual 只包含少量 subject，必须避免把同 subject 的 ideal/self 数据同时放入训练造成身份泄漏。

### 模型

先用小而稳定的 baseline：

- DeepConvLSTM 或 1D ResNet；
- 一个轻量 Transformer；
- 输入方案分别测 raw XYZ 和 orientation-robust 表征（magnitude / learned rotation augmentation）。

第一轮不要同时更换生成器、模型和 loss，否则无法归因。

### 指标

- Macro-F1（主指标）
- Balanced accuracy
- Per-class F1
- Worst-group accuracy / F1
- 相对 in-domain drop：

```text
RobustnessDrop = F1_in_domain - F1_shifted_setup
```

- 5 个 seeds 的 mean ± std 或 bootstrap 95% CI
- 参数量、训练时间和 synthetic data 数量

成功标准不应只看 overall F1 提升；推荐同时要求：

1. shifted setup 的 Macro-F1 显著提升；
2. in-domain ideal 性能没有明显下降；
3. worst-group 改善；
4. 对至少一个外部 dataset 仍有增益。

### Phase 3：关键消融

### 生成器消融


| 实验                        | 变化                      |
| ------------------------- | ----------------------- |
| D only                    | 只换 activity/source clip |
| D+B                       | 加体型随机化                  |
| D+P                       | 加 placement 随机化         |
| D+H                       | 加 hardware 随机化          |
| D+B+P+H                   | 全部                      |
| optimized vs unoptimized  | 若后续接入 WIMUSim 参数辨识      |
| LLM bank vs fixed sampler | 判断 LLM 是否真的增加有效多样性      |


### 数据规模

固定 real data，synthetic 取 `0.25× / 0.5× / 1× / 2× / 5×`，画性能-规模曲线。若性能很快饱和，继续批量生成没有收益。

### 后处理

先比较：

1. engine H only；
2. engine H + 简单 calibrated drift/bias；
3. 完整 fixed recipe（若未来实现）。

只有 2/3 在 fidelity 或 downstream 上显著优于 1，才值得维护 IMU fixed pipeline。

### Phase 4：跨数据集与开放任务

在 REALDISP 内验证后，再选有重叠 activity 的外部集：

- RealWorld HAR
- PAMAP2
- MM-Fit
- USC-HAD / MotionSense（视位置与 taxonomy）

先做 taxonomy 映射和 shared-class eval，再考虑 free-text retrieval、captioning 或 conditional generation。

---

## 8. 最大的 Eval 风险：数据泄漏与“伪合成”

当前 clip 的 D 是从 REALDISP 的 IMU orientation 反推 joint local quaternion。它不是独立的人体动作来源。

因此：

- 若用 subject 10 的真实 clip 构造 D，再在 subject 10 的真实 IMU 上测试，不是严格的 sim-to-unseen-subject；
- 若同一 clip 的不同 slice 分别进入 train/test，也会泄漏动作相位和个体模式；
- 仅改变 P/H 并不会创造新的 motion semantics；
- `random_seed` 换了 clip/窗口/噪声，不等于新的独立 subject。

正确顺序：

```text
先划分 source subjects/clips
→ 只用 train-source clips 构造 synthetic train
→ real val/test 保持完全隔离
→ 最好再做 external-dataset test
```

这应作为所有实验的 P0 检查。

---

## 9. 相关工作与可借鉴点

### 9.1 WIMUSim（2025）

[WIMUSim: simulating realistic variabilities in wearable IMUs for HAR](https://doi.org/10.3389/fcomp.2025.1514933)

核心：

- B/D/P/H 可微参数化；
- 用同步 real IMU + motion 数据做梯度参数辨识；
- Comprehensive Parameter Mixing（CPM）和 Personalized Dataset Generation（PDG）；
- 论文报告 CPM 相比 real/non-optimized virtual 训练提升约 4–10 pp，PDG 平均约 4 pp。

对本项目的直接启示：

1. 目前 SensorSim 只用了“参数变换”外壳，尚未使用论文最关键的参数辨识；
2. 在扩大随机范围前，应先用真实数据校准 B/P/H operating points；
3. CPM 式 factor mixing 很适合作为 B/P/H 消融 baseline。

### 9.2 PPDA for HAR（2026）

[Physically Plausible Data Augmentations for Wearable IMU-based HAR](https://doi.org/10.1109/JSEN.2026.3661047)

结果：

- REALDISP、REALWORLD、MM-Fit 三个数据集；
- PPDA 相比对应 STDA 平均提升 Macro-F1 约 3.7 pp，最高 13 pp；
- 在部分设置中可用更少真实 subject 达到竞争性能。

建议：本项目至少要把 P/B/H 物理增强和普通 rotation/jitter/time warp 做同预算对照。

### 9.3 REALDISP 与 sensor displacement

- [UCI REALDISP dataset](https://archive.ics.uci.edu/dataset/305/realdisp+activity+recognition+dataset)
- [Dealing with the Effects of Sensor Displacement in Wearable Activity Recognition](https://doi.org/10.3390/s140609995)

三种 scenario：

- ideal：专家标准佩戴；
- self：用户自行佩戴，更接近真实部署；
- mutual/induced：人为引入更强位移，代表边界条件。

这天然给出 ideal → self / mutual 的 setup robustness protocol。当前 manifest 缺 mutual，应优先补齐或至少从原始 REALDISP 中保留为真实 test。

### 9.4 MotionPrint / location-invariant HAR（2024）

[Advancing Location-Invariant and Device-Agnostic Motion Activity Recognition](https://arxiv.org/abs/2402.03714)

可借鉴：

- 多 device、多 location 同步数据；
- 单模型跨位置评估；
- cross-location synthesis；
- 将位置泛化作为显式 protocol，而不是混合所有位置随机切分。

### 9.5 IMUGPT 2.0（2024）

[IMUGPT 2.0](https://arxiv.org/abs/2402.01049)

路线：文本 → motion generation → virtual IMU，优势是 semantic diversity。

本项目判断：值得作为中期扩展 D 的来源，但不是第一优先级。当前最需要证明的是现有 REALDISP D + B/P/H 是否能改善 setup robustness。

### 9.6 CROMOSim（2022）

[CROMOSim](https://arxiv.org/abs/2202.10562)

利用 SMPL surface 支持任意 body placement，并用学习模型修正 pose/virtual-to-real gap。

启示：当前 WIMUSim 只支持 9 个离散 joint-attached placement；若目标真正是 “any position sim”，需要 body surface 表示，而不仅是对 9 个位置加小扰动。

### 9.7 CrossHAR 与 RelCon（2024）

- [CrossHAR](https://doi.org/10.1145/3659597)：跨数据集 hierarchical self-supervised pretraining。
- [RelCon](https://arxiv.org/abs/2411.18822)：大规模 wearable motion foundation model，强调 rotation-aware semantic similarity。

启示：setup-agnostic pretraining 不一定需要先做大模型；可以先用 masked reconstruction / contrastive consistency，在同一 D 的不同 P/H view 之间构造 positive pair。

### 9.8 Wonderwall（2026）

[Wonderwall: A Virtual-to-Real Foundation Model for IMU-based HAR](https://doi.org/10.1145/3789688)

核心：

- 第一阶段用 physics-based synthetic motion 学 biomechanical priors；
- 第二阶段用整理后的真实多数据集做 refinement 和 semantic alignment；
- dynamic graph encoder 适应不同 sensor configuration；
- 在 10 个异构 HAR benchmark 上测 zero/few/full-shot。

这是最贴近本项目的近期路线。建议采用它的“两阶段 virtual-to-real”思路，而不是 synthetic-only。

### 9.9 AnyMo（2026 preprint）

[AnyMo: Geometry-Aware Setup-Agnostic Modeling of Human Motion in the Wild](https://arxiv.org/abs/2605.22715)

核心：

- dense body-surface physics simulation；
- 不同 placement view 的 predictive/contrastive pretraining；
- graph encoder + masked partial observations；
- 对 14 个 unseen dataset 做 zero-shot HAR，并扩展 retrieval/captioning。

对 SensorSim 的具体借鉴：

1. 用同一 D 在多个 P 下生成 paired views；
2. 随机 mask IMU，训练 topology robustness；
3. 把 body geometry 作为模型输入，而非只给固定 channel order；
4. free-text retrieval 放在 setup-agnostic encoder 稳定之后。

截至 2026-07-12，其官方 GitHub 仍写明代码正在准备，不能把它当作可直接复现的现成 baseline。

---

## 10. 对当前实现的建议优先级

### P0：本周必须做

1. 修复 clip/output 权限与可移植路径；
2. 完成真实 clip Layer A 和 Agent N=3 Layer B；
3. 把 time axis 改为 `arange / sample_rate` 并加最小单元测试；
4. 定义 subject-disjoint/source-disjoint split；
5. 建立 real-only HAR baseline；
6. 补 mutual test 数据或明确它为何不可用。

### P1：第一轮实验

1. 生成小规模、类平衡 synthetic train；
2. 比较 real-only / standard augmentation / synthetic pretrain；
3. 做 P、H、B 消融；
4. 报告 ideal → self/mutual robustness drop；
5. 检查 Stage 8 并发随机数复现性。

### P2：结果支持后再做

1. 用真实数据校准 P/H 或接入上游 optimizer；
2. fixed IMU post-processing；
3. 更多 motion source（MoCap/video/text-to-motion）；
4. geometry-aware graph encoder；
5. free-text retrieval / captioning。

### 暂不优先

- 直接扩成大规模 foundation model；
- 在没有 real fidelity/下游证据时加入复杂 drift/artifact；
- 只增加 N_CANDIDATES、但不做 coverage 与 leakage 检查；
- 把 cross-position generation 本身当作最终任务。

---

## 11. 集群批量建议

`full-batch-fixpost.slurm` 可借鉴：

- batch 目录隔离；
- simulator seed 与 post seed 分离；
- 每文件独立 seed；
- 单文件失败继续；
- 记录 commit hash 和配置。

IMU v0 应先只跑 simulator：

```bash
MODALITY=imu
N_BATCHES=1
N_CANDIDATES=33
SIM_SEED=0
```

33 候选可用于第一轮检查 33 个 activity path split，但最终是否每类执行成功仍需看 filter/finalize yield。

不要设置 `ENGINE=wimusim` 后直接执行 fixed Step 2；当前 registry 无该 recipe。

每次 batch 额外保存：

- git commit；
- 完整 config snapshot；
- query；
- seed；
- manifest hash/version；
- source subject/clip split；
- blackboard 与失败原因；
- coverage report。

---

## 12. 明早建议向师兄确认的问题

1. 能否给当前账号读取 `wimusim_clips` 和写 WIMUSim output 的 group 权限？
2. 当前 1044 clips 是如何构建的？缺失的 build script 在哪个 branch/目录？
3. mutual scenario 为什么未进入 manifest？是数据缺失、转换失败，还是有意保留作 test？
4. setup-agnostic 的目标到底是：
  - 同一 body location 的佩戴偏移；
  - 未见 body location；
  - 不同 sensor subset；
  - 还是跨 dataset/device 全部包含？
5. 第一阶段真实 target dataset 定 REALDISP，还是 RealWorld/PAMAP2/MM-Fit？
6. 是否已有 HAR baseline 代码在另一个 repo？
7. 本期是否要求 free-text retrieval？Master Table 注释看起来它应排在 setup-agnostic HAR 之后。
8. 是否允许先不用 post-processor，只评估 WIMUSim 内置 H？

---

## 13. 可向老师汇报的三阶段 Plan

### Stage A：一周内，建立可信 baseline

- 打通真实 clip；
- 完成信号 QA；
- 固定 subject/scenario split；
- 跑 real-only 和 standard augmentation baseline。

交付：可复现脚本、coverage/QA 报告、baseline Macro-F1。

### Stage B：随后一至两周，验证 synthetic value

- 类平衡生成；
- synthetic pretrain → real finetune；
- B/P/H 消融；
- ideal → self/mutual；
- 统计显著性与 robustness drop。

交付：主结果表、消融、domain gap 分析。

### Stage C：由结果决定扩展

- 若 P/H 有效：校准参数或补 fixed recipe；
- 若 D 多样性不足：引入 MoCap/video/text-to-motion；
- 若不同 topology 是核心：paired placement + masked sensor + graph encoder；
- 若 open-vocabulary 是正式目标：再做 text alignment/retrieval。

---

## 14. 最终判断

SensorSim 的 IMU 方向已有一个可以工作的物理引擎 adapter，但还不能直接把“生成了很多 JSON”视为研究进展。最有价值、风险最低的路线是：

```text
权限与真实 smoke
→ 无泄漏的数据协议
→ real-only baseline
→ synthetic-to-real setup robustness
→ B/P/H 消融
→ 再决定是否扩生成器或模型
```

WIMUSim 的 P/B/H 可控性与 REALDISP 的 ideal/self/mutual 设计高度匹配，这使 setup-agnostic HAR 成为合理切入点。真正决定项目质量的将是：**是否避免 source leakage、是否在 shifted setup 而非随机切分上提升、以及 synthetic 增益能否跨数据集复现。**