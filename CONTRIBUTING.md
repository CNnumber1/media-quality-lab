# 贡献指南

感谢参与改进 Media Quality Lab。本项目是一个本地运行的视频质检工具，代码规模不大，但对**可验证性**和**仓库卫生**的要求较高：判定逻辑必须有测试，入库文件不能带本机痕迹。

## 1. 开发环境

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

`-e` 用于让 `src/media_quality_lab` 可导入且改动立即生效；`[dev]` 带 `pytest`、`ruff` 与绘图用的 `matplotlib`。

`config/toolchain.local.json` 需自行按 `config/toolchain.example.json` 复制并填写本机 FFmpeg 路径，该文件已被忽略，**不要提交**。

## 2. 提交前必须通过

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check src tests scripts examples conftest.py
.\.venv\Scripts\python.exe scripts\check_publication_metadata.py
```

- 测试基线：**232 passed**（其中 13 个为 `integration` 标记的真实工具链用例，缺 FFmpeg 时 skip）。新增行为须同时新增用例，不允许以减少用例换取通过。
- 常规测试**不得依赖真实 FFmpeg**：外部进程调用请沿用现有做法 monkeypatch。需要真实工具链的证据放进 `tests/integration/`，标 `pytest.mark.integration`，并在缺工具链时 `skip`。
- 涉及 `tmp_path` 的用例无需额外处理：仓库根的 `conftest.py` 负责在会话开始时清掉上一轮遗留的临时目录（Windows 上 pytest 留下的目录符号链接无法直接 `unlink`）。
- **不要**把编辑器写入 Markdown 的发布元数据带进提交（头部 `AIGC` / `ContentProducer` / `PropagateID` 等 YAML 块，尾部"内容由 AI 生成"声明）。CI 的 `publication-hygiene` job 与本地 hook 跑的是同一个脚本；本地想提前拦截，执行一次 `pre-commit install`。

## 3. 代码约定

| 约定 | 说明 |
| --- | --- |
| 分层依赖 | `cli → commands → inspection → checks → rules / analysis / reporting → core → paths`，禁止反向 import，禁止 `core` 引用 `scripts` |
| 路径来源 | 仓库内路径一律取自 `media_quality_lab/paths.py`，不得在模块内写死路径或依赖当前工作目录 |
| 外部进程 | 统一走 `subprocess.run` + 显式超时，异常转换为模块内的具名错误类型 |
| 判定输出 | 每条 check 固定输出 `execution_status / evaluation_status / measurements / findings / criteria_applied`，`Finding` 附带 `severity` 与 `message`，便于报告回溯 |
| 失败隔离 | 单文件失败只记录到 coverage，不向上抛出中断整轮 |
| 规则来源 | 规则只能来自 `--profile` 指定的 Profile 文件，禁止引入默认配置或隐式 fallback |
| 风格 | 行宽 100，导入顺序由 ruff 统一（`ruff check --fix` 可自动修复） |
| 文档语言 | 代码注释与文档以中文为主，标识符与命令保持英文 |

### 新增一条质检规则

1. 在 `rules/registry.py` 注册规则 ID 与它需要的测量值。
2. 在 `checks/` 下实现执行器：probe 类放 `probe_checks.py`，需要 FFmpeg 分析的放 `event_checks.py`，并在 `checks/executors.py` 挂上调度。
3. 在 `profiles/default.yaml` 的 `checks` 列表里加一条：`rule_id` + `criteria` / `params`，必要时 `severity_override`（不写进 Profile 的规则本轮不会执行）。
4. 补 `tests/test_cli_inspect.py` 或对应契约用例，覆盖达标、不达标、以及"本版本无执行器"三种情况。
5. 更新 `docs/rules-registry.md` 与 `docs/usage.md` 的规则说明。

### 新增一种视频扩展名或实验指标

- 扩展名：`core/scanner.VIDEO_EXTENSIONS`（能被扫描枚举）与 Profile 的 `allowed_extensions`（能否通过质检）语义不同，按需分别修改。
- 实验指标：在 `src/media_quality_lab/ladder/export.py` 的 `run_metric` / `evaluate_sample` 增加调用与校验分支（`scripts/run_quality_ladder.py` 只是转调 CLI 的向后兼容入口），并在 `scripts/plot_quality_ladder.py` 的强校验中登记新的 `*_status` 与帧数要求，否则绘图会把不完整数据当有效结果。

## 4. 分支与提交信息

- 分支命名：`feat/<主题>`、`fix/<主题>`、`docs/<主题>`、`chore/<主题>`。
- 提交信息采用 Conventional Commits 风格，首行不超过 72 字符：

```
feat(quality): add bitrate ceiling rule
fix(probe): normalize "N/A" duration to None
docs(experiment): record v1 ladder results
refactor(cli): extract flattened row builder
```

- 一个提交只做一件事；纯格式化或重排导入的改动单独提交，便于审阅。

## 5. 不要提交的内容

`config/toolchain.local.json`、`data/input/`、`data/output/`、`data/reference/`、`data/experiments/passlogs/`、`.venv/`、`.pytest_tmp/`、各类 `.bak_*` 备份。这些均已在 `.gitignore` 中忽略；若发现被跟踪，请用 `git rm --cached` 移除。

同时请确认入库文件中不含本机绝对路径：`git grep -n -E "[A-Za-z]:[\\\\/]"` 的结果应只有文档里刻意展示路径格式的示例。

## 6. 报告问题

使用 `.github/ISSUE_TEMPLATE/` 下的模板：缺陷填实际现象、复现命令、Python 与 FFmpeg 版本、相关报错（请删掉本机路径）；需求说明要解决的问题、期望的输入输出，涉及规则的请给出阈值与严重级别。

## 7. 文档同步

改动以下任一项时，必须在同一个 PR 内更新文档：

| 改动 | 需更新 |
| --- | --- |
| 规则、阈值、报告字段 | `docs/usage.md`、`README.md` 的核心能力表 |
| 分层、模块职责、错误类型 | `docs/architecture.md` |
| 实验流程、指标口径、结果数据 | `docs/quality-experiment.md`、`docs/reproduction.md` |
| 用户可见的行为变化 | `CHANGELOG.md` 的 `[Unreleased]` 段 |
