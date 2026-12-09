# 使用方法

## 1. 环境准备

要求：Python ≥ 3.10（本仓库在 3.12 上验证）、FFmpeg / FFprobe 可用。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

依赖有三种安装口径，任选其一即可：

| 方式 | 命令 | 说明 |
| --- | --- | --- |
| requirements（推荐给使用者） | `pip install -r requirements-dev.txt` | `requirements.txt` 只含 `matplotlib`（绘图用），dev 文件额外带 `pytest` |
| 可编辑安装（推荐给开发者） | `pip install -e ".[dev]"` | 同时注册 `media-quality-lab` 控制台命令，依赖与 `pyproject.toml` 一致 |
| 仅跑体检（不画图） | `pip install -e .` | 体检流水线只用标准库 + FFmpeg，无需 `matplotlib` |

## 2. 配置 FFmpeg 工具链

路径不写进代码、不入库：

```powershell
Copy-Item config\toolchain.example.json config\toolchain.local.json
```

```json
{
  "ffmpeg_path": "<FFmpeg 安装目录>/bin/ffmpeg.exe",
  "ffprobe_path": "<FFmpeg 安装目录>/bin/ffprobe.exe"
}
```

生效规则（实现见 `core/toolchain.py`）：

- 两个字段都必须是非空字符串，否则报"配置项 xxx 必须是非空字符串"；
- 相对路径按**仓库根目录**解析，也支持绝对路径；
- 目标必须存在且是文件；
- 文件缺失或 JSON 非法时，CLI 与三个实验脚本都会在启动阶段退出。

先验证一次工具链是否够用（尤其 `libx265` 与 `libvmaf`）：

```powershell
.\.venv\Scripts\python.exe examples\inspect_toolchain.py
```

## 3. 用 Profile 体检视频（`inspect`）

把待检视频放进目录（**非递归**，只看第一层），然后显式指定一份 Profile：

```powershell
.\.venv\Scripts\python.exe main.py inspect --profile profiles\default.yaml
# 等价写法：
.\.venv\Scripts\python.exe -m media_quality_lab inspect --profile profiles\default.yaml
# 可编辑安装后：
media-quality-lab inspect --profile profiles\default.yaml
```

`--profile` 是**必填项**，没有默认值、没有回退文件。不给就报错退出（退出码 `2`）——猜一个阈值比拒绝执行更危险。

可选参数：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--profile PATH` | 必填 | 规则唯一来源 |
| `--input DIR` | `data/input` | 待检目录，只看第一层 |
| `--output DIR` | `data/output` | 报告根目录 |
| `--run-id ID` | 时间戳 | 本次运行的目录名，可用于区分实验批次 |

行为约定：

- 支持扩展名：`.mp4 .avi .mov .mkv .flv .wmv .webm .m4v .ts`；
- 输入目录不存在 / 不是目录 → 报错退出（`2`）；目录里没有视频 → 报错退出（`2`）；
- 逐 asset 执行：解析元数据 → 与 Profile 逐条比对 → 需要解码的规则跑 FFmpeg 滤镜；
- 单文件异常分析超时上限 600 秒；
- 报告写入 `<output>/<run_id>/run_report.json`，这是本次运行**唯一**的权威结果；
- 结束时打印运行摘要（profile 身份、asset 数、check 完成情况、findings 计数）与报告路径。

成功输出示例：

```text
run: 20261202T203040
profile: short_video_upload 1.0.0 (sha256 6d911abcd6cb…)
effective_config_sha256: a886412b2701c8bd…
assets: 2  execution: completed  verdict: fail
verdict_reason: breach
checks: planned 22 completed 22 failed 0 not_applicable 0 blocked 0 unsupported 0
findings: error 2 warning 2 info 0
report: data/output/20261202T203040/run_report.json
```

当 Profile 里包含 `audio.silence` 时，摘要会在 `findings` 之后多一行：

```text
silence_coverage: checks 1 measured_intervals 1 unclosed_events 0
```

`measured_intervals` 是可以按 position 判定的静音区间数，`unclosed_events` 是到文件结束
仍没有停止时间的区间数。`unclosed_events > 0` 表示静音没有被测全，此时
`event_count.details.all_silence_intervals_measured` 为 `false`；这些都只是观测信息，
不参与 criteria，也不改变 verdict。Profile 不含该规则时这一行不会打印（打印 `0 / 0`
会被读成"测全了"）。

退出码：

| 退出码 | 含义 |
| --- | --- |
| `0` | 全部检查执行完成，且没有 `fail` 级别的 finding |
| `1` | 全部检查执行完成，但至少有一条 `fail` |
| `2` | 配置错误：参数、Profile、工具链有问题，没有检任何视频 |
| `3` | 检查不完整：有本该执行的 check 没执行（blocked / failed / unsupported），结论只是下界 |

注意 `3` 优先于 `1`：只看退出码的调用方不能把一个残缺的结论当成最终结论。`not_applicable` 不算缺口（规则本身不适用于该文件），它只会让 asset 的 `execution_status` 变成 `partial`。

不带子命令时不再执行任何体检，只打印用法并返回 `2`：

```text
media-quality-lab: no command given
  inspect a directory with an explicit profile:
      media-quality-lab inspect --profile profiles/default.yaml
  check a profile without decoding any media:
      media-quality-lab profile validate <profile>
  measure the HEVC bitrate ladder:
      media-quality-lab export-ladder
  see every option:
      media-quality-lab --help
```


## 4. Profile 配置校验（`profile validate`）

在跑视频之前先回答一个配置问题：**这份 Profile 能不能执行？执行起来到底长什么样？**

```powershell
.\.venv\Scripts\python.exe -m media_quality_lab profile validate tests\contract\fixtures\profiles\profile_ugc_short_video.yaml
# 可编辑安装后：media-quality-lab profile validate <profile.yaml>
```

这条命令只做三件事，且**不调用 FFmpeg / FFprobe、不读任何视频**：

1. 走完 Loader 的三阶段（解析 → Schema 校验 → 语义校验）；
2. 打印解析后的 `ResolvedProfile`：规则清单与执行顺序、**生效参数**（Registry 补齐的默认值标 `(default)`）、判定条件与最终 severity；
3. 打印身份 Hash：`profile_sha256`（作者写了什么）与 `effective_config_sha256`（实际怎么跑，含 Registry 补齐的默认值与 `registry_digest`）。

成功输出示例（节选）：

```text
Profile
  profile_id              ugc_short_video
  profile_version         1.0.0
  profile_schema_version  1

Identity
  profile_sha256           d3c51381...6cc1ab8d
  effective_config_sha256  6b2f1773...e83233
  registry_digest          acff73e3...5d3f115b6

Resolved checks (11)
   9. video.black_screen  [video]  severity=error
    params:   black_picture_ratio=0.98, black_pixel_threshold=0.1, min_candidate_duration_seconds=0.5
    criteria: max_single_interval_seconds=0.5, max_total_seconds=2.0
    runtime:  probe_result, video_stream, ffmpeg_filter:blackdetect
```

判定与退出码：

| 情况 | 退出码 | 输出位置 |
| --- | --- | --- |
| Profile 可执行 | `0` | stdout |
| 读不到、非 UTF-8、Schema 不合法、语义矛盾、规则未知或重复、依赖缺失 | `2` | stderr |

失败时会给出精确位置，例如：

```text
profile validate: FAILED: config/profiles/bad.yaml
  config/profiles/bad.yaml: checks[0].criteria: min_fps=60 is above max_fps=24; no measurement can satisfy both
  nothing was inspected; fix the entry above and run again
```

两点口径需要特别注意：

- `runtime:` 行是**运行时能力**（是否有视频流、能否跑 `blackdetect` 滤镜等），缺失时该条 check 记为 `not_applicable`/`blocked`，**不会**被判成 PASS，也不会因为 Profile 没写而报错；
- 校验阶段**不会**因为 asset 不具备某项能力而失败——那是执行阶段的事，退出码 `1`/`3` 留给 `inspect`。

## 5. 码率阶梯测量（`export-ladder`）

体检回答的是"这条视频够不够格"，这个子命令回答的是另一类问题：**同一份母版压到不同码率，质量掉了多少**。它按清单逐档解码比对，是实验命令而不是配置命令——会真跑 FFmpeg，四档约几分钟。

```powershell
.\.venv\Scripts\python.exe -m media_quality_lab export-ladder
# 可编辑安装后：
media-quality-lab export-ladder
```

可选参数：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--manifest PATH` | `data/experiments/hevc_ladder_manifest.json` | 四档样本清单（含 `expected_frames`） |
| `--reference PATH` | `data/reference/reference_720p_ffv1.mkv` | FFV1 无损母版，不入库 |
| `--output DIR` | `data/experiments/quality_metrics/hevc_ladder_v1` | 输出目录，**必须不存在或为空** |
| `--model NAME` | `vmaf_v0.6.1` | VMAF 模型 |
| `--expected-frames N` | 取清单里的 `expected_frames` | 逐帧覆盖校验口径 |

行为约定：

- 母版或清单缺失、清单无样本、输出目录非空 → 直接退出（`2`），**不写任何文件、不覆盖任何文件**；
- 每档先 FFprobe 对齐五项（宽、高、像素格式、帧率、帧数）与时长（容差 0.05 s），不一致即该档失败；
- 每档每指标的逐帧数必须等于期望帧数，否则该指标判 `FAILED_VALIDATION`；
- 单档单指标计算超时 1200 秒；
- **不发明阈值**：报告只写测量值，没有 PASS / FAIL 判定，也没有"建议码率"。

产出：

| 文件 | 内容 |
| --- | --- |
| `quality_ladder_report.json` / `.csv` | 完整报告：每档 probe 结果、三项指标、逐帧统计日志路径 |
| `ladder_summary.json` | 精简版：每档 target 码率与实测视频流码率、PSNR / SSIM / VMAF、`measurement_status` |

`measurement_status` 只有两个取值：`MEASURED`（四档全部测量成功）与 `PARTIAL`（至少一档失败，失败档**保留在列表里**并标 `sample_status`，不删除）。

退出码：

| 退出码 | 含义 |
| --- | --- |
| `0` | 所有档位测量成功 |
| `1` | 跑完了，但至少一档失败（失败档保留） |
| `2` | 请求无法执行（清单 / 母版缺失、清单为空、输出目录非空），未写任何文件 |

母版与四档样本都不入库，仓库里只有报告与逐帧指标日志。默认清单 `hevc_ladder_manifest.json` 指向历史单母版口径（720p / 30 fps / 969 帧），重跑需自备 `data/reference/reference_720p_ffv1.mkv`。仓库当前入库的阶梯结果（`quality_metrics/konvid_ladder_v1/`）走的是真实序列口径，做法见下。

一份清单只描述"一个参考 + 若干失真样本"，所以多序列要逐序列调用：

```powershell
# 1) 生成 FFV1 母版 + 四档样本 + 单序列清单（序列取自 data\input\datasets\konvid-1k）
.\.venv\Scripts\python.exe scripts\generate_konvid_ladder.py --sequences 10008004183.mp4,4265466447.mp4

# 2) 逐序列测量：参考 = 该序列自己的母版
.\.venv\Scripts\python.exe -m media_quality_lab export-ladder `
    --manifest data\experiments\konvid_ladder_v1\manifest_10008004183.json `
    --reference data\reference\konvid_ladder_v1\10008004183_ffv1.mkv `
    --output data\experiments\quality_metrics\konvid_ladder_v1\10008004183
```

生成脚本按源文件原始分辨率与帧率建母版，不缩放、不改帧率；产物已存在即拒绝重跑。测量时两侧时间轴按参考视频真实帧率重建（支持 `30000/1001`、`2997/100` 这类分数帧率），清单里的 `expected_fps` 与参考不符会整轮拒绝，不写半份报告。旧入口 `scripts/run_quality_ladder.py` 保留同名，内部转调本命令，参数不变。

## 6. 导出编码契约（`export-contract`）

这个子命令回答的问题不是"这条视频好不好"，而是：**我已经测过的码率点，能不能交给别的系统直接用**。它把 `codec_rd_points.csv` 聚合成一份带版本号和溯源哈希的契约文件，**不测量、不解码、不调 FFmpeg**，几毫秒完成，可以安全地放进 CI 或被打包脚本调用。

```powershell
.\\.venv\\Scripts\\python.exe -m media_quality_lab export-contract
# 可编辑安装后：
media-quality-lab export-contract
```

可选参数：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--points PATH` | `data/experiments/codec_rd_v1/codec_rd_points.csv` | 已测 RD 点表 |
| `--output PATH` | `data/experiments/codec_rd_v1/ladder_contract.json` | 契约输出路径 |
| `--force` | 关 | 目标已存在时必须显式加，才允许覆盖 |

行为约定：

- 只接受 `status=SUCCESS` 的行；跳过行会写进 `caveats`，不静默丢弃、也不补猜；
- 任一必需列为空或非数值即跳过该行，**不把缺失值读成 0**；缺必需列整体返回 `2`；
- 按 `(codec, target_bitrate_kbps)` 跨序列聚合：实测码率与各项质量取均值，VMAF 另记跨序列最差帧；
- 契约里**没有**阈值、没有 pass / fail、没有"推荐码率"——判据属于消费方，写在这里就是越权；
- 目标文件已存在且未加 `--force` → 直接返回 `2`，不覆盖。

契约形状（节选）：

| 字段 | 含义 |
| --- | --- |
| `contract_version` | 契约格式版本，当前 `1.0`；结构变化才增，不随数据变 |
| `producer` | 固定 `MediaQualityLab`，消费方可据此做来源校验 |
| `source` | 点表相对路径、行数、sha256——数据换了这里必变 |
| `scope` | 本契约覆盖的编码器与目标码率区间，明示"只在这个范围内成立" |
| `points[]` | 每个 `(codec, target)` 的实测码率、实测/目标比、VMAF 均值与最差帧、PSNR、SSIM、逐序列明细 |
| `caveats[]` | 跳过行清单与口径说明（样本量、源本身是有损压片等） |

退出码：

| 退出码 | 含义 |
| --- | --- |
| `0` | 契约已写入 |
| `1` | 点表里没有任何可用点（全部失败或缺值），未写文件 |
| `2` | 请求无法执行（点表缺失、缺必需列、目标已存在且未 `--force`），未写任何文件 |

当前契约建立在 `codec_rd_v1` 阶段：6 条 KoNViD-1k 真实序列 × libx264 / libx265 × 300 / 600 / 1000 / 1500 kbps，48 个点全部 SUCCESS。**覆盖范围之外没有数字**——上一档不存在，就不要编一个。

## 7. 规则只来自 Profile

规则全部写在 Profile 里，仓库默认的一份是 `profiles/default.yaml`，共 18 条 check：

| rule_id | 类别 | criteria（判定条件） | severity |
| --- | --- | --- | --- |
| `file.allowed_extension` | 容器 | `allowed_extensions: .mp4 .mov` | error |
| `file.video_stream_required` | 流布局 | `required: true` | error |
| `file.audio_stream_required` | 流布局 | `required: true` | warning |
| `video.resolution` | 画面几何 | 长边 ≥ 1280、短边 ≥ 720 | error |
| `video.frame_rate` | 画面几何 | 24–60 fps | error |
| `video.duration` | 画面几何 | 1–180 秒 | error |
| `video.codec` | 编码 | `allowed: h264 hevc` | warning |
| `video.bitrate` | 码率 | ≥ 1 000 000 bps | warning |
| `video.black_screen` | 异常测量 | 空（只测量） | — |
| `video.freeze` | 异常测量 | 空（只测量） | — |
| `video.blur` | 异常测量 | 空（只测量） | — |
| `audio.integrated_loudness` | 音频 | 空（只测量） | — |
| `audio.loudness_range` | 音频 | 空（只测量） | — |
| `audio.sample_peak` | 音频 | 空（只测量） | — |
| `audio.true_peak` | 音频 | 空（只测量） | — |
| `audio.clipping` | 音频 | 空（只测量） | — |
| `audio.silence` | 音频 | 空（只测量） | — |
| `av_timing.stream_duration_consistency` | 音视频时序 | 空（只测量） | — |

三条约定：

- **checks[] 的存在与否就是开关**：不写这条 check 就是不执行它，没有额外的 `enabled` 字段。
- **criteria 是业务判断，params 是测量口径**：`criteria` 决定 PASS / WARNING / FAIL，`params` 决定怎么量（例如黑屏最短时长、模糊抽样间隔）。改 `params` 会改变测量值，改 `criteria` 会改变判定，两者都会改变 `effective_config_sha256`。
- **severity 只在偏离 Registry 默认值时才写**：`severity_override` 钉住"我们验证过的响度"，避免 Registry 默认值日后变化时静默变严。

事件规则（黑屏 / 冻结 / 模糊）与音频规则（响度 / 峰值 / 削波 / 静音）在默认 Profile 里 **criteria 为空**，因此 `evaluation_status=not_evaluated`：只记录测量值，不发明阈值。要判定就显式写 criteria，并同时升 `profile_version`。

音频规则需要音频流：无声轨的素材会让 7 条音频与时序规则变成 `not_applicable`，该资产的 `execution_status` 因此为 `partial`。这是"前提不成立"，不是执行失败。

## 8. `run_report.json` 的字段

顶层：

| 字段 | 说明 |
| --- | --- |
| `schema_version` | 报告 schema 版本 |
| `context` | 运行上下文：`run_id`、起止时间、`application`、`toolchain`、`profile_ref`、`effective_config_sha256`、`effective_config_snapshot`、`runtime` |
| `execution_status` | `completed` / `partial` / `failed` |
| `quality_verdict` | `pass` / `warning` / `fail` / `not_evaluated` |
| `coverage` | `planned` / `completed` / `failed` / `skipped` / `not_applicable` / `blocked` / `unsupported` 计数 |
| `assets[]` | 每个文件一条结果 |
| `summary` | 运行级计数：`asset_count`、`finding_count`、`findings_by_severity{error,warning,info}`，全部由 `assets[]` 派生并与之交叉校验 |
| `warnings[]` | 运行期提示（例如某条规则因能力缺失被 blocked 的原因） |

`assets[]` 每条：

| 字段 | 说明 |
| --- | --- |
| `asset_id` / `display_name` / `sha256` / `size_bytes` | 文件身份 |
| `execution_status` / `quality_verdict` / `coverage` | 该文件的执行状态、判定与覆盖度 |
| `media_info` | 归一化后的媒体元数据（编码、分辨率、帧率、码率、时长、流数量等） |
| `checks[]` | 每条规则的结果，见下表 |

`checks[]` 每条：

| 字段 | 说明 |
| --- | --- |
| `check_result_id` / `rule_id` / `category` | 身份 |
| `execution_status` | `completed` / `failed` / `blocked` / `unsupported` / `not_applicable` |
| `evaluation_status` | `pass` / `warning` / `fail` / `not_evaluated` |
| `measurements[]` | 测量值：`metric_name`、`value`、`unit`、`scope`、`time_range` 等 |
| `findings[]` | 判定结论：`severity`、`message_code`、`message`、`measurement_refs` |
| `criteria_applied` | 实际生效的判定条件（可直接对照 Profile 那一行）；其 `not_configured` 列出该规则可判但 Profile 未配置的维度 |
| `skip_reason` | 只在 `not_applicable` / `blocked` / `unsupported` 下有值：`code`（`NO_AUDIO_STREAM` / `MEASUREMENT_UNAVAILABLE` / …）与 `message`；其余状态为 `null` |
| `duration_ms` / `error` | 耗时；执行异常时的错误说明 |

**`measurements` 与 `findings` 是两个不同的东西**：前者回答"量到了什么"，后者回答"是否达标"。一条 check 可以有 measurements 而 findings 为空（事件规则只测量），也可以有 findings 而 measurements 被裁剪（错误场景）。

### 复核 `effective_config_sha256`

`context.effective_config_snapshot` **就是** `context.effective_config_sha256` 的原像，不是 Profile 原文，也不含作者说明。它只有三个键：

| 键 | 内容 |
| --- | --- |
| `profile_schema_version` | Profile 文档 schema 版本 |
| `checks[]` | 真正执行的规则，按 `rule_id` 升序，每条只含 `rule_id`、`params`、`criteria`、`severity` |
| `registry_digest` | 本轮使用的规则注册表摘要 |

复核只需报告本身，不必依赖本工具：把该对象按 RFC 8785（JCS）序列化后取 SHA-256，应等于 `context.effective_config_sha256`。`params` 里写的是**合并 Registry 默认值之后**的实参，所以省略参数与显式写同样的默认值得到同一个摘要；改作者说明、`profile_id`、文档 hash 都不会改变它，改参数、阈值、`severity` 或 `registry_digest` 则一定改变。


## 9. 异常检测的口径

| 项目 | 默认参数 | 说明 |
| --- | --- | --- |
| 黑屏 `blackdetect` | 最短 2 s、`pic_th=0.98`、`pix_th=0.10` | 按原始帧率检测，输出起止时间与时长 |
| 冻结 `freezedetect` | 噪声容差 0.001、最短 2 s | 同上 |
| 模糊 `blurdetect` | 1 fps 抽样 | 无参考模糊指标，**不设通用合格阈值**，需结合分辨率与内容校准 |
| 信号统计 `signalstats` | 1 fps 抽样 | 记录 YAVG/YMIN/YMAX/UAVG/VAVG 的统计值 |

## 10. 测试

```powershell
.\.venv\Scripts\python.exe -m pytest          # 492 passed
.\.venv\Scripts\python.exe -m pytest -q tests\test_cli_inspect.py
.\.venv\Scripts\python.exe -m pytest -q -m integration    # 只跑真实工具链用例
```

常规用例不需要 FFmpeg：所有外部进程调用都被 monkeypatch，任何机器都能跑完整套件。命令相关模块各管一件事：

- `tests/test_cli_inspect.py`：`inspect` 的命令契约——Profile 必填、退出码 `0/1/2/3`、事件规则只测量、报告 JSON 可往返；
- `tests/test_cli_profile_validate.py`：`profile validate` 的三阶段校验与错误定位；
- `tests/test_cli_export_ladder.py`：`export-ladder` 的命令契约——拒绝覆盖、清单 / 母版缺失的 `2`、全成功 `0` / 有档失败 `1`、`ladder_summary.json` 不出现任何判定字段；
- `tests/test_ladder_export.py`：测量口径本身——帧率按参考视频真实值重建两条时间轴（含 `30000/1001`、`2997/100`）、非法帧率拒绝而非取整、三项指标统一拿到参考路径、清单帧率与参考不符时整轮拒绝且不建报告目录；
- `tests/test_default_profile_migration.py`：`profiles/default.yaml` 与旧 `config/quality_rules.json` 的逐字段 parity（旧文件已归档到 `docs/migration/legacy_quality_rules.json`）；
- `tests/test_check_publication_metadata.py`：发布卫生检查——编辑器注入的头部元数据与尾部声明必须被拦下，正文讨论 AIGC 不能被误报。

`tests/integration/` 是另一层：用 `python -m media_quality_lab` 起**真实独立进程**，配真实 FFmpeg 编码的小样本，没有可用工具链时整体 skip（`config/toolchain.local.json` 指向的 ffmpeg / ffprobe 必须可执行）。

- `tests/integration/test_cli_process_exit_codes.py`：四种进程退出码的真机用例——干净视频 `0`、阈值不满足 `1`、缺 `--profile` / Profile 不存在 / 输入目录不存在 / 空批次 `2`、报告不可写 `3`。
- `tests/integration/test_cli_inspect_profiles.py`：Profile 决定执行行为而非仅被读取——规则缺席则不产生检查、`severity_override` 只改判定不改测量、省略的参数取 Registry 默认值、默认 Profile 是唯一规则来源、缺 Profile 不会回落到归档的旧配置。

发布卫生检查也可单独跑，CI 与本地 hook 用的是同一个脚本：

```powershell
.\.venv\Scripts\python.exe scripts\check_publication_metadata.py           # 检查仓库文档
.\.venv\Scripts\python.exe scripts\check_publication_metadata.py docs\usage.md   # 检查指定文件
```

本地想让它提交前自动拦截，执行一次 `pre-commit install` 即可；规则不另存一份，仍由上面的脚本判定。

## 11. 排错

| 现象 | 原因 | 处置 |
| --- | --- | --- |
| 输出 `no command given` | 没给子命令，或旧用法（无子命令批量体检）已被移除 | 用 `inspect --profile <path>` |
| 报 `the following arguments are required: --profile` | 只写了 `inspect` | 显式给一份 Profile，没有默认值 |
| 报 `profile file not found` | 路径写错 | 相对路径按**仓库根**解析，或直接写绝对路径 |
| 退出码 `3` 且 `blocked > 0` | 环境缺能力（例如没有 `blackdetect` 滤镜 / FFmpeg 不可用） | 看 `warnings[]` 与 `checks[].error`；补齐工具链后重跑。**不要**把退出码 `3` 当成 PASS |
| 退出码 `3` 且 `unsupported > 0` | Profile 里的 rule_id 依赖当前构建不具备的执行器 | 跑 `profile validate` 看该条的 `runtime:` 行 |
| 退出码 `2` 且提示 schema 不符 | Profile 结构或字段类型错 | 错误信息会给出精确路径，如 `checks[0].criteria: ...` |
| 报 `no supported video found` | 输入目录为空，或视频在子目录里 | 扫描非递归，把文件放到第一层 |
| 某条事件规则 `not_applicable` + `NO_SAMPLED_FRAMES` | 视频太短，抽样不到画面帧 | 属正常行为；换更长的素材，或延长 `sample_interval_seconds` 之下的可用窗口 |
| `criteria_applied` 为空、`evaluation_status=not_evaluated` | 该规则在 Profile 里没写 criteria（默认 Profile 的三条事件规则如此） | 需要判定就在 Profile 里补 criteria，并升 `profile_version` |
| 摘要里 `verdict: not_evaluated` + `verdict_reason: measurement_only` | 全轮只测量、没有可判的条件 | 同上 |
| 摘要里 `verdict: not_evaluated` + `verdict_reason: blocked` | 有检查本应执行但没跑成（缺 FFmpeg / 缺滤镜 / 分析失败） | 看 `coverage` 与 `warnings`，修环境后重跑 |
| 报 `PermissionError: ... pytest-current` | Windows 上系统临时目录的符号链接无法清理 | 仓库已通过 `--basetemp=.pytest_tmp` 规避 |

---
