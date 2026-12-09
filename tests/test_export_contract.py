"""``export-contract`` must aggregate honestly and refuse to overwrite silently.

The command exports numbers that already exist, so the two things worth pinning
are: what it does with a row it cannot use (skip and say so, never guess), and
what it does when the target contract already exists (stop, unless ``--force``).

The default point table is real measured data and is read by one test, but only
to check the shape of the contract - not to assert any VMAF value, which would
turn a measurement into a golden number this repository has no right to freeze.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from media_quality_lab.commands.export_contract import (
    CONTRACT_VERSION,
    DEFAULT_POINT_TABLE,
    EXIT_CONFIG_ERROR,
    EXIT_NO_POINTS,
    EXIT_OK,
    build_contract,
    format_contract,
    run_export_contract,
)

HEADER = (
    "sequence,codec,target_bitrate_kbps,video_stream_bitrate_kbps,"
    "actual_container_bitrate_kbps,file_size_mb,frames,encode_seconds,"
    "psnr_db,ssim,vmaf_mean,vmaf_min,status\n"
)


def _row(
    sequence: str = "a.mp4",
    codec: str = "libx264",
    target: int = 300,
    measured: float = 315.0,
    psnr: str = "34.5",
    ssim: str = "0.89",
    vmaf: str = "39.1",
    vmaf_min: str = "22.1",
    status: str = "SUCCESS",
) -> str:
    return (
        f"{sequence},{codec},{target},314.0,{measured},0.3,200,0.7,"
        f"{psnr},{ssim},{vmaf},{vmaf_min},{status}\n"
    )


def _points_file(tmp_path: Path, *rows: str) -> Path:
    path = tmp_path / "codec_rd_points.csv"
    path.write_text(HEADER + "".join(rows), encoding="utf-8")
    return path


def test_aggregates_across_sequences_per_codec_and_target(tmp_path: Path) -> None:
    """Two sequences at the same rung average, and the worst frame is kept."""
    points = _points_file(
        tmp_path,
        _row(sequence="a.mp4", measured=300.0, vmaf="80.0", vmaf_min="70.0"),
        _row(sequence="b.mp4", measured=320.0, vmaf="90.0", vmaf_min="50.0"),
        _row(sequence="a.mp4", codec="libx265", measured=280.0, vmaf="84.0", vmaf_min="60.0"),
    )
    contract = build_contract(points)

    assert contract["contract_version"] == CONTRACT_VERSION
    assert len(contract["points"]) == 2

    x264 = contract["points"][0]
    assert (x264["codec"], x264["target_bitrate_kbps"], x264["n_sequences"]) == ("libx264", 300, 2)
    assert x264["measured_bitrate_kbps"] == pytest.approx(310.0)
    assert x264["vmaf_mean"] == pytest.approx(85.0)
    # 最坏帧取跨序列最小值，不是平均：平均值会掩盖单序列崩掉的帧
    assert x264["vmaf_min_worst"] == pytest.approx(50.0)
    assert [s["sequence"] for s in x264["per_sequence"]] == ["a.mp4", "b.mp4"]


def test_failed_rows_are_skipped_and_listed_not_guessed(tmp_path: Path) -> None:
    """A row whose status is not SUCCESS must not become a contract point."""
    points = _points_file(
        tmp_path,
        _row(sequence="ok.mp4"),
        _row(sequence="broken.mp4", status="FAILED"),
    )
    contract = build_contract(points)

    assert contract["source"]["rows"] == 2
    assert contract["source"]["used_rows"] == 1
    assert contract["points"][0]["n_sequences"] == 1
    skipped = contract["source"]["skipped_rows"]
    assert [s["sequence"] for s in skipped] == ["broken.mp4"]
    assert "FAILED" in skipped[0]["reason"]


def test_empty_numeric_column_is_skipped_rather_than_read_as_zero(tmp_path: Path) -> None:
    """A blank VMAF is a missing measurement; 0.0 would be a wrong one."""
    points = _points_file(tmp_path, _row(sequence="ok.mp4"), _row(sequence="blank.mp4", vmaf=""))
    contract = build_contract(points)

    assert contract["source"]["used_rows"] == 1
    assert contract["source"]["skipped_rows"][0]["sequence"] == "blank.mp4"
    assert contract["points"][0]["n_sequences"] == 1


def test_missing_required_column_is_a_request_error(tmp_path: Path) -> None:
    """A table without the published columns is not this command's input."""
    path = tmp_path / "wrong.csv"
    path.write_text("sequence,codec,target_bitrate_kbps\n", encoding="utf-8")

    with pytest.raises(Exception) as excinfo:
        build_contract(path)
    assert "缺少必需列" in str(excinfo.value)


def test_run_refuses_to_overwrite_without_force(tmp_path: Path) -> None:
    """A consumer may pin the contract hash, so a silent rewrite is a bug."""
    points = _points_file(tmp_path, _row())
    target = tmp_path / "ladder_contract.json"
    target.write_text('{"pinned": true}\n', encoding="utf-8")

    code = run_export_contract(points, target, force=False)
    assert code == EXIT_CONFIG_ERROR
    assert json.loads(target.read_text(encoding="utf-8")) == {"pinned": True}


def test_run_writes_contract_when_forced(tmp_path: Path) -> None:
    points = _points_file(tmp_path, _row())
    target = tmp_path / "ladder_contract.json"
    target.write_text("{}\n", encoding="utf-8")

    code = run_export_contract(points, target, force=True)
    assert code == EXIT_OK
    written = json.loads(target.read_text(encoding="utf-8"))
    assert written["points"][0]["codec"] == "libx264"
    assert written["caveats"]


def test_run_reports_no_points_when_nothing_usable(tmp_path: Path) -> None:
    points = _points_file(tmp_path, _row(status="FAILED"))
    target = tmp_path / "ladder_contract.json"

    assert run_export_contract(points, target) == EXIT_NO_POINTS
    assert not target.exists()


def test_run_rejects_a_missing_table(tmp_path: Path) -> None:
    code = run_export_contract(tmp_path / "absent.csv", tmp_path / "out.json")
    assert code == EXIT_CONFIG_ERROR


def test_contract_declares_scope_and_caveats_and_applies_no_threshold() -> None:
    """The contract states what it is not, and never grades a rung."""
    contract = build_contract(DEFAULT_POINT_TABLE)
    assert contract["scope"]["dimension"] == "encoding"
    assert contract["scope"]["bitrate_basis"] == "actual_container_bitrate_kbps"
    assert contract["caveats"]

    text = format_contract(contract)
    # 表体不得出现判定词；脚注里那句「不做合格判定」是免责说明，单独排除
    body = text.split("单位：")[0]
    for forbidden in ("PASS", "FAIL", "合格", "达标", "推荐"):
        assert forbidden not in body
    # 契约只写实测点，档与档之间没有插值出来的点
    targets = {p["target_bitrate_kbps"] for p in contract["points"]}
    assert targets == {300, 600, 1000, 1500}
