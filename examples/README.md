# Examples

Two runnable entry points that use the `media_quality_lab` package directly
instead of the CLI. All of them need a working FFmpeg/FFprobe pair — either
install the package (`pip install -e ".[dev]"`) or just run them from a
checkout, in which case `src/` is added to `sys.path` automatically.

| 脚本 | 作用 | 依赖 |
| --- | --- | --- |
| `inspect_toolchain.py` | 检查 FFmpeg/FFprobe 路径、版本，以及 `libx265` / `libvmaf` / `psnr` / `ssim` 是否可用 | 仅 FFmpeg |
| `analyze_single_video.py` | 单个视频的元数据测量 + 黑屏/冻结/模糊/信号统计（只测量，不做规则判定） | FFmpeg + FFprobe |

```powershell
# 1. 先确认工具链可用
python examples\inspect_toolchain.py

# 2. 测量单个视频（加 --json 可看完整结果；路径换成你自己的素材）
python examples\analyze_single_video.py clips\your_clip.mp4
```

**规则判定不在 examples 里。** 判定需要一份 Profile，唯一入口是：

```powershell
python main.py inspect --profile profiles\default.yaml --input clips --output data\output
```

也就是说 examples 只演示"怎么调用包取测量值"，"怎么按规则判"请走 CLI，避免示例脚本里长出一套平行的判定逻辑。

配置来源与 CLI 完全一致：默认读取 `config/toolchain.local.json`，可用
`--toolchain` 指向另一份配置；该文件不入库，模板见
`config/toolchain.example.json`。
