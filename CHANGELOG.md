# CHANGELOG

本文件按**阶段**记录 VideoInspector 的迭代过程。每个阶段完成后，在该阶段的收尾提交上打标签 `v<版本号>-stage<n>`（当前为 `v0.1-stage1`），归档包与标签一一对应，便于回看任意阶段的状态。

约定：
- 只记录"阶段级"变化，不逐条罗列日常小修；细节以该阶段的提交记录与对应报告为准。
- "验证数据"一栏只写实际跑出来的结果，不写预期值。
- 新阶段在文件顶部追加，旧阶段内容不修改。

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
