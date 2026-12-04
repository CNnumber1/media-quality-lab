# 项目一（S1）工程收口记录

本文件不新增任何验收结论，只做三件事：把 S1 各阶段**已经拿到的证据**归位、把**尚未闭合的项**挑明、把**不属于工程侧的决定**交出去。写在 2026-12-04，最后更新于 `b62daad`。

**发布状态（`b62daad`）**：`v0.4-stage4` 已作为**工程交付快照**打 annotated tag 并推送（tag object `42eda55` → `b62daad`），tag message 逐条列出本文件 §1 的"未 CLOSED"项与 G18 / G16 / G15 的未决语义。该标签**不构成业务验收**；业务收口要等 `docs/decisions/v0.4-stage4_business_decisions.md` 逐项裁决、`profile_version` 升 `1.3.0` 并重录基线后单独记录，不复用该标签含义。

一句话结论：**工程侧能闭合的都闭合了；S1-5 与 S1-6 仍不能以"业务验收通过"关闭，缺的是业务阈值与三个语义决策，不是代码。**

## 1. 阶段状态

| 阶段 | 主题 | 状态 | 依据 |
| --- | --- | --- | --- |
| S1-3 | Profile 成为唯一规则来源 | **CLOSED** | `s1-3.md`，换 Profile 即换行为，旧配置无执行路径 |
| S1-4 | 报告成为可自证的对象 | **CLOSED**（2026-12-03） | `s1-4.md` §1，CSV 通道退役、快照可重算 |
| S1-5 | 音频测量链接入 | 测量链交付，**未 CLOSED** | `s1-5.md` §1、§6、§8 |
| S1-6 | 视频事件判定骨架 | 骨架 + G19 修复交付，**未 CLOSED** | `s1-6.md` §1、§9、§10 |
| S1-7 | CI 跑真实媒体 + 工具链基线 | 工程交付，**远端首跑已绿** | `s1-7.md` §5（Run #20 / `77296d9`）、§7 |

两个"未 CLOSED"都不是进度问题，是口径问题：`profiles/default.yaml` 里 `video.black_screen` / `video.freeze` / `video.blur` 与全部音频规则的 `criteria` 仍为空，18 条规则只测量、不判定。

## 2. 本轮闭合的缺陷：G19

`G19`（EOF 处仍未闭合的事件不进累计时长）在 `2876c47` 从分析层修掉：

- 分析器读 FFmpeg 输入头的 `Duration:`，对没有结束时间的探测区间在媒体时长处闭合，并给每个事件标 `end_source = detector | media_eof`；
- 规则层把 EOF 闭合区间当作正常可测区间，`details.end_source` 与 `details.media_eof_events` 保留来源；
- `Duration: N/A` 时不编造测量值，继续保持未闭合、不判定。

证据：`pytest -q` 405 passed、`pytest -m integration -q` 38 passed、`ruff check .` 通过、`check_publication_metadata.py` 17 篇 clean；端到端用例 `tests/integration/test_eof_event_criteria.py` 证明 EOF 黑屏 1.5 s 会产出 finding 并让 run 失败，0.4 s 的 EOF 与内部闭合区间都不触发。

这是**测量缺陷的闭合，不是阈值的闭合**：`max_total_seconds` 依然没有值，G19 修好只意味着这条规则从此有了可信输入。

## 3. 三个工程缺口的处置

三项都写清楚了修法，也都明确写着"不在 S1-5/S1-6 顺手改"，因为没有一项是纯阈值问题。

| 缺口 | 事实 | 两种修法 | 影响面 |
| --- | --- | --- | --- |
| **G16**（已按 ① 落地，见下） | `clipping_ratio` / `flat_factor` 取自 `astats` 的 `Peak count`，有损重建后该群体不存在：同一削顶信号在 WAV 里 0.2677，在 AAC 里 7e-06（= 1/N），与"仅仅过载"不可区分 | ① 在规则注册表标注"仅对 PCM 输入有效"；② 用 `true_peak` 规则替代削波规则 | ②会改变 Profile 测什么；两者都会动 Registry 语义，因此都改 `registry_digest` 与 `profile_version` |
| **G17**（已按 ① 落地，见下） | `black_screen.params.min_candidate_duration_seconds: 2.0` 在本工具链上完全无效（`blackdetect` 的 `d` 不过滤短段），而 `freezedetect` 的同名 `d` 是闭区间下限 | ① 在 checks 层自己过滤并写明；② 停止暴露该参数 | ①会改变黑屏 `event_count` 语义（0.03 s 闪黑不再计数），并连带影响现有 EOF fixture 的期望值 |
| **G18** | 全片静音被归类为 `leading`，没有 `whole`；只约束 `max_trailing_seconds` 的 Profile 会放过一个没有声音的资产。1.2.0 基线在 KoNViD-1k 200 条上实测命中 2 条（1%），两条的 `fail` 都只来自分辨率/码率，**没有任何 finding 来自无声**（`s1-6.md` §11.6） | 加 `whole` 位置，并把"位置分类"与"criteria 匹配"拆开；再决定该区间计入一个上限、两个上限，还是专用上限 | 位置枚举、报告 schema、哪些规则触发；**且"全片无声是否违规"本身是业务问题** |

**G16 已按 ① 落地**：`RuleDescriptor` 新增 `measurement_caveats` 字段，`audio.clipping` 声明 `pcm_source`，`profile validate` 输出 `assumes: pcm_source`（说明见 `docs/rules-registry.md` §2.4）。要点是**这一步闭合的是"读数方式"，不是"盲区"**：

- 变的是契约：`registry_digest` 由 `4bf3bff7…` 变为 `6141de80…`，`effective_config_sha256` 由 `4f23d7a6…` 变为 `81500ded…`；`profile_version` 保持 `1.1.0`，因为 Profile 的规则集合与阈值都没动，改的只是"这条规则承认自己有前提"。
- 不变的是能力：有损素材上的 `clipping_ratio` 仍是 `1 / sample_count`，**交付容器上的削波依然测不出来**。因此 ① 不解除"不能据此判定未削波"的禁令，也不构成 ② 的替代。
- 未做 ② 的理由：它改变 Profile 测什么，且要先定"用什么代表削波"（`true_peak` / `sample_peak` / 新过载规则），属业务侧口径决策。`true_peak` 在 AAC 上可测（真削顶 +0.7 dBTP，仅过载 +3.6 dBTP），选项保持敞开。

**G17 已按 ① 落地**：`checks/event_checks.py` 在测量、计数、判定之前丢弃时长不足 `min_candidate_duration_seconds` 的事件，容差 `1e-3` 仅用于吸收检测器边界的四舍五入。这一步闭合的是"参数是否被当真"，不是阈值：

- 变的是口径：黑屏 `event_count` 不再等于 `blackdetect` 的原始条数，`event_count` 的 details 里同时给出 `detected_events`、`sub_threshold_events` 与实际生效的 `min_candidate_duration_seconds`，差额是记录在案的而不是推断出来的。`profile_version` 由 `1.1.0` 升到 `1.2.0`，`profile_sha256` 由 `493b21c7…` 变为 `ac915e79…`；`registry_digest` 与 `effective_config_sha256` 不变，因为 Registry 与 Profile 的规则集合、阈值都没动。
- 不变的是检测器：`blackdetect` 仍然吐出每一个短段，滤波发生在检测之后而非检测之内；`freezedetect` 的 `d` 本身有效，检查层的过滤只是让同名字段在两处含义一致。
- 由此产生的可比性边界：同一个资产在 1.1.0 与 1.2.0 上可能得到不同的黑屏事件数与累计时长，**旧 run 必须重跑，不能直接比较**。`criteria` 仍为 `{}`，因为"短于 2 s 不算黑屏"是迁移来的分析器默认值，不是业务方批过的阈值。
- **已重跑（2026-12-04）**：KoNViD-1k 200 条按 1.2.0 重录，run `konvid1k_s1_baseline_v1_2_0`。摘要层（资产数、checks 计划/完成/不适用、finding 三级计数）与 1.1.0 逐项相同；数值差异只有两处——`video.black_screen.event_count` 由 38 段（6 个资产）变为 0（`detected_events: 38`、`sub_threshold_events: 38`），`video.freeze` 由未闭合事件变为 1 段 8.0 s 的 EOF 闭合区间。其余全部指标逐值相同。记录与复现见 `s1-6.md` §11。

结论放在这里：**G17 已落地（工程可批的决策，选了 ①），G18 必须业务先给语义；G16 的规则注册表标注已完成，但它不闭合有损链路的削波判定。** 在此之前，任何依赖 trailing 静音或削波比例的 Profile 都应视为对相应缺陷盲。

## 4. 交出去的清单

以下不再是工程待办，而是外部输入：

1. **视频事件阈值**：黑屏单段/累计、冻结单段/累计、模糊分数上限。分布事实已在 `s1-6.md` §9 / §11（KoNViD-1k 200 条，按 1.2.0 口径重录），但分布不是阈值。顺带一个必须先回答的耦合问题：当前 floor `2.0 s` 高于本集全部自然黑屏段（最长 0.77 s），floor 与单段上限必须一起定，否则上限永远不会被触发。
2. **音频阈值**：响度目标与容差（必须成对给）、峰值上限、静音单段/累计/次数。
3. **G18 的业务语义**：全片无声算不算违规、算在哪一类。
4. **G17 的方案选择**：见 §3 表格，需一句话拍板。G16 已按 ① 落地，但 ② 仍待业务定口径（用什么代表削波）。

## 5. 不可声明清单

为了避免后续把工程语言读成验收语言，明确列出当前**不能**说的话：

- 不能说"阈值已确定"——`criteria` 全空，18 条规则只测量；
- 不能说"S1-5 / S1-6 已验收通过"——工程闭合与业务闭合是两件事；
- 不能说"CI 已证明媒体链路可用"扩写成普遍结论——可以说的只是 `media-integration` 在远端真实跑通了一次（Run #20 / `77296d9`，7 个 job 全绿，`integration-report` 零 skip），覆盖范围仅限 **Linux + apt 版 FFmpeg**；Windows 侧真实媒体仍无任何自动化证据。G16 之后的 Run #21（`d8b1611`）、#22（`746c3ec`）、#23（`0428ba2`）、#24（`19ea812`）同样全绿，但它们只证明"改动没有破坏 CI"，不扩大这条覆盖范围，也不能读成"历史所有运行都通过"（Run #19 / `33990ce` 是 Failure，红在 `pip install -e .`）；
- 不能把 `execution: partial` 读成失败——它是"部分规则前提不成立"（如无音轨资产的 67 条 `not_applicable`）。

## 6. 下一步最小动作

1. ~~在 GitHub Actions 页面确认 `2876c47` 的 `media-integration` job 结论，回填 `s1-7.md` §5；~~ **已完成（2026-12-04）**：`77296d9` 的 Run #20 全绿；
2. ~~G16 选方案~~ **已完成（2026-12-04）**：registry 新增 `measurement_caveats`，`audio.clipping` 标注 `pcm_source`；~~下一步就 G17 选方案~~ **已完成（2026-12-04）**：G17 选 ①，检查层执行 `min_candidate_duration_seconds`，`profile_version` 随之到 `1.2.0`（`0428ba2`，远端 Run #23 全绿）；
3. ~~把 1.2.0 口径的基线补齐~~ **已完成（2026-12-04）**：KoNViD-1k 200 条按 1.2.0 重录，数字差异只在事件层，`s1-6.md` §11；
4. G18 拿到业务语义后再动位置枚举；
5. 阈值到位时在 `1.2.0` 之上递增发布 `1.3.0`（`1.2.0` 已被 G17 的测量口径修正占用），旧 run 与新 run 因 `effective_config_sha256` 与 `profile_version` 不同而不可逐字节比较，这一点在 `s1-5.md` §2.4 已写明。
