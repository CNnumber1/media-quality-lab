# VideoInspector / Media Quality Lab

一个面向"短视频平台上传质检"场景的本地视频质量检测与实验项目：既提供批量视频体检工具（媒体信息解析、规则质检、异常片段检测），也提供一套可复现的 HEVC 码率梯度质量评价实验（PSNR / SSIM / VMAF）。

---

## 一、项目定位与功能

### 1. 批量视频质检主程序（`main.py`）

对 `data/input/` 下的视频逐个体检，三条互不依赖的处理线：

| 处理线 | 作用 | 实现模块 |
| --- | --- | --- |
| 媒体信息解析 | 调用 FFprobe 读取编码、分辨率、帧率、码率、时长等元数据 | `src/probe.py` |
| 规则质检 | 按 `config/quality_rules.json` 中的规则判定 PASS / WARNING / FAIL | `src/quality_analyzer.py` |
| 视频异常分析 | 检测黑屏片段、冻结画面，并抽样评估模糊程度 | `src/video_analyzer.py` |

结果导出为三份 CSV（写入 `data/output/`）：`video_report.csv`、`quality_report.csv`、`anomaly_report.csv`。

规则质检的 8 项检查：`allowed_extensions`、`video_stream`、`resolution`、`frame_rate`、`duration`、`audio_stream`、`video_codec`、`video_bitrate`。默认规则为初始配置（如允许 `.mp4/.mov`、长边 ≥1280、短边 ≥720、帧率 24–60、时长 1–180 秒），见 `config/quality_rules.json`。

### 2. HEVC 码率梯度质量实验（`scripts/`）

以同一段无损参考母版为基准，生成 4 档目标码率（1000 / 500 / 250 / 180 kbps）的 HEVC 样本，逐档计算 PSNR、SSIM、VMAF，产出机器可读报告与质量曲线图。该实验用于回答"码率下降时客观质量如何变化"，是项目当前唯一的定量结论来源。

---

## 二、环境依赖

- **Python**：3.12（本机验证版本 3.12.2）
- **运行依赖**：`requirements.txt` → `matplotlib>=3.8,<4`（仅绘图脚本需要）
- **开发/测试依赖**：`requirements-dev.txt` → `-r requirements.txt` + `pytest>=8,<10`

安装步骤（Windows PowerShell，在项目根目录执行）：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

`.venv/` 已在 `.gitignore` 中忽略，不入库。

---

## 三、FFmpeg / FFprobe 要求

项目不内置 FFmpeg，需要本机安装并支持以下能力：

| 能力 | 用途 | 校验方式 |
| --- | --- | --- |
| `libx265` 编码器 | 两遍编码生成 HEVC 样本 | `ffmpeg -hide_banner -encoders` 中应出现 `libx265` |
| `libvmaf` 滤镜 | 计算 VMAF | `ffmpeg -hide_banner -filters` 中应出现 `libvmaf` |
| `psnr` / `ssim` 滤镜 | 计算 PSNR、SSIM（FFmpeg 自带） | 同上命令可见 |
| `ffprobe` | 读取流信息与帧数（`-count_frames`） | 能正常执行 `ffprobe -version` |

说明：Windows 上官方 essentials 构建通常同时包含 `libx265` 与 `libvmaf`；本项目实验使用的构建经校验二者均可用。若使用发行版仓库安装的 FFmpeg 而缺少 `libvmaf`，VMAF 一档会直接失败，需改用带 `--enable-libvmaf` 的构建。

---

## 四、工具链配置方式

FFmpeg / FFprobe 的路径通过本地配置文件提供，**不写入代码、不入库**。

1. 复制模板：

   ```powershell
   Copy-Item config\toolchain.example.json config\toolchain.local.json
   ```

2. 编辑 `config/toolchain.local.json`，填入本机真实路径：

   ```json
   {
     "ffmpeg_path": "<FFmpeg 安装目录>/bin/ffmpeg.exe",
     "ffprobe_path": "<FFmpeg 安装目录>/bin/ffprobe.exe"
   }
   ```

3. 生效规则（实现见 `src/toolchain.py`）：
   - 两个字段都必须是**非空字符串**，否则报"配置项 xxx 必须是非空字符串"；
   - 相对路径按**项目根目录**解析，也支持绝对路径；
   - 指向的文件必须**存在且是文件**，否则报错；
   - 文件缺失或 JSON 格式错误时，`main.py` 与三个实验脚本都会在启动阶段直接退出。

`config/toolchain.local.json` 已在 `.gitignore` 中忽略，请勿提交。

---

## 五、`main.py` 用法

`main.py` **不接受任何命令行参数**（源码中没有 argparse 入口），运行方式固定：

```powershell
.\.venv\Scripts\python.exe main.py
```

执行行为：

- 扫描目录：`data/input/`（**非递归**，只看该目录第一层文件），支持扩展名 `.mp4 .avi .mov .mkv .flv .wmv .webm .m4v .ts`；
- 目录不存在、路径不是目录、或目录内无视频文件时，打印提示后正常退出；
- 逐文件依次执行：媒体解析 → 规则质检（仅在解析成功后执行）→ 视频异常分析（即使解析失败也会尝试）；
- 单个文件某一环节失败不会中断批处理，失败信息进入对应错误列表，程序结尾统一汇总打印；
- 结果写入 `data/output/`（目录不存在会自动创建）：`video_report.csv`、`quality_report.csv`、`anomaly_report.csv`；
- 单文件异常分析的超时上限为 600 秒（`ANALYSIS_TIMEOUT_SECONDS`）。

控制台会输出每个文件的处理进度、三类统计（解析成功/失败、PASS/WARNING/FAIL 计数、黑屏与冻结事件总数）以及报告输出目录。

---

## 六、单元测试运行方式

```powershell
.\.venv\Scripts\python.exe -m pytest
```

`pytest.ini` 配置：`testpaths = tests`、`python_files = test_*.py`、`addopts = --import-mode=importlib`。当前测试集覆盖 `probe`、`scanner`、`reporter`、`quality_analyzer`、`video_analyzer` 与 `main` 六个模块，全部通过（57 passed）。

---

## 七、HEVC 码率梯度实验复现步骤

### 1. 准备参考母版（需自备）

实验依赖一份**无损参考母版**，仓库中不提供（体积大且涉及素材版权），需自行准备并放到固定路径：

```
data/reference/reference_720p_ffv1.mkv
```

母版规格必须完全满足以下条件，否则脚本会在核验阶段直接报错退出：

| 项目 | 要求 |
| --- | --- |
| 编码 | FFV1 无损 |
| 分辨率 | 1280x720 |
| 像素格式 | `yuv420p` |
| 帧率 | `30/1`（30 fps） |
| 帧数 | 969 帧 |
| 时长 | 约 32.3 秒 |

若手上素材规格不同，需先用 FFmpeg 转成上述规格，例如：

```powershell
ffmpeg -i your_source.mp4 -vf "scale=1280:720,fps=30" -c:v ffv1 -pix_fmt yuv420p -an -sn data\reference\reference_720p_ffv1.mkv
```

转换后务必用 `ffprobe -count_frames` 复核帧数为 969，否则后续对齐校验会失败。

### 2. 依序调用三个脚本

三个脚本均为**无参数的 `main()` 入口**，都必须在项目根目录下运行（脚本内部按 `Path(__file__).resolve().parents[1]` 定位项目根）：

```powershell
# 第一步：两遍编码生成四档 HEVC 样本
.\.venv\Scripts\python.exe scripts\generate_hevc_ladder.py

# 第二步：逐档计算 PSNR / SSIM / VMAF，生成报告
.\.venv\Scripts\python.exe scripts\run_quality_ladder.py

# 第三步：绘制质量曲线图
.\.venv\Scripts\python.exe scripts\plot_quality_ladder.py
```

**第一步 `generate_hevc_ladder.py`**

- 目标码率固定为 `[1000, 500, 250, 180]` kbps，编码参数 `libx265` + `preset medium` + `yuv420p` + `-frames:v 969` + `-fps_mode passthrough`；
- 每档做两遍编码：第 1 遍 `pass=1` 写统计文件，第 2 遍 `pass=2` 出片（并加 `-tag:v hvc1`、`-movflags +faststart`）；
- 输出位置：视频 → `data/experiments/hevc_<rate>k.mp4`；两遍统计 → `data/experiments/passlogs/hevc_<rate>k.stats`；实验清单 → `data/experiments/hevc_ladder_manifest.json`；
- 每个样本生成后立即用 FFprobe 复核编码格式、分辨率、像素格式、帧率、帧数、时长（时长容差 0.05 秒）；
- **防覆盖**：`hevc_ladder_manifest.json` 已存在、任一 `hevc_<rate>k.mp4` 已存在、或对应 `.stats` 已存在时，脚本直接报错退出。重跑前需自行移走这些产物。

**第二步 `run_quality_ladder.py`**

- 前置条件：`data/experiments/hevc_ladder_manifest.json` 必须存在；输出目录 `data/experiments/quality_metrics/hevc_ladder_v1/` 必须**不存在或为空**，否则报错退出；
- 每档在 `.../hevc_ladder_v1/<样本名>/` 下生成 6 个文件：`psnr_frames.log`、`psnr_ffmpeg.log`、`ssim_frames.log`、`ssim_ffmpeg.log`、`vmaf.json`、`vmaf_ffmpeg.log`；
- 对齐策略：参考与失真两路均先 `settb=AVTB,setpts=N/(30*TB)` 重置时间基后再比较，`shortest=1:repeatlast=0`；开工前与每档都会校验参考/样本的宽度、高度、像素格式、帧率、帧数五项完全一致，且时长差不得超过 0.05 秒，否则报"视频对齐失败"并终止；
- 汇总输出：`data/experiments/quality_metrics/hevc_ladder_v1/quality_ladder_report.csv`（UTF-8 BOM）与 `quality_ladder_report.json`，`summary` 按目标码率**从高到低**排序；
- 单档单指标计算超时上限 1200 秒；
- 路径记录：FFmpeg 以项目根为工作目录、输入输出均按**项目相对路径**传入，`quality_ladder_report.json` 中的 `stats_file` / `json_file` / `execution_log` 同样记录为项目相对路径，因此产物中不含本机绝对路径，换机器可直接复现。

**第三步 `plot_quality_ladder.py`**

- 读取上一步的 `quality_ladder_report.json` 的 `summary`，绘图前做强校验：必须恰好 4 档、`sample_status` 为 SUCCESS、PSNR/SSIM/VMAF 三项 `*_status` 均为 SUCCESS、各自帧数均为 969、数值有限、实际视频流码率不重复；
- 横轴使用**实际视频流码率**（`video_stream_bitrate_kbps`，非目标码率），纵轴分别为 PSNR / SSIM / VMAF；
- 输出 `.../hevc_ladder_v1/charts/bitrate_vs_psnr.png`、`bitrate_vs_ssim.png`、`bitrate_vs_vmaf.png`（300 dpi）；
- 若同名 PNG 已存在，脚本会先把旧图备份为 `<文件名>.bak_<时间戳>.png` 再覆盖（备份文件已被 `.gitignore` 忽略）。

---

## 八、指标口径

| 指标 | 计算方法 | 取值字段 | 说明 |
| --- | --- | --- | --- |
| PSNR | FFmpeg `psnr` 滤镜，`stats_version=2` 逐帧统计后取 `average` | `psnr_average_db` | 单位 dB，越高越好；仅亮/色三通道均值的整体平均 |
| SSIM | FFmpeg `ssim` 滤镜逐帧统计后取 `All` | `ssim_all` | 0–1，越高越好 |
| VMAF | FFmpeg `libvmaf` 滤镜，模型 `version=vmaf_v0.6.1`，取 `pooled_metrics.vmaf.mean` | `vmaf_mean` | 0–100，越高越好；`n_threads=2` |
| 帧数校验 | 逐帧统计文件行数 / VMAF JSON 帧数组长度 | `psnr_frames` / `ssim_frames` / `vmaf_frames` | 三项均必须等于 `expected_frames = 969`，否则该指标判为 FAILED_VALIDATION |
| 码率口径 | 目标码率来自清单；实际码率分别记录容器码率与实际视频流码率 | `target_video_bitrate_kbps` / `actual_container_bitrate_kbps` / `video_stream_bitrate_kbps` | 绘图用视频流码率，避免容器开销干扰 |

参考视频的 `expected_frames` 固定为 **969**，任何一档帧数不符都会被判定为对齐失败，实验不会产出"看似合理"的错误结果。

---

## 九、实验结论（四档实测数据）

数据来源：`data/experiments/quality_metrics/hevc_ladder_v1/quality_ladder_report.json` 的 `summary`（本次报告生成时间 2026-11-30，四档全部 SUCCESS，各指标帧数均为 969）。

| 目标码率 | 实际容器码率 | 实际视频流码率 | 文件大小 | PSNR (dB) | SSIM | VMAF |
| --- | --- | --- | --- | --- | --- | --- |
| 1000 kbps | 970.384 kbps | 966.522 kbps | 3.918 MB | 50.391437 | 0.995373 | 96.084154 |
| 500 kbps | 479.839 kbps | 475.986 kbps | 1.937 MB | 47.750530 | 0.992905 | 94.466137 |
| 250 kbps | 240.289 kbps | 236.440 kbps | 0.970 MB | 44.935357 | 0.988946 | 91.347982 |
| 180 kbps | 172.397 kbps | 168.548 kbps | 0.696 MB | 43.507443 | 0.986131 | 88.987802 |

可读出的趋势：

- 四项码率等距下降时，三个指标均单调下降，但**下降速度不同**：从 1000 kbps 降到 180 kbps（码率降至约 17%），PSNR 下降 6.88 dB，SSIM 仅下降 0.0092，VMAF 下降 7.10 分；
- SSIM 全程保持在 0.986 以上，对码率变化最不敏感；PSNR 与 VMAF 的变化幅度接近，说明在本素材上二者判别趋势一致；
- 180 kbps 档 VMAF 仍接近 89，说明该素材（静态性较强的 720p 单场景）属于 HEVC 编码的"容易样本"，不宜据此推断复杂运动内容的表现。

---

## 十、目录结构说明

```
VideoInspector/
├── main.py                     # 批量视频质检主入口（无命令行参数）
├── requirements.txt            # 运行依赖（matplotlib）
├── requirements-dev.txt        # 开发依赖（含 pytest）
├── pytest.ini                  # pytest 配置（testpaths=tests）
├── .gitignore                  # 忽略本机配置、缓存、中间产物与个人素材
├── README.md
├── config/
│   ├── toolchain.example.json  # 工具链配置模板（入库）
│   ├── toolchain.local.json    # 本机实际路径（不入库）
│   └── quality_rules.json      # 规则质检的阈值配置
├── src/
│   ├── __init__.py
│   ├── toolchain.py            # 加载并校验 FFmpeg/FFprobe 配置
│   ├── scanner.py              # 扫描输入目录的视频文件
│   ├── probe.py                # FFprobe 元数据解析
│   ├── quality_analyzer.py     # 规则质检
│   ├── video_analyzer.py       # 黑屏/冻结/模糊异常分析
│   └── reporter.py             # CSV 导出
├── scripts/
│   ├── generate_hevc_ladder.py # ① 两遍编码生成四档 HEVC 样本
│   ├── run_quality_ladder.py   # ② 计算 PSNR/SSIM/VMAF 并出报告
│   ├── plot_quality_ladder.py  # ③ 绘制三张质量曲线
│   └── run_quality_pilot*.py / run_synthetic_anomaly_test*.py / run_video_analysis_samples.py
│                               #    历史试验与样例脚本，不属于主链路
├── tests/                      # 单元测试（6 个测试模块）
├── data/
│   ├── input/                  # 待检视频（本地素材，不入库）
│   ├── output/                 # main.py 的三份 CSV 报告（不入库）
│   ├── reference/              # FFV1 参考母版（体积大，不入库）
│   ├── inspection_samples/     # 人工构造的质检样例（不入库）
│   └── experiments/            # HEVC 码率梯度实验产物
│       ├── hevc_1000k.mp4 / hevc_500k.mp4 / hevc_250k.mp4 / hevc_180k.mp4
│       ├── hevc_ladder_manifest.json
│       ├── passlogs/           # x265 两遍统计（不入库）
│       └── quality_metrics/
│           ├── hevc_ladder_v1/ # 主实验：逐档指标 + csv/json 报告 + charts 三图
│           └── pilot_hevc_500k*/ # 早期试点（不入库）
└── backups/                    # 手工备份（不入库）
```

入库与忽略的边界：`data/experiments` 下的四档 MP4、`hevc_ladder_manifest.json`、`hevc_ladder_v1` 下的 CSV / JSON / 三张 PNG 与逐档指标日志需要入库；`passlogs/`、`pilot_*`、`data/input`、`data/output`、`data/reference`、`data/inspection_samples`、`backups/` 以及各类 `.bak_* / .backup_* / .before_* / .broken_* / .recovery_*` 备份文件均被忽略。

---

## 十一、实验局限

1. **单素材、单场景**：全部结论来自同一段 969 帧的 720p 参考母版，画面运动与纹理复杂度单一，不能外推到动画、强运动、夜景或高纹理内容。
2. **编码参数固定**：仅使用 `preset medium`，未覆盖 `fast/veryslow` 等预设，也未测试 CRF、GOP、B 帧策略等其他编码路径；换参数后最优码率区间可能明显位移。
3. **模型版本依赖**：VMAF 结果绑定 `vmaf_v0.6.1` 模型；FFmpeg/libvmaf 版本升级或改用 `vmaf_4k`、NEG 等模型后数值不可直接比较，跨版本数据不应混排。
4. **指标本身的口径限制**：PSNR/SSIM 为逐帧全帧平均，对局部失真不敏感；VMAF 亦为感知模型的近似，三者均无法替代主观评测。
5. **无音频、8bit 4:2:0**：样本统一为 `-an` 无音轨、`yuv420p` 8bit，未覆盖 10bit/HDR 与音频码率对上传质检的影响。
6. **样本量小**：每档仅 1 个样本、共 4 个数据点，曲线只能反映趋势，不能作为码率—质量模型的拟合依据。
7. **不可跨内容泛化**：本实验给出的是"该素材在给定编码配置下的质量—码率关系"，而非平台通用推荐码率表。
