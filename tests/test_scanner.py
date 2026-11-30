from pathlib import Path

import pytest

from src.scanner import scan_videos


def test_scan_supported_video_extensions(tmp_path):
    """只识别支持的视频扩展名。"""

    filenames = [
        "a.mp4",
        "b.mkv",
        "c.mov",
        "d.MP4",
        "ignore.txt",
        "ignore.yaml",
        "ignore.gif",
    ]

    for filename in filenames:
        (tmp_path / filename).write_bytes(b"test")

    results = scan_videos(tmp_path)

    result_names = [path.name for path in results]

    assert result_names == [
        "a.mp4",
        "b.mkv",
        "c.mov",
        "d.MP4",
    ]


def test_scan_returns_sorted_results(tmp_path):
    """扫描结果应按文件名排序。"""

    for filename in ["z.mp4", "a.mp4", "m.mp4"]:
        (tmp_path / filename).write_bytes(b"test")

    results = scan_videos(tmp_path)

    assert [path.name for path in results] == [
        "a.mp4",
        "m.mp4",
        "z.mp4",
    ]


def test_scan_empty_directory(tmp_path):
    """空目录应返回空列表。"""

    results = scan_videos(tmp_path)

    assert results == []


def test_scan_nonexistent_directory(tmp_path):
    """目录不存在时应抛出 FileNotFoundError。"""

    missing_dir = tmp_path / "missing"

    with pytest.raises(FileNotFoundError):
        scan_videos(missing_dir)


def test_scan_path_is_file(tmp_path):
    """传入文件路径时应抛出 NotADirectoryError。"""

    file_path = tmp_path / "not_a_directory.txt"
    file_path.write_text("test", encoding="utf-8")

    with pytest.raises(NotADirectoryError):
        scan_videos(file_path)
