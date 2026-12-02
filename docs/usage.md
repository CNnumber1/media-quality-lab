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

## 3. 批量视频体检

把待检视频放进 `data/input/`（**非递归**，只看第一层），然后：

```powershell
.\.venv\Scripts\python.exe main.py
# 等价写法：
.\.venv\Scripts\python.exe -m media_quality_lab
# 可编辑安装后：
media-quality-lab
```

不带子命令时执行上述批量流程（与改造前完全一致）。行为约定：

- 支持扩展名：`.mp4 .avi .mov .mkv .flv .wmv .webm .m4v .ts`；
- 目录不存在 / 不是目录 / 无视频时打印提示后正常退出；
- 逐文件执行：媒体解析 → 规则质检（仅解析成功时）→ 异常分析（始终执行）；
- 单文件异常分析超时上限 600 秒（`ANALYSIS_TIMEOUT_SECONDS`）；
- 结果写入 `data/output/`（自动创建）：`video_report.csv`、`quality_report.csv`、`anomaly_report.csv`；
- 结束时打印三类统计与失败清单。

想对**任意目录**批量处理、且不改动仓库数据目录，用示例脚本：

```powershell
.\.venv\Scripts\python.exe examples\batch_scan_custom_dir.py D:\clips --output report.csv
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

## 5. 质检规则与阈值

规则位于 `config/quality_rules.json`，8 项检查如下（`enabled=false` 可停用，`severity` 只能是 `FAIL` 或 `WARNING`）：

| 检查 | 字段 | 默认阈值 | 严重级别 |
| --- | --- | --- | --- |
| `allowed_extensions` | `values` | `.mp4`、`.mov` | FAIL |
| `video_stream` | `required` | 必须有视频流 | FAIL |
| `resolution` | `min_long_edge` / `min_short_edge` | 长边 ≥1280、短边 ≥720 | FAIL |
| `frame_rate` | `min_fps` / `max_fps` | 24–60 | FAIL |
| `duration` | `min_seconds` / `max_seconds` | 1–180 秒 | FAIL |
| `audio_stream` | `required` | 必须有音频流 | WARNING |
| `video_codec` | `allowed` | `h264`、`hevc` | WARNING |
| `video_bitrate` | `min_bps` | ≥1 000 000 bps | WARNING |

`overall_status` 取所有检查中最严重的一项：任一 `FAIL` 即 FAIL，否则任一 `WARNING` 即 WARNING，全部通过为 PASS。

## 6. 三份报告的字段

**`video_report.csv`**（媒体元数据，一行一文件）：`filename`、`format`、`duration`、`size`、`bit_rate`、`video_codec`、`width`、`height`、`fps`、`video_bit_rate`、`audio_codec`、`sample_rate`、`channels`、`has_video`、`has_audio`、`file_path`、`format_long_name`、`avg_frame_rate`、`r_frame_rate`、`fps_source`、`pixel_format`、`video_stream_count`、`audio_stream_count`、`subtitle_stream_count`、`video_streams_json`、`audio_streams_json`。

> `file_path` 为运行时的真实路径，属于本机信息；`data/output/` 已整体忽略，不会随仓库分发。

**`quality_report.csv`**（规则质检，一行一文件）：`filename`、`overall_status`、`pass_count`、`warning_count`、`fail_count`、`inspection_error`，以及 8 项检查各自的 `*_status` / `*_actual` / `*_expected` / `*_message`（共 32 列）。

`overall_status` 取值：`PASS`、`WARNING`、`FAIL`、`NOT_EVALUATED`（质检引擎自身出错）。媒体解析失败时写 `FAIL`，且所有检查为 `NOT_RUN`。

**`anomaly_report.csv`**（异常分析，一行一文件）：`filename`、`analysis_status`、`black_screen_detected` / `black_screen_event_count` / `black_screen_total_duration_seconds` / `black_screen_events_json`、`freeze_*`（同结构）、`blur_sample_fps` / `blur_sampled_frames` / `blur_score_mean` / `blur_score_min` / `blur_score_max` / `blur_metric`、`signal_sampled_frames` / `yavg_mean` / `ymin_min` / `ymax_max` / `uavg_mean` / `vavg_mean`、`analysis_error`。

CSV 均为 UTF-8 BOM，Excel 直接双击不乱码。

## 7. 异常检测的口径

| 项目 | 默认参数 | 说明 |
| --- | --- | --- |
| 黑屏 `blackdetect` | 最短 2 s、`pic_th=0.98`、`pix_th=0.10` | 按原始帧率检测，输出起止时间与时长 |
| 冻结 `freezedetect` | 噪声容差 0.001、最短 2 s | 同上 |
| 模糊 `blurdetect` | 1 fps 抽样 | 无参考模糊指标，**不设通用合格阈值**，需结合分辨率与内容校准 |
| 信号统计 `signalstats` | 1 fps 抽样 | 记录 YAVG/YMIN/YMAX/UAVG/VAVG 的统计值 |

## 8. 单元测试

```powershell
.\.venv\Scripts\python.exe -m pytest        # 57 passed
.\.venv\Scripts\python.exe -m pytest -q tests\test_quality_analyzer.py
```

测试不需要 FFmpeg：所有外部进程调用都被 monkeypatch。

## 9. 排错

| 现象 | 原因 | 处置 |
| --- | --- | --- |
| 启动即报"找不到工具链配置文件" | 未创建 `config/toolchain.local.json` | 从 `toolchain.example.json` 复制并填路径 |
| 报"配置项 ffmpeg_path 指向的文件不存在" | 路径写错，或相对路径误按当前目录理解 | 相对路径一律相对**仓库根**；或直接写绝对路径 |
| 报"没有发现视频文件" | `data/input/` 为空，或视频在子目录里 | 目录扫描非递归，把文件放到第一层 |
| `quality_report.csv` 全部 FAIL + `media parse failed` | FFprobe 不可执行 / 文件损坏 | 先跑 `examples\inspect_toolchain.py`，再单独用 FFprobe 验证文件 |
| 所有文件都 WARNING（`audio_stream`、`video_bitrate`） | 素材无音轨或码率低于 1 Mbps | 属正常判定，按需调整 `quality_rules.json` |
| `anomaly_report.csv` 出现 `analysis_status=FAILED` | FFmpeg 执行失败或超过 600 秒 | 看 `analysis_error` 列；长视频可提高 `ANALYSIS_TIMEOUT_SECONDS` |
| 报 `PermissionError: ... pytest-current` | Windows 上系统临时目录的符号链接无法清理 | 仓库已通过 `--basetemp=.pytest_tmp` 规避；若自定义配置请保留该参数 |
