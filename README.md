# Media Quality Lab

**面向"短视频平台上传质检"的本地视频体检工具 + 可复现的编码质量实验。**

对一批待上传视频做自动体检：解析媒体元数据、按**显式指定的 Profile** 判定每条规则、检出黑屏与冻结片段，产出可回溯的 JSON 运行报告；并对报告里的元数据类判定做**换路径独立复核**（独立 ffprobe 重算，逐值 / 逐判定比对）。实验侧以同一份无损母版为基准，量化 1000 → 180 kbps 四档码率下的 PSNR / SSIM / VMAF 变化；再以 6 段真实短视频做 H.264 / H.265 双编码器对照，给出等质量下的 BD-rate。

Python 3.10+ · MIT License · 依赖仅 FFmpeg/FFprobe 与标准库（绘图另需 matplotlib）· `pytest` 492 passed

## 核心能力

| 能力 | 输入 | 输出 |
| --- | --- | --- |
| 媒体信息解析 | 一个目录下的视频 | 每条 asset 的编码、分辨率、帧率、码率、时长、流数量等元数据 |
| Profile 质检 | `profiles/default.yaml`（或任一份 Profile） | 每条规则的测量值、判定条件、severity 与 findings |
| 异常检测 | 两遍 FFmpeg 滤镜（全帧率 + 1 fps 抽样） | 黑屏/冻结事件明细、模糊分值、亮度与色度统计 |
| 运行报告 | 上述三者 | `data/output/<run_id>/run_report.json`：本次运行的唯一权威结果 |
| 码率梯度实验 | 每条序列各自的 FFV1 无损母版 + 单序列清单 | 四档 HEVC 样本、逐帧指标日志、`quality_ladder_report.{csv,json}`、`ladder_summary.json`、三张质量曲线 |
| 编码 RD 基准 | 6 段真实短视频 × 4 档码率 × 2 编码器 | 48 点结果、`codec_rd_points.csv`、`bdrate.json`、四张 RD / BD-rate 图 |
| 独立复核（元数据类） | 一份 `run_report.json` + 原素材 | `recheck.json` / `recheck.md`：换 ffprobe 路径重算的值级与判定级一致率、分歧清单 |
| 感知类证据包 | 一份 `run_report.json` + 原素材 | 截图 / 波形、`cases.csv` 人工工作单、`evidence.md` 逐案例页 |
| 阈值影响面扫描 | 一份 `run_report.json` | `sensitivity.json` / `sensitivity.md`：阈值取各候选值时的不合格资产数 |
| 编码契约导出 | `codec_rd_points.csv`（已测 RD 点） | `ladder_contract.json`：按编码器 × 目标码率聚合的实测码率与质量，供下游播放/选档项目消费 |

- **规则只来自 Profile**：`inspect` 必须给 `--profile`，没有默认配置、没有回退文件；报错比猜测更安全。
- **单文件失败不阻断整轮**：解析、质检、异常分析三条处理线互不依赖，未完成的检查计入 coverage，而不是假装通过。
- **可解释判定**：每条检查都带 `status / actual / expected`，报告可逐项回溯到 Profile 里的哪一行。
- **可移植**：仓库不含本机绝对路径；本机路径只存在于不入库的 `config/toolchain.local.json`。


## 四档实测结果（历史单母版口径）

> 本节是早期 `hevc_ladder_v1` 的结果，母版为 720p / 30 fps / 969 帧，母版不入库、本机也没有留存副本。下面的数字与本页后面「真实序列四档阶梯」**不可直接对照**（参考分辨率、帧率、档位、素材都不同），完整分析见 [docs/quality-experiment.md](docs/quality-experiment.md)。

母版：1280x720、30 fps、969 帧、FFV1 无损。编码：`libx265` + `preset medium` + `yuv420p`，两遍编码。

| 目标码率 | 实际视频流码率 | 文件大小 | PSNR (dB) | SSIM | VMAF |
| --- | --- | --- | --- | --- | --- |
| 1000 kbps | 966.522 kbps | 3.918 MB | 50.391437 | 0.995373 | 96.084154 |
| 500 kbps | 475.986 kbps | 1.937 MB | 47.750530 | 0.992905 | 94.466137 |
| 250 kbps | 236.440 kbps | 0.970 MB | 44.935357 | 0.988946 | 91.347982 |
| 180 kbps | 168.548 kbps | 0.696 MB | 43.507443 | 0.986131 | 88.987802 |

码率降至约 17% 时，PSNR 下降 6.88 dB、VMAF 下降 7.10 分，而 SSIM 仅下降 0.0092——三项指标对码率的敏感度差异明显。数据来源与完整分析见 [docs/quality-experiment.md](docs/quality-experiment.md)。

## 真实序列四档阶梯（`konvid_ladder_v1`）

与下方「编码器 RD 对比」同一批 6 段 KoNViD-1k 真实短视频：每段各自生成 FFV1 无损母版（保留原始 960x540 与 24 / 25 / 23.976 / 29.97 fps），四档 `libx265` 两遍 ABR 编码，再逐档测 PSNR / SSIM / VMAF。参考视频就是该段自己的母版，所以分数不受跨分辨率缩放污染。

| 目标码率 | 实测视频流码率均值 | PSNR (dB) | SSIM | VMAF 均值 | VMAF 逐序列区间 |
| --- | --- | --- | --- | --- | --- |
| 1500 kbps | 1383.483 kbps | 42.4533 | 0.978455 | 95.0488 | 86.601 ~ 99.087 |
| 1000 kbps | 927.991 kbps | 40.6284 | 0.970174 | 90.5199 | 80.2699 ~ 97.3237 |
| 600 kbps | 560.317 kbps | 38.4390 | 0.956010 | 82.3155 | 69.5668 ~ 91.9137 |
| 300 kbps | 284.089 kbps | 35.6327 | 0.929834 | 66.9814 | 49.7893 ~ 81.1863 |

6 序列 × 4 档 = 24 档全部 `sample_status=SUCCESS`，每档三项指标的逐帧数与各自母版帧数（192 / 200 / 240）相等。档位与 `codec_rd_v1` 的 x265 点相同（300 / 600 / 1000 / 1500 kbps：实测 284.1 / 560.3 / 928.0 / 1383.5 kbps，VMAF 66.98 / 82.31 / 90.52 / 95.05），两条链路逐档吻合——它们共用同一批源，因此可以互相印证，而不是各自自洽。

边界：阶梯只回答"同一参考下质量随码率怎么变"，不做阈值判定、不给推荐码率；与上一节 `hevc_ladder_v1` 的数字不可混用。母版与四档样本不入库，生成与重跑方式见 [docs/usage.md](docs/usage.md) 第 5 节。

## 编码器 RD 对比（H.264 vs H.265）

6 段 KoNViD-1k 真实短视频（540p）、`preset medium`、两遍 ABR、4 档码率 × 2 编码器 = 48 个数据点，每点校验三指标逐帧数与源帧数相等。

| 序列 | VMAF BD-rate | PSNR BD-rate |
| --- | --- | --- |
| 10008004183 | -18.82% | -10.79% |
| 4265466447 | -17.91% | -10.49% |
| 5419510404 | +0.30% | -18.42% |
| 6469679863 | -13.82% | -18.09% |
| 8152764264 | -28.06% | -33.72% |
| 9812351333 | -14.79% | -13.78% |
| **中位数** | **-16.35%** | **-15.94%** |

负值表示 x265 在同等质量下更省码率。三点必须与数字一起引用：

- 优势**随码率下降而放大**：300 kbps 档 VMAF 平均高 10.4 分且码率低 11%，1500 kbps 档 VMAF 反而平均低 1.15 分；
- 代价是约 **5.0 倍**编码耗时（0.965 s → 4.893 s/点）；
- SSIM 的 BD-rate 在本实验的窄质量区间内失效（均值 +7.08%、中位 -4.13%，方向相反），**不可引用**，原因见 [docs/codec-rd-benchmark.md](docs/codec-rd-benchmark.md#8-ssim-的-bd-rate-为什么不能直接用)。

## 结果可信度：两层复核

重跑一遍同一套代码只能证明"结果稳定"，不能证明"结果正确"。所以复核分两层，手段不同：

| 层 | 覆盖对象 | 手段 | 当前状态 |
| --- | --- | --- | --- |
| 元数据类 | 分辨率、帧率、码率、音轨存在性 | 独立 ffprobe 重算，逐值 / 逐判定比对 | 已完成 |
| 感知类 | 黑屏、冻结、模糊、静音 | 切截图与波形，由人看 / 听 | 证据包已生成，**人工结论未填写** |

`konvid1k_s1_baseline_v1_2_0`（200 条资产）上的元数据层结果：

| 项 | 数值 |
| --- | ---: |
| 资产身份校验（sha256 + 大小） | 200 / 200 |
| 判定级比对一致 | 800 / 800，矛盾 0 |
| 值级比对 | 1000 项中 868 精确一致，132 精度截断，**0 真分歧** |

132 项"精度截断"全部落在 `frame_rate`：报告存 3 位小数（`23.976`），独立重算得
完整值，差值不到一个最小刻度。脚本把它单独记账而不是并入"一致"或"不一致"——
前者掩盖报告契约缺口，后者虚报问题。

感知类这一层**没有**用"换算法重算"充数：换实现得到的差异分不清是 bug 还是口径
差异。当前只做到"证据已切片、工作单与统计口径就绪"，18 个案例 / 40 张图已生成，
但 `human_verdict` 全空，跑统计脚本会明确输出"无法计算确认率"。详见
[docs/review/independent-review.md](docs/review/independent-review.md)。

阈值该定多少仍然不由本工具决定。`scripts/threshold_sensitivity.py` 只算影响面
（"若阈值取 X，这批素材会判掉多少条"），候选值取自观测分布的分位点，不写回
Profile，也不输出建议值。

四个脚本都只读 `run_report.json` 加原素材，不重跑 `inspect`：

```powershell
# 元数据类：独立 ffprobe 重算并逐值 / 逐判定比对
.\.venv\Scripts\python.exe scripts\independent_recheck.py `
  --report data\output\konvid1k_s1_baseline_v1_2_0\run_report.json `
  --input data\input\datasets\konvid-1k `
  --out data\output\konvid1k_s1_baseline_v1_2_0\recheck

# 感知类：切截图 / 波形 + 生成人工工作单
.\.venv\Scripts\python.exe scripts\build_perception_evidence_pack.py `
  --report data\output\konvid1k_s1_baseline_v1_2_0\run_report.json `
  --input data\input\datasets\konvid-1k `
  --out data\output\konvid1k_s1_baseline_v1_2_0\review_pack

# 人工填完 cases.csv 的 human_verdict 后统计确认率
.\.venv\Scripts\python.exe scripts\score_evidence_review.py `
  --cases data\output\konvid1k_s1_baseline_v1_2_0\review_pack\cases.csv

# 阈值影响面
.\.venv\Scripts\python.exe scripts\threshold_sensitivity.py `
  --report data\output\konvid1k_s1_baseline_v1_2_0\run_report.json `
  --out data\output\konvid1k_s1_baseline_v1_2_0\threshold_sensitivity
```

## 快速开始

```powershell
# 1. 安装（在仓库根目录执行）
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
#    或安装为可编辑包并注册 media-quality-lab 命令：
#    .\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 2. 配置工具链（本机路径不入库）
Copy-Item config\toolchain.example.json config\toolchain.local.json
#    编辑 config\toolchain.local.json，填入本机 ffmpeg.exe / ffprobe.exe 路径

# 3. 用 Profile 体检 data\input\ 下的视频
.\.venv\Scripts\python.exe main.py inspect --profile profiles\default.yaml
```

运行结果写入 `data/output/<run_id>/run_report.json`，终端同时打印本轮的 coverage、findings 与退出码。

先确认 Profile 能不能跑（**不调用 FFmpeg、不读视频**）：

```powershell
.\.venv\Scripts\python.exe main.py profile validate profiles\default.yaml
```

### 重跑码率阶梯实验（`export-ladder`）

`export-ladder` 是实验命令，不是体检命令：它**会真解码**，四档跑几分钟，输出目录非空即拒绝覆盖。

```powershell
.\.venv\Scripts\python.exe -m media_quality_lab export-ladder
# 可编辑安装后：media-quality-lab export-ladder
# 默认读 data\experiments\hevc_ladder_manifest.json，写 data\experiments\quality_metrics\hevc_ladder_v1\
```

产出 `quality_ladder_report.csv` / `quality_ladder_report.json`（每档带逐帧证据路径）与 `ladder_summary.json`（每档 target / 实测码率、PSNR / SSIM / VMAF、`measurement_status`，失败档保留并标 `PARTIAL`）。无任何质量阈值，只测量。退出码：`0` 全部档位测量成功、`1` 完成但有档位失败、`2` 请求无法执行（未写任何文件）。旧入口 `scripts\run_quality_ladder.py` 保留原名，内部转调同一条命令，参数不变。

想先确认 FFmpeg 能力是否够用（`libx265` / `libvmaf` / `psnr` / `ssim`）：

```powershell
.\.venv\Scripts\python.exe examples\inspect_toolchain.py
```

### 导出下游可消费的编码契约（`export-contract`）

这是本仓库唯一对外的"交付接口"：把已经测过的 RD 点聚合成一份版本化契约，**不测量、不解码、不调 FFmpeg**，秒级完成。

```powershell
.\\.venv\\Scripts\\python.exe -m media_quality_lab export-contract
# 默认读 data\\experiments\\codec_rd_v1\\codec_rd_points.csv，写同目录 ladder_contract.json；已存在则需 --force
```

契约内容：`contract_version` / `producer` / `source`（含点表 sha256）/ `scope` / `quality_metrics` / `points` / `caveats`。每个 `(codec, target_bitrate_kbps)` 一行，给出实测码率、实测/目标比、VMAF 均值与最差帧、PSNR、SSIM，以及逐序列明细。
只读 `status=SUCCESS` 的点；空值跳过而不是当 0；缺必需列直接返回 `2`；**不下任何结论**——契约里没有阈值、没有合格判定、没有"推荐码率"，下游项目要判定必须自己给约束。退出码：`0` 写入成功、`1` 无可用的点、`2` 请求无法执行（未写任何文件）。

当前契约覆盖 libx264 / libx265 的 300 / 600 / 1000 / 1500 kbps 四档（6 条序列聚合）。下游（如 `StreamQoELab`）只能精确匹配这些点，覆盖范围之外的码率必须留空，不能插值。

### 直接调用包

```python
from media_quality_lab import analyze_video, probe_video
from media_quality_lab.inspection import inspect_directory

metadata = probe_video("clips/demo.mp4")
anomaly = analyze_video("clips/demo.mp4", ffmpeg_path="<FFmpeg>/bin/ffmpeg.exe")
print(metadata["video_codec"], anomaly["black_screen"])

# 规则判定走 Profile，唯一入口：
outcome = inspect_directory(profile_path="profiles/default.yaml", input_dir="clips")
print(outcome.report.quality_verdict, outcome.exit_code)
```

更多示例（单视频元数据与异常、工具链自检）见 [examples/](examples/)。


## 目录结构

```
MediaQualityLab/
├── main.py                     # 轻量启动器：注入 src/ 后转调 media_quality_lab.cli（子命令透传）
├── src/media_quality_lab/      # 包本体（src 布局）
│   ├── cli.py                  # 命令行入口：inspect / profile validate / export-ladder / export-contract，无子命令即用法错误
│   ├── paths.py                # 仓库级路径常量
│   ├── commands/               # inspect 与 profile validate 的命令实现
│   ├── checks/                 # 每条规则的执行器（probe 检查 / 事件检查）与运行时能力探测
│   ├── inspection/             # Profile → 执行计划 → 逐 asset 执行 → RunReport 与退出码
│   ├── rules/                  # Profile Loader（解析 / Schema / 语义校验）与规则 Registry
│   ├── models/                 # RunReport、AssetResult、CheckResult、Finding 等数据模型
│   ├── core/                   # toolchain / scanner / probe
│   └── analysis/               # video_analyzer（黑屏、冻结、模糊、信号统计）
├── profiles/                   # quality profile（default.yaml 是唯一默认规则来源）
├── scripts/                    # 码率梯度实验三步 + 编码 RD 基准 + 独立复核 + 感知证据包 + 阈值影响面 + 迁移报告 + 发布卫生检查
├── examples/                   # 可直接运行的最小示例
├── tests/                      # 单元与契约用例 + integration 真实工具链用例（501 用例）
├── docs/                       # 架构、使用、实验结果、迁移与复现步骤
├── .github/                    # CI、issue 模板、PR 模板、dependabot
├── config/                     # 只放 toolchain 模板/本机配置（规则已迁至 profiles/）
├── data/                       # input / output / reference（均不入库）+ experiments（仅清单/日志/报告/曲线入库，MP4 不入库）
├── pyproject.toml              # 依赖、打包、pytest、ruff 配置
├── requirements*.txt           # 兼容用依赖清单（内容与 pyproject 一致）
├── CONTRIBUTING.md             # 贡献流程与代码约定
├── CHANGELOG.md                # 版本与阶段记录
└── LICENSE                     # MIT
```


## 文档导航

| 文档 | 内容 |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | 分层与模块职责、依赖方向、一次 inspect 的数据流、错误模型、路径约定、扩展指引 |
| [docs/usage.md](docs/usage.md) | 安装三种口径、工具链配置、CLI 行为、11 条规则阈值、`run_report.json` 字段、排错表 |
| [docs/rules-registry.md](docs/rules-registry.md) | 规则注册表：rule_id、默认参数、依赖的测量值、默认 severity |
| [docs/migration/quality_rules_json_to_profile.md](docs/migration/quality_rules_json_to_profile.md) | 旧 `config/quality_rules.json` 到 `profiles/default.yaml` 的逐字段对照与等价性验证 |
| [docs/quality-experiment.md](docs/quality-experiment.md) | 实验设计、指标口径、四档实测结果与趋势、7 项局限 |
| [docs/codec-rd-benchmark.md](docs/codec-rd-benchmark.md) | H.264/H.265 对照：参考口径取舍、受控变量、48 点结果、BD-rate 与不可引用项、8 项局限与引用规则 |
| [docs/reproduction.md](docs/reproduction.md) | 从零复现的 8 个步骤、验收自检点、常见失败处置 |
| [docs/review/independent-review.md](docs/review/independent-review.md) | 两层复核：元数据类的独立重算口径与数字、感知类证据包与人工工作单、不在复核范围内的项、可引用/不可引用表述 |

## 开发与测试

```powershell
.\.venv\Scripts\python.exe -m pytest            # 492 passed（integration 用例缺 FFmpeg 时 skip）
.\.venv\Scripts\python.exe -m ruff check src tests scripts examples conftest.py main.py
```

单元测试不需要真实 FFmpeg：外部进程调用全部被 monkeypatch。`inspect` 的端到端用例（`tests/test_cli_inspect.py`）用固定答案替代 FFmpeg，验证的是"命令契约"——退出码 `0/1/2/3`、Profile 是唯一规则来源、事件规则只测量不判定、报告 JSON 可往返。已知缺口见 [docs/characterization/known_gaps.md](docs/characterization/known_gaps.md)。

## 入库边界

| 入库 | 不入库（`.gitignore`） |
| --- | --- |
| 源码、测试、示例、文档、CI 配置 | `config/toolchain.local.json`（含本机路径） |
| `profiles/*.yaml`、`config/toolchain.example.json` | `data/input/`、`data/output/`、`data/reference/`（母版体积大） |
| `data/experiments/` 的清单、指标日志、报告与三张曲线 | `passlogs/`、`.venv/`、`.pytest_tmp/`、各类 `.bak_*` 备份 |
| `data/experiments/codec_rd_v1/` 的 `manifest.json`、`points/*/point.json`、逐帧指标日志、CSV/JSON 报告与四张图 | `data/experiments/*.mp4` 与 `points/*/*/dist.mp4`（含实际画面的失真样本）、`codec_rd_v1/passlogs/`（两遍编码统计文件），均在本地生成 |

复核产物（`recheck/`）、感知证据包（`review_pack/`，含 40 张抽帧图）与阈值影响面（`threshold_sensitivity/`）都写在 `data/output/<run_id>/` 下，跟随该目录一起不入库——它们含真实画面，且都能由脚本按 `run_report.json` 重新生成。


## 已知局限

**单母版实验**：单素材单场景、仅 `preset medium` 一条编码路径、VMAF 绑定 `vmaf_v0.6.1`、样本统一无音轨 8bit 4:2:0、共 4 个数据点。结论只描述"该素材在该配置下的质量—码率关系"，不构成平台通用推荐码率表。详见 [docs/quality-experiment.md](docs/quality-experiment.md#7-实验局限)。

**RD 对比**：参考为数据集源文件而非无损母版（绝对值偏低，只可横向比较）、6 段 540p 样本、单一 `preset medium`、单一 VMAF 模型、单机单次耗时测量；SSIM 的 BD-rate 因质量区间过窄而失效，明确不可引用。详见 [docs/codec-rd-benchmark.md](docs/codec-rd-benchmark.md#9-实验局限)。

**复核范围**：独立复核只覆盖四条元数据规则；感知类规则（黑屏 / 冻结 / 模糊 / 静音）只有证据切片和空工作单，**人工结论尚未填写**，不计入任何"已复核"表述。阈值仍待业务裁决，影响面扫描不构成阈值依据。详见 [docs/review/independent-review.md](docs/review/independent-review.md)。

## 许可

[MIT](LICENSE)
