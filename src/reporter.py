
import csv
from pathlib import Path


def export_to_csv(results, output_path):
    """
    将视频元数据列表导出为 CSV 文件。

    Args:
        results: 视频元数据字典组成的列表
        output_path: CSV 文件保存路径

    Returns:
        Path: 生成的 CSV 文件路径
    """

    output_path = Path(output_path)

    # 自动创建输出目录
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if not results:
        raise ValueError("没有可导出的解析结果")

    # 使用第一条数据确定 CSV 表头
    fieldnames = list(results[0].keys())

    # 写入 CSV
    with output_path.open(
        mode="w",
        newline="",
        encoding="utf-8-sig"
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames,
            extrasaction="ignore"
        )

        writer.writeheader()
        writer.writerows(results)

    return output_path
