# HEVC 码率梯度实验

## 1. 要回答的问题

同一份无损母版，在 1000 / 500 / 250 / 180 kbps 四档目标码率下用 HEVC 编码，客观质量（PSNR / SSIM / VMAF）如何变化、变化的相对幅度是否一致。这是本仓库目前**唯一的定量结论来源**。

## 2. 素材与硬约束

参考母版不进仓库（体积与版权），需自备并放在 `data/reference/reference_720p_ffv1.mkv`，规格必须完全一致：

| 项目 | 要求 |
| --- | --- |
| 编码 | FFV1 无损 |
| 分辨率 | 1280x720 |
| 像素格式 | `yuv420p` |
| 帧率 | `30/1` |
| 帧数 | 969 |
| 时长 | 约 32.3 s |

任何一项不符，脚本在对齐校验阶段直接报错退出——这是刻意设计：宁可失败，也不产出"看起来合理"的错误数据。

## 3. 三步流水线

| 步骤 | 脚本 | 输入 | 输出 |
| --- | --- | --- | --- |
| ① 编码 | `scripts/generate_hevc_ladder.py` | 参考母版 | `data/experiments/hevc_<rate>k.mp4`、`passlogs/hevc_<rate>k.stats`、`hevc_ladder_manifest.json` |
| ② 指标 | `media-quality-lab export-ladder`（旧名 `scripts/run_quality_ladder.py` 仍可用） | 清单 + 四档样本 | `data/experiments/quality_metrics/hevc_ladder_v1/` 下每档 6 个文件 + `quality_ladder_report.csv/json` + `ladder_summary.json` |
| ③ 绘图 | `scripts/plot_quality_ladder.py` | `quality_ladder_report.json` | `.../charts/bitrate_vs_psnr.png`、`bitrate_vs_ssim.png`、`bitrate_vs_vmaf.png`（300 dpi） |

编码参数固定为 `libx265` + `preset medium` + `yuv420p` + `-frames:v 969` + `-fps_mode passthrough`，两遍编码（`pass=1` 写统计、`pass=2` 出片并加 `-tag:v hvc1`、`-movflags +faststart`）。每档编码完立即用 FFprobe 复核编码、分辨率、像素格式、帧率、帧数、时长（容差 0.05 s）。

**入库范围**：`hevc_<rate>k.mp4` 含实际画面，**只在本地生成、不进入仓库**（`.gitignore` 忽略 `data/experiments/*.mp4`）；仓库只保留 `.stats`、指标日志、报告 JSON/CSV 与曲线图，复现者按本文件描述的参数从自己的参考母版重新生成，即可得到同规格样本。

**防覆盖**：清单或任一 `hevc_<rate>k.mp4` / `.stats` 已存在时，步骤①直接退出；步骤②要求输出目录不存在或为空。重跑前需自行移走旧产物。

## 4. 对齐与校验策略

- 参考与失真两路都先 `settb=AVTB,setpts=N/(30*TB)` 重置时间基后再比较，比较时用 `shortest=1:repeatlast=0`，避免尾部补帧污染指标。
- 开工前与每档开始前，都校验宽度、高度、像素格式、帧率、帧数五项完全一致，且时长差 ≤0.05 s，否则报"视频对齐失败"并终止。
- 每个指标的帧数必须等于 `expected_frames = 969`，否则该指标判 `FAILED_VALIDATION`。
- 单档单指标计算超时 1200 秒。
- 绘图前做强校验：恰好 4 档、`sample_status=SUCCESS`、三项指标 `*_status=SUCCESS`、各自帧数 969、数值有限、实际视频流码率不重复。

## 5. 指标口径

| 指标 | 计算方法 | 取值字段 | 说明 |
| --- | --- | --- | --- |
| PSNR | `psnr` 滤镜，`stats_version=2` 逐帧统计后取 `average` | `psnr_average_db` | dB，越高越好 |
| SSIM | `ssim` 滤镜逐帧统计后取 `All` | `ssim_all` | 0–1，越高越好 |
| VMAF | `libvmaf` 滤镜，模型 `vmaf_v0.6.1`，取 `pooled_metrics.vmaf.mean` | `vmaf_mean` | 0–100，越高越好，`n_threads=2` |
| 码率 | 目标码率来自清单 | `target_video_bitrate_kbps` / `actual_container_bitrate_kbps` / `video_stream_bitrate_kbps` | 绘图用视频流码率，避免容器开销干扰 |

## 6. 四档实测结果

数据来源：`data/experiments/quality_metrics/hevc_ladder_v1/quality_ladder_report.json` 的 `summary`（报告生成于 2026-11-30，四档全部 SUCCESS，各指标帧数均为 969）。

| 目标码率 | 实际容器码率 | 实际视频流码率 | 文件大小 | PSNR (dB) | SSIM | VMAF |
| --- | --- | --- | --- | --- | --- | --- |
| 1000 kbps | 970.384 kbps | 966.522 kbps | 3.918 MB | 50.391437 | 0.995373 | 96.084154 |
| 500 kbps | 479.839 kbps | 475.986 kbps | 1.937 MB | 47.750530 | 0.992905 | 94.466137 |
| 250 kbps | 240.289 kbps | 236.440 kbps | 0.970 MB | 44.935357 | 0.988946 | 91.347982 |
| 180 kbps | 172.397 kbps | 168.548 kbps | 0.696 MB | 43.507443 | 0.986131 | 88.987802 |

可读出的趋势：

- 三个指标均随码率单调下降，但**下降速度不同**：码率从 1000 kbps 降到 180 kbps（约 17%），PSNR 降 6.88 dB、SSIM 仅降 0.0092、VMAF 降 7.10 分。
- SSIM 全程 ≥0.986，对码率变化最不敏感；PSNR 与 VMAF 幅度接近，在本素材上判别趋势一致。
- 180 kbps 档 VMAF 仍接近 89，说明该素材（静态性较强的 720p 单场景）属于 HEVC 的"容易样本"。

## 7. 实验局限

1. **单素材、单场景**：全部结论来自同一段 969 帧 720p 母版，运动与纹理复杂度单一，不能外推到动画、强运动、夜景或高纹理内容。
2. **编码参数固定**：只用 `preset medium`，未覆盖 `fast/veryslow`、CRF、GOP、B 帧策略等其他路径。
3. **模型版本依赖**：VMAF 绑定 `vmaf_v0.6.1`，FFmpeg/libvmaf 升级或换用 `vmaf_4k`、NEG 后数值不可直接比较。
4. **指标口径限制**：PSNR/SSIM 为逐帧全帧平均，对局部失真不敏感；VMAF 也是感知模型的近似，三者均不能替代主观评测。
5. **无音频、8bit 4:2:0**：样本统一 `-an` 无音轨、`yuv420p`，未覆盖 10bit/HDR 与音频码率对上传质检的影响。
6. **样本量小**：每档 1 个样本、共 4 个数据点，曲线只能反映趋势，不能用于拟合码率—质量模型。
7. **不可跨内容泛化**：给出的是"该素材在给定编码配置下的质量—码率关系"，不是平台通用推荐码率表。

---

本文件只做**纵向**观察（同一母版下质量随码率如何变化），不涉及编码器之间的横向比较。
"HEVC 相对 H.264 在同等质量下省多少码率"由 [codec-rd-benchmark.md](codec-rd-benchmark.md) 记录：
6 段真实短视频、双编码器、48 个数据点，按 VMAF 的中位 BD-rate 约 -16%，并给出该数字成立与不成立的区间。
