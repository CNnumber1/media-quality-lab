# 测试用固定件

这里只有 `manifests/event_boundary_cases.json`，没有媒体文件。这是刻意的：样本视频由
`scripts/calibration/generate_event_fixtures.py` 现场合成，仓库里只保留"样本是怎么造的、
应该测出什么"。

## 为什么视频不入库

23 个样本加起来约 20 MB，全部可以由生成器在 8 秒内重建，而入库意味着每次改动
`gblur` / `drawbox` 的构造式都要重传二进制文件，审查时也看不出版本之间差在哪。真正需要
版本化的东西是构造式与预期值，不是像素。

CI 同样不预置样本：`tests/integration/test_event_detection_fixtures.py` 会在临时目录里
调用生成器合成它需要的那 19 个样本，跑完随 pytest 的 `--basetemp` 一起丢弃。

## manifest 的三栏

| 字段 | 含义 | 谁写的 |
| --- | --- | --- |
| `construction` | 样本怎么造的（帧数、滤波链、引脚区间） | 人，写死在生成器里 |
| `ground_truth` | 由构造式推出的物理事实，不依赖任何测量 | 人，写死在生成器里 |
| `observation` | 生产链分析器的真机读数 | `--measure` 回填 |

三栏分开，是为了让"构造说不该有、实测却有"这种偏差直接可见。如果只存一栏，任何一处
口径漂移都会变成一句写在文档里的断言，而不是一条会失败的测试。

## 重新生成

```powershell
# 全量重造并回填实测值
.venv\Scripts\python.exe scripts\calibration\generate_event_fixtures.py --clean --measure

# 只重造一类（black_screen / freeze / blur / audio）
.venv\Scripts\python.exe scripts\calibration\generate_event_fixtures.py --clean --measure --only freeze

# 视频已在本地，只重新测量
.venv\Scripts\python.exe scripts\calibration\generate_event_fixtures.py --skip-generate --measure
```

样本默认落在 `data/input/calibration_event_fixtures/`，该目录在 `.gitignore` 覆盖范围内。
`--output-dir` 可以指到别处，但不要指向仓库内的非忽略目录。

实测结论与这些样本支撑了什么、不支持什么，见
`docs/calibration/event_boundary_measurements.md`。
