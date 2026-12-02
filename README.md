# Media Quality Lab

**面向"短视频平台上传质检"的本地视频体检工具 + 可复现的 HEVC 码率梯度质量实验。**

对一批待上传视频做自动体检：解析媒体元数据、按**显式指定的 Profile** 判定每条规则、检出黑屏与冻结片段，产出可回溯的 JSON 运行报告；并以同一份无损母版为基准，量化 1000 → 180 kbps 四档码率下的 PSNR / SSIM / VMAF 变化。

Python 3.10+ · MIT License · 依赖仅 FFmpeg/FFprobe 与标准库（绘图另需 matplotlib）· `pytest` 232 passed

## 核心能力

| 能力 | 输入 | 输出 |
| --- | --- | --- |
| 媒体信息解析 | 一个目录下的视频 | 每条 asset 的编码、分辨率、帧率、码率、时长、流数量等元数据 |
| Profile 质检 | `profiles/default.yaml`（或任一份 Profile） | 每条规则的测量值、判定条件、severity 与 findings |
| 异常检测 | 两遍 FFmpeg 滤镜（全帧率 + 1 fps 抽样） | 黑屏/冻结事件明细、模糊分值、亮度与色度统计 |
| 运行报告 | 上述三者 | `data/output/<run_id>/run_report.json`：本次运行的唯一权威结果 |
| 码率梯度实验 | 一份 969 帧 FFV1 母版 | 四档 HEVC 样本、逐帧指标日志、`quality_ladder_report.{csv,json}`、三张质量曲线 |

- **规则只来自 Profile**：`inspect` 必须给 `--profile`，没有默认配置、没有回退文件；报错比猜测更安全。
- **单文件失败不阻断整轮**：解析、质检、异常分析三条处理线互不依赖，未完成的检查计入 coverage，而不是假装通过。
- **可解释判定**：每条检查都带 `status / actual / expected`，报告可逐项回溯到 Profile 里的哪一行。
- **可移植**：仓库不含本机绝对路径；本机路径只存在于不入库的 `config/toolchain.local.json`。


## 四档实测结果

母版：1280x720、30 fps、969 帧、FFV1 无损。编码：`libx265` + `preset medium` + `yuv420p`，两遍编码。

| 目标码率 | 实际视频流码率 | 文件大小 | PSNR (dB) | SSIM | VMAF |
| --- | --- | --- | --- | --- | --- |
| 1000 kbps | 966.522 kbps | 3.918 MB | 50.391437 | 0.995373 | 96.084154 |
| 500 kbps | 475.986 kbps | 1.937 MB | 47.750530 | 0.992905 | 94.466137 |
| 250 kbps | 236.440 kbps | 0.970 MB | 44.935357 | 0.988946 | 91.347982 |
| 180 kbps | 168.548 kbps | 0.696 MB | 43.507443 | 0.986131 | 88.987802 |

码率降至约 17% 时，PSNR 下降 6.88 dB、VMAF 下降 7.10 分，而 SSIM 仅下降 0.0092——三项指标对码率的敏感度差异明显。数据来源与完整分析见 [docs/quality-experiment.md](docs/quality-experiment.md)。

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

想先确认 FFmpeg 能力是否够用（`libx265` / `libvmaf` / `psnr` / `ssim`）：

```powershell
.\.venv\Scripts\python.exe examples\inspect_toolchain.py
```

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
│   ├── cli.py                  # 命令行入口：inspect / profile validate，无子命令即用法错误
│   ├── paths.py                # 仓库级路径常量
│   ├── commands/               # inspect 与 profile validate 的命令实现
│   ├── checks/                 # 每条规则的执行器（probe 检查 / 事件检查）与运行时能力探测
│   ├── inspection/             # Profile → 执行计划 → 逐 asset 执行 → RunReport 与退出码
│   ├── rules/                  # Profile Loader（解析 / Schema / 语义校验）与规则 Registry
│   ├── models/                 # RunReport、AssetResult、CheckResult、Finding 等数据模型
│   ├── core/                   # toolchain / scanner / probe
│   ├── analysis/               # video_analyzer（黑屏、冻结、模糊、信号统计）
│   └── reporting/              # reporter（CSV 导出）
├── profiles/                   # quality profile（default.yaml 是唯一默认规则来源）
├── scripts/                    # 码率梯度实验三步 + 迁移报告生成 + 发布卫生检查
├── examples/                   # 可直接运行的最小示例
├── tests/                      # 单元与契约用例 + integration 真实工具链用例（232 用例）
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
| [docs/reproduction.md](docs/reproduction.md) | 从零复现的 8 个步骤、验收自检点、常见失败处置 |

## 开发与测试

```powershell
.\.venv\Scripts\python.exe -m pytest            # 232 passed（integration 用例缺 FFmpeg 时 skip）
.\.venv\Scripts\python.exe -m ruff check src tests scripts examples conftest.py main.py
```

单元测试不需要真实 FFmpeg：外部进程调用全部被 monkeypatch。`inspect` 的端到端用例（`tests/test_cli_inspect.py`）用固定答案替代 FFmpeg，验证的是"命令契约"——退出码 `0/1/2/3`、Profile 是唯一规则来源、事件规则只测量不判定、报告 JSON 可往返。已知缺口见 [docs/characterization/known_gaps.md](docs/characterization/known_gaps.md)。

## 入库边界

| 入库 | 不入库（`.gitignore`） |
| --- | --- |
| 源码、测试、示例、文档、CI 配置 | `config/toolchain.local.json`（含本机路径） |
| `profiles/*.yaml`、`config/toolchain.example.json` | `data/input/`、`data/output/`、`data/reference/`（母版体积大） |
| `data/experiments/` 的清单、指标日志、报告与三张曲线 | `passlogs/`、`.venv/`、`.pytest_tmp/`、各类 `.bak_*` 备份 |
| — | `data/experiments/*.mp4`（含实际画面的四档样本，本地生成） |


## 已知局限

单素材单场景、仅 `preset medium` 一条编码路径、VMAF 绑定 `vmaf_v0.6.1`、样本统一无音轨 8bit 4:2:0、共 4 个数据点。结论只描述"该素材在该配置下的质量—码率关系"，不构成平台通用推荐码率表。详见 [docs/quality-experiment.md](docs/quality-experiment.md#7-实验局限)。

## 许可

[MIT](LICENSE)
