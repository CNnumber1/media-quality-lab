---
AIGC:
    Label: "1"
    ContentProducer: 001191440300708461136T1XGW3
    ProduceID: 7249ec200c72cba86f68a2e1e936d726_7c8ba8c4eca111f1b13a525400de85a5
    ReservedCode1: FyKjq8es0xpQBQ4oOGF9U6AA0hEGK4g2B619Tqaz8rjcWyEjW/W+rCAM202g8HNIxgcIl+5PrinhnLbCAD+ey7Nv5X68l2NGnVfXWGhtNUah9MVWPqVwzwhDcGbmRr9XqO1VE93EXrmDgXIFp7cSg1w+p+JuCkTZB98Z9mIZPWJhiwTr4ruy8BzrH2k=
    ContentPropagator: 001191440300708461136T1XGW3
    PropagateID: 7249ec200c72cba86f68a2e1e936d726_7c8ba8c4eca111f1b13a525400de85a5
    ReservedCode2: FyKjq8es0xpQBQ4oOGF9U6AA0hEGK4g2B619Tqaz8rjcWyEjW/W+rCAM202g8HNIxgcIl+5PrinhnLbCAD+ey7Nv5X68l2NGnVfXWGhtNUah9MVWPqVwzwhDcGbmRr9XqO1VE93EXrmDgXIFp7cSg1w+p+JuCkTZB98Z9mIZPWJhiwTr4ruy8BzrH2k=
---

# 架构设计与模块职责

## 1. 设计目标

- **可移植**：仓库内不出现本机绝对路径，换机器 / 换素材可直接复用。
- **可验证**：核心判定逻辑（解析归一化、规则质检、报告展开）与外部进程调用分离，全部可用单元测试覆盖，测试不依赖真实 FFmpeg。
- **可解释**：每个判定都带 `check / status / actual / expected / message` 五要素，报告能逐项回溯。
- **失败不互相污染**：媒体解析、规则质检、异常分析三条处理线互不依赖，单条线失败不影响其余两条。

## 2. 目录分层

```
src/media_quality_lab/
├── __init__.py          # 公共 API 出口（对外唯一 import 面）
├── __main__.py          # 支持 python -m media_quality_lab
├── cli.py               # 批量质检入口：编排三条处理线 + 导出报告 + 汇总统计
├── paths.py             # 仓库级路径常量（全部由本文件位置推导）
├── py.typed             # PEP 561 类型标记
├── core/                # 基础设施：进程调用、输入扫描、规则判定
│   ├── toolchain.py     # 加载并校验 FFmpeg/FFprobe 配置
│   ├── scanner.py       # 扫描输入目录（非递归）
│   ├── probe.py         # FFprobe 元数据解析 + 字段归一化
│   └── quality_analyzer.py  # 规则质检（8 项检查）
├── analysis/            # 媒体分析：需要解码/滤镜的深度检测
│   └── video_analyzer.py    # 黑屏、冻结、模糊、信号统计
└── reporting/           # 输出：结果落盘
    └── reporter.py      # 通用 CSV 导出（UTF-8 BOM）
```

`tests/` 按包内模块一一对应；`scripts/` 是码率梯度实验的三个可执行脚本；`examples/` 是直接调用包的示例。

## 3. 模块职责与依赖方向

| 模块 | 职责 | 依赖 | 不负责 |
| --- | --- | --- | --- |
| `core/toolchain.py` | 读取 `config/toolchain.local.json`，校验字段非空、路径存在且为文件，相对路径按仓库根解析 | 仅标准库 | 不检查编码器/滤镜能力（见 `examples/inspect_toolchain.py`） |
| `core/scanner.py` | 列出目录第一层受支持扩展名的文件并排序 | 仅标准库 | 不递归、不校验文件是否真为视频 |
| `core/probe.py` | 调 FFprobe 取流信息，把 `N/A`、空串、非整数等脏值归一化为 `None` | `toolchain` 提供的 ffprobe 路径 | 不做任何业务判定 |
| `core/quality_analyzer.py` | 按 `config/quality_rules.json` 逐项判定，产出 `overall_status` 与 `checks[]` | `probe` 的输出字典 | 不调用外部进程 |
| `analysis/video_analyzer.py` | 两遍 FFmpeg 滤镜：① 全帧率 `blackdetect` / `freezedetect`；② 每秒抽样 `blurdetect` / `signalstats` | 调用方传入的 ffmpeg 路径 | 不设置模糊通用阈值 |
| `reporting/reporter.py` | 把字典列表写成 CSV（`utf-8-sig`，表头取首行键序） | 仅标准库 | 不做字段筛选与排序 |
| `cli.py` | 编排三条处理线、展开扁平化行、导出三份 CSV、打印统计与错误清单 | 上述全部 + `paths` | 不含任何判定逻辑 |

依赖方向是严格的单向：`cli → analysis/reporting → core → paths`，`core` 内部 `quality_analyzer → probe 的输出结构`（数据依赖，非模块依赖）。不存在反向 import，也不存在 `core` 依赖 `scripts` 的情况。

## 4. 三条处理线的数据流

```
data/input/*.mp4
   │ scanner.scan_videos()          非递归、排序
   ├─ probe_video()     ──► metadata dict ──► video_report.csv
   │        │
   │        └─ analyze_quality() ──► {overall_status, checks[]} ──► quality_report.csv
   │                                       （解析失败时写 FAIL + NOT_RUN 行）
   └─ analyze_video()   ──► {black_screen, freeze, blur, signal_stats} ──► anomaly_report.csv
                                    （与 FFprobe 无关，解析失败仍会尝试）
```

关键点：**异常分析不依赖解析结果**。即便 FFprobe 失败，`analyze_video` 仍会执行，因此 `anomaly_report.csv` 的文件数与输入视频数一致；而 `quality_report.csv` 在解析失败时写一条显式 FAIL 记录，而不是缺行。

## 5. 错误模型

| 层 | 异常类型 | 触发条件 | 上层处理 |
| --- | --- | --- | --- |
| 工具链 | `ToolchainError` | 配置缺失、字段非字符串/空串、路径不存在或不是文件、JSON 非法 | CLI 启动阶段直接退出，不处理任何视频 |
| 探测 | `ProbeError`（子类 `ProbeTimeoutError` / `ProbeExecutionError` / `ProbeOutputError`） | 文件不存在、进程启动失败、超时、输出无法解析 | 记入失败列表，该文件质检写 FAIL 行，继续下一个文件 |
| 质检配置 | `QualityConfigError` | `rules` 结构非法、`severity` 不是 FAIL/WARNING | 该文件写 `NOT_EVALUATED` 行，继续下一个文件 |
| 分析 | 普通 `Exception` | FFmpeg 失败、超时（默认 600 s） | 写 `analysis_status=FAILED` 行，继续下一个文件 |

约定：**单文件失败永不中断批处理**，结束时统一打印"媒体解析失败 / 规则质检错误 / 异常分析错误"三张清单。

## 6. 路径与配置约定

- 所有仓库级路径集中在 `paths.py`，由 `Path(__file__).resolve().parents[2]` 推导出仓库根，因此**与调用时的工作目录无关**。
- 该设计意味着 CLI 必须**在仓库内运行**（检出目录或 editable 安装）；若把包以普通方式装进 site-packages，`PROJECT_ROOT` 会指向 site-packages，`config/` 与 `data/` 将不可见。
- 配置分三类：`config/quality_rules.json`（入库，业务阈值）、`config/toolchain.example.json`（入库，模板）、`config/toolchain.local.json`（不入库，含本机路径）。
- 实验脚本同样不使用绝对路径：FFmpeg 以仓库根为工作目录，输入输出按仓库相对路径传入，报告里记录的也是相对路径。

## 7. 测试策略

- `tests/` 共 6 个测试模块、57 个用例，覆盖 `probe` 的字段归一化与异常分支、`scanner` 的扩展名与目录校验、`quality_analyzer` 的 8 项规则与配置校验、`video_analyzer` 的事件解析、`reporter` 的编码与表头、`cli` 的扁平化与失败行构造。
- 外部进程一律 monkeypatch，测试**不需要真实 FFmpeg**，因此可在任意 CI 机器上跑完整套件。
- `pyproject.toml` 中 `pythonpath = ["src"]`，无需安装即可 `pytest`；`--basetemp=.pytest_tmp` 把临时目录留在仓库内（已被 `.gitignore` 忽略），规避 Windows 上系统临时目录符号链接清理失败的问题。

## 8. 扩展指引

- **加一条质检规则**：在 `quality_rules.json` 的 `rules` 下加一项 → 在 `quality_analyzer.analyze_quality()` 里加一次 `add_check(...)` → 在 `cli.py` 的 `CHECK_NAMES` 元组登记名称（决定 CSV 列）→ 补 `tests/test_quality_analyzer.py` 用例。
- **加一种视频扩展名**：改 `scanner.VIDEO_EXTENSIONS`；若同时属于"允许上传格式"，还要改 `quality_rules.json` 的 `allowed_extensions.values`（两者语义不同，不要混用）。
- **加一个实验指标**：在 `scripts/run_quality_ladder.py` 增加一档滤镜调用与校验分支，并在 `plot_quality_ladder.py` 的强校验中登记新指标的 `*_status` 与帧数要求，否则绘图阶段会把不完整数据当有效结果。
*（内容由AI生成，仅供参考）*
