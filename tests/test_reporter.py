import csv

import pytest

from media_quality_lab.reporting.reporter import export_to_csv


def test_export_csv_success(tmp_path):
    """测试 CSV 报告生成、目录创建和数据完整性。"""

    output_path = tmp_path / "reports" / "video_report.csv"

    results = [
        {
            "filename": "video_测试.mp4",
            "video_codec": "h264",
            "width": 1920,
            "height": 1080,
            "fps": 30.0,
        },
        {
            "filename": "video_002.mp4",
            "video_codec": "hevc",
            "width": 2560,
            "height": 1440,
            "fps": 29.97,
        },
    ]

    report_file = export_to_csv(results, output_path)

    assert report_file == output_path
    assert report_file.exists()
    assert report_file.stat().st_size > 0

    # 检查 UTF-8 BOM
    with report_file.open("rb") as file:
        content = file.read()

    assert content.startswith(b"\xef\xbb\xbf")

    # 检查 CSV 数据
    with report_file.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        reader = csv.DictReader(file)
        rows = list(reader)

    assert len(rows) == 2
    assert rows[0]["filename"] == "video_测试.mp4"
    assert rows[0]["video_codec"] == "h264"
    assert rows[1]["width"] == "2560"


def test_export_csv_empty_results(tmp_path):
    """没有解析结果时应抛出 ValueError。"""

    output_path = tmp_path / "empty.csv"

    with pytest.raises(ValueError):
        export_to_csv([], output_path)

    assert not output_path.exists()
