# 复现步骤

目标：在一台干净的机器上，从零跑出 `docs/quality-experiment.md` 中的四档数据与三张曲线图。

## 0. 前置检查清单

| 检查项 | 命令 | 期望 |
| --- | --- | --- |
| Python | `python --version` | ≥ 3.10 |
| FFmpeg 可用 | `ffmpeg -version` | 正常输出版本 |
| `libx265` | `ffmpeg -hide_banner -encoders \| findstr libx265` | 出现 `libx265` |
| `libvmaf` | `ffmpeg -hide_banner -filters \| findstr libvmaf` | 出现 `libvmaf` |
| `psnr` / `ssim` | `ffmpeg -hide_banner -filters \| findstr psnr` | 均出现 |
| 磁盘余量 | — | ≥ 2 GB（四档样本 + 逐帧日志） |

也可以一次跑完这些检查：

```powershell
.\.venv\Scripts\python.exe examples\inspect_toolchain.py
```

> Windows 官方 essentials 构建通常同时带 `libx265` 与 `libvmaf`。若发行版仓库安装的 FFmpeg 缺 `libvmaf`，VMAF 一档会直接失败，需换用 `--enable-libvmaf` 的构建。

## 1. 安装依赖与配置工具链

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
Copy-Item config\toolchain.example.json config\toolchain.local.json
# 编辑 config\toolchain.local.json，填入本机 ffmpeg / ffprobe 路径
```

## 2. 准备参考母版

放到固定路径 `data/reference/reference_720p_ffv1.mkv`。若手头素材规格不同，先转成要求的规格：

```powershell
ffmpeg -i your_source.mp4 -vf "scale=1280:720,fps=30" -c:v ffv1 -pix_fmt yuv420p -an -sn data\reference\reference_720p_ffv1.mkv
```

复核四项硬指标（编码 FFV1、1280x720、yuv420p、969 帧）：

```powershell
ffprobe -v error -count_frames -select_streams v:0 -show_entries stream=codec_name,width,height,pix_fmt,avg_frame_rate,nb_read_frames -of default=nw=1 data\reference\reference_720p_ffv1.mkv
```

帧数不是 969 时不要继续——后续对齐校验必然失败。

## 3. 第一步：生成四档 HEVC 样本

```powershell
.\.venv\Scripts\python.exe scripts\generate_hevc_ladder.py
```

- 目标码率固定 `[1000, 500, 250, 180]` kbps，每档两遍编码；
- 产物：`data/experiments/hevc_{1000,500,250,180}k.mp4`、`data/experiments/passlogs/*.stats`、`data/experiments/hevc_ladder_manifest.json`；
- 四个 MP4 是含画面的编码产物，**只在本地生成、不入库**（`.gitignore` 已忽略 `data/experiments/*.mp4`），仓库仅保留清单、.stats、日志与报告；
- 每档生成后自动 FFprobe 复核；时长容差 0.05 s。
- 若已有同名产物，脚本会报错退出：需要重跑时先移走 `hevc_ladder_manifest.json`、四个 MP4 与对应 `.stats`。

## 4. 第二步：计算 PSNR / SSIM / VMAF

```powershell
.\.venv\Scripts\python.exe -m media_quality_lab export-ladder
# 等价旧入口（保留同名，内部转调同一条命令）：
# .\.venv\Scripts\python.exe scripts\run_quality_ladder.py
```

- 前置：`hevc_ladder_manifest.json` 存在；`data/experiments/quality_metrics/hevc_ladder_v1/` 不存在或为空；
- 每档在 `.../hevc_ladder_v1/<样本名>/` 下产出 6 个文件：`psnr_frames.log`、`psnr_ffmpeg.log`、`ssim_frames.log`、`ssim_ffmpeg.log`、`vmaf.json`、`vmaf_ffmpeg.log`；
- 汇总：`quality_ladder_report.csv`（UTF-8 BOM，`summary` 按目标码率从高到低）、`quality_ladder_report.json`，以及给下游用的精简版 `ladder_summary.json`（每档 target / 实测码率与三项指标，失败档保留并标 `PARTIAL`）；
- 报告中的 `stats_file` / `json_file` / `execution_log` 均为**仓库相对路径**，因此产物不含本机绝对路径，可直接入库。

## 5. 第三步：绘制质量曲线

```powershell
.\.venv\Scripts\python.exe scripts\plot_quality_ladder.py
```

- 输出 `.../hevc_ladder_v1/charts/bitrate_vs_{psnr,ssim,vmaf}.png`（300 dpi）；
- 横轴用实际视频流码率（非目标码率）；
- 同名 PNG 已存在时会先备份为 `<文件名>.bak_<时间戳>.png`（备份已被 `.gitignore` 忽略）。

## 6. 验收自检

| 检查点 | 位置 | 期望 |
| --- | --- | --- |
| 四档样本 | `data/experiments/hevc_*k.mp4`（本地生成，不入库） | 4 个文件，hvc1 / 1280x720 / 30 fps / 969 帧 |
| 清单 | `data/experiments/hevc_ladder_manifest.json` | 4 条记录，含目标码率与实测元数据 |
| 汇总报告 | `.../hevc_ladder_v1/quality_ladder_report.json` | `summary` 4 条，全部 `SUCCESS`，三项指标帧数 969 |
| 曲线 | `.../hevc_ladder_v1/charts/` | 3 张 PNG，横轴码率单调递增 |
| 数值一致性 | 对比 `docs/quality-experiment.md` | PSNR/SSIM/VMAF 与表中四位小数吻合（同版本 FFmpeg） |

## 7. 常见失败与处置

| 报错 | 原因 | 处置 |
| --- | --- | --- |
| 参考母版规格校验失败 | 编码/分辨率/像素格式/帧率/帧数不符 | 按第 2 步重新转码并 `-count_frames` 复核 |
| "视频对齐失败" | 宽度/高度/像素格式/帧率/帧数或时长（>0.05 s）不一致 | 检查样本是否被替换；重新执行第一步 |
| VMAF 一档失败 | FFmpeg 缺 `libvmaf` | 换用带 `--enable-libvmaf` 的构建 |
| 编码阶段超时 | 机器较慢或 `preset` 过重 | 本仓库固定 `preset medium`；先确认机器可正常两遍编码小样本 |
| 第二步报输出目录非空 | 上一次实验残留 | 移走 `hevc_ladder_v1/` 后重跑（该目录是本次实验的唯一产物目录） |
| 绘图报"恰好 4 档"校验失败 | 报告里档数不足或含失败档 | 回看 `quality_ladder_report.json` 的 `sample_status` 与各 `*_status` |

## 8. 耗时参考

在本机（Windows 11、`preset medium`、720p/969 帧）上，完整三步约需数分钟量级：编码占大头，指标计算次之，绘图秒级。换机器或换素材后不必对照本数字，只需对照第 6 节的验收自检。
