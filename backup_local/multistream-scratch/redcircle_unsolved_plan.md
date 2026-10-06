# 红圈 cell：口径、已解决清单、未解决逐格方案

## 1. 口径与数据来源

**三张图**（2026-09-13 用户把 cap=26464 官方池 k-shot 矩阵给师兄看，红笔圈的就是这三张）：

1. `.../assets/52464316f6d5089cdf9d560d1347e07a-d3359431-54e9-4024-ab76-6aa3c41c83c6.png` — opp_g / mhealth / realworld × 五模型
2. `.../assets/2ddfc338766f14f7f2713a8548118a53-620e8f9f-e3e5-48a7-bb7f-e7787ce80118.png` — har70plus / ucihar / whar
3. `.../assets/04c841f7bfe6d0626e76f1abe15348f3-183b3dad-b6b8-4eca-a77a-2423ccd7d715.png` — shoaib

历史文字清单见 `ptft-redbox-causes.canvas.tsx` 的 `RED` 表，与红墨水一致；ucihar 五条蓝线都在黑线上，没圈。

**主分析口径（已按用户确认更新）**

- **主表 = 红圈 ∩ (蓝 < 黑)**。蓝 = `kshot_fixed26464.csv` 的 `ft`（vanilla PT→FT），黑 = 同表 `ro_mean`。蓝 ≥ 黑的格子不进主表，见附录 A。
- `har70plus × deepconvlstm` **只圈 k=1/2/5**；k=10/20/full 不进主表。
- 已解决只用于「曾经蓝<黑、现在有方法抬上去」（或柱状图指定那批）。不要把「蓝已≥黑所以没问题」标成已解决后留在主表。

**「已解决」判定优先级**

1. 柱状图指定 cell（`kshot_probe_whar_har70_realworld_bars.csv` 绿柱）：**过蓝即可**，即使仍低于黑。
  `whar transformer k=1, k=5`；`har70plus transformer k=1, k=20, full`；`realworld attend full`。
2. 其他 cell：需要实际探针 **过黑线均值**（`best_probe_f1 >= ro_mean`），含分层抽 / cnn1d-GN。过蓝不过黑 → 仍未解决，notes 写「已有部分抬升」。
3. `opp_g attend` 中仍满足蓝<黑的 k：分层抽已过黑，或按上一轮口径视为已解决（仅 k=5 分层抽未过黑均值，缺口在 σ 内）。
4. 缺口在 1σ 内且没有任何过黑方法：仍未解决，notes 可标「缺口在σ内 / 疑似噪声」；噪声稍后人工确认，不擅自改 status。

**协议（源码核对，未改）**

- 训练入口：`python -m ts_ssl.scripts.run_multistream_full_finetune`（repo `SensorSim-multistream`）
- sim_only PT（官方 PPDA+HML，`random.sample` cap=26464，seed=0）→ real k-shot full-ft；对照 real_only 3-seed
- FT 默认：`reinit_head=True`、整网 `lr=1e-3`、`class_balanced_loss=true` / `inv_sqrt`、early-stop `val_loss` patience=20 `min_epochs=50`、batch=128
- 指标：`f1_score(..., average="macro", zero_division=0)`，没有传 `labels=range(C)`
- 主数字：`ptft_fixed26464/figs/kshot_fixed26464.csv`；探针：`ptft_kfill/figs/kshot_probe_overlay.csv`；柱状图：`ptft_kfill/figs/kshot_probe_whar_har70_realworld_bars.csv`；分层抽：`ptft_opp_g_strat/{official,paper}/.../metadata.json`；GN：`ptft_cnn1d_gn/{official,paper}/.../metadata.json`

CSV：

- `/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_kfill/figs/redcircle_cells.csv`
- `/work/hdd/bgbj/miralemzhang/multistream-scratch/redcircle_cells.csv`

---



## 2. 红圈主表

共 **36** 格（红圈 ∩ 蓝<黑，且 dcl 只 k=1/2/5）：已解决 **20**，未解决 **16**。

红框面板（圈法不变；进主表的 k 已按蓝<黑过滤）：


| 图   | dataset × model        | 圈法   | 进主表的 k                     |
| --- | ---------------------- | ---- | -------------------------- |
| 1   | opp_g attend           | 整格   | 1,2,5,10,full（k=20 蓝≥黑，附录） |
| 1   | opp_g deepconvlstm     | 整格   | 5                          |
| 1   | opp_g cnn1d            | 整格   | 10,20,full                 |
| 1   | mhealth tinyhar        | 整格   | 5,10,20                    |
| 1   | mhealth cnn1d          | 整格   | 5,10,20,full               |
| 1   | realworld attend       | 只圈末端 | full                       |
| 1   | realworld cnn1d        | 整格   | 5                          |
| 2   | har70plus deepconvlstm | 左侧   | 1,2,5                      |
| 2   | har70plus cnn1d        | 整格   | 1,5,full                   |
| 2   | har70plus transformer  | 整格   | 1,20,full                  |
| 2   | whar transformer       | 整格   | 1,5,20                     |
| 3   | shoaib cnn1d           | 整格   | 1,2,5,10,20,full           |


---



## 3. 已解决摘要（20）


| dataset   | model        | k    | vanilla | 黑线            | 最优实验                     | 标签             | 依据                        |
| --------- | ------------ | ---- | ------- | ------------- | ------------------------ | -------------- | ------------------------- |
| opp_g     | attend       | 1    | 0.5251  | 0.6368±0.0168 | 官方分层抽 **0.7553**         | 分层抽            | 过黑                        |
| opp_g     | attend       | 2    | 0.4835  | 0.6491±0.0654 | 官方分层抽 **0.7063**         | 分层抽            | 过黑                        |
| opp_g     | attend       | 5    | 0.5104  | 0.7165±0.0415 | paper分层抽 **0.7082**      | 分层抽            | 上一轮口径；未过黑，缺口 0.0083 在 σ 内 |
| opp_g     | attend       | 10   | 0.5899  | 0.7097±0.0269 | 官方分层抽 **0.7960**         | 分层抽            | 过黑                        |
| opp_g     | attend       | full | 0.8958  | 0.8959±0.0159 | 官方分层抽 **0.9137**         | 分层抽            | 过黑                        |
| opp_g     | deepconvlstm | 5    | 0.6412  | 0.6635±0.1228 | paper分层抽 **0.6947**      | paper分层抽       | 过黑                        |
| opp_g     | cnn1d        | 10   | 0.7260  | 0.7432±0.0680 | 官方分层抽 **0.8412**         | 分层抽            | 过黑                        |
| opp_g     | cnn1d        | 20   | 0.7599  | 0.7840±0.0465 | 官方分层抽 **0.8133**         | 分层抽            | 过黑                        |
| mhealth   | cnn1d        | 5    | 0.9072  | 0.9193±0.0446 | paper-GN **0.9383**      | paper-cnn1d-GN | 过黑（官方 GN 0.8883 未过）       |
| mhealth   | cnn1d        | 10   | 0.9125  | 0.9199±0.0178 | paper-GN **0.9383**      | paper-cnn1d-GN | 过黑（官方 GN 0.9355 也过）       |
| mhealth   | cnn1d        | full | 0.9125  | 0.9566±0.0173 | 官方 GN **0.9714**         | cnn1d-GN       | 过黑                        |
| realworld | attend       | full | 0.6170  | 0.6917±0.0138 | paper-disc **0.7722**    | paper-disc     | 柱状图；且已过黑（官方 B **0.7718**） |
| har70plus | transformer  | 1    | 0.3274  | 0.3679±0.0608 | off keep **0.3548**      | keep-head      | 柱状图（仍低于黑）                 |
| har70plus | transformer  | 20   | 0.5727  | 0.7731±0.0172 | off both **0.8117**      | keep+disc      | 柱状图；且已过黑                  |
| har70plus | transformer  | full | 0.7491  | 0.8640±0.0954 | off disc/both **0.8755** | disc-LR        | 柱状图；且已过黑                  |
| whar      | transformer  | 1    | 0.1843  | 0.1922±0.0774 | paper-keep **0.4452**    | paper-keep     | 柱状图；且已过黑                  |
| whar      | transformer  | 5    | 0.3557  | 0.4060±0.0504 | off disc **0.3645**      | disc-LR        | 柱状图（仍低于黑）                 |
| shoaib    | cnn1d        | 10   | 0.6836  | 0.7806±0.0344 | 官方 GN **0.8122**         | cnn1d-GN       | 过黑                        |
| shoaib    | cnn1d        | 20   | 0.6876  | 0.7494±0.0729 | 官方 GN **0.7911**         | cnn1d-GN       | 过黑                        |
| shoaib    | cnn1d        | full | 0.6897  | 0.7362±0.0408 | 官方 GN **0.8197**         | cnn1d-GN       | 过黑                        |


分层抽实现（只改 PT 抽样，FT 仍是 vanilla full-ft）：

- 代码：`multistream-scratch/ts_ssl_scratch/stratified_sim.py` 的 `stratified_cap`；sbatch `run_opp_g_strat.sbatch`
- 额度：`cap // n_classes`，不够的类贡献全部（不放回），剩余名额按 class-id 轮询补给还有余量的类；`random.seed(0)`；`sim_max_train=26464`
- 日志（`ptft_opp_g_strat/oppg_strat_3153998.out`）：`class_hist_train=[6616,6616,6616,6616]`，`src_hist_train=[12558,13906]`（PPDA/HML）
- 对照随机抽回放（同一 seed/cap/池）：opp_g walk **52.7%** / stand 25.5% / sit 13.9% / lie 8.0%；真实 train 则是 stand 2239 / walk 933 / sit 776 / lie 144
- k=5 混淆：随机蓝 sit 163 条里 **84** 打成 lie；官方分层抽只剩 **3** 条。keep-head/disc-LR 在 attend k=5 只把 0.510 抬到 0.529，**没解决**；分层抽才按口径解决

cnn1d-GN：`configs/scratch/cnn1d_gn.yaml`，`GroupNorm(num_groups=8)`，必须 PT+FT 都换 GN。数字来自 `ptft_cnn1d_gn/{official,paper}/ft_*_cnn1d_gn_rfix_k*_fullft_s0/metadata.json` 的 `metrics.f1_macro`。

柱状图绿柱两格仍低于黑线（`whar transformer k=5`、`har70plus transformer k=1`）按用户口径算已解决。

---



## 4. 未解决逐格分析（16）

公共设定（各格相同，下文不重复）：窗口 10s×20Hz=200；FT 换头、不冻 backbone、AdamW 1e-3、class-balanced CE、min_epochs=50。k-shot 用 `_kshot_subsample`（每类 min(k, 该类 train 条数)，seed+1）。

### A. opp_g × cnn1d full

- 数字：蓝 0.9073 vs 黑 0.9089±0.0106（差 0.0016）。官方分层抽 0.9015、paper 0.9050，都没过蓝。
- 方法：不必再分层。可当噪声 / 3-seed；cnn1d-GN 对本格优先级低（PT 没崩，缺口不是 BN）。



### B. mhealth × tinyhar k=5 / 10 / 20

- 数字：k=5 **0.8052 vs 0.9029±0.0339**（真缺口）；k=10 −0.0201（σ=0.0361）；k=20 −0.0130（σ=0.0356）。k=1 已是 +0.59。n_train k=5=60 / val=44。架构：TinyHAR 含 `BatchNorm2d`，filter_num=64，GRU+attn。
- 真实 12 类近似均匀（train 每类 ~35，jump 仅 7）；test jump=3。k=5 混淆：walk 13/15 打成 climbing stairs；sitting 混到 standing / 抬臂。
- 随机 sim：walk 40.5%，jump 23 条（0.1%），抬臂 53，弯腰 77。分层抽（尚未在 mhealth 跑）会把 jump 用满 300、抬臂 750、弯腰 1080。
- 方法：
  1. **分层抽 PT**（复用 `stratified_sim.py`，改 `DATASETS=mhealth MODELS=tinyhar`）— 预期 **中**。风险：tinyhar k=1 已经很好，分层可能伤低 k。
  2. **FT freeze BN**（TinyHAR `BatchNorm2d` 设 eval，affine 可训）— 预期 **低～中**。k=5 batch=60<128。
  3. **disc-LR** — 预期 **低**。k=5 best_ep=12。



### C. mhealth × cnn1d k=20

- 数字：蓝钉死 0.9125 vs 黑 0.9611±0.0236。官方/paper GN 均为 **0.9383**，过蓝未过黑。
- vanilla full 混淆（同钉死曲线）：sitting 6/16→弯腰；crouch 4/13→弯腰；jog 5/15→run。
- 方法：
  1. **分层抽 + 原 BN 或 GN** — 预期 **中～高**。分层回放：jump 300 / 抬臂 750 / 骑车 1860 / 弯腰 1080。mhealth 还没跑分层抽。
  2. 不要 freeze BN：PT 已经 0.127，冻住等于锁死坍缩。



### D. realworld × cnn1d k=5

- 数字：0.5706 vs 0.6919±0.0491（−0.12）。PT **0.0641**（88% 打成 lying）。HML 一条没用：随机回放 `src_hist=[26464, 0]`。`sim_label_map` 没有其它集都写了的短名。
- 已跑 GN：k=5 **0.6605 / paper 0.6630**，仍低于黑。
- 方法：
  1. **B-senaug PT** — 预期 **中～高**。同集 attend full 上官方 B 把 0.617→0.772。风险：attend 修的是 walk/stairs，cnn1d 修的是 lying 坍缩。
  2. **HML 短名 + 分层抽（必须绑在一起）** — 预期 **中**。只补短名会灌入 HML 十几万 walk。
  3. **cnn1d-GN**（已跑）— 部分兑现，不够单独消红框。



### E. har70plus × deepconvlstm k=1 / 2 / 5

- 数字：0.3283 / 0.4090 / 0.4435，分别低于 0.4049 / 0.4778 / 0.5471。k=1 缺口在 σ 内。n_train=7 / 13 / 28。test **楼梯两类 support=0**。k=5 混淆：walk 大量进 shuffling；sit 129/291→lying；且出现楼梯列预测（伪类稀释）。
- 方法：
  1. **评测/训练丢掉 test 0-support 类** — 预期 **中（图会立刻好看）**。可在 PT `sim_label_map` 去掉 `climbingup/down`。风险：改协议，real_only 也要重评才可比。
  2. **disc-LR** — 预期 **低～中**。k 小、DCL 无 BN。
  3. **分层抽** — 预期 **低 / 可能为负**（会给楼梯各 4121 条，test 却没有）。不要先做。
  4. **DCL mean-pool** — 预期 **低**。无本仓库新证据，不进本轮必做。



### F. har70plus × cnn1d k=1 / 5 / full

- 数字：0.2979<0.3245；**0.4852<0.5939**（主坑）；0.8439<0.8671（full 缺口在 σ 内）。PT 0.1825。k=5 混淆：walk→shuffling 51；stand 48/91→shuffling；sit 22→lying；有楼梯预测。
- 方法：
  1. **cnn1d-GN**（har70plus 还没跑）— 预期 **中**。不要预期修楼梯伪类。
  2. **丢掉楼梯类**（同 E.1）— 预期 **中**。
  3. **disc-LR** — 预期 **低～中**。full best_ep=34。



### G. whar × transformer k=20

- 数字：0.5608 vs 0.5717±**0.1057**，差 0.011，远小于 σ。test **仅 61 条**，楼梯 test=0。已跑 keep/disc/both **全部低于 vanilla**（最好 keep 0.466）。
- k=20 混淆：walk 16/16 对；sit 2/2→stand；jump 11/18→walk。没有楼梯预测。
- 方法：先当噪声 / 3-seed；**不要再 disc-LR**。paper-keep 在 k=20 预期低。



### H. shoaib × cnn1d k=1 / 2 / 5

- 数字：全程蓝<黑。PT **0.0079**。真实 downstairs 的 train/test 全是 0。随机 sim：walk 49.3%，biking **0.6%**（159 条），jog 2.3%。
- **已跑官方 GN**：k=1 0.6166 仍 < 0.6538（过蓝未过黑）；k=2/5 **比 BN 更差**。GN 救的是中高 k（已解决），不是 k=1 万能药。k=2/5 缺口在 σ 内。
- 方法：
  1. **分层抽（建议叠在 GN 或 BN 上）** — 预期 **中**。bike/jog 从几十条提到一千+。风险：仍会预训练 downstairs 伪类。
  2. **去掉 downstairs 类** — 预期 **低～中**。
  3. freeze BN：禁止（PT 已崩）。

---



## 5. 跨 cell 共享方法


| 短标签               | 具体改什么                                                                                                | 共享格子                                                 | 理论涨点                                                   | 风险                         |
| ----------------- | ---------------------------------------------------------------------------------------------------- | ---------------------------------------------------- | ------------------------------------------------------ | -------------------------- |
| 分层抽               | factory `ts_ssl_scratch.stratified_sim:build_stratified_sim_loaders`；只改 sim_only PT；cap=26464 seed=0 | 已在 opp_g 五模型跑完；下一步 mhealth/shoaib cnn1d（及可选 tinyhar） | 高（类先验错位）                                               | har70plus/whar 会加大楼梯伪类，先别用 |
| cnn1d-GN          | 新模型 `cnn1d_gn` + `configs/scratch/cnn1d_gn.yaml`；PT+FT 都换；`num_groups=8`                             | 已跑 mhealth/shoaib/realworld；缺 har70plus（及 opp_g，低优先） | 中～高（PT 崩 + 中高 k）                                       | k=2/5 可能比 BN 差（shoaib 已发生） |
| disc-LR           | env `PTFT_BACKBONE_LR=1e-5`，`probe_hooks.py` 包装 AdamW                                                | transformer / attend / dcl 的中高 k                     | 中（har70plus k=20/full 已兑现）；低（attend k=5、whar k=20 已失败） | 小缺口格会低于 vanilla            |
| keep-head         | `multistream.scratch.reinit_head=false`                                                              | 同语义 PT 头                                             | 单独低；与 disc 组合才强                                        | 头与下游类空间必须已对齐               |
| keep+disc         | 上两者                                                                                                  | har70plus transformer 高 k 已验证                        | 中～高                                                    | 需现成 PT                     |
| B-senaug          | factory `ts_ssl_scratch.sim_sensor_aug:build_sim_aug_loaders`                                        | realworld（attend full 已验证）→ 同集 cnn1d                 | 中                                                      | 重跑 PT；只改 sim 训练窗           |
| 去 0-support 类     | 改 map 或评测 labels；raw `y_test` 已确认 har70plus/whar 楼梯=0、shoaib downstairs=0                            | har70plus dcl/cnn1d、whar、shoaib                      | 中（报表/伪类）                                               | 改协议则 RO 也要重评               |
| HML 短名            | `realworld.sim_label_map` 补 walk/stand/sit/lie/jump/run                                              | 只 realworld                                          | 中，且必须绑分层抽                                              | 单独补会灌 walk                 |
| TinyHAR freeze-BN | FT 时 `BatchNorm2d` eval                                                                              | mhealth tinyhar k=5                                  | 低～中                                                    | 未跑过                        |


文献里对得上本设定、因而写进上表的点：few-shot IMU 用 head 1e-3 / encoder ≪1e-3（arXiv:2507.13482）；虚拟 IMU 对稀有类有帮助（arXiv:2506.07612）；WIMUSim 的 P/H 随机化与 B-senaug 同类（Frontiers 2025 WIMUSim）；小 batch 用 GN 替代 BN（Wu & He ECCV 2018）。**Attend mixup/center、DCL mean-pool 仍不进必做。**

---



## 6. 建议的下一轮实验顺序

按「理论涨点」不按作业量。针对 **16 格未解决**。本次 **不提交 slurm**。

1. **分层抽 → mhealth cnn1d（尤其 k=20）+ shoaib cnn1d k=1/2/5**（官方池，seed=0，cap=26464）。代码已有，这两集还没跑。对口随机抽饿死的弯腰/抬臂/骑车/jump 和 bike/jog。可顺带看 tinyhar k=5。
2. **cnn1d-GN → har70plus**（realworld k=5 已跑仍差约 0.03，不必重跑 GN）。
3. **realworld cnn1d k=5：B-senaug**（与已成功的 attend full 共享 factory），或「HML 短名 + 分层」二选一先做 B（不动 map）。
4. **har70plus 楼梯伪类**：PT 丢掉 climbingup/down，或报表增加 test-present macro。打 dcl k=1/2/5 和 cnn1d k=5。
5. **mhealth tinyhar k=5 freeze-BN**（复用现成 PT）。
6. **whar transformer k=20、opp_g cnn1d full、mhealth tinyhar k=10/20、har70plus cnn1d full、shoaib k=2/5**：默认不跑新方法；若要跑，先 3-seed 而不是新方法（多格缺口在 σ 内）。

---



## 7. 已按用户确认更新

本轮已落实：

1. 主分析 = 红圈 ∩ (蓝<黑)；蓝≥黑的 28 个整格展开 k 移出主表，见附录 A。
2. `har70plus × deepconvlstm` 只保留 k=1/2/5。
3. 凡实验上已解决的都标「已解决」：柱状图绿柱 6 格；opp_g attend（蓝<黑的 5 个 k）；分层抽过黑的 opp_g cnn1d k=10/20、dcl k=5；GN 过黑的 mhealth cnn1d k=5/10/full、shoaib cnn1d k≥10。
4. 绿柱仍低于黑的两格（whar transformer k=5、har70plus transformer k=1）保持已解决。
5. 噪声不改 status；仅在 notes 标「缺口在σ内 / 疑似噪声」。

**数字对得上、无需再问的点**：柱状图 6 格、opp_g 分层抽、mhealth/shoaib/realworld GN 均已回 `metadata.json` / overlay / bars csv。

**仍标未解决、但接近噪声（不改 status）**：opp_g cnn1d full（差 0.0016）；whar transformer k=20（差 0.011，σ=0.106）；mhealth tinyhar k=10/20；har70plus cnn1d full、dcl k=1；shoaib cnn1d k=2/5。

---



## 附录 A. 整格被圈但该 k 蓝已 ≥ 黑（本轮不盯）

共 **28** 个 k（红圈集合展开后蓝≥黑；不含 har70plus dcl 的 k=10/20/full，那些本来就没圈进主分析）。


| dataset × model       | 不进主表的 k        | 备注                                    |
| --------------------- | -------------- | ------------------------------------- |
| opp_g attend          | 20             | 蓝 0.7594 ≥ 黑 0.7412                   |
| opp_g deepconvlstm    | 1,2,10,20,full | 仅 k=5 蓝<黑                             |
| opp_g cnn1d           | 1,2,5          | k=1 官方分层抽 0.8276 等不占主表                |
| mhealth tinyhar       | 1,2,full       | k=1 蓝已 +0.59                          |
| mhealth cnn1d         | 1,2            | k=1 官方 GN 0.8284 不占主表                 |
| realworld cnn1d       | 1,2,10,20,full | 仅 k=5 蓝<黑；full 官方 GN 0.6270 过蓝过黑但不在主表 |
| har70plus cnn1d       | 2,10,20        |                                       |
| har70plus transformer | 2,5,10         |                                       |
| whar transformer      | 2,10,full      |                                       |


