
from pathlib import Path


# 支持的视频文件格式
VIDEO_EXTENSIONS = {
    ".mp4",
    ".avi",
    ".mov",
    ".mkv",
    ".flv",
    ".wmv",
    ".webm",
    ".m4v",
    ".ts",
}


def scan_videos(input_dir):
    """
    扫描指定目录中的视频文件。

    Args:
        input_dir: 视频文件所在目录

    Returns:
        list: 视频文件路径列表
    """
    folder = Path(input_dir)

    if not folder.exists():
        raise FileNotFoundError(f"目录不存在：{folder}")

    if not folder.is_dir():
        raise NotADirectoryError(f"指定路径不是文件夹：{folder}")

    video_files = []

    for item in folder.iterdir():
        if item.is_file() and item.suffix.lower() in VIDEO_EXTENSIONS:
            video_files.append(item)

    return sorted(video_files)
