# 架构设计与模块职责

## 1. 设计目标

- **规则只有一个来源**：判定条件全部写在显式指定的 Profile 里。没有默认 Profile，没有回退文件，没有隐藏阈值——缺参数就报错，不猜。
- **可移植**：仓库内不出现本机绝对路径，换机器 / 换素材可直接复用。
- **可验证**：判定逻辑（Profile 解析、规则求值、覆盖度统计、退出码）与外部进程调用分离，全部可用单元测试覆盖，测试不依赖真实 FFmpeg。
- **可解释**：每条检查都保留 `status / measurements / findings / criteria_applied`，报告能逐项回溯到 Profile 里的哪一行。
- **失败不互相污染**：单个 asset 或单条规则失败不中断整轮，未执行的检查计入 coverage，而不是假装通过。

## 2. 目录分层

```
src/media_quality_lab/
├── __init__.py          # 公共 API 出口
├── __main__.py          # 支持 python -m media_quality_lab
├── cli.py               # 参数解析与命令分发（profile validate / inspect）
├── paths.py             # 仓库级路径常量（全部由本文件位置推导）
├── py.typed             # PEP 561 类型标记
├── commands/            # 命令实现：把一次调用翻译成一次运行
│   ├── profile.py       # profile validate：解析 + 校验 + 打印 resolved profile
│   └── inspect.py       # inspect：解析参数、调用 runner、输出摘要与报告路径
├── inspection/          # 运行编排：计划、执行、判定、退出码
│   ├── plan.py          # 由 Profile 生成执行计划（每条 check 一份任务）
│   ├── runner.py        # 逐 asset 跑计划，汇总 RunReport，决定退出码
│   └── verdict.py       # asset / run 级判定聚合（pass / warning / fail / not_evaluated）
├── checks/              # 规则实现：把一条规则翻译成测量与判定
│   ├── context.py       # 执行上下文（元数据、分析结果、工具链能力、已算量缓存）
│   ├── executors.py     # 能力探测、执行调度、blocked / unsupported 归类
│   ├── probe_checks.py  # 只读元数据的规则（扩展名、流、分辨率、时长、码率、编码……）
│   ├── event_checks.py  # 依赖解码/滤镜的规则（黑屏、冻结、模糊）
│   ├── interval_aggregation.py  # 同一 criterion 下多段超标的窗口描述与 Finding 归并
│   ├── judgement.py     # check / asset / run 三级判定与判定原因
│   └── evaluation.py    # criteria 比较原语，产出 findings 与 severity
├── rules/               # 规则身份：注册表、Profile 装载、规范化哈希
│   ├── registry.py      # rule_id → 默认参数、依赖的测量值、默认 severity、执行能力要求
│   ├── loader.py        # 读取 YAML、合并注册表默认值、产出 ResolvedProfile
│   └── canonical.py     # 规范化序列化与 effective_config_sha256
├── models/              # 数据模型：RunReport 及其组成（纯数据，无 IO）
│   ├── run_report.py
│   ├── asset_result.py
│   ├── check_result.py
│   ├── coverage.py
│   ├── enums.py
│   └── ...
├── core/                # 基础设施：进程调用、输入扫描、元数据解析
│   ├── toolchain.py
│   ├── scanner.py
│   └── probe.py
└── analysis/            # 媒体分析：需要解码/滤镜的深度检测
    └── video_analyzer.py
```

`tests/` 按包内模块一一对应；`scripts/` 是码率梯度实验的三个可执行脚本（生成样本 / 跑指标 / 画曲线）加一个迁移报告生成脚本；`examples/` 是直接调用包的示例。

## 3. 模块职责与依赖方向

| 模块 | 职责 | 依赖 | 不负责 |
| --- | --- | --- | --- |
| `rules/loader.py` | 读取 Profile YAML，按 `rules/registry.py` 补默认参数，产出 `ResolvedProfile`、`EffectiveConfigSnapshot` 与 `effective_config_sha256`（摘要由快照算出，报告里保存这份快照，复核者无需本仓库即可重算） | `registry`、`canonical` | 不执行任何检查、不访问媒体文件 |
| `rules/registry.py` | 登记 rule_id 的默认 criteria / params、依赖的测量值、默认 severity、所需执行能力 | 仅标准库 | 不做判定 |
| `inspection/plan.py` | 把 `ResolvedProfile` 展平成每条 check 的执行计划 | `rules`、`models` | 不读媒体 |
| `inspection/runner.py` | 逐 asset 执行计划、汇总 coverage 与 verdict、决定退出码 | `checks`、`core`、`analysis`、`models` | 不做参数解析、不打印用户界面 |
| `checks/probe_checks.py` | 只依赖元数据的规则，同步返回测量值 | `models` | 不调用外部进程 |
| `checks/event_checks.py` | 依赖 `analyze_video` 的规则；同一 criterion 下多段超标归并为一条 Finding | `analysis` | 不设置通用阈值（阈值全部来自 Profile） |
| `checks/judgement.py` | 由 findings 与 criteria 推导 check / asset / run 三级 `EvaluationStatus`，并给出判定原因（breach / clean / partially_judged / measurement_only / blocked / nothing_judged） | `models` | 不读媒体、不做阈值比较 |
| `inspection/verdict.py` | 把 `judgement` 的结论暴露成 `asset_verdict` / `run_verdict` 两个入口 | `checks/judgement`、`models` | 不重复实现判定规则 |
| `checks/executors.py` | 探测运行时能力（ffmpeg 是否可用、滤镜是否存在），把无法执行的 check 归类为 blocked / unsupported | `core/toolchain` | 不解释 criteria |
| `commands/inspect.py` | 参数校验、输入目录校验、调用 runner、打印摘要与退出码 | `inspection`、`paths` | 不含判定逻辑 |
| `commands/profile.py` | 解析并校验 Profile，打印 resolved 结果 | `rules` | 不访问媒体 |
| `core/toolchain.py` | 读取 `config/toolchain.local.json`，校验字段非空、路径存在且为文件 | 仅标准库 | 不检查滤镜能力 |
| `core/scanner.py` | 列出目录第一层受支持扩展名的文件并排序 | 仅标准库 | 不递归、不校验文件是否真为视频 |
| `core/probe.py` | 调 FFprobe 取流信息，把脏值归一化为 `None` | `toolchain` 提供的 ffprobe 路径 | 不做业务判定 |
| `analysis/video_analyzer.py` | 两遍 FFmpeg 滤镜：① 全帧率 `blackdetect` / `freezedetect`；② 每秒抽样 `blurdetect` / `signalstats` | 调用方传入的 ffmpeg 路径 | 不设置阈值 |

依赖方向是严格的单向：

```
cli → commands → inspection → checks → rules/models → core/analysis → paths
```

`models` 只被依赖、不依赖任何业务模块；`checks` 不 import `inspection`；`inspection` 不 import `commands`；不存在反向 import，也不存在业务模块依赖 `scripts` 的情况。

## 4. 一次 inspect 的数据流

```
profiles/default.yaml
   │ load_profile()               合并注册表默认值、算 effective_config_sha256
   ▼
ResolvedProfile
   │ build_plan()                 每条 check 一份任务
   ▼
data/input/*.mp4
   │ scan_videos()                非递归、排序
   ├─ probe_video()   ──► metadata ──► probe checks（同步判定）
   └─ analyze_video() ──► events   ──► event checks（只测量，除非 Profile 给了 criteria）
   │
   ▼
RunReport ──► data/output/<run_id>/run_report.json
   │
   └─ exit code: 0 clean / 1 inspected and failed / 2 config error / 3 not fully inspected
```

关键点：

- **Probe 失败不再杀死整个 asset**：解析失败的 asset 记为 `execution_status=failed`，依赖元数据的 check 归为 `blocked`，事件类 check 若具备分析能力仍会尝试执行。
- **事件规则默认只测量**：`video.black_screen` / `video.freeze` / `video.blur` 在默认 Profile 里没有 criteria，因此 `evaluation_status=not_evaluated`，只给测量值。想要判定就在 Profile 里显式写 criteria。
- **同一维度的多段超标只算一条 Finding**：`max_single_interval_seconds` 按事件归并，一条 Finding 通过 `measurement_refs` 指向所有超标区间，`message` 里列出前 3 段窗口（更多时补"等 N 段"）；总量与次数各自是独立 Finding。未闭合的区间不虚构时长，只计入 `event_count`。
- **`not_evaluated` 必须能说清是哪种**：`checks/judgement.py` 把状态与原因分开，`measurement_only`（Profile 没写 criteria）、`blocked`（检查没跑成）、`nothing_judged`（什么判定都没有）在报告摘要里以 `verdict_reason` 一行给出，JSON schema `1.0` 不变。
- **`criteria_applied` 同时说明"没配什么"**：除实际生效的 criteria 外，`not_configured` 列出该规则 criteria schema 里 Profile 未配置的维度，用来区分"判过并通过"与"根本没要求"。
- **退出码是契约**：只要有一条本该执行的 check 没执行（blocked / failed / unsupported），退出码就是 `3`——即使其余检查都通过。`not_applicable` 不算缺口（规则本身不适用于这个文件）。

## 5. 错误模型

| 层 | 异常类型 | 触发条件 | 上层处理 |
| --- | --- | --- | --- |
| 参数 | `InspectionError` | 缺 `--profile`、Profile 文件不存在、输入目录不存在 | 打印一行错误，退出码 `2` |
| Profile | `ProfileError` / `UnknownRuleError` / `RuleError` | YAML 非法、schema 不符、未知 rule_id、criteria 类型错 | 退出码 `2`，不处理任何视频 |
| 工具链 | `ToolchainError` | 配置缺失、字段非法、路径不存在 | 退出码 `2` |
| 探测 | `ProbeError`（`ProbeTimeoutError` / `ProbeExecutionError` / `ProbeOutputError`） | 文件不存在、进程启动失败、超时、输出无法解析 | 该 asset 记 `failed`，继续下一个文件 |
| 分析 | `VideoAnalysisError` / `VideoAnalysisTimeoutError` | FFmpeg 失败或超时 | 依赖它的 check 记 `failed`，不阻断其他 check |

约定：**单个 asset 或单条规则失败永不中断整轮**；结束时在 `run_report.json` 的 `coverage` 与退出码里如实体现。

## 6. 路径与配置约定

- 所有仓库级路径集中在 `paths.py`，由 `Path(__file__).resolve().parents[2]` 推导出仓库根，因此**与调用时的工作目录无关**。
- 该设计意味着 CLI 必须**在仓库内运行**（检出目录或 editable 安装）；若把包以普通方式装进 site-packages，`PROJECT_ROOT` 会指向 site-packages，`profiles/` 与 `data/` 将不可见。
- 配置分三类：`profiles/*.yaml`（入库，规则与阈值）、`config/toolchain.example.json`（入库，模板）、`config/toolchain.local.json`（不入库，含本机路径）。
- 实验脚本同样不使用绝对路径：FFmpeg 以仓库根为工作目录，输入输出按仓库相对路径传入，报告里记录的也是相对路径。

## 7. 测试策略

- `tests/` 分三类：`tests/` 顶层的单元与命令契约用例、`tests/integration/` 的真实工具链用例、`tests/contract/` 的共享 fixtures。共 357 个用例：`probe` 字段归一化与异常分支、`scanner` 扩展名与目录校验、`video_analyzer` 事件解析，`inspect` / `profile validate` 的命令契约、报告对象与 JSON Schema 契约（含 `effective_config_snapshot` 作为哈希原像的自洽性）、check / asset / run 三级判定与多区间归并、loader 从 Registry schema 派生的事件规则交叉校验、Profile 迁移 parity，以及发布卫生检查。
- 单元与命令契约层的外部进程一律 monkeypatch，测试**不需要真实 FFmpeg**，因此可在任意 CI 机器上跑完整套件。`inspect` 的这类端到端用例用固定探测/分析结果替代 FFmpeg，验证的是命令契约——退出码 `0/1/2/3`、Profile 是唯一规则来源、事件规则只测量、报告 JSON 可往返。
- `tests/integration/` 是补充而非替代：它们以 `python -m media_quality_lab` 启动**真实独立进程**，用真实 FFmpeg 编码出的小样本跑完整链路，缺工具链时整体 skip。
  - `test_cli_process_exit_codes.py`：进程退出码矩阵。进程内调用 `main(argv)` 只能证明函数返回值，进程退出码由解释器决定，二者不是一回事，所以这里断言的是 `returncode`；其中"报告写入失败"用只读目标目录触发，"输入目录不存在"覆盖 `scan_videos` 的 `FileNotFoundError` 到 `2` 的映射。
  - `test_cli_inspect_profiles.py`：证明 Profile 决定执行行为，而不只是被读取。规则缺席则连 skipped 检查都不该出现；只改 `severity_override` 时测量值必须逐字节相同而判定改变；Profile 省略的参数必须取 Registry 里评审过的默认值，并写进 `effective_config_snapshot`。
- `pyproject.toml` 中 `pythonpath = ["src"]`，无需安装即可 `pytest`；`--basetemp=.pytest_tmp` 把临时目录留在仓库内（已被 `.gitignore` 忽略），规避 Windows 上系统临时目录符号链接清理失败的问题。

### 7.1 发布卫生

Markdown 用编辑器参与写作时，可能被回写头部 YAML 元数据（`AIGC` / `ContentProducer` / `PropagateID` 等）和尾部"内容由 AI 生成"声明。这类内容属于编辑器，不属于仓库，混进提交后会被下游反复复制。

- `scripts/check_publication_metadata.py` 是唯一实现，CI 的 `publication-hygiene` job 与本地 `.pre-commit-config.yaml` 调用同一个脚本，不存在两套规则。
- 判定的是**形状**而非话题：头部出现 `aigc` 字段，或两个以上编辑器专属字段成块出现，才算；正文里讨论 AIGC 不算。BOM、CRLF、大小写、全角冒号、Markdown 强调符号都不影响判定。
- `tests/test_check_publication_metadata.py` 同时覆盖"漏放"和"误报"两个方向，并额外断言仓库当前文档通过该检查。

## 8. 扩展指引

- **加一条规则**：在 `checks/` 里实现测量与判定 → 在 `rules/registry.py` 登记 rule_id、默认参数、依赖的测量值、默认 severity 与所需执行能力 → 在 `profiles/default.yaml` 显式列出并给 criteria / severity → 补测试。跳过 Registry 的 rule_id 会在 `profile validate` 阶段直接报 `UnknownRuleError`。
- **加一种视频扩展名**：改 `core/scanner.py` 的 `VIDEO_EXTENSIONS`；若同时属于"允许上传格式"，还要改 Profile 里 `file.allowed_extension` 的 `allowed_extensions`（两者语义不同，不要混用）。
- **加一个实验指标**：在 `ladder/export.py` 的 `run_metric` / `evaluate_sample` 增加一档滤镜调用与校验分支（`scripts/run_quality_ladder.py` 只是转调 CLI 的向后兼容入口，不在那里写逻辑），并在 `scripts/plot_quality_ladder.py` 的强校验中登记新指标的 `*_status` 与帧数要求，否则绘图阶段会把不完整数据当有效结果。
