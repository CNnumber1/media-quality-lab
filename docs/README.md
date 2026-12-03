# 文档索引

Media Quality Lab 的详细说明按主题拆分在本目录，`README.md` 只保留定位、核心能力、快速开始与实测结论。

| 文档 | 内容 | 适合谁 |
| --- | --- | --- |
| [architecture.md](architecture.md) | 包结构与分层、模块职责、依赖方向、数据流、错误模型、路径与配置约定、测试策略 | 要读懂或改造代码的人 |
| [usage.md](usage.md) | 环境安装、工具链配置、`inspect` 命令与退出码、Profile 规则表、`run_report.json` 字段、排错 | 要把工具跑起来的人 |
| [quality-experiment.md](quality-experiment.md) | HEVC 码率梯度实验设计、指标口径、四档实测结果与结论、实验局限 | 关心"码率—质量"数据的人 |
| [reproduction.md](reproduction.md) | 从零复现实验的完整步骤、校验点、产物清单与常见失败处置 | 要重跑实验或换素材的人 |
| [rules-registry.md](rules-registry.md) | 规则注册表语义：默认参数归属、Registry digest、Runtime Prerequisites 与 Check Dependencies 的区别 | 要加规则或改默认值的人 |
| [acceptance/s1-3.md](acceptance/s1-3.md) | S1-3 阶段验收记录：退出码矩阵、Profile 决定行为的证据、发布卫生、交给 S1-4 的接口 | 要核对"这一阶段凭什么算做完"的人 |
| [acceptance/s1-4.md](acceptance/s1-4.md) | S1-4 关闭记录：CSV reporter 退役、strict run summary、配置快照成为哈希原像 | 要核对报告口径与退出码证据的人 |
| [acceptance/s1-5.md](acceptance/s1-5.md) | S1-5 阶段记录：六条音频规则与音视频时长差接入、测量链与真实素材证据、音频阈值为何同样留空 | 要核对"音频为什么只测不判""响度怎么量的"的人 |
| [acceptance/s1-6.md](acceptance/s1-6.md) | S1-6 阶段记录：判定骨架已交付的范围与证据、业务阈值为何留空、数据集到位后的标定入口 | 要核对"事件规则为什么只测不判""阈值凭什么这么定"的人 |
| [acceptance/s1-7.md](acceptance/s1-7.md) | S1-7 阶段记录：CI 首个真实媒体 job、skip 门禁的两个方向验证、契约测试锁住的承重结构 | 要核对"CI 到底有没有跑真实素材"的人 |
| [acceptance/s1-closeout.md](acceptance/s1-closeout.md) | S1 工程收口记录：各阶段真实状态、G19 闭合证据、G16/G17/G18 两个方案与影响面、交出去的清单与不可声明清单 | 要把项目一结项、或想确认"现在究竟能说什么"的人 |
| [calibration/event_boundary_measurements.md](calibration/event_boundary_measurements.md) | 事件与音频指标的边界实测：23 个构造样本的 ground truth 与真机读数、五条硬结论、四条实现缺口（G16–G19） | 要核对"阈值卡在边界上会报什么""这一项指标到底能不能用"的人 |
| [migration/quality_rules_json_to_profile.md](migration/quality_rules_json_to_profile.md) | 旧 `config/quality_rules.json` 到 `profiles/default.yaml` 的逐字段对照、被丢弃字段的理由、行为等价性验证方法 | 要弄清"配置为什么长这样"的人 |
| [characterization/README.md](characterization/README.md) | 旧批量流程的 baseline 快照与已知缺口归档（S1-3.3 已退场，仅作历史依据） | 想弄清当前 Report 模型设计动机的人 |

## 推荐阅读顺序

1. 只想跑通体检：`README.md` 的「快速开始」→ [usage.md](usage.md)。
2. 想改代码或加规则：[architecture.md](architecture.md) → `tests/` 下的对应用例。
3. 想核对某阶段的验收口径：[acceptance/s1-3.md](acceptance/s1-3.md)。
4. 想复现或扩展码率实验：[quality-experiment.md](quality-experiment.md) → [reproduction.md](reproduction.md)。
5. 想问"这条阈值凭什么这么定"：[migration/quality_rules_json_to_profile.md](migration/quality_rules_json_to_profile.md) → [rules-registry.md](rules-registry.md)。

## 文档约定

- 命令默认在**仓库根目录**用 PowerShell 执行，解释器路径统一写作 `.venv\Scripts\python.exe`。
- 路径示例一律使用仓库相对路径（如 `data/input/`），不出现本机绝对路径。
- 涉及 FFmpeg 能力的说明，均以 `ffmpeg -hide_banner -filters` / `-encoders` 可验证为准。
- 涉及**具体数值**的实测结论，必须同时说明是在哪条构建上测的。已声明的构建写在
  `config/ffmpeg-baseline.json`（CI 一条、本机测量一条），CI 用
  `scripts/install_pinned_ffmpeg.py` 安装并按 SHA-256 校验，用
  `scripts/verify_toolchain_baseline.py --strict` 拒绝未声明构建。未声明的构建视为未验证，
  换构建要重测，不能沿用旧数字。
