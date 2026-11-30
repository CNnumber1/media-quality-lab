
"""Media Quality Lab external media-tool management."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..paths import DEFAULT_TOOLCHAIN_CONFIG, PROJECT_ROOT

#: Local toolchain configuration file (git-ignored).
DEFAULT_CONFIG = DEFAULT_TOOLCHAIN_CONFIG


class ToolchainError(RuntimeError):
    """Raised when FFmpeg or FFprobe cannot be configured or executed."""


@dataclass(frozen=True)
class Toolchain:
    ffmpeg_path: Path
    ffprobe_path: Path
    config_path: Path


def _resolve_executable(
    raw_path: Any,
    field_name: str,
) -> Path:
    """Resolve an executable path from configuration."""

    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ToolchainError(
            f"配置项 {field_name} 必须是非空字符串"
        )

    path = Path(raw_path.strip()).expanduser()

    if not path.is_absolute():
        path = PROJECT_ROOT / path

    path = path.resolve()

    if not path.exists():
        raise ToolchainError(
            f"{field_name} 指向的文件不存在：{path}"
        )

    if not path.is_file():
        raise ToolchainError(
            f"{field_name} 指向的路径不是文件：{path}"
        )

    return path


def load_toolchain(
    config_path: str | Path | None = None,
) -> Toolchain:
    """Load FFmpeg and FFprobe paths from project configuration."""

    path = Path(config_path) if config_path else DEFAULT_CONFIG

    if not path.is_absolute():
        path = PROJECT_ROOT / path

    path = path.resolve()

    if not path.is_file():
        raise ToolchainError(
            f"找不到工具链配置文件：{path}"
        )

    try:
        with path.open("r", encoding="utf-8-sig") as file:
            config = json.load(file)

    except json.JSONDecodeError as error:
        raise ToolchainError(
            f"工具链 JSON 配置格式错误：{error}"
        ) from error

    except OSError as error:
        raise ToolchainError(
            f"无法读取工具链配置：{error}"
        ) from error

    if not isinstance(config, dict):
        raise ToolchainError("工具链配置必须是 JSON 对象")

    ffmpeg_path = _resolve_executable(
        config.get("ffmpeg_path"),
        "ffmpeg_path",
    )

    ffprobe_path = _resolve_executable(
        config.get("ffprobe_path"),
        "ffprobe_path",
    )

    return Toolchain(
        ffmpeg_path=ffmpeg_path,
        ffprobe_path=ffprobe_path,
        config_path=path,
    )


def _get_version(
    executable: Path,
    timeout: int = 15,
) -> str:
    """Execute an FFmpeg-family tool and return its version line."""

    try:
        result = subprocess.run(
            [str(executable), "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )

    except subprocess.TimeoutExpired as error:
        raise ToolchainError(
            f"工具启动超时：{executable}"
        ) from error

    except OSError as error:
        raise ToolchainError(
            f"无法启动工具 {executable}：{error}"
        ) from error

    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()

        raise ToolchainError(
            f"工具运行失败：{executable}\n"
            f"Exit code: {result.returncode}\n"
            f"Details: {detail or '无错误输出'}"
        )

    output = (result.stdout or result.stderr).strip()

    if not output:
        raise ToolchainError(
            f"工具没有返回版本信息：{executable}"
        )

    return output.splitlines()[0]


def verify_toolchain(
    toolchain: Toolchain | None = None,
) -> dict[str, dict[str, str]]:
    """Verify both tools and return their executable paths and versions."""

    tools = toolchain or load_toolchain()

    return {
        "ffmpeg": {
            "path": str(tools.ffmpeg_path),
            "version": _get_version(tools.ffmpeg_path),
        },
        "ffprobe": {
            "path": str(tools.ffprobe_path),
            "version": _get_version(tools.ffprobe_path),
        },
    }
