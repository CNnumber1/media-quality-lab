---
AIGC:
    Label: "1"
    ContentProducer: 001191440300708461136T1XGW3
    ProduceID: 7249ec200c72cba86f68a2e1e936d726_7b5ecdb5eca111f1b0c5525400cd780f
    ReservedCode1: FAGxjReJxATwB21FE/vFggNdwbYUGraaRXjkB137kfdReVgCPd6EtZFizQwM3e+awkp2rhh03eJQ+mefDz+KavrnMx8F+VSVAXvuNXaqtmS/l/ilFUJFqWhX6Uc3nOPUWjzuH6ckDtfVL8BumIOcIZIykgN4E3Lr1E0CrdiBOKKSgTzmv/vBSDArjJc=
    ContentPropagator: 001191440300708461136T1XGW3
    PropagateID: 7249ec200c72cba86f68a2e1e936d726_7b5ecdb5eca111f1b0c5525400cd780f
    ReservedCode2: FAGxjReJxATwB21FE/vFggNdwbYUGraaRXjkB137kfdReVgCPd6EtZFizQwM3e+awkp2rhh03eJQ+mefDz+KavrnMx8F+VSVAXvuNXaqtmS/l/ilFUJFqWhX6Uc3nOPUWjzuH6ckDtfVL8BumIOcIZIykgN4E3Lr1E0CrdiBOKKSgTzmv/vBSDArjJc=
---

# Media Quality Lab

**面向"短视频平台上传质检"的本地视频体检工具 + 可复现的 HEVC 码率梯度质量实验。**

对一批待上传视频做自动体检：解析媒体元数据、按可配置规则判 PASS / WARNING / FAIL、检出黑屏与冻结片段；并以同一份无损母版为基准，量化 1000 → 180 kbps 四档码率下的 PSNR / SSIM / VMAF 变化。

Python 3.10+ · MIT License · 依赖仅 FFmpeg/FFprobe 与标准库（绘图另需 matplotlib）· `pytest` 57 passed

## 核心能力

| 能力 | 输入 | 输出 |
| --- | --- | --- |
| 媒体信息解析 | 一个目录下的视频 | `video_report.csv`：编码、分辨率、帧率、码率、时长、流数量等 26 列 |
| 规则质检 | `config/quality_rules.json` 的 8 条规则 | `quality_report.csv`：总体结论 + 每项检查的实际值/期望值/说明 |
| 异常检测 | 两遍 FFmpeg 滤镜（全帧率 + 1 fps 抽样） | `anomaly_report.csv`：黑屏/冻结事件明细、模糊分值、亮度与色度统计 |
| 码率梯度实验 | 一份 969 帧 FFV1 母版 | 四档 HEVC 样本、逐帧指标日志、`quality_ladder_report.{csv,json}`、三张质量曲线 |

- **单文件失败不阻断批处理**：解析、质检、异常分析三条处理线互不依赖，失败项单独汇总。
- **可解释判定**：每项检查都带 `check / status / actual / expected / message`，报告可逐项回溯。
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

# 3. 批量体检 data\input\ 下的视频
.\.venv\Scripts\python.exe main.py
```

三份报告写入 `data/output/`。想先确认 FFmpeg 能力是否够用（`libx265` / `libvmaf` / `psnr` / `ssim`）：

```powershell
.\.venv\Scripts\python.exe examples\inspect_toolchain.py
```

### 直接调用包

```python
from media_quality_lab import probe_video, analyze_quality, analyze_video

metadata = probe_video("clips/demo.mp4")
quality = analyze_quality(metadata)                    # 用 config/quality_rules.json
anomaly = analyze_video("clips/demo.mp4", ffmpeg_path="<FFmpeg>/bin/ffmpeg.exe")
print(quality["overall_status"], quality["fail_count"], anomaly["black_screen"])
```

更多示例（单视频体检、任意目录批量出 CSV、工具链自检）见 [examples/](examples/)。

## 目录结构

```
MediaQualityLab/
├── main.py                     # 轻量启动器：注入 src/ 后转调 media_quality_lab.cli
├── src/media_quality_lab/      # 包本体（src 布局）
│   ├── cli.py                  # 批量质检编排入口
│   ├── paths.py                # 仓库级路径常量
│   ├── core/                   # toolchain / scanner / probe / quality_analyzer
│   ├── analysis/               # video_analyzer（黑屏、冻结、模糊、信号统计）
│   └── reporting/              # reporter（CSV 导出）
├── scripts/                    # 码率梯度实验三步：编码 → 指标 → 绘图
├── examples/                   # 可直接运行的最小示例
├── tests/                      # 57 个用例，外部进程全部 monkeypatch
├── docs/                       # 架构、使用、实验结果、复现步骤
├── .github/                    # CI、issue 模板、PR 模板、dependabot
├── config/                     # quality_rules.json（入库）+ toolchain 模板/本机配置
├── data/                       # input / output / reference（均不入库）+ experiments（入库）
├── pyproject.toml              # 依赖、打包、pytest、ruff 配置
├── requirements*.txt           # 兼容用依赖清单（内容与 pyproject 一致）
├── CONTRIBUTING.md             # 贡献流程与代码约定
├── CHANGELOG.md                # 版本与阶段记录
└── LICENSE                     # MIT
```

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | 分层与模块职责、依赖方向、三条处理线的数据流、错误模型、路径约定、扩展指引 |
| [docs/usage.md](docs/usage.md) | 安装三种口径、工具链配置、CLI 行为、8 条规则阈值、三份报告字段、排错表 |
| [docs/quality-experiment.md](docs/quality-experiment.md) | 实验设计、指标口径、四档实测结果与趋势、7 项局限 |
| [docs/reproduction.md](docs/reproduction.md) | 从零复现的 8 个步骤、验收自检点、常见失败处置 |

## 开发与测试

```powershell
.\.venv\Scripts\python.exe -m pytest            # 57 passed
.\.venv\Scripts\python.exe -m ruff check src tests scripts examples conftest.py
```

测试不需要真实 FFmpeg：所有外部进程调用都被 monkeypatch，因此 CI 也能跑全套件（见 `.github/workflows/ci.yml`）。

## 入库边界

| 入库 | 不入库（`.gitignore`） |
| --- | --- |
| 源码、测试、示例、文档、CI 配置 | `config/toolchain.local.json`（含本机路径） |
| `config/quality_rules.json`、`toolchain.example.json` | `data/input/`、`data/output/`、`data/reference/`（母版体积大） |
| `data/experiments/` 的四档样本、清单、指标日志与三张曲线 | `passlogs/`、`.venv/`、`.pytest_tmp/`、各类 `.bak_*` 备份 |

## 已知局限

单素材单场景、仅 `preset medium` 一条编码路径、VMAF 绑定 `vmaf_v0.6.1`、样本统一无音轨 8bit 4:2:0、共 4 个数据点。结论只描述"该素材在该配置下的质量—码率关系"，不构成平台通用推荐码率表。详见 [docs/quality-experiment.md](docs/quality-experiment.md#7-实验局限)。

## 许可

[MIT](LICENSE)

*（内容由AI生成，仅供参考）*
