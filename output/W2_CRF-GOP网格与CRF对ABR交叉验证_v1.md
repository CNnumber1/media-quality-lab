---
AIGC:
    Label: "1"
    ContentProducer: 001191440300708461136T1XGW3
    ProduceID: 7249ec200c72cba86f68a2e1e936d726_c1fb9439f53211f187d1525400de85a5
    ReservedCode1: M3kO/oRrXUfuTu+B+cY1JvdkjOyoF+S79PCLs40ctstJqg+9ALDbsmDc9tO9YPYfYr2oDogGYvQUxlisyN24vI+OAmrw9cpPySYFKfxzL+V7nAu1QawOmcZ4M3bExS0JoQs6LkHCvUA6SmmRY0gyDyn/liV40+sU9FnYN9CC/YdSMXTGVvzQ0yuxCk0=
    ContentPropagator: 001191440300708461136T1XGW3
    PropagateID: 7249ec200c72cba86f68a2e1e936d726_c1fb9439f53211f187d1525400de85a5
    ReservedCode2: M3kO/oRrXUfuTu+B+cY1JvdkjOyoF+S79PCLs40ctstJqg+9ALDbsmDc9tO9YPYfYr2oDogGYvQUxlisyN24vI+OAmrw9cpPySYFKfxzL+V7nAu1QawOmcZ4M3bExS0JoQs6LkHCvUA6SmmRY0gyDyn/liV40+sU9FnYN9CC/YdSMXTGVvzQ0yuxCk0=
---

# W2：CRF × GOP × preset 质量-码率网格（v1）

- 实验日期：2026-12-11
- 数据目录：`data/experiments/crf_gop_grid_v1/`
- 脚本：`scripts/run_crf_gop_grid.py`（网格采集与汇总）、`scripts/compare_crf_vs_abr.py`（与既有 ABR 梯子交叉验证）
- 工具链：`D:\tools\ffmpeg-vmaf-v1\bin\ffmpeg.exe`（本地测量工具，未升格为 CI 契约）
- 质量口径：VMAF `v1.0.16_3d0h`，测量侧转 `yuv420p10le` 输入；CAMBI 为独立 feature。**不设任何质量阈值，全部为测量值**

## 1. 结论摘要

1. 72 个点全部成功，帧对齐 72/72 OK，码率与质量均随 CRF 单调递减，无异常点。
2. **GOP 从 250 缩到 50（preset 不变）在等质量下要多付约 2.2% 码率**（BD-rate 中位 +2.22%，6/6 源为正）。短 GOP 唯一可见收益是 VMAF 略高（同 CRF 下 +0.02~+0.19 分），不足以抵消码率代价。
3. **preset medium → slow 在等质量下少用约 16.5% 码率**（BD-rate 中位 −16.49%，6/6 源落在 −18.4%~−10.1%），代价是编码耗时 3.2~3.9 倍。
4. **CRF 与 ABR 在同 preset 下基本等价**：`g250_medium` 相对既有 ABR 梯子的 BD-rate 中位 −3.32%，换用锚点法为 +2.78%，两法方向相反且都跨越 0；6 个源里有 1 个源 CRF 反而更费（+2.39%）。因此"把 ABR 换成 CRF"本身不构成码率收益来源。
5. 源间码率需求离散极大：VMAF v1 = 85 时，各源所需码率 348~1174 kbps，相差约 3.4 倍。这是 W3 求解器（按内容分配档位）真正可挖掘的空间，本节只给出动机，不给收益承诺。

> 表述边界：以上均为本地 6 源、960×540、8-bit 编码输入、离线指标对比结果，不代表真实用户 QoE，不构成生产级或线上阈值验收结论。

## 2. 实验设计

| 项 | 取值 |
| --- | --- |
| 源 | KoNViD-1K 中 6 条真实视频（与 W1 同一批） |
| 参考 | `data/reference/konvid_ladder_v1/<id>_ffv1.mkv`（无损，已验证与源像素一致，PSNR=inf） |
| 编码器 | libx265，单遍 CRF，`-pix_fmt yuv420p` |
| 配置 | `g250_medium`（preset medium, keyint 250）、`g50_medium`（preset medium, keyint 50）、`g250_slow`（preset slow, keyint 250） |
| CRF | 18 / 23 / 28 / 33 |
| 规模 | 6 源 × 3 配置 × 4 CRF = 72 点 |
| 测量 | 逐点 VMAF v1 10-bit mean、CAMBI mean/p95、实测码率、编码耗时 |
| 帧对齐 | 复用 `ladder/export.py` 的 `fps_expression`，按参考 `avg_frame_rate` 重建时间轴（避免 W1 早期出现的 ±1 帧错位） |
| 幂等 | 每点落 `point.json`，重跑自动跳过已完成点 |

GOP 生效性已用关键帧位置核验：`g50_medium` 关键帧为 `[0,50,100,150]`，`g250_*` 在 200 帧片段内只有首帧 IDR，与 `keyint` 设定一致。

## 3. 结果一：跨源均值

见 `data/experiments/crf_gop_grid_v1/summary.md` 第 1 节（12 行完整表）。摘关键行：

| 配置 | CRF | 码率 kbps | VMAF v1 | CAMBI | 编码耗时 s |
| --- | ---: | ---: | ---: | ---: | ---: |
| g250_medium | 18 | 3015.2 | 96.185 | 3.068 | 3.43 |
| g250_medium | 23 | 1685.0 | 93.236 | 2.827 | 2.62 |
| g250_medium | 28 | 884.1 | 88.066 | 2.496 | 2.08 |
| g250_medium | 33 | 450.0 | 80.269 | 2.171 | 1.86 |
| g250_slow | 23 | 1847.1 | 94.760 | 2.897 | 10.17 |
| g250_slow | 33 | 505.1 | 83.851 | 2.154 | 5.91 |
| g50_medium | 23 | 1729.0 | 93.256 | 2.873 | 2.74 |
| g50_medium | 33 | 470.1 | 80.458 | 2.304 | 1.73 |

同 CRF 下 `g250_slow` 比 `g250_medium` 质量高约 0.8~3.6 分，但码率也高 7~12%；因此**不能直接比同 CRF 的码率，必须比等质量**，这正是下面 BD-rate 的作用。

## 4. 结果二：BD-rate（同质量下的码率差异）

方法：在两条 RD 曲线的**质量交集内**做 101 点分段线性采样（log10 码率域）取平均差，不做外插。逐源配对后取跨源中位数。

| 对比 | BD-rate 中位数 | 逐源范围 | n | 结论 |
| --- | ---: | --- | ---: | --- |
| g250_slow vs g250_medium | **−16.49%** | −18.37% ~ −10.09% | 6 | slow 明显更省，6/6 一致 |
| g50_medium vs g250_medium | **+2.22%** | +0.30% ~ +4.17% | 6 | 短 GOP 更费，6/6 一致 |

逐源明细见 `summary.md` 第 2 节。

**方法论修正记录**：最初沿用项目 `run_codec_rd_benchmark.py` 的三次多项式拟合，结果在源 9812351333 上给出 `g250_slow +8.16%`（即 slow 更费），与逐点数据矛盾（该源 slow 在 4 个 CRF 点上同时更高质更高码，等质量必然更省）。定位为 4 点三次多项式在质量区间端点的外插伪影，遂改为交集内分段线性采样，该源修正为 −16.75%，与其余 5 源一致。`run_codec_rd_benchmark.py` 本身未改动，其数据点多于 4 个时多项式拟合更稳。

等质量锚点法（以 `g250_medium` 每个 CRF 点实测 VMAF 为锚，在对比曲线上内插码率）作为交叉校验：`g250_slow` −9.02%（18 个可用锚点），`g50_medium` +2.48%（18 个），方向与 BD-rate 一致，幅度更保守（因锚点落在对比曲线覆盖范围外时被跳过）。

## 5. 结果三：CRF vs 既有 ABR 梯子（交叉验证）

对比对象：`data/experiments/konvid_ladder_v1` 的 ABR 4 档（目标 1500/1000/600/300 kbps，libx265 preset medium，码率取 manifest 中实测 `stream_bit_rate_bps`），质量取 W1 已测的 `vmaf_v1_10bit_mean`。两边参考、编码器、preset、像素格式、VMAF 模型一致，故可比。

> 需标注的工程假设：ABR 梯子的 manifest 未显式声明 GOP，按 x265 默认 keyint 视作与 `g250_*` 同 GOP。这是假设，不是已核实条件。

| 配置 | BD-rate vs ABR 中位 | 逐源范围 | 等质量锚点法中位 | 可用锚点 |
| --- | ---: | --- | ---: | ---: |
| g250_medium | −3.32% | −4.35% ~ +2.39% | +2.78% | 17 |
| g250_slow | −17.72% | −20.32% ~ −10.76% | −13.14% | 14 |
| g50_medium | −0.82% | −2.45% ~ +6.86% | +5.11% | 16 |

关键判断：

1. **同 preset 下 CRF 与 ABR 等价**（`g250_medium` 在两法下分别为 −3.32% 与 +2.78%，方向相反且都跨越 0）。两法不一致的原因：BD-rate 只在两曲线质量交集内采样，而锚点法锚定在 ABR 各档实测质量上并含不可达跳过；说明两条曲线的交叉点在交集之外，形状并非简单的整体平移。**结论只能表述为"无显著差异"，不能挑选有利的那个数字。**
2. **`g250_slow` 相对 ABR 的 −17.72% 不能全部归因于编码模式**，它同时包含 preset 从 medium 提到 slow 的收益。要做纯模式对比，只能看同 preset 的 `g250_medium` 行。
3. 因此：**W3 若要在简历上给出"省 X% 码率"，收益来源不能是 CRF/ABR 的替换，而应是"按内容分配档位 + preset 选择"。**

## 6. 结果四：源间码率需求离散度（W3 动机）

各源在目标质量下用线性插值求所需码率（不外推），同一质量口径：

| 目标 VMAF v1 | ABR 可插值源数 | ABR 中位 kbps | ABR 最小~最大 | CRF(medium) 可插值源数 | CRF 中位 kbps | CRF 最小~最大 |
| ---: | ---: | ---: | --- | ---: | ---: | --- |
| 82 | 4 | 752 | 606~899 | 2 | 719 | 595~843 |
| 85 | 5 | 480 | 383~1153 | 5 | 432 | 348~1174 |
| 88 | 5 | 633 | 527~1138 | 6 | 623 | 575~1131 |

VMAF 85 时源间所需码率差约 3.4 倍（348 kbps vs 1174 kbps），而固定 4 档梯子对所有源下发同一组码率档位。这构成 W3"per-clip 档位分配"的动机。

**这一节不是收益结论**：上表可插值源数只有 2~6，且没有做任何档位求解。真正的"节省 X%"必须由 W3 的求解器与对照实验产出，W2 不做承诺。

## 7. 编码耗时代价

| CRF | medium 耗时 s | slow 耗时 s | 倍数 |
| ---: | ---: | ---: | ---: |
| 18 | 3.43 | 12.07 | 3.52× |
| 23 | 2.62 | 10.17 | 3.89× |
| 28 | 2.08 | 7.74 | 3.73× |
| 33 | 1.86 | 5.91 | 3.18× |

slow 用约 3.5 倍编码时间换约 16.5% 码率。离线批处理场景可接受，实时/在线转码场景不成立——W3 若把 slow 纳入候选，必须把编码耗时作为约束一并记录，并在结论里明示该权衡。

## 8. 自检与可复现性

- 规模校验：`points 72/72 SUCCESS`，CSV/JSON/MD 三份报告同源生成。
- 单调性自检：6 源 × 3 配置，码率随 CRF 递减、VMAF 随 CRF 递减，**无异常点**（`summary.md` 第 4 节）。
- GOP 生效性：关键帧位置核验通过（见第 2 节）。
- 帧对齐：72/72 点 `alignment=OK`，`vmaf_frames` 与 `ref_frames` 一致。
- 幂等续跑：重跑全部跳过，未重复编码。
- 静态检查：`ruff check scripts/run_crf_gop_grid.py scripts/compare_crf_vs_abr.py` 均通过。
- 复现命令：
  ```
  .venv\Scripts\python.exe scripts\run_crf_gop_grid.py --ffmpeg D:\tools\ffmpeg-vmaf-v1\bin\ffmpeg.exe --ffprobe D:\tools\ffmpeg-vmaf-v1\bin\ffprobe.exe
  .venv\Scripts\python.exe scripts\compare_crf_vs_abr.py
  ```

## 9. 限制与未覆盖项

1. **编码输入为 8-bit（`yuv420p`）**，测量侧才转 10-bit 喂 v1 模型。10-bit 编码本身未测，因此"10-bit 编码收益"不在本报告结论内。
2. **只有 6 条真实源、960×540、200~240 帧短片**，无 1080p/4K，无合成源；结论不能外推到更高分辨率或长视频。
3. **GOP 只测了 250 与 50 两档**，未做场景自适应 GOP、未测 open-GOP/closed-GOP 差异。
4. **单遍 CRF，无 VBV/HRD 约束、无两遍 ABR 校准**，与真实流媒体编码器的码率控制存在差距。
5. **CAMBI 只记录不判定**：无任何阈值可用，未做"是否可见色带"的结论。
6. **ABR 梯子的 GOP 为假设值**（见第 5 节标注）。
7. 未做主观打分，VMAF v1 只是客观指标；不声称代表真实用户 QoE。
8. `config/ffmpeg-baseline.json` 未改动，`profile_version` 未提升；新 FFmpeg 仅作为本地测量工具固化在 `D:\tools\ffmpeg-vmaf-v1`。

## 10. 交付给 W3 的输入

- `data/experiments/crf_gop_grid_v1/rd_points_for_solver.json`：72 个 (源, 配置, CRF) → (码率, VMAF v1, CAMBI, 编码耗时) 点，**不内置任何阈值**，阈值由 W3 的约束条件显式传入。
- `data/experiments/crf_gop_grid_v1/crf_gop_points.csv`：同上，便于外部工具读。
- `data/experiments/crf_gop_grid_v1/crf_vs_abr.json`：CRF 曲线与 ABR 梯子的 BD-rate 明细，W3 对照"固定 4 档"基线时直接用。

W3 需要在此之上做的事：把"每源固定档位"改为"按目标质量求解最小总码率"，并用单测覆盖约束边界；对照表必须给出同 VMAF 下的码率节省百分比与求解耗时。

*（内容由AI生成，仅供参考）*
