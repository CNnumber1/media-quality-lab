# 事件与音频指标的边界实测（N1，2026-12-03）

这份记录回答的是 KoNViD-1k 那 200 条自然素材回答不了的问题。分布能说明"自然素材里
黑屏段最长 0.7674 s"，但说明不了"阈值正好卡在 0.5 s 时检测器报什么"、"黑屏写满片尾
会不会被算进累计时长"、"有损容器里的削波还能不能被测出来"。这些问题只能靠构造样本
回答，因为构造样本自带 ground truth。

样本本身的**视频不入库**（`data/input/` 在 `.gitignore` 里，可随时重生成），入库的是
生成器、manifest 与这份实测记录：

| 产物 | 路径 | 是否入库 |
| --- | --- | --- |
| 生成器 | `scripts/calibration/generate_event_fixtures.py` | 是 |
| 构造式与实测值 | `tests/fixtures/manifests/event_boundary_cases.json` | 是 |
| 回归测试 | `tests/integration/test_event_detection_fixtures.py` | 是 |
| 22+1 个样本视频 | `data/input/calibration_event_fixtures/` | 否 |

## 0. 验证基线（本文所有数字的适用范围）

这份文件里的"FFmpeg 怎么表现"不是 FFmpeg 的通性，是**某个具体构建**的表现。黑屏段能精确
报到 1 帧、`freezedetect` 的 `d` 是闭区间下限、`clipping_ratio` 在有损容器上归零，都是
在下面这条构建上实测出来的：

| 角色 | 构建 | 平台 | 声明位置 |
| --- | --- | --- | --- |
| 本机测量基线 | `2025-05-15-git-12b853530a-essentials_build-www.gyan.dev` | Windows x86_64 | `config/ffmpeg-baseline.json` → `local-windows-gyan-2025-05-15-git-12b853530a` |
| CI 回归基线 | `n8.1.4`（FFmpeg-Builds `autobuild-2026-12-02-15-56`，`linux64-gpl`，SHA-256 固定在声明文件里） | Linux x86_64 | `config/ffmpeg-baseline.json` → `ci-linux-ffmpeg-n8.1.4-gpl` |

两条基线分工不同，不能混着读：

- **精确值只对本机测量基线成立。** 表里的 `0.0333 s`、`0.2677` 这类数字来自 Windows 构建，
  CI 那条构建没有逐项复测过同样的数字，所以它不构成对 CI 基线的事实陈述。
- **回归断言只锁跨版本稳定的性质。** `tests/integration/test_event_detection_fixtures.py`
  断言的是"事件存在/闭合/不被拆段/时长在同一量级"，冻结时长用 0.1 s 容差而不是帧级值，
  为的就是让两条基线都能通过。帧级边界不进断言，进文档。
- **未声明的构建一律视为未验证。** 换一条 FFmpeg 构建跑，结论不自动迁移；`d` 参数是否仍
  不生效、`freezedetect` 边界是否仍是闭区间，都要重新测一遍才算数。CI 用
  `MQL_STRICT_TOOLCHAIN=1` 把"未声明构建"判成失败，就是为了不让这种迁移悄悄发生。
- **移动基线是一次需要审查的改动。** `config/ffmpeg-baseline.json` 只指向固定 release tag
  和固定哈希，不跟 `latest` 走；改动它等于宣布旧测量作废，必须重测后再改。

安装与校验脚本：`scripts/install_pinned_ffmpeg.py`（下载、校验哈希、失败不回退）、
`scripts/verify_toolchain_baseline.py --strict`（拒绝未声明构建）。

`--strict` 查两件事，缺一不可：

1. 解析到的 `ffmpeg` / `ffprobe` 属于 `role: ci` 的声明条目——本机那条 `local_measurement`
   不算，它只能给本文的数字作证，不能充当 CI 的回归基线。
2. 这两个可执行文件的真实路径落在安装器刚解压的目录里。安装器把该目录写进
   `MQL_PINNED_FFMPEG_BIN`（`$GITHUB_ENV`），校验时据此比对。只比版本字符串是不够的：
   runner 镜像自带的 FFmpeg 可能印出同一行 banner，那样"用的是固定构建"就退化成了一次
   字符串比较，而归档根本没被用过。

本机测量基线另带 provenance（`config/ffmpeg-baseline.json` → `provenance`）：`-version`
输出、`-buildconf`、以及两个二进制的 SHA-256。这样本文的数字可以追溯到具体字节，而不是
追溯到"某天某版本号"——同一天也可能存在其他构建印出同样的 banner。

CI 侧的闭合证据只能是 GitHub Actions 的真实运行记录：安装的是声明里的 `n8.1.4`、`--strict`
通过、集成套件在这条构建下通过。本机跑绿测试不能替代这一步。

## 1. 样本集

统一 320x240 / 30 fps。选 30 fps 是为了让"边界值"能按整数帧精确构造：候选上限
0.4667 / 0.5 / 0.8 s 正好是 14 / 15 / 24 帧，不会因为帧率粗糙把 0.4667 变成 0.5。
视频类样本统一 3.0 s，异常段放中间——FFmpeg 的黑屏与冻结检测只在事件**结束**时才打印
结束时间，贴着片尾的事件必然变成未闭合事件，这一点单独用 EOF 样本覆盖。

视频轨一律无损编码（`-crf 0 -preset ultrafast`）。原因来自一次失败复现：同一段 1.5 s
冻结用有损 `ultrafast` 编码后，`freezedetect` 把起点推迟 0.07~0.3 s 并切成 0.233 s +
1.2 s 两段；换无损后起点精确回到 1.000 s。样本里只允许有一个被标定的异常，不允许把
编码噪声也带进来当第二个变量。

23 个样本分为五类：黑屏 6 个、冻结 4 个、模糊 4 个、音频 8 个（静音 5 + 削波 3）、
无音轨 1 个。

## 2. 黑屏：长度精确，但 `d` 参数不生效

构造 1.5 s 彩 + N 帧黑 + 1.5 s 彩，实测：

| 样本 | 构造黑段 | `event_count` | 已闭合段 | 实测单段时长 | 累计时长 |
| --- | --- | --- | --- | --- | --- |
| `black_none` | 0 | 0 | 0 | — | 0 |
| `black_1f_0p033` | 1 帧 = 0.0333 s | 1 | 1 | 0.0333 s | 0.0333 s |
| `black_14f_0p467` | 14 帧 = 0.4667 s | 1 | 1 | 0.4667 s | 0.4667 s |
| `black_15f_0p500` | 15 帧 = 0.5000 s | 1 | 1 | 0.5000 s | 0.5000 s |
| `black_24f_0p800` | 24 帧 = 0.8000 s | 1 | 1 | 0.8000 s | 0.8000 s |
| `black_eof_0p600` | 18 帧，写满片尾 | 1 | 0 | — | **0** |

两条必须记住的事实：

1. **`blackdetect` 的 `d` 参数在这套工具链上不过滤短黑段。** 0.0333 s 的黑段在
   `d=0.1 / 0.5 / 0.8 / 2.0 / 5.0` 下全部上报，起止完全相同。这意味着
   `profiles/default.yaml` 里 `video.black_screen.params.min_candidate_duration_seconds: 2.0`
   并没有起到"短于 2 s 不算"的作用，黑屏"多长算超标"只能在 checks 层用
   `max_single_interval_seconds` 决定，`max_event_count` 也不能当作"严重黑屏次数"读
   ——它会把 0.03 s 的闪黑一并数进去。
2. **写到片尾的事件不进累计时长。** EOF 样本的 `event_count` 是 1，但
   `total_duration_seconds` 是 0，因为它没有 `end_seconds`。推论：一段整段变黑的素材，
   `max_total_seconds` 类的规则会给它 0 s，也就是**放过**。任何"累计时长"型阈值都必须
   同时看 `unclosed_events`。

## 3. 冻结：`d` 是可靠的闭区间过滤器

冻结段从 1.0 s 开始，实测：

| 样本 | 构造冻结 | 已闭合段 | 实测时长 | 累计时长 |
| --- | --- | --- | --- | --- |
| `freeze_none` | 0 | 0 | — | 0 |
| `freeze_15f_0p500` | 15 帧 = 0.5 s | 1 | 0.5 s | 0.5 s |
| `freeze_45f_1p500` | 45 帧 = 1.5 s | 1 | 1.5 s | 1.5 s |
| `freeze_eof_0p600` | 18 帧，到片尾 | 0 | — | 0（1 个未闭合，起点 1.0 s） |

`d` 的边界实测（同一批样本换 `freezedetect` 的 `d`）：

| 冻结长度 | `d=0.4` | `d=0.5` | `d=0.51` | `d=1.5` | `d=1.51` |
| --- | --- | --- | --- | --- | --- |
| 0.5 s | 上报 | 上报 | 不上报 | 不上报 | 不上报 |
| 1.5 s | 上报 | 上报 | 上报 | 上报 | 不上报 |

即 `d` 是**闭区间下限**，`时长 >= d` 才上报。所以 `d` 可以当"最短候选冻结"的可信过滤器，
而黑屏的 `d` 不行——同一个 Profile 里两个 `d` 参数语义不同，这一点必须写清楚。

与黑屏同理，EOF 冻结的累计时长为 0，"整段卡住"的素材不会触发 `max_total_seconds`。

## 4. 模糊：方向可信，绝对值不可移植

同一段运动画面加不同强度的 `gblur`，`blurdetect` 的 `score_mean`：

| 样本 | `gblur sigma` | `score_mean` |
| --- | --- | --- |
| `blur_sigma0` | 0（清晰） | 4.580 |
| `blur_sigma1` | 1 | 6.100 |
| `blur_sigma3` | 3 | 10.837 |
| `blur_sigma6` | 6 | 17.909 |

单调递增，方向确定：**分数越高越糊**。注意这与 Profile 里 `min_score_*` 的字段名
（"低于即违规"）方向相反，命名与语义的错位需要在口径文档里说明，否则会被读反。

能得出的结论只有"方向可信 + 在这套素材与分辨率上量级如何"。绝对值随内容、分辨率、
纹理密度漂移，跨素材不可移植，因此仍然不能凭这张表给业务阈值。

## 5. 静音：位置分类正确，全片静音的分类是错的

3.0 s、440 Hz 正弦，静音门限 -50 dB、最短 0.5 s：

| 样本 | 构造 | 事件数 | `position` | 累计静音 |
| --- | --- | --- | --- | --- |
| `silence_none` | 全程有声 | 0 | — | 0 |
| `silence_internal_2s` | 中间 2.0 s 无声 | 1 | `internal` | 2.0 s |
| `silence_leading_1p5s` | 前 1.5 s 无声 | 1 | `leading` | 1.5 s |
| `silence_trailing_1p5s` | 后 1.5 s 无声 | 1 | `trailing` | 1.5 s |
| `silence_whole_3s` | 全程无声 | 1 | **`leading`** | 3.008 s |

`silence_whole_3s` 的两处偏差值得记下来：它被分类成 `leading`（首部静音），而不是
"全片无声"这个独立类别；累计时长 3.008 s 也略大于素材的 3.0 s。前者意味着**"整段无声
是否违规"这个问题在当前实现里没有专门的信号**，只能靠"唯一一段静音覆盖了几乎所有时长"
这种间接判断；后者是容器/编码时长取整，量级 8 ms，不影响业务判断但要在口径里注明。

## 6. 削波：`clipping_ratio` 在有损容器上失效

| 样本 | 构造 | integrated | true peak | sample peak | `clipping_ratio` | `flat_factor` | `full_scale` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `clip_reference` | 0.5 倍幅值 | -9.0 LUFS | -5.7 dBTP | -5.72 dBFS | 0.0 | 0.0 | False |
| `clip_saturated` | 1.5 倍幅值，无限幅 | -3.5 LUFS | **+3.6 dBTP** | +3.56 dBFS | **7e-06** | 0.0 | True |
| `clip_hard_clipped` | 1.5 倍幅值，先经 s16 夹平 | -1.9 LUFS | **+0.7 dBTP** | +0.69 dBFS | **7e-06** | 0.0 | True |

`clip_hard_clipped` 是真正被削平过的素材（峰值被夹到 0 dBFS 后编码），它的
`clipping_ratio` 与"只是过载、没削平"的 `clip_saturated` **一模一样，都是 7e-06**。
7e-06 乘以 144000 个采样点约等于 **1** —— 也就是 `peak_count` 恒为 1。

追查下去的原因：`clipping_ratio` 由 FFmpeg `astats` 的 `Peak count`（达到最大值的采样
点个数）除以采样总数得到，而 AAC 解码重建后的波形已经不再有"大量采样点共享同一个最大值"
这个前提，最大值只出现在一个点上。用同一段信号做对照（临时探针，未入库）：

| 容器 | peak | `Peak count` | 采样数 | 比值 | `flat_factor` |
| --- | --- | --- | --- | --- | --- |
| WAV（PCM s16） | 0.000265 dB | 38553 | 144000 | **0.2677** | 22.21 |
| M4A（AAC 192k） | 0.688 dB | 1 | 144384 | **7e-06** | 0.00 |

结论明确：**`clipping_ratio` 与 `flat_factor` 只在无损 PCM 上有意义；在 AAC/MP3/Opus
这类有损容器上恒等于 1/采样数，与素材是否削波无关。** 所以短视频上传场景（必然是有损
交付）里，这一项不是"阈值待定"，而是**当前口径不可用**。可用的过载信号是 `true_peak`：
参考 -5.7 dBTP、硬削 +0.7 dBTP、过载 +3.6 dBTP，三者区分清晰，且 `> 0 dBTP` 天然对应
"超过数字满刻度"这个物理事实。

## 7. 无音轨：分析器抛错，不返回空指标

`audio_absent` 样本只有视频轨。`analyze_audio()` 会抛 `AudioAnalysisError`
（FFmpeg 报 `Stream map '0:a:0' matches no streams`），而不是返回一套空值。
这是需要记住的契约：调用链必须先探测音轨，否则一段纯视频素材会让整条分析抛异常。
KoNViD 那 200 条里 9 条无音轨、产出 67 条 `not_applicable`，说明上游确实做了跳过。

## 8. 这些数据支持什么

* 黑屏、冻结的**时长测量**在帧精度内可信（误差不超过半帧），因此
  `max_single_interval_seconds` 这类"按秒设阈值"的字段有可测量的输入。
* 冻结的 `d` 可以作为候选过滤器使用，且边界是闭区间，可以按 `threshold-ε /
  threshold / threshold+ε` 三档设计回归样本。
* 模糊分数方向确定，可以作为"同一素材变糊"的判据，`min_score_*` 的命名需要与方向对齐。
* 静音的三种位置（leading / internal / trailing）分类正确，可以支撑"片头/片尾静音"
  与"中间掉音"分开判定的设计。
* `true_peak` 可以区分"过载"与"正常"，是当前唯一可用的削波相关业务信号。

## 9. 这些数据不支持什么

* **不支持给任何业务阈值定数。** 边界样本证明的是"检测器在 X 秒时报什么"，不是
  "X 秒算不算违规"。违规线属于业务口径，样本再精确也推不出来。
* **不支持在 `profiles/default.yaml` 里填 criteria。** 填了就等于把校准事实冒充成平台
  标准，`effective_config_sha256` 会变，而依据只有一份自造样本。
* **不支持 `max_total_seconds` 单独使用**（EOF 未闭合事件不进累计），也不支持
  `max_event_count` 单独使用（`blackdetect` 的 `d` 不过滤短段）。
* **不支持用 `clipping_ratio` 做任何业务判定**（有损容器上恒为噪声量级）。
* **不支持把模糊阈值跨素材复用**（绝对值依赖内容与分辨率）。

## 10. 由此发现的实现问题

已登记进 `docs/characterization/known_gaps.md`：

| 编号 | 问题 | 影响 |
| --- | --- | --- |
| G16 | `clipping_ratio` / `flat_factor` 在有损容器上恒为 1/采样数 | 削波检测在真实交付链路上不可用，不能据此设阈值 |
| G17 | `blackdetect` 的 `d` 不过滤短黑段，与 Profile 声明的候选时长不一致 | `max_event_count` 语义失真；Profile 参数看似生效实则装饰 |
| G18 | 全片静音被分类为 `leading`，且累计时长略大于素材 | "整段无声是否违规"缺少直接信号；1.2.0 基线自然集 2/200 同形复现 |
| G19 | 片尾未结束的事件不进累计时长（N2-3 已修：分析层按媒体时长闭合并标记 `end_source=media_eof`） | 修复前"整段黑屏/整段冻结"在累计口径下为 0；修复后有时长，但阈值仍待业务确认 |

### 10.4 G19 修复后的复测

同一批 EOF 样本在修复后重跑（Windows `2025-05-15-git-12b853530a`），结果与构造一致：

| 样本 | 构造 | 修复前 | 修复后 |
| --- | --- | --- | --- |
| `black_eof_0p600` | 1.5 s 彩 + 0.6 s 黑到片尾，媒体时长 2.1 s | `closed 0`、`total_duration 0.0` | `end_source=media_eof`、`end 2.1 s`、`total_duration 0.6 s`、`unclosed 0` |
| `freeze_eof_0p600` | 1.0 s 运动 + 0.6 s 冻结到片尾，媒体时长 1.6 s | `closed 0`、`total_duration 0.0` | `end_source=media_eof`、`end 1.6 s`、`total_duration 0.6 s`、`unclosed 0` |

闭合点是探针给出的媒体时长，不是估计值；`Duration: N/A` 时仍保持未闭合、不参与判定。端到端触发行为见 `tests/integration/test_eof_event_criteria.py`。

## 11. 断言覆盖矩阵（23 个样本）

`tests/integration/test_event_detection_fixtures.py` 对 23 个样本全部有断言，
每个样本至少被一条测试锁定。写这张表的目的很直接：样本存在但没有断言，等于
测量结论没有任何保护，"文档说有、代码不管"的偏差没人会发现。

| 样本 | 类型 | 锁定的断言 | 性质 |
| --- | --- | --- | --- |
| `black_none` | 黑屏 | `test_black_screen_absent_has_no_event` | 无事件（防误报） |
| `black_1f_0p033` | 黑屏 | `test_black_screen_duration_matches_construction` | 半帧精度时长 |
| `black_14f_0p467` | 黑屏 | 同上 | 半帧精度时长 |
| `black_15f_0p500` | 黑屏 | 同上 | 半帧精度时长 |
| `black_24f_0p800` | 黑屏 | 同上 | 半帧精度时长 |
| `black_eof_0p600` | 黑屏 | `test_black_screen_at_eof_is_closed_at_media_end` | EOF 闭合到媒体末尾（G19 已修） |
| `freeze_none` | 冻结 | `test_freeze_absent_has_no_event` | 无事件（防误报） |
| `freeze_15f_0p500` | 冻结 | `test_freeze_duration_matches_construction` | 半帧精度时长 |
| `freeze_45f_1p500` | 冻结 | `test_freeze_long_duration_is_a_single_closed_event` | 长事件不拆分（宽松容差） |
| `freeze_eof_0p600` | 冻结 | `test_freeze_at_eof_is_closed_at_media_end` | EOF 闭合到媒体末尾（G19 已修） |
| `blur_sigma0` | 模糊 | `test_blur_score_increases_with_sigma`、`test_blur_sigma1_is_measured_and_sits_between_neighbours` | 基线参照 + 单调性 |
| `blur_sigma1` | 模糊 | `test_blur_sigma1_is_measured_and_sits_between_neighbours` | 有效测量 + 落在相邻档之间 |
| `blur_sigma3` | 模糊 | 同 blur 两条 | 单调性中间档 |
| `blur_sigma6` | 模糊 | `test_blur_score_increases_with_sigma` | 单调性上沿 |
| `silence_none` | 音频 | `test_silence_absent_has_no_event_but_metrics_are_measured` | 无事件 + 测量确实完成 |
| `silence_internal_2s` | 音频 | `test_silence_position_is_classified` | 位置 = internal |
| `silence_leading_1p5s` | 音频 | 同上 | 位置 = leading |
| `silence_trailing_1p5s` | 音频 | 同上 | 位置 = trailing |
| `silence_whole_3s` | 音频 | `test_silence_whole_file_is_one_interval_covering_the_file`、`test_silence_whole_file_position_is_leading_only_known_gap` | 覆盖整段 + G18 现状回归锁 |
| `audio_absent` | 音频 | `test_absent_audio_track_raises_instead_of_returning_empty_metrics` | 契约：抛错而非空指标 |
| `clip_reference` | 音频 | `test_clipping_ratio_is_blind_on_lossy_media` | 对照组 |
| `clip_saturated` | 音频 | 同上 | 有损链路削波盲区（G16） |
| `clip_hard_clipped` | 音频 | 同上 | 有损链路削波盲区（G16） |

两点需要说清楚：

* `freeze_45f_1p500` 用 0.1 s 的宽松容差，不用半帧。它是"长冻结不被拆段"的
  证据，帧级边界依赖 FFmpeg 构建版本，写死会在换构建时误报——这是 N1 结论
  只对已验证工具链成立（P2）在测试层的对应处理。
* `silence_whole_3s` 的 position 断言锁的是**当前行为**（`leading`），不是期望
  行为，见 G18。修 `position` 语义要动枚举与判定口径，属于需要裁决的设计变更，
  工程侧不擅自改；这条断言变红就说明有人动了它，应同步改写覆盖断言与缺口登记。

## 12. 复现

```powershell
# 生成 23 个样本并回填实测值（约 8 秒）
.venv\Scripts\python.exe scripts\calibration\generate_event_fixtures.py --clean --measure

# 只生成某一类
.venv\Scripts\python.exe scripts\calibration\generate_event_fixtures.py --only freeze

# 只做回归，不写样本目录
.venv\Scripts\python.exe -m pytest tests/integration/test_event_detection_fixtures.py -q
```

manifest 里 `construction` 是构造式、`ground_truth` 是由构造式推出的物理事实、
`observation` 是真机实测值。三栏分开存放就是为了让"构造说不该有、实测却有"或者
"构造说有、实测没有"直接变成可见的差异，而不是变成一句写在文档里的断言。
