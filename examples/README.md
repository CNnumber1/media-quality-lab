# Examples

Three runnable entry points that use the `media_quality_lab` package directly
instead of the CLI. All of them need a working FFmpeg/FFprobe pair — either
install the package (`pip install -e ".[dev]"`) or just run them from a
checkout, in which case `src/` is added to `sys.path` automatically.

| 脚本 | 作用 | 依赖 |
| --- | --- | --- |
| `inspect_toolchain.py` | 检查 FFmpeg/FFprobe 路径、版本，以及 `libx265` / `libvmaf` / `psnr` / `ssim` 是否可用 | 仅 FFmpeg |
| `analyze_single_video.py` | 单个视频的元数据 + 规则质检 + 黑屏/冻结/模糊分析 | FFmpeg + FFprobe |
| `batch_scan_custom_dir.py` | 对任意目录批量做元数据 + 规则质检，CSV 输出到自定路径 | FFmpeg + FFprobe |

```powershell
# 1. 先确认工具链可用
python examples\inspect_toolchain.py

# 2. 体检单个视频（加 --json 可看完整结果）
python examples\analyze_single_video.py data\experiments\hevc_500k.mp4

# 3. 批量体检任意目录
python examples\batch_scan_custom_dir.py data\experiments --output report.csv
```

配置来源与 CLI 完全一致：默认读取 `config/toolchain.local.json`，可用
`--toolchain` 指向另一份配置；该文件不入库，模板见
`config/toolchain.example.json`。
