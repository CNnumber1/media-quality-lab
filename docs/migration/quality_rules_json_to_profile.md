# 旧配置迁移：`config/quality_rules.json` → `profiles/default.yaml`

S1-3.2 的产物说明。目标不是"把 JSON 翻译成 YAML"，而是把**一份写死的质检脚本**换成**一份可审计的配置**，并且证明换完之后判定行为没变。

配套材料：

| 文件 | 作用 |
| --- | --- |
| `profiles/default.yaml` | 迁移结果，仓库默认 Profile |
| `docs/migration/migration_report.json` | 机器生成的逐字段对照结果（8 条规则、3 组新增声明、0 处不一致） |
| `scripts/emit_migration_report.py` | 生成上面那份 JSON 的脚本，可重复运行、可比对 |
| `tests/test_default_profile_migration.py` | 把对照结果与 Profile 身份钉成测试，防止日后静默漂移 |

---

## 1. 迁移前：配置是什么角色

`config/quality_rules.json` 是一个 60 行的 JSON，描述"短视频平台上传质检"这件事：

- 顶层 `schema_version: 1`、`profile_id: short_video_upload`、中文 `profile_name` / `description`；
- `rules` 是 8 个具名规则对象：`allowed_extensions`、`video_stream`、`resolution`、`frame_rate`、`duration`、`audio_stream`、`video_codec`、`video_bitrate`；
- 每条规则自带 `enabled`、`severity`（`FAIL` / `WARNING`）、阈值字段（`min_long_edge` 等）与一句 `message` 文案。

读取者是批量流程：`cli.py` → `core/quality_analyzer.load_quality_rules()` → `analyze_quality()`。这个读取函数很宽松——只要求根节点是对象、`rules` 是非空对象，其余字段一律不管：

```python
if not isinstance(rules, dict) or not rules:
    raise QualityConfigError("配置中缺少有效的 rules 对象")
return config
```

宽松在迁移时反而是好事：给文件加弃用标记不会弄坏旧读取路径（见 §5）。

### 旧配置的四个结构性缺陷

1. **测量口径与业务判定混在一起**。`resolution.min_long_edge` 是业务要求（"至少 720p"），而黑屏检测的 `2.0 秒`是测量阈值（"多长的黑场才算一个黑场事件"）。两者写在同一层，读的人分不清哪些能改、改了会怎样。
2. **有些测量参数根本没在配置里**。黑屏 / 冻结 / 模糊的检测参数硬编码在 `analysis/video_analyzer.py` 的函数签名里（`black_min_duration=2.0`、`freeze_noise=0.001`、`sample_fps=1.0`……）。改这个值不产生任何配置变更记录，报告里也看不出来——"同样的配置为什么这次判得不一样"这类问题无从回答。
3. **开关是字段而不是结构**。`enabled: false` 意味着一条规则可以"存在但关闭"，于是会出现半开状态：别的字段还引用着它，实际却不执行。
4. **没有配置身份**。旧 JSON 没有哈希，改了阈值之后历史报告无法判断"当时用的是哪一版规则"。

Profile 体系针对这四点分别给出：`params`（测量口径，Registry 冻结默认值）与 `criteria`（业务判定）分离、参数必须显式声明并进入 `effective_config_sha256`、`checks[]` 的存在就是开关、双重哈希标识配置身份。

---

## 2. 迁移后：两套读取路径并存，但只有一份配置源

| | 旧路径 | 新路径 |
| --- | --- | --- |
| 配置文件 | `config/quality_rules.json`（已标 Deprecated） | `profiles/default.yaml` |
| 读取者 | `cli.py` 无子命令的批量流程 | `media-quality-lab profile validate`（S1-3.1 已落地）；`inspect` 在 S1-3.3 接入 |
| 规则来源 | JSON 里写死的 8 条 | Rule Registry 的 11 条 implemented 规则 |
| 默认值来源 | Analyzer 函数签名 + 规则键 | Registry `default_params`，合并进 `ResolvedCheck.params` |
| 身份 | 无 | `profile_sha256` + `effective_config_sha256` + `registry_digest` |

必须说清楚的现状：**目前没有任何生产代码路径读取 `profiles/default.yaml`**。读它的只有 `profile validate` 命令、迁移脚本和测试。批量流程仍走旧 JSON，这是刻意的顺序——先完成迁移与对照（S1-3.2），再让 `inspect` 显式只认 `--profile`（S1-3.3），避免出现"两份配置都在生效、谁说了算不清楚"的中间态。

---

## 3. 逐规则对照

8 条旧规则全部落在 11 条已实现规则上，阈值一位不差：

| 旧 key | 新 rule_id | criteria | 旧 severity | 新 severity | 结论 |
| --- | --- | --- | --- | --- | --- |
| `allowed_extensions` | `file.allowed_extension` | `allowed_extensions: [".mp4", ".mov"]` | FAIL | error | identical |
| `video_stream` | `file.video_stream_required` | `required: true` | FAIL | error | identical |
| `audio_stream` | `file.audio_stream_required` | `required: true` | WARNING | warning（钉住） | identical |
| `resolution` | `video.resolution` | `min_long_edge: 1280`, `min_short_edge: 720` | FAIL | error | identical |
| `frame_rate` | `video.frame_rate` | `min_fps: 24`, `max_fps: 60` | FAIL | error | identical |
| `duration` | `video.duration` | `min_seconds: 1`, `max_seconds: 180` | FAIL | error | identical |
| `video_codec` | `video.codec` | `allowed: ["h264", "hevc"]` | WARNING | warning（钉住） | identical |
| `video_bitrate` | `video.bitrate` | `min_bps: 1000000` | WARNING | warning（钉住） | identical |

字段改名的理由只有一条：`criteria` 的键名现在由 Registry 的 `criteria_schema` 定义，是"这条规则能判什么"的公开契约，不再跟旧 JSON 的随手命名绑定。`min_long_edge` 这类本来就语义清楚的键保留原名，减少无谓 diff。

Profile 里 checks 的顺序就是执行顺序，前 8 条与旧流程的处理顺序一致（容器 → 几何 → 编码 → 码率），三条事件测量排在其后。

---

## 4. 严重级别：`FAIL`/`WARNING` → `error`/`warning`

映射是 `FAIL → error`、`WARNING → warning`。这不是改名游戏，而是拆开了旧模型里一个含糊的地方：

- `Severity`（`info` / `warning` / `error`）回答"这条规则违反后有多严重"，属于**配置**；
- `EvaluationStatus`（`pass` / `warning` / `fail` / `not_evaluated`）回答"这次具体检测的结论"，属于**报告**；
- `ExecutionStatus`（`completed` / `skipped` / `blocked` / `unsupported` / …）回答"这次检测到底执行了没有"，也属于**报告**。

旧模型的 `overall_status` 把三者压成一个字段，于是"这条规则没测"和"这条规则测过且通过"都显示为 PASS。新模型不允许这样合并——`ERROR` 不能伪装成 `PASS`。

三条 WARNING 规则（音频流、编码、码率）在 Profile 里显式写了 `severity_override: warning`。看起来与 Registry 默认值相同、像是冗余，其实是故意的：它把"我们验证过的响度"钉在配置里，日后 Registry 默认值提高时不会静默变严。这也解释了为什么 `migration_report.json` 里它们的 `severity_origin` 是 `profile_override` 而不是 `registry_default`——报告读的是 Profile 文档里写了什么，不是"最后算出来的值和默认值一不一样"。

---

## 5. 被丢掉的三个旧字段

| 字段 | 处理 | 理由 |
| --- | --- | --- |
| `enabled` | 删除 | `checks[]` 的存在与否就是开关。少一个布尔字段，就少一种"存在但关闭"的半开状态。 |
| `message` | 删除 | 自由文案改由 `Finding.message_code` + 报告渲染层负责。配置不该持有面向人的措辞，否则同一份判定在不同语言/不同报告里要维护多份文案。 |
| `severity` | 改名 | 变成可选的 `severity_override`：只有偏离 Registry 默认值时才写。默认值集中在 Registry，避免 8 份配置各自抄一遍。 |

旧文件本身**没有删除**，而是加了三个下划线开头的标记字段：

```json
"_deprecated": true,
"_deprecated_by": "profiles/default.yaml",
"_deprecated_note": "自 S1-3.2 起 Profile 是唯一配置入口……S1-3.3 接通 inspect 后删除。逐字段对照见 docs/migration/quality_rules_json_to_profile.md。"
```

已知风险与处置：旧读取函数只是 `config.get("rules")`，不会因为多出未知键而报错（这一点有测试守着：`test_legacy_document_is_deprecated_but_still_loads` 会真的调用 `load_quality_rules()`）。删除时点定在 S1-3.3：`inspect` 切换完成、旧批量流程退场之后。

---

## 6. 新增的三组声明：把函数签名里的参数搬进配置

旧流程其实也做黑屏、冻结、模糊检测，只是参数不在配置里。迁移时把它们提到 Profile 的 `params`，并保持数值不变：

| 规则 | Analyzer 旧参数 | Profile `params` | 值 |
| --- | --- | --- | --- |
| `video.black_screen` | `black_min_duration` | `min_candidate_duration_seconds` | 2.0 |
| | `black_picture_ratio` | `black_picture_ratio` | 0.98 |
| | `black_pixel_threshold` | `black_pixel_threshold` | 0.10 |
| `video.freeze` | `freeze_min_duration` | `min_candidate_duration_seconds` | 2.0 |
| | `freeze_noise` | `freeze_noise_threshold` | 0.001 |
| `video.blur` | `sample_fps` | `sample_interval_seconds` | 1.0 |

两点值得注意：

- **显式写出而不是依赖 Registry 默认值**。这三组值恰好等于 Registry 的 `default_params`，完全可以省略；但显式写出让"迁移来的口径"在文件里可读——日后有人问"这个 2 秒哪来的"，答案在配置文件里，不在 Python 签名里。
- **`criteria` 留空是显式决定，不是遗漏**。旧流程只记录异常（黑屏区间多长、模糊分数多少），从不给通过/不通过。迁移不替业务方发明阈值：给 `video.black_screen` 编一个 `max_total_seconds: 2.0` 会凭空改变准出结果。判定策略属于后续 S1-6（多事件 Finding 归并、severity 聚合、完整准出策略）。真要补判定时，`criteria` 一改 `effective_config_sha256` 就变，同时应升 `profile_version`。

顺带绕开一个坑：loader 对事件规则有一条交叉校验——如果 `params.min_candidate_duration_seconds > criteria.max_single_interval_seconds`，加载期直接报错，因为"每个检出的黑场都已经符合上限，这条规则永远不可能 FAIL"。`criteria` 留空时该检查不触发，所以本阶段不会被这条校验拦住；等 S1-6 填判定条件时才需要认真处理两个值的相对大小。

---

## 7. 行为对照结论

**等价的**（有测试断言）：

- 8 条规则的阈值、严重级别、执行顺序；
- 黑屏 / 冻结 / 模糊的检测参数；
- 因此对同一批素材，"哪些文件过、哪些不过"的结论不变。

**刻意不同的**（写进 `migration_report.json` 的 `known_differences`）：

1. **报告文案**。旧流程把 `message` 原样写进 CSV；新模型由 `Finding.message_code` 生成。判定口径不变，措辞会变，所以 `tests/baseline/` 里的历史 CSV 不能和新报告逐字符比对，只能比对判定结论。
2. **状态语义**。"未检查"不再计为 PASS，见 §4。
3. **规则生效范围**。旧流程永远跑 8 条；现在由 Profile 决定跑哪些，本文件是 11 条。

一句话概括这一节：**这份 Profile 不是"新版本"，而是"旧配置的换一种写法"**。它的价值不在改变行为，而在把行为变成可审计、可哈希、可替换的东西。

---

## 8. 自己验证一遍

四条命令，都不需要 FFmpeg，也不需要真实素材：

```powershell
# 1. 看解析结果：11 条 check、effective params、两个哈希、registry digest
python -m media_quality_lab profile validate profiles/default.yaml

# 2. 重新生成对照报告；--check 只比对不写文件，CI 可用
python scripts/emit_migration_report.py
python scripts/emit_migration_report.py --check

# 3. 迁移合同测试（含"提交的报告是否过期"这一条）
python -m pytest tests/test_default_profile_migration.py -q
```

第 1 条命令会打印 `Resolved checks`，重点看三处：

- 全部 11 条 check 里没有出现 `(default)` 标记——说明每一个生效参数都是 Profile 里写出来的，没有一个是从 Registry 悄悄补的；
- 三条事件规则只显示 `params`、`criteria` 为空；
- `Identity` 段的 `effective_config_sha256` 与下表一致。

---

## 9. 当前身份值

| 项 | 值 |
| --- | --- |
| `profile_id` | `short_video_upload` |
| `profile_version` | `1.0.0` |
| `profile_sha256` | `6d911abcd6cbac8e638abee1ad341ae654933786d7a0fc2a8e45ff948d4615ec` |
| `effective_config_sha256` | `a886412b2701c8bd525feecaf051a3aaece3b2d9e736b8eb35ad53a42c21f975` |
| `registry_digest` | `acff73e352c653e54755cb6be350b47e25325eb912c238f3522a4e95d3f115b6` |
| 旧 JSON 的 sha256 | 见 `migration_report.json` 的 `source.legacy_rules_sha256` |

前两个哈希的区别：`profile_sha256` 覆盖作者写的文档字段（含 `notes`，所以改注释也会变），`effective_config_sha256` 覆盖解析后的有效配置并纳入 `registry_digest`。测试钉住的是后者——它才是"报告身份"，也是 Registry 默认值漂移时唯一会动的地方。

---

## 10. 遗留债务与下一步

| 事项 | 何时处理 |
| --- | --- |
| `inspect` 接入 `ResolvedProfile`，必须显式 `--profile`，不暗中回退旧 JSON | S1-3.3 |
| 退出码 0/1/2/3 口径落地 | S1-3.4 |
| 旧 `quality_rules.json` 删除 | S1-3.3 接通之后 |
| `docs/usage.md` 第 5 节仍把旧 JSON 写成规则来源；`README.md`、`docs/architecture.md` 有同类引用 | S1-3.5 统一修订（提前改会写出尚未成立的事实） |
| 事件规则的 `criteria`（黑屏/冻结/模糊的准出判定） | S1-6 |

这一节是刻意留的：迁移文档只对已经成立的事说话，未落地的部分标到具体阶段，免得下次读到它的人以为 Profile 已经在生产路径上生效。
