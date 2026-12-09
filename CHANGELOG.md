# CHANGELOG

本文件按**阶段**记录 Media Quality Lab 的迭代过程。每个阶段完成后，在该阶段的收尾提交上打标签 `v<版本号>-stage<n>`（当前为 `v0.1-stage1`），归档包与标签一一对应，便于回看任意阶段的状态。

约定：
- 只记录"阶段级"变化，不逐条罗列日常小修；细节以该阶段的提交记录与对应报告为准。
- "验证数据"一栏只写实际跑出来的结果，不写预期值。
- 新阶段在文件顶部追加，旧阶段内容不修改。

---

## [unreleased] - 2026-12-09

**阶段主题**：定量证据补齐。既有 `hevc_ladder_v1` 只能回答"质量随码率怎么变"，回答不了"HEVC 相对 AVC 到底省多少码率、值不值得多花编码时间"——因为它是单母版、单编码器、4 个点。本阶段新增双编码器 RD 基准：6 段真实短视频 × 4 档码率 × 2 编码器 = 48 个数据点，并明确标出哪一列数字不可引用。同时补上"这些数字凭什么信"的复核闭环：元数据类换 ffprobe 路径重算，感知类切证据交人复核，阈值影响面单独可算。本阶段以标签 `v0.5-evidence` 标记该工程状态；该标签只声明证据层的完成度，不声明任何业务裁决完成。

### 1. 本阶段做了什么

| 变更项 | 前 | 后 |
| --- | --- | --- |
| 定量证据 | 1 母版 × 1 编码器 × 4 档 = 4 点 | 追加 6 序列 × 2 编码器 × 4 档 = 48 点 |
| 可比性 | 只能纵向看码率影响 | 可横向算 BD-rate（等质量下的码率差） |
| 指标体系 | PSNR / SSIM / VMAF 均照报 | 三指标照报，但标注 SSIM 的 BD-rate 在本设定下失效、不可引用 |
| 报告可信度 | 重跑一致即算可信 | 元数据类换 ffprobe 路径独立重算：800/800 判定一致、值级 0 真分歧；感知类证据包与人工工作单就绪 |
| 阈值影响面 | 阈值空着，定值影响多大没人知道 | 每个数值阈值可扫出"取某值会判掉多少条"，候选值取自观测分位点，不写回 Profile |

- **新增 `scripts/run_codec_rd_benchmark.py`**：`libx264`/`libx265` 平行两遍 ABR 编码 + 三指标测量 + BD-rate 拟合 + 四张图。设计上做了四件事：
  - **幂等**：每点独立落盘 `points/<序列>/<编码器>_<码率>k/point.json`，重跑跳过已成功点；
  - **可分段**：`--time-budget` / `--point-limit` 支持按时间或点数停在上限，长跑不必一次跑完；
  - **清单锁定参数**：`manifest.json` 一旦生成即固定素材与参数，命令行与清单不一致时直接报错拒绝混跑，避免把两套参数的数据悄悄合并；
  - **逐点硬校验**：三指标逐帧数必须等于源帧数，不等则记 `FAILED_VALIDATION` 而不是"少比几帧也当成功"。
- **参考口径写清取舍**：KoNViD-1k 提供的是已被平台压缩的源文件，不是无损母版。用它当参考会让绝对分数偏低，但同一参考下两编码器的相对差值仍然成立。文档第 3 节把这一点写成结论边界，避免后续被当成绝对质量标定引用。
- **同目标码率并非等码率**：两遍 ABR 下 x265 实际码率比 x264 低 8%–11%。因此逐档横比分数无意义，BD-rate 一律用实测视频流码率拟合。文档第 6.1 节显式提示。
- **SSIM 列如实标注失效**：4 档 SSIM 跨度仅 0.016–0.020，BD-rate 的 log 域拟合会把测量抖动放大成几十个百分点，均值 +7.08% 与中位 -4.13% 方向相反。本阶段不改算法，只把证据与原因写清并标"不可引用"，留作后续换口径（MS-SSIM / 固定质量点插值）的输入。
- **新增 `tests/test_codec_rd_benchmark.py`（10 个用例）**：BD-rate 是这份证据里唯一无法靠肉眼复核的数字，因此单独钉住三件事——数学口径（同质量下码率减半必须算出 -50%，码率翻倍必须算出 +100%，两条曲线的码率档位可以不同）、退化输入不静默给数（少于 4 点、质量区间不重叠返 `None`；长度不一致直接抛错而不是悄悄截断）、指标字段取错要暴露（SSIM 缺 `all` 键必须落 `None` 而不是拿别的键凑值），另覆盖 `FAILED_VALIDATION` 点不参与拟合。顺带修掉脚本里 4 处 ruff 问题（未用 `math` 导入、3 处 `zip()` 缺显式 `strict`）。
- **新增 `docs/codec-rd-benchmark.md`**：回答什么、与既有实验的关系矩阵、参考取舍、受控变量、运行方式（含续跑）、结果表、4 条带边界的结论、SSIM 失效分析、8 项局限、可引/不可引的写法示例。
- **README 同步**：新增"编码器 RD 对比"节（逐序列 BD-rate 与三条必读约束）、文档导航、入库边界（`dist.mp4` 与 `codec_rd_v1/passlogs/` 不入库）、已知局限拆分为"单母版实验"与"RD 对比"两段。
- **交叉引用**：`docs/quality-experiment.md` 末尾指向新文档，两份实验的职责边界（纵向 / 横向）不再靠读者猜。
- **`.gitignore` 补两行**：`codec_rd_v1/points/*/*/dist.mp4`（含实际画面的失真样本）与 `codec_rd_v1/passlogs/`（两遍编码统计文件）。原有 `data/experiments/*.mp4` 只覆盖顶层，盖不住子目录。
- **新增 `scripts/independent_recheck.py`**：不复用 `src/` 里任何解析代码，用独立 ffprobe 调用重算分辨率、帧率、码率、音轨存在性，再与 `run_report.json` 逐值、逐判定比对，输出 `recheck.json` / `recheck.md`。它要回答的不是"能不能跑第二遍"，而是"换一条代码路径，结论会不会变"。三件事刻意分开记账：**资产身份**（sha256 + 大小对不上就不许比）、**判定级**（800 条判定是否同结论）、**值级**（1000 个值是否同值），避免一句"一致率 100%"把三个层次糊在一起。
- **精度截断单独记账**：132 项值级差异全部是 `frame_rate` 的 3 位小数保存（报告 `23.976` vs 重算完整值），差值小于一个最小刻度。既不并入"一致"（会掩盖报告契约缺口），也不算"分歧"（会虚报问题），单列一类并在文档点名。
- **新增 `scripts/build_perception_evidence_pack.py`**：黑屏 / 冻结 / 静音这类规则没法用"换算法重算"复核——换个实现得到的是另一种口径，差异分不清是 bug 还是定义不同。改为切证据：按报告里的精确区间抽首尾帧与波形，输出 `cases.csv`（`human_verdict` / `human_note` 留空）、`evidence.md` 逐案例页、`pack.json`。视频事件额外算区间首尾帧 PSNR 作为客观辅助（`a087` 冻结案例 53.76 dB），但明确写"这不是判定"。
- **新增 `scripts/score_evidence_review.py`**：把人工填的结论按 `rule_id` 汇总成确认率 + 95% Wilson 区间。`UNCERTAIN` 与空白不进分母；一条已定论记录都没有时输出"无法计算确认率"而不是给 0%——空样本不能当成结论。
- **新增 `scripts/threshold_sensitivity.py`**：阈值仍归业务方，但"取某值会判掉多少条"可以由工具算。候选值取自观测分布分位点（默认 21 点），输出 `sensitivity.json` / `sensitivity.md`。三处显式设限：不输出建议值、不写回 Profile、`below` 阈值高于观测最大值这类全量不合格的边界要写进表里。
- **新增 `docs/review/independent-review.md`**：两层复核的口径、数字、证据包状态、**不在复核范围内的项**（阈值合理性、感知类主观判定、RD 实验参考口径），以及可引用 / 不可引用表述各一组。
- **新增 39 个用例**：`tests/test_perception_evidence_pack.py`、`tests/test_score_evidence_review.py`（合计 25）、`tests/test_threshold_sensitivity.py`（14），钉住案例选取顺序与去重、PSNR `inf` 解析、Wilson 区间数学口径、`below`/`above` 严格比较、缺测量不计分母、Markdown 不出现"建议阈值"。
- **新增 `export-ladder` 子命令，码率阶梯从"一次性脚本"变成可复用命令**：原来 `scripts/run_quality_ladder.py` 是 578 行的独立脚本，逻辑只能整段跑、结果只能整段看。现在测量逻辑搬到包内 `ladder/export.py`，CLI 只负责参数与退出码：`--manifest` / `--reference` / `--output` / `--model` / `--expected-frames` 全部可覆盖默认值。旧脚本名保留为**向后兼容 wrapper**，内部转调同一条命令，参数不变——避免 README、旧笔记和肌肉记忆三方漂移。新增两层输出：`quality_ladder_report.{json,csv}` 保留每档逐帧证据路径，`ladder_summary.json` 只留 target / 实测码率 + 三项指标 + `measurement_status`（`MEASURED` / `PARTIAL`），供下游播放与选档模拟直接消费。**仍然不发明阈值**：summary 里没有任何 pass / fail / verdict / acceptable 字段，失败档保留并标 `PARTIAL` 而不是删掉。退出码分三档：`0` 全成功、`1` 有档失败、`2` 请求无法执行（不写任何文件、不覆盖任何文件）。
- **新增 `tests/test_cli_export_ladder.py`（16 个用例）**：钉住命令契约而不是滤镜数学——母版 / 清单缺失、清单为空、输出目录非空都必须退 `2` 且不写盘；全成功 `0`、一档失败仍 `1`；`format_ladder()` 必须把 target 码率与实测码率分开显示、缺失指标落 `n/a`、失败档不消失；`build_ladder_summary()` 断言 **不存在** `pass` / `fail` / `verdict` / `acceptable` / `threshold_met` 之类判定字段。
- **新增 `export-contract` 子命令，已测的 RD 点变成可交付物**：`export-ladder` 解决的是"怎么测"，但测完的数字仍然只是本仓库内部的文件，别的系统要消费就得自己解析 CSV、自己对字段。`commands/export_contract.py` 把 `codec_rd_points.csv` 聚合成版本化契约 `ladder_contract.json`：`contract_version` / `producer` / `source`（含点表 sha256）/ `scope` / `quality_metrics` / `points` / `caveats`，每个 `(codec, target_bitrate_kbps)` 一行，给实测码率、实测/目标比、VMAF 均值与跨序列最差帧、PSNR、SSIM 与逐序列明细。三条边界写死在代码里：**只读 SUCCESS 行**（跳过行进 `caveats`，不静默丢弃也不补猜）、**空值不当 0**（缺值跳过）、**不发明判据**（契约里没有阈值、没有 pass/fail、"推荐码率"属于消费方）。该命令不测量、不解码、不调 FFmpeg，可安全放进打包或 CI。退出码：`0` 写入、`1` 无可用点、`2` 请求无法执行。
- **新增 `tests/test_export_contract.py`（9 个用例）**：钉住跨序列聚合口径（最差帧取 min 而非均值）、非 SUCCESS 行跳过并记录、空数值跳过而不是读成 0、缺必需列报错、未 `--force` 不覆盖、无可用点不写文件、表缺失报错，以及契约文本里不出现任何判定词。
- **README 同步**：新增"结果可信度：两层复核"节（两层手段对照表、复核数字、为什么感知类不用重算充数）与"重跑码率阶梯实验（`export-ladder`）"节（会真解码、默认路径、产出、退出码、旧入口说明）；核心能力表补复核三行与 `ladder_summary.json`；目录结构补 `export-ladder`；文档导航与入库边界同步（复核产物随 `data/output/` 不入库且可按报告重新生成）。

### 2. 验证数据

```
run_codec_rd_benchmark.py（分 3 轮 --time-budget 跑完）  →  预期 48，已落盘 48，成功 48
                                                           三指标帧数与源帧数全部相等（192–240 帧）
run_codec_rd_benchmark.py --report-only（重算）            →  BD-rate 与首轮逐字节一致，exit 0
scripts/independent_recheck.py（200 条资产）               →  身份 200/200 通过；判定 800/800 一致、矛盾 0
                                                             值级 1000 项：868 精确 / 132 精度截断 / 0 真分歧
scripts/build_perception_evidence_pack.py                  →  18 案例（事件 8 / 模糊 10），40 张图，抽图失败 0
scripts/score_evidence_review.py                           →  18 例全部未复核，明确输出"无法计算确认率"
scripts/threshold_sensitivity.py                           →  8/8 阈值可扫，200 条资产，输出 21 点影响面
pytest（含本阶段新增 39 个用例）                            →  476 passed in 20.87s
pytest（追加 export-ladder 的 16 个契约用例后）            →  492 passed in 21.73s
pytest（追加 export-contract 的 9 个契约用例后）           →  501 passed in 21.22s
pytest -q tests/test_cli_export_ladder.py                  →  16 passed
media-quality-lab --help                                   →  列出 profile / inspect / export-ladder / export-contract，exit 0
export-contract（读 codec_rd_points.csv）                   →  48/48 行可用，8 个契约点（2 编码器 × 4 档），
                                                              x264 300/600/1000/1500k 实测 315.6/614.5/1010.7/1506.7 kbps，VMAF 56.58/79.25/90.32/96.20，
                                                              x265 实测 284.1/560.3/928.0/1383.5 kbps，VMAF 66.98/82.31/90.52/95.05，写 ladder_contract.json，exit 0
export-ladder 四档真跑（历史单母版口径）                    →  未复跑（本机 data/reference/ 缺 720p/969 帧母版，不入库）；
                                                              guard rails 全部由单元测试与手工调用验证，未被伪造为"已跑通"
scripts/generate_konvid_ladder.py（6 序列）                →  6 个 FFV1 母版 + 24 档 HEVC 样本 + 6 份单序列 manifest，exit 0
export-ladder（6 序列各跑一次，参考=各自母版）              →  24/24 档 sample_status=SUCCESS，逐帧数 192/200/240 与各自母版相等，exit 0
ruff check src tests scripts examples conftest.py main.py →  All checks passed!
scripts/check_publication_metadata.py                     →  21 Markdown file(s) clean, exit 0
```

结果摘要（x265 相对 x264，负值=更省码率）：

| 指标 | 均值 | 中位数 | 逐序列区间 |
| --- | --- | --- | --- |
| VMAF BD-rate | -15.52% | -16.35% | -28.06% ~ +0.30% |
| PSNR BD-rate | -17.55% | -15.94% | -33.72% ~ -10.49% |
| SSIM BD-rate | +7.08% | -4.13% | 不可引用（见上） |

编码耗时：x264 均值 0.965 s/点，x265 均值 4.893 s/点，约 5.0 倍。

### 3. 阶梯实验换口径并首次真跑（2026-12-09）

历史 `hevc_ladder_v1` 的母版（720p / 30 fps / 969 帧）在本机从未留存，`data/reference/` 是空的，所以 `export-ladder` 自建立起只验证过 guard rails，没有一次真跑。补母版有两条路：拼接循环凑出 969 帧，或按 `codec_rd_v1` 已用的 6 段真实源各自建母版。取后者——拼接转场会让"无损母版"名不副实，且与 RD 实验不同源，横向对照会失效。

| 变更项 | 前 | 后 |
| --- | --- | --- |
| 阶梯参考 | 单份 720p / 30 fps / 969 帧母版（本机缺失） | 6 段 KoNViD 真实序列各自的 FFV1 母版，保留原始分辨率与帧率 |
| 档位 | 1000 / 500 / 250 / 180 kbps | 1500 / 1000 / 600 / 300 kbps（与 `codec_rd_v1` 同档） |
| 与 RD 实验的关系 | 不同源，不可横向对照 | 同一批源，可交叉引用 |
| 真跑状态 | 从未执行 | 24/24 档 `sample_status=SUCCESS` |

- **新增 `scripts/generate_konvid_ladder.py`**：每条序列独立生成 FFV1 母版与四档 `libx265` 两遍 ABR 样本，每序列落一份 `manifest_<stem>.json`（记录参考文件名、帧数、帧率、分辨率），产物已存在即拒绝重跑；FFmpeg 输出写日志文件而非终端缓冲，失败时回显日志尾部而不是被超时打断。
- **修两处会让测量说谎的缺陷**（`src/media_quality_lab/ladder/export.py`）：
  - 指标滤镜把两侧时间轴都按硬编码 30 fps 重建（`setpts=N/(30*TB)`）。参考视频是 25 fps、24 fps 或 `30000/1001` 时，两侧仍会被重采样到同一条 30 fps 时间轴，于是**测量照常返回一个看着合理的分数**，实际比对的帧序已不是一一对应。现改为按参考视频真实帧率重建，并新增 `fps_expression()` 处理分数帧率，非法值（0、负数、空、缺分母）直接抛 `LadderError` 而不是静默取整。
  - PSNR 分支调用时漏传 `reference_path`，首次真跑会以 `TypeError` 中断而不是给出结果。已补齐，并新增用例钉住"三项指标都拿到同一份参考路径"。
- **新增 `tests/test_ladder_export.py`（16 个用例）**：帧率字符串的通过 / 拒绝口径、滤镜图里两条时间轴都按序列帧率重建且不出现 30、`-fps_mode passthrough`、三项指标统一签名、清单声明帧率与参考不符时整轮拒绝且不建报告目录。FFmpeg 边界全部用假实现，断言的是"会跑什么命令"，不解码视频。
- **`.gitignore` 补两行**：`konvid_ladder_v1/*.mp4`（含实际画面的四档样本）与 `konvid_ladder_v1/logs/`（编码过程日志）。逐帧指标日志与报告按既有约定入库。
- **口径变更必须写在前头**：`konvid_ladder_v1` 与历史 `hevc_ladder_v1` 的数字**不可直接对照**——参考分辨率、帧率、档位、素材都不同。能做的是"同一批源上 HEVC 的质量随码率怎么变"，以及与本仓库 `codec_rd_v1` 的 x265 同档点交叉核对。

结果（6 序列 × 4 档，按档聚合；VMAF / PSNR / SSIM 为跨序列均值，末列为 VMAF 逐序列区间）：

| 目标码率 | 实测视频流码率均值 | PSNR (dB) | SSIM | VMAF 均值 | VMAF 区间 |
| --- | --- | --- | --- | --- | --- |
| 1500 kbps | 1383.483 kbps | 42.4533 | 0.978455 | 95.0488 | 86.601 ~ 99.087 |
| 1000 kbps | 927.991 kbps | 40.6284 | 0.970174 | 90.5199 | 80.2699 ~ 97.3237 |
| 600 kbps | 560.317 kbps | 38.4390 | 0.956010 | 82.3155 | 69.5668 ~ 91.9137 |
| 300 kbps | 284.089 kbps | 35.6327 | 0.929834 | 66.9814 | 49.7893 ~ 81.1863 |

与 `codec_rd_v1` 的 x265 同档点（300/600/1000/1500 kbps：实测 284.1/560.3/928.0/1383.5 kbps，VMAF 66.98/82.31/90.52/95.05）逐档吻合，两条链路相互印证而不是各自自洽。

---

## [v0.4-stage4] - 2026-12-02

**阶段主题**：规则入口收口。`inspect --profile` 上线后，仓库里残留着第二套入口——无子命令即执行的旧批量流程、`config/quality_rules.json`、旧 `quality_analyzer.py` 引擎、锁定旧行为的 baseline 快照与测试。两套入口共存意味着判定口径有两个来源，且其中一套不再被维护。本阶段把旧入口整体退场，Profile 成为唯一规则来源。

### 1. 本阶段做了什么

| 变更项 | 前 | 后 |
| --- | --- | --- |
| 命令模型 | 无子命令 = 批量体检，`profile validate` 为附加命令 | 只有 `inspect --profile` 与 `profile validate`；无子命令打印用法并返回 `2` |
| 规则来源 | `config/quality_rules.json`（8 条）+ `profiles/*.yaml` | 仅 `profiles/*.yaml`；旧 JSON 归档到 `docs/migration/legacy_quality_rules.json` |
| 判定引擎 | `core/quality_analyzer.py` + 三份 CSV | `checks/` + `inspection/` + `rules/` + `run_report.json` |
| 退出码 | `0` / `1`（通过 / 有 FAIL） | `0` / `1` / `2` / `3`（含"检查不完整"） |

- **CLI 收口**：`cli.py` 从 461 行降到约 125 行，只保留 `profile validate` 与 `inspect`；缺少子命令时输出两行用法提示并返回 `EXIT_CONFIG_ERROR`，不再隐式跑旧批量。
- **公共 API 清理**：`paths.py` 删除 `DEFAULT_QUALITY_RULES`；`media_quality_lab/__init__.py` 移除 `analyze_quality` / `load_quality_rules`、新增 `inspect_directory`；`core/__init__.py` 移除 `quality_analyzer`。
- **旧资产退场**：删除 `core/quality_analyzer.py`、`scripts/capture_baseline.py`、`examples/batch_scan_custom_dir.py`、`tests/baseline/`（含 `current/` 与 `manifest.json`）、`tests/test_main.py`、`tests/test_integration_pipeline.py`、`tests/test_quality_analyzer.py`、`tests/test_baseline_artifacts.py`。
- **归档而非丢弃**：`tests/baseline/README.md` 与 `known_gaps.md` 迁到 `docs/characterization/`（它们解释了当前 Report 模型为何这样设计），并加退休说明；旧 JSON 内容迁到 `docs/migration/legacy_quality_rules.json`。
- **退出码语义修正**：`inspection/runner.py` 原先只把 `failed` 当未完成，导致"一条 `not_applicable` + 其余全部 completed"被误判为 `1`。改为：`not_applicable` 是完成答案（只让 asset 变 `partial`），`blocked` / `failed` / `unsupported` 任一非零才返回 `EXIT_INCOMPLETE`。
- **文档同步**：`docs/architecture.md` 按新分层重写、`docs/usage.md` 第 3/5/6/8/9 节改为 `inspect` 契约与 Profile 规则表、`examples/README.md` 只保留两个测量示例、`README.md` 与 `CONTRIBUTING.md` 的导航与规则数口径更新。
- **退出码验收补测**：S1-3.3 之前所有 `inspect` 端到端用例都走进程内 `main(argv)` + `capsys`，证明的是函数返回值，而进程退出码由解释器决定，二者并不等价。新增 `tests/integration/test_cli_process_exit_codes.py`，以 `python -m media_quality_lab` 启动真实独立进程、断言 `returncode`，覆盖干净 `0`、阈值不满足 `1`、缺 `--profile` / Profile 不存在 / 输入目录不存在 / 空批次 `2`、报告不可写 `3` 五类真机路径。顺带修正 `commands/inspect.py`：报告写入失败原先会抛未捕获的 `OSError`，被解释器记成退出码 `1`，与"质量不合格"混淆；现映射为 `EXIT_INCOMPLETE`（`3`）并保持 `stdout` 无摘要。
- **输入路径错误归因修正**：`scan_videos` 对不存在的目录抛 `FileNotFoundError`，原先没有映射，落到 `inspect` 的兜底分支被记成退出码 `3`——那是"工具链或媒体让我们没跑完"的语义，会把调用方引向错误原因；`docs/usage.md` 与 `docs/architecture.md` 早已写明这种情况应为 `2`。现在在 `inspection/runner.py` 把 `FileNotFoundError` / `NotADirectoryError` 映射为 `EXIT_CONFIG_ERROR`，并新增进程级用例 `test_a_missing_input_directory_exits_two`。
- **Profile 行为验收补测**：新增 `tests/integration/test_cli_inspect_profiles.py`，证明 Profile 不是"被读进来"而是"决定执行"。同一素材分别跑只含 `video.duration` 与另加 `video.resolution` 的 Profile：未列出的规则不产生 `CheckResult`，更不会变成 `skipped`；只改 `severity_override`（`warning` → `error`）时测量值与 Finding 代码逐项相同，只有判定、Finding severity 与退出码改变；Profile 省略的参数取 Registry 默认值并进入 `effective_config_snapshot`（隐式默认与显式写默认值 `effective_config_sha256` 相同、`profile_sha256` 不同）；`profiles/default.yaml` 的 11 条规则与执行顺序即为唯一来源；缺 `--profile` 时不会回落到归档的旧 JSON。
- **发布卫生**：编辑器参与写 Markdown 时会把头部 YAML 元数据（`AIGC` / `ContentProducer` / `PropagateID` 等）与尾部"内容由 AI 生成"声明写回文件。新增 `scripts/check_publication_metadata.py` 作为唯一判定实现，CI 增加 `publication-hygiene` job、仓库增加 `.pre-commit-config.yaml` 本地 hook，两处调用同一脚本。判定的是字段形状而非话题（正文讨论 AIGC 不误报），BOM / CRLF / 大小写 / 全角冒号 / 强调符号均不影响结果；`tests/test_check_publication_metadata.py` 覆盖漏放与误报两个方向，并断言仓库当前文档通过。

### 2. 验证数据

```
ruff check .                                                  →  All checks passed!
pytest -q                                                     →  232 passed in 32.14s
pytest -q -m integration                                      →  13 passed
scripts/check_publication_metadata.py                         →  11 Markdown file(s) clean, exit 0
inspect（真机 smoke：彩色 + 纯黑两份 3s 素材）                 →  assets 2, planned 22, completed 21,
                                                                 not_applicable 1, verdict fail, EXIT 1
```

- 新增回归用例 `test_one_blocked_check_among_completed_ones_still_reports_an_incomplete_run`：一个 completed + 一个 blocked → asset `partial`、`coverage.blocked == 1`、退出码 `3`。
- 旧 JSON 与新 Profile 的逐字段 parity 由 `tests/test_default_profile_migration.py` 守住，迁移报告见 `docs/migration/quality_rules_json_to_profile.md`。
- 测试总数由 208 增至 232：`+8` 进程退出码、`+5` Profile 行为、`+11` 发布卫生检查。
- 阶段验收记录：`docs/acceptance/s1-3.md`（退出码矩阵、Profile 行为证据、发布卫生、交给 S1-4 的接口）。

### 3. S1 收口进展（2026-12-03 ~ 2026-12-04）

S1 是本阶段的收尾批次。`v0.4-stage4` 已在 S1 收口提交上以**工程交付快照**形式打 annotated tag；标签 message 与本节都写明"业务阈值未收口"，该标签不构成任何业务验收声明。

| 子项 | 主题 | 状态 |
| --- | --- | --- |
| S1-3 | Profile 成为唯一规则来源 | CLOSED |
| S1-4 | 报告成为可自证的对象 | CLOSED（2026-12-03） |
| S1-5 | 音频测量链接入 | 测量链交付，**未 CLOSED**（音频 `criteria` 全空） |
| S1-6 | 视频事件判定骨架 | 骨架交付，**未 CLOSED**（黑屏 / 冻结 / 模糊 `criteria` 全空） |
| S1-7 | CI 真实媒体 + 工具链基线 | 工程交付，7/7 job 全绿 |

- **测量口径修正（G17）**：`min_candidate_duration_seconds` 原先只是声明、不影响执行；现改为 checks 层短事件过滤真正生效，`profile_version` 由 1.1.0 升至 **1.2.0**（这是测量口径修正，不是业务阈值批准）。loader 同时拒绝 `min_candidate_duration_seconds > max_single_interval_seconds` 的 Profile——那种组合下任何检出事件都天然通过、check 永不失败。
- **观测层补强（G18，A+B 路线）**：新增 `inspection/silence_coverage.py` 聚合 `measured_intervals` / `unclosed_events`；`inspect` 的 stdout 摘要打印 `silence_coverage: checks N measured_intervals N unclosed_events N`（只上屏，不进报告）；`audio.silence` 的 `details` 增加 `all_silence_intervals_measured`。**判定语义未改**：2.0 s 全静音素材在只约束 `max_trailing_seconds` 的 Profile 下仍判 `pass`，全片无声是否违规仍待业务裁决。
- **削波前提显性化（G16）**：`RuleDescriptor` 增加封闭词表 `measurement_caveats`，`audio.clipping` 标注 `pcm_source`，`profile validate` 输出 `assumes: pcm_source`。PCM s16 削顶读数 `clipping_ratio=0.2677`，而 M4A/AAC 下真削顶与仅过载都读到 `7e-06`——lossy 容器上该规则量不到削波，是否改用 `true_peak` 或新增 overload 规则属于业务口径。
- **异常码结构化（G15）**：`CheckResult.skip_reason` 只允许 `not_applicable` / `blocked` / `unsupported`，报告 schema 1.0 以 optional 字段兼容旧报告。67 条 `not_applicable` 中 `NO_AUDIO_STREAM` 63 条、`MEASUREMENT_UNAVAILABLE` 4 条；后者表示"素材没有可测信号"，是否继续与"规则不适用"共享状态仍待业务确认。
- **EOF 事件闭合（G19，engineering closed）**：解析 FFmpeg `Duration` 后把无 end 的事件闭合到媒体 EOF，`end_source = detector | media_eof`；时长未知时仍保持 unclosed。
- **1.2.0 基线重录**：`run_id = konvid1k_s1_baseline_v1_2_0`，KoNViD-1k 200 条，`assets=200`、`execution=partial`、`verdict=fail`、`planned=3600 / completed=3533 / failed=0 / not_applicable=67`，`effective_config_sha256=81500ded…4a38be4e`。产物在 `.gitignore` 范围内，不入库。
- **待业务裁决清单**：阈值与语义项汇总为 `docs/decisions/v0.4-stage4_business_decisions.md`（20 个阈值键 + D1 G18 / D2 G16 / D3 G15 三项语义裁决），`docs/acceptance/s1-5.md` / `s1-6.md` 已回链。工程侧实测：同一素材空 `criteria` 时事件与静音规则为 `not_evaluated`，只填两个键后立即 `fail`，finding 与阈值一一对应——阈值到位即生效，无需再改代码。

**`v0.4-stage4` 的标签语义（工程交付，非业务收口）**：本文件顶部约定标签打在"阶段完成"的收尾提交上。当前 `profiles/default.yaml` 的 18 条规则里有 10 条（黑屏 / 冻结 / 模糊、六条音频、容器时序一致性）`criteria` 为空，只测量不判定，因此该标签**只能**被当作"工程交付快照"读取：annotated tag 的 message 逐条列出未收口项，判定口径的唯一权威是 `docs/decisions/v0.4-stage4_business_decisions.md` 与 `docs/characterization/known_gaps.md`。业务收口要等裁决单逐项落定、`profile_version` 升 `1.3.0` 并重录基线后再单独记录，不复用本标签的工程快照语义。

```
ruff check .                                                  →  All checks passed!
pytest -q                                                     →  427 passed
scripts/check_publication_metadata.py                         →  exit 0（全部 Markdown clean）
CI（commit 738077a）                                          →  7/7 job success
```

---

## [v0.3.1] - 2026-11-30

**阶段主题**：公开仓库隐私清理。`data/experiments/` 下四个含实际画面内容的 HEVC 样本移出仓库——不只是当前版本，而是从全部提交历史中移除，确保任何人无法从历史提交下载到这些素材。

### 1. 本阶段做了什么

| 变更项 | 前 | 后 |
| --- | --- | --- |
| `data/experiments/hevc_*k.mp4` | 4 个文件（约 7.5 MB）随仓库分发 | 工作区删除 + 全历史移除，`.gitignore` 永久忽略 |
| 跟踪文件数 | 86 | 82 |
| 入库内容 | 样本视频 + 清单 + 指标日志 + 报告 + 曲线 | 清单 + 指标日志 + 报告 + 曲线（无画面内容） |

- 用 `git filter-repo --invert-paths --path-glob "data/experiments/*.mp4"` 重写全部 12 个提交，提交数与提交说明保持不变，但所有 commit hash 与 3 个标签 hash 再次变化，远端需 force push 覆盖。
- `.gitignore` 新增 `data/experiments/*.mp4`，避免本地重跑实验后误提交。
- 文档口径统一为"样本本地生成、不入库"：`README.md`（目录树与入库边界表）、`docs/quality-experiment.md`（新增"入库范围"段）、`docs/reproduction.md`（产物说明与验收自检表）、`examples/README.md`（示例改用用户自有素材路径）。

### 2. 验证数据

```
git log --all --pretty=format: --name-only | grep '\.mp4$'   →  0 命中
git status --porcelain                                        →  空（工作区 clean）
git rev-list --count HEAD                                     →  12
git ls-files | wc -l                                          →  82
.git 目录体积                                                  →  0.80 MB（重写前含视频约 8 MB 级）
```

- 保留的 `psnr/ssim/vmaf` 日志与 `quality_ladder_manifest.json` 经核查只含编码参数、帧数与指标数值，元数据中 `handler_name` 统一为 `VideoHandler`，不含拍摄时间、设备型号或原始素材文件名。
- 三张 `bitrate_vs_*.png` 由报告数据程序生成，不含任何画面内容，继续保留。

---

## [v0.3-stage3] - 2026-11-30

**阶段主题**：按实习主线命名彻底重命名项目（VideoInspector → Media Quality Lab），一次性消掉旧名残留，避免后续反复返工，并为 GitHub 归档做准备。**业务行为零改动**。

### 1. 本阶段做了什么

| 变更项 | 前 | 后 |
| --- | --- | --- |
| 仓库目录 | `1.VideoInspector` | `1.MediaQualityLab` |
| Python 包 | `src/videoinspector/` | `src/media_quality_lab/` |
| 分发名 | `name = "videoinspector"` | `name = "media-quality-lab"` |
| 控制台命令 | `videoinspector` | `media-quality-lab` |
| `python -m` 入口 | `python -m videoinspector` | `python -m media_quality_lab` |

- 全仓替换旧名引用：`README.md`、`docs/*`、`examples/*`、`scripts/*`、`tests/*`、`main.py`、`pyproject.toml`、`.github/workflows/ci.yml`、`.gitignore`、`CONTRIBUTING.md`、`LICENSE`、包内模块注释，共 27 个文件；包目录整体用 `git mv` 迁移，Git 历史保持连续。
- 面向用户的展示名统一为 `Media Quality Lab`，代码标识符统一为 `media_quality_lab`，分发名与仓库名统一为 `media-quality-lab`。
- 顺带修正 `docs/usage.md` 中示例脚本路径的笔误。
- 本阶段未创建任何 GitHub 远端，未执行 `git push`，所有变更仅存在本地。

### 2. 验证数据

```
python -m pytest -q                                          →  57 passed
python -m ruff check src tests scripts examples conftest.py main.py  →  All checks passed!
```

- 用例数仍为 57，全部为 import 路径调整，判定逻辑、阈值、报告字段与实验数据均未改动。
- 全仓检索 `videoinspector` / `video-inspector` / `video_inspector` / `VideoInspector`（排除 `.git`、`.venv`、缓存目录）：命中 0 处。

### 3. 本阶段提交与标签

| 提交 | 说明 |
| --- | --- |
| （见 `git log`） | refactor!: rename project to Media Quality Lab |
| （本文件提交） | docs: add stage-3 changelog |

标签：`v0.3-stage3`（annotated tag，打在本文件提交上）。

---

## [v0.2-stage2] - 2026-11-30

**阶段主题**：不新增功能，按主流开源仓库的标准形态重构项目结构（工程化、文档化、可贡献）。

参照对象是 Netflix/vmaf 一类成熟媒体项目的仓库组织方式：`src` 布局 + 分层包、`pyproject.toml` 单一配置入口、`docs/` 承担深度文档、`examples/` 提供可直接运行的代码、`.github/` 承载 CI 与协作模板、`CONTRIBUTING` 定义贡献规则。**业务行为零改动**，判定逻辑、阈值、报告字段、三张曲线全部与 stage1 一致。

### 1. 本阶段做了什么

#### 1.1 目录与包结构

| 变化 | 前 | 后 |
| --- | --- | --- |
| 包形态 | `src/` 下 7 个扁平模块 | `src/media_quality_lab/` 分层包 |
| 编排入口 | `main.py` 内 `main()` 直接编排 | `main.py` 为轻量启动器，逻辑迁至 `media_quality_lab/cli.py` |
| 基础层 | 隐含在 `toolchain.py` 内 | 新增 `core/`（`toolchain` / `scanner` / `probe` / `quality_analyzer`） |
| 分析层 | `video_analyzer.py` 散在 `src/` | `analysis/video_analyzer.py` |
| 输出层 | `reporter.py` 散在 `src/` | `reporting/reporter.py` |
| 路径常量 | 各模块各写一遍 | 统一收敛到 `media_quality_lab/paths.py` |
| 包元数据 | 无 | `py.typed`（PEP 561 标记）、`__main__.py`（`python -m media_quality_lab`） |

依赖方向固定为 `cli → analysis / reporting → core → paths`，禁止反向引用；`main.py` 通过注入 `src/` 到 `sys.path` 保持旧命令兼容，因此 `python main.py`、三个实验脚本、`pytest` 的调用方式全部不变。

#### 1.2 工程配置

- 新增 `pyproject.toml`：`[project]` 声明名称/版本 0.2.0/`requires-python >=3.10`/依赖、`[project.optional-dependencies].dev`（pytest、ruff、matplotlib）、`[project.scripts] media-quality-lab` 命令入口、setuptools `src` 布局与包发现、`[tool.pytest.ini_options]`（`testpaths`、`--import-mode=importlib`）、`[tool.ruff]`（行宽 100、规则集、`scripts`/`examples` 允许延迟导入的 `per-file-ignores`）。
- `requirements.txt` / `requirements-dev.txt` 保留并与 pyproject 依赖保持一致，兼容不支持 `pyproject` 的部署方式；`pytest.ini` 内容已并入 `pyproject.toml`，文件移除。
- 新增 `conftest.py`：pytest 会话开始时以 symlink-aware 方式清理 `.pytest_tmp`，解决 Windows 上 pytest 9 保留 `<test>current` 目录符号链接、导致下一轮会话 `PermissionError` 的问题（连续 3 次会话稳定通过）。

#### 1.3 文档体系

新增 `docs/`，把原先集中在 README 的长内容拆分为四份专题文档，README 只保留首屏与导航：

| 文档 | 承载内容 |
| --- | --- |
| `docs/README.md` | 文档索引与阅读路径 |
| `docs/architecture.md` | 分层与模块职责、依赖方向、三条处理线数据流、错误模型、路径约定、扩展指引 |
| `docs/usage.md` | 三种安装口径、工具链配置、CLI 行为、8 条规则阈值、三份报告字段、排错表 |
| `docs/quality-experiment.md` | 实验设计、指标口径、四档实测结果与趋势、7 项局限 |
| `docs/reproduction.md` | 从零复现的 8 个步骤、验收自检点、常见失败处置 |

README 重写为：一句话定位 → 核心能力表 → 四档实测结果表 → 快速开始 → 包级 API 示例 → 目录树 → 文档导航 → 测试命令 → 入库边界 → 已知局限 → 许可。

#### 1.4 示例与协作设施

- `examples/`：三个可直接运行、无需真实视频的示例——工具链自检（校验 `libx265` / `libvmaf` / `psnr` / `ssim` 能力）、单视频体检（解析 + 质检 + 异常分析全流程）、任意目录批量出 CSV。
- `.github/`：`workflows/ci.yml`（Python 3.10–3.12 矩阵，跑 ruff + pytest，不依赖真实 FFmpeg）、`ISSUE_TEMPLATE/bug_report.yml` 与 `feature_request.yml`、`ISSUE_TEMPLATE/config.yml`、`pull_request_template.md`、`dependabot.yml`。
- `CONTRIBUTING.md`：环境准备、提交前必过命令、代码约定（分层/路径/外部进程/判定输出/失败隔离/风格）、新增规则与新增指标的落地步骤、Conventional Commits 规范、禁入内容清单、文档同步矩阵。
- `.gitattributes`（统一 LF、二进制与实验产物标记）、`.editorconfig`、`LICENSE`（MIT）。
- `.gitignore` 增补 `build/`、`dist/`、`*.egg-info/`、`.ruff_cache/`、`.pytest_tmp/`。

### 2. 验证数据

#### 2.1 测试与静态检查

```
python -m pytest -q                                   →  57 passed
python -m ruff check src tests scripts examples conftest.py  →  All checks passed!
```

用例数与 stage1 完全一致（57 个），全部为 import 路径调整，无一条用例被删除或放宽。

#### 2.2 重构前后一致性

- 四档实验数据来自 `data/experiments/quality_metrics/hevc_ladder_v1/quality_ladder_report.json`，本次未重跑实验，指标数值与 stage1 记录逐位一致（PSNR 50.391437 / 47.750530 / 44.935357 / 43.507443 等）。
- 三份报告字段、8 条规则阈值、`config/*.json`、`data/` 结构未作任何修改。

#### 2.3 仓库卫生

- 全仓检索 `D:\proj` 及常见盘符路径：命中 0 处（文档中的路径仅为格式示例）。
- 不入库项复核：`config/toolchain.local.json`、`data/input/`、`data/output/`、`data/reference/`、`data/experiments/passlogs/`、`.venv/`、`.pytest_cache/`、`.pytest_tmp/`、`.ruff_cache/`、`__pycache__/` 均被 `git check-ignore` 命中。

### 3. 结构对照

```
stage1                              stage2
────────────────────────────────    ────────────────────────────────────────
main.py（含全部编排）          →    main.py（启动器）+ src/media_quality_lab/cli.py
src/{7 个扁平模块}             →    src/media_quality_lab/{cli,paths} + core/ + analysis/ + reporting/
pytest.ini                     →    pyproject.toml
（无）                         →    docs/（5 份）、examples/（3 个）、.github/（7 个）、
                                    CONTRIBUTING.md、LICENSE、.gitattributes、.editorconfig、conftest.py
```

### 4. 已知限制

功能与数据层面的 7 项局限与 stage1 完全一致（单素材单场景、仅 `preset medium`、VMAF 绑定 `vmaf_v0.6.1`、指标口径近似、8bit 4:2:0 无音轨、4 个数据点、不可跨内容泛化），详见 `docs/quality-experiment.md`。

本阶段新增的工程限制：CI 不运行真实 FFmpeg，因此 FFmpeg 相关行为仍只在本地验证；`examples/` 未被 `tests/` 覆盖，改动示例后需人工运行确认。

### 5. 本阶段提交与标签

| 提交 | 说明 |
| --- | --- |
| `b7e52a4` | refactor(pkg): migrate to src layout with layered package |
| `79072da` | docs: document architecture, usage, experiment and reproduction |
| `d928d48` | chore: add github templates, CI workflow and repository conventions |
| （本文件提交） | docs: add stage-2 changelog |

标签：`v0.2-stage2`（annotated tag，打在本文件提交上）。

---

## [v0.1-stage1] - 2026-11-30

**阶段主题**：建立可复现的本地视频质检工具，并完成首个定量实验基线（HEVC 码率—质量梯度）。

### 1. 本阶段做了什么

#### 1.1 批量视频质检主程序

- `main.py`：无命令行参数的主入口，扫描 `data/input/`（非递归，支持 `.mp4 .avi .mov .mkv .flv .wmv .webm .m4v .ts` 九种扩展名），逐文件串联三条互不依赖的处理线；单文件失败不中断批处理，结尾统一汇总错误。
- 媒体信息解析（`src/probe.py`）：调用 FFprobe 读取编码、分辨率、像素格式、帧率、码率、时长等元数据。
- 规则质检（`src/quality_analyzer.py`）：依 `config/quality_rules.json` 判定 PASS / WARNING / FAIL，覆盖 8 项检查——`allowed_extensions`、`video_stream`、`resolution`、`frame_rate`、`duration`、`audio_stream`、`video_codec`、`video_bitrate`。
- 视频异常分析（`src/video_analyzer.py`）：检测黑屏片段、冻结画面，并抽样评估模糊程度，单文件超时上限 600 秒。
- 结果导出（`src/reporter.py`）：向 `data/output/` 写出 `video_report.csv`、`quality_report.csv`、`anomaly_report.csv`。

#### 1.2 工具链配置与工程约束

- `src/toolchain.py` + `config/toolchain.example.json`：FFmpeg / FFprobe 路径走本地配置，校验"非空字符串 + 文件存在"，相对路径按项目根解析；`config/toolchain.local.json` 不入库。
- `.gitignore` 明确入库边界：`toolchain.local.json`、`data/input`、`data/output`、`data/reference`、`passlogs/`、`.venv/`、各类 `.bak_* / .backup_* / .before_* / .broken_* / .recovery_*` 备份文件全部忽略。
- 全部代码与产物中不含本机绝对路径，报告里的路径统一记为项目相对路径，换机器可直接复现。

#### 1.3 HEVC 码率梯度质量实验

三个无参数脚本按序执行，全部须在项目根目录运行：

| 步骤 | 脚本 | 产出 |
| --- | --- | --- |
| ① 生成样本 | `scripts/generate_hevc_ladder.py` | 4 档目标码率（1000 / 500 / 250 / 180 kbps）HEVC 样本、两遍统计、`hevc_ladder_manifest.json` |
| ② 计算指标 | `scripts/run_quality_ladder.py` | 逐档 PSNR / SSIM / VMAF 六件套 + `quality_ladder_report.csv/json` |
| ③ 绘制曲线 | `scripts/plot_quality_ladder.py` | 三张 300 dpi 质量曲线图 |

关键工程约束：
- 编码：`libx265` + `preset medium` + `yuv420p` + 969 帧 + `-fps_mode passthrough`，两遍编码；
- 防覆盖：清单、样本、`.stats` 任一已存在即报错退出，避免静默覆盖历史实验；
- 对齐校验：参考与失真两路先 `settb=AVTB,setpts=N/(30*TB)` 重置时间基，`shortest=1:repeatlast=0`；每档开工前校验宽高、像素格式、帧率、帧数五项全等，时长差 ≤ 0.05 秒，帧数必须等于 969，否则判 FAILED_VALIDATION 并终止；
- 绘图前强校验：恰好 4 档、样本与三指标均 SUCCESS、帧数均 969、数值有限、实际流码率不重复；横轴用实际视频流码率而非目标码率。

#### 1.4 单元测试与文档

- `tests/` 六个测试模块覆盖 `probe`、`scanner`、`reporter`、`quality_analyzer`、`video_analyzer`、`main`。
- `README.md` 覆盖环境依赖、FFmpeg 能力要求、工具链配置、三条使用路径、指标口径、目录结构与实验局限。
- 引用母版规格（FFV1 无损 / 1280x720 / yuv420p / 30 fps / 969 帧 / 约 32.3 秒）作为实验硬前置，仓库不内置素材。

### 2. 验证数据

#### 2.1 单元测试

```
python -m pytest  →  57 passed
```

#### 2.2 四档实测结果

数据来源：`data/experiments/quality_metrics/hevc_ladder_v1/quality_ladder_report.json` 的 `summary`，生成于 2026-11-30，四档全部 SUCCESS，各指标帧数均为 969。

| 目标码率 | 实际视频流码率 | 文件大小 | PSNR (dB) | SSIM | VMAF |
| --- | --- | --- | --- | --- | --- |
| 1000 kbps | 966.522 kbps | 3.918 MB | 50.391437 | 0.995373 | 96.084154 |
| 500 kbps | 475.986 kbps | 1.937 MB | 47.750530 | 0.992905 | 94.466137 |
| 250 kbps | 236.440 kbps | 0.970 MB | 44.935357 | 0.988946 | 91.347982 |
| 180 kbps | 168.548 kbps | 0.696 MB | 43.507443 | 0.986131 | 88.987802 |

趋势：码率从 1000 kbps 降到 180 kbps（约降至 17%）时，三项指标全部单调下降，但敏感度不同——PSNR 降 6.88 dB、SSIM 仅降 0.0092、VMAF 降 7.10 分；SSIM 对码率变化最不敏感，PSNR 与 VMAF 变化幅度接近、判别趋势一致。

#### 2.3 仓库状态

- 默认分支 `master`，本阶段 5 次提交（`feat` → `data` → `docs` → `chore` → `docs`），入库 58 个文件。
- 提交后全仓检索确认：无本机绝对路径、无禁入项（`toolchain.local.json`、`passlogs`、`*.bak_*`、`data/input`、`data/reference` 均未入库）。

### 3. 已知限制

1. **单素材单场景**：结论仅来自一段 969 帧 720p 参考母版，不能外推至动画、强运动、夜景或高纹理内容。
2. **编码参数固定**：仅 `preset medium`，未覆盖 `fast/veryslow`、CRF、GOP、B 帧策略等其他路径。
3. **模型版本绑定**：VMAF 结果绑定 `vmaf_v0.6.1`，模型或 libvmaf 版本变更后数值不可直接比较。
4. **指标口径限制**：PSNR / SSIM 为逐帧全帧平均，对局部失真不敏感；VMAF 为感知模型近似，三者均不能替代主观评测。
5. **样本规格单一**：无音轨、8bit 4:2:0，未覆盖 10bit / HDR 与音频码率的影响。
6. **样本量小**：每档仅 1 个样本、共 4 个数据点，只能反映趋势，不可作为码率—质量模型拟合依据。
7. **不可跨内容泛化**：给出的是"该素材在给定编码配置下的质量—码率关系"，不是平台通用推荐码率表。

### 4. 本阶段提交与标签

| 提交 | 说明 |
| --- | --- |
| `8165bb0` | feat: establish media quality analysis toolkit |
| `3daa73b` | data: add HEVC bitrate ladder evaluation results |
| `f5bdef4` | docs: document setup and experiment reproduction |
| `bfdef69` | chore: remove legacy pilot and debug scripts |
| `bf9e976` | docs: sync directory structure with repository state |
| （本文件提交） | docs: add stage-1 changelog |

标签：`v0.1-stage1`（annotated tag，打在本文件提交上）。
