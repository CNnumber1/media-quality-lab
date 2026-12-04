# 规则注册表（Rule Registry）设计说明

本文件说明 `src/media_quality_lab/rules/registry.py` 的语义约定。规则注册表是**测量语义的唯一来源**：一条规则需要什么参数、默认值是多少、产生哪些指标、缺什么条件就无法测量，都只能在这里定义。Profile 只负责"这次跑哪些规则、覆盖哪些阈值"，不定义语义。

## 1. 为什么要独立于 Profile 与 Analyzer

默认参数若藏在 Analyzer 的函数签名或 `config/quality_rules.json` 之外的地方，会出现最坏的可追溯性问题：Profile 文本没变、`effective_config_sha256` 也没变，但检测结果变了，报告无法自证。因此：

- 影响测量行为的默认参数必须**冻结在 Registry**，并随 `resolved_checks` 进入有效配置 Hash；
- Profile 只保存作者显式写下的覆盖值（`declared_params`），用于区分"显式配置"与"采用默认值"；
- `registry_digest` 是 Registry 全文的 canonical hash，纳入 effective config 身份，Registry 改动必然改变报告身份。

## 2. 两个容易混淆的字段：Runtime Prerequisites 与 Check Dependencies

早期实现把两者混成一个 `prerequisites` 字段，导致 `video.black_screen` 之类规则写成"依赖 `file.video_stream_required` 这条规则"，从而让 Profile 必须额外写一条与之无关的检查才能通过校验。这是错误建模。现拆为两个字段，语义互斥：

| 字段 | 回答的问题 | 缺失时的正确反应 | 是否进入 Profile 校验 |
| --- | --- | --- | --- |
| `runtime_prerequisites` | 这条规则在**运行时**需要哪些媒体能力？ | 该 check 记 `not_applicable` / `blocked` / `unsupported`，或让任务在更上层被判为 `blocked`；**不得**伪造成 PASS | 否。Profile 只跑一条事件规则是合法用法（调试单规则） |
| `check_dependencies` | 这条规则的**判定结果**是否消费另一条规则的输出？ | Profile 未纳入被依赖规则时，加载期即报语义错误 | 是，强校验 |

判定口径很简单：**去掉另一条规则还能不能测出这条规则的指标？** 能，就是 runtime prerequisite（例如有没有视频流、这个 ffmpeg 构建有没有 `blackdetect` 滤镜）；不能，才是 check dependency（例如"综合评分"消费"清晰度分"）。当前 18 条 implemented 规则（8 条文件与视频判定、3 条视频事件测量、6 条音频测量、1 条音视频时序）全部只有 runtime prerequisites，没有任何 check dependency，该字段为后续阶段预留。

### 2.1 runtime_prerequisites 的取值

封闭词表，拼错在 import 期就报错，避免"声明了却没人检查"的静默弱化：

| 取值 | 含义 |
| --- | --- |
| `probe_result` | FFprobe 返回了可解析的流布局 |
| `video_stream` | 存在可解码的视频流 |
| `audio_stream` | 存在可解码的音频流 |
| `frame_sampling` | 需要逐帧访问（如清晰度抽样） |
| `ffmpeg_filter:<name>` | 本构建存在指定 ffmpeg 滤镜，如 `ffmpeg_filter:blackdetect` |

### 2.2 check_dependencies 的约束

- 必须是本 Registry 已实现的 `rule_id`，指向未实现规则会让所有使用该规则的 Profile 无法构建，因此构造 Registry 时报错；
- 不允许自依赖；
- 加载期校验：Profile 若未纳入被依赖规则，`ProfileError`，不做静默降级。

### 2.3 为什么不做运行时告警

不引入 warning 级别：默认用户不看 warning，而"Profile 少写一条规则"与"素材缺音轨"是两类不同性质的问题——前者是配置错误，后者是素材事实。把两者都塞进同一个告警通道，最终结果是没人区分。

### 2.4 measurement_caveats：测量成立的前提

`runtime_prerequisites` 回答"这台机器能不能测"，`measurement_caveats` 回答"这个数在什么输入上才算数"。后者不是可安装的能力，装什么软件都补不上——输入不是它假设的样子，数字就没有解释力。因此单列为封闭词表，并在 `RuleDescriptor.summary` 里写清人话版本：

| 取值 | 含义 | 当前使用方 |
| --- | --- | --- |
| `pcm_source` | 指标统计"恰好落在满量程的采样点数量"，该总体只在解码样本等于原始样本时存在；有损重建后总体瓦解，比值退化为 `1 / sample_count` | `audio.clipping`（`clipping_ratio`、`flat_factor`） |

`audio.clipping` 标注 `pcm_source` 是对 G16 的处理：短剧交付链一律有损，该指标在有损容器上不可用，这不是"阈值待定"而是"指标失效"。标注只声明前提，不改变 Profile 测什么、不新增业务阈值；`audio.true_peak` 在有损容器上仍可测量（真削顶 +0.7 dBTP、仅过载 +3.6 dBTP），故不带该标注。证据与复现见 `docs/calibration/event_boundary_measurements.md` §6，未闭合的残余（有损链缺少削波判定替代）保持在 `docs/characterization/known_gaps.md` G16。

## 3. 与 S1-6 的边界

Registry 只声明依赖关系与所需能力，不在本阶段建设通用依赖引擎。多事件 Finding 归并、severity 聚合、完整质量准出策略属于 S1-6；运行时能力探测在 Runner 适配层实现，探测结果落到每个 check 的 `status` 上。

S1-6 的工程骨架已落地（`checks/judgement.py` 的三级判定与判定原因、`checks/interval_aggregation.py` 的同维度多区间归并、loader 从 `criteria_schema` 派生的事件规则交叉校验）。**业务阈值仍由业务方在 Profile 里给出**：默认 Profile 的事件规则与音频规则 `criteria` 依旧是 `{}`，Registry 不替业务方发明数值，也不会因为代码具备判定能力就改动 `effective_config_sha256`。两处阈值已决定**暂缓标定，待真实数据集给出分布后再定**，范围与恢复入口见 `docs/acceptance/s1-6.md`（事件规则）与 `docs/acceptance/s1-5.md`（音频规则）。

## 4. 修改 Registry 的检查清单

1. 新增规则：`RuleDescriptor` 填 `rule_id`（必须带命名空间）、`category`、`summary`、`params_schema` + `default_params`（schema 声明了的参数必须有默认值，否则加载期报错）、`criteria_schema`、`produces_metrics`、`runtime_prerequisites`、`default_severity`。
2. 改默认值：视为**语义变更**，会移动 `registry_digest` 与所有报告的 `effective_config_sha256`，提交信息里要写明理由。
3. 改 runtime prerequisites：确认 Runner 侧有对应探测实现，避免声明了没人检查的能力。
4. 新增 `measurement_caveats`：先确认该前提确实只由输入决定（装软件补不回来的才算），再往 `MEASUREMENT_CAVEATS` 词表里加 token 并在 `summary` 写清人话解释；只标注受影响的规则，不做全局标注。
5. 跑全量测试与 `ruff check`；`tests/contract/test_rule_registry.py` 会校验词表、依赖合法性、caveat 词表封闭性与 digest 稳定性。`tests/test_default_profile_migration.py` 冻结了 `registry_digest` 与 `effective_config_sha256`，改动后按该文件注释口径更新，并在提交信息里说明是否升 `profile_version`。
