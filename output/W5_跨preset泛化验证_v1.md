---
AIGC:
    Label: "1"
    ContentProducer: 001191440300708461136T1XGW3
    ProduceID: 7249ec200c72cba86f68a2e1e936d726_96a5ced3f65f11f1a94f525400de85a5
    ReservedCode1: 9l9GjwjNyqH/0K7B4KQm+sLZnHRWQbBOgy38ut5q4WAuZGEG2uMR193BUCcryVT1elRQCnFxsKjO/BTPo0XzWH751hoRU4Gx0YM5YEz9ktNfK6XVwvaP6TRY96KzQqfrWTlbCQyphVavVQ2uvC5TfZXt3+bUTpoa1XwQ6E/7Dg0dLgXSh29RzcbQlcU=
    ContentPropagator: 001191440300708461136T1XGW3
    PropagateID: 7249ec200c72cba86f68a2e1e936d726_96a5ced3f65f11f1a94f525400de85a5
    ReservedCode2: 9l9GjwjNyqH/0K7B4KQm+sLZnHRWQbBOgy38ut5q4WAuZGEG2uMR193BUCcryVT1elRQCnFxsKjO/BTPo0XzWH751hoRU4Gx0YM5YEz9ktNfK6XVwvaP6TRY96KzQqfrWTlbCQyphVavVQ2uvC5TfZXt3+bUTpoa1XwQ6E/7Dg0dLgXSh29RzcbQlcU=
---

# W5-G：跨 preset 外推验证（medium → slow）v1

日期：2026-12-13
实验目录：`data/experiments/w5_generalization_v1/`
脚本：`scripts/run_w5_generalization_v5.py`

## 1. 要回答的问题

W5 v4 的全部结论都是「留一源（LOSO）」得到的：每个源都在没见过它的情况下被预测，
但**编码器参数始终固定为 x265 medium / keyint 250 / 960×540**。可预期的追问是：

> 换一个编码器 preset，这条「SI/TI → RD 曲线 → 引导选点」的链条还成立吗？

本实验把 v4 在 medium 上训练的模型**直接搬到一个它从未见过的 preset（slow）**上评估。
源、特征、CRF 格点都不变，唯一变化的是「特征到曲线的映射」。因此它检验的是**外推**，
而不是跨内容泛化（后者由 v4 的 LOSO 覆盖）。

## 2. 设计与数据

| 项目 | 内容 |
| --- | --- |
| 训练集 | `g250_medium`：31 源 × 6 CRF（18/23/28/33/36/40）= 186 点，沿用 v4 |
| 评估集 | `g250_slow`：同 31 源 × 6 CRF，模型从未见过该 preset |
| 网格总量 | 438 点，0 失败（本轮新增 slow 228 点，覆盖 38 源，其中 7 源无 SI/TI 特征不入模） |
| 预测方式 | 仍为 LOSO：预测某源时排除该源本身，特征侧无泄漏 |
| 指标 | 与 v4 完全同口径：总码率偏差中位、单源绝对偏差中位/P90、回退比例、质量违约率、质量缺口 P90 |

单源 6 点的实测成本（中位，编码 + 测量）：

| config | preset | 编码/点 | 测量/点 | 每源 6 点 |
| --- | --- | --- | --- | --- |
| g250_medium | medium | 1.61 s | 2.28 s | 23.3 s |
| g250_slow | slow | 5.15 s | 2.46 s | 45.7 s |

## 3. 主结果（G2 特征组：内容特征 + 源码率 + fps）

| 方案 | 扫描成本 | v4 内部：总码率偏差 | v4 单源\|dev\| | v4 违约率 | 外推：总码率偏差 | 外推 单源\|dev\| | 外推 违约率 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| S1b 固定扫 3 点（不用模型） | 3/6 | +28.54% | 28.86% | 0% | +30.13% | 25.74% | 0% |
| S2 零扫描（纯预测） | 0/6 | −3.71% | 19.12% | 46.67% | +12.79% | 23.12% | 27.13% |
| S3 预测 + 1 点校准 | 1/6 | −1.44% | 6.71% | 44.08% | +5.69% | 11.86% | 25.81% |
| S4 预测 + 2 点校准 | 2/6 | −0.76% | 2.91% | 46.77% | +1.66% | 4.99% | 37.10% |
| **S1d 预测引导选 3 点** | **3/6** | **+8.32%** | **4.33%** | **0%** | **+9.86%** | **6.20%** | **0%** |

P90 单源偏差：S1d 从 27.72% 升到 37.23%；S1b 从 65.12% 升到 69.53%。
质量缺口 P90：S1d 在两次评估中都是 0。

三个特征组（G0 最少 / G1 内容 / G2 内容+元信息）在 S1d 上的外推总偏差分别为
10.25% / 11.31% / 9.86%，与内部评估的 9.62% / 9.60% / 8.32% 一致地落在同一量级。

## 4. 结论

1. **主结论跨 preset 稳定。** 「每源 6 点扫到 3 点」在未见过的 slow preset 上仍是
   总码率代价 9.86%、单源绝对偏差 6.20%、质量违约 0%、缺口 P90 为 0；
   相对固定 3 点方案（30.13%）仍有约 3.1 倍的优势（内部评估为 3.4 倍）。
2. **相对收益有衰减，但未失效。** 引导选点的收益部分依赖「预测曲线与当前 preset 的匹配」，
   换成 slow 后总码率偏差 +1.54 个百分点、单源绝对偏差 +1.87 个百分点。
   因此正确表述是「引导选点在其他 preset 上依然有效、但收益会打折」，不是「与 preset 无关」。
3. **零扫描与少校准仍然不可用。** 外推后 S2 的总偏差由 −3.71% 翻成 +12.79%，
   单源绝对偏差 23.12%、违约率 27.13%；S4 的总偏差只有 1.66% 但违约率 37.10%、
   缺口 P90 0.52 VMAF。再次印证：**总码率偏差会被源间误差抵消，必须与违约率、
   质量缺口一起读**；少量实测点不可省。

## 5. 边界（不写进对外材料的表述）

- 只验证了 **一个 preset（slow）**，不能推广为「任意 preset / 任意编码器均已验证」。
- 分辨率、编码器（x265 以外）、fps 均未变化，不能称「跨分辨率验证」。
- 31 源、540p、8 s 短片、VMAF v1 10bit 的受控网格，不是生产编码链路；
  不能称「生产环境稳定」「线上可用」。
- 结论成立的前提是**至少实测 3 个 CRF 点**；零扫描版本在本实验里违约率 27% 以上。

## 6. 复现

```powershell
# 补齐 slow 网格（已完成的点自动跳过）
python scripts\run_crf_gop_grid.py --ffmpeg <ffmpeg> --ffprobe <ffprobe> `
    --crf 18,23,28,33,36,40 --configs g250_slow

# 外推评估
python scripts\run_w5_generalization_v5.py --alpha 1.0
```

产物：`w5g_report.json`（全量指标与逐目标明细）、`w5g_scheme_targets.csv`（逐目标行）。
*（内容由AI生成，仅供参考）*
