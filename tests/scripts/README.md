# 可复用测试脚本

核心回归由项目内技能提供执行器和报告工具。下列命令从仓库根目录执行。

新增脚本时说明对应任务、用例、运行命令、依赖、环境参数、断言依据、退出码和数据清理方式。使用 `python3` 运行 Python 脚本；沿用后续确认的项目框架，不预先引入依赖。

脚本输出定向至[当前 Run](../../AGENTS.md#任务与执行)，凭据通过受控的本地配置或环境变量提供，不写入源码、参数示例或日志。一次性探索脚本先留在 `.runtime/`，验证并经确认后再沉淀。

## 已登记脚本

### [kb_doctor.py](kb_doctor.py)
- **用途**：只读环境体检与发版预检工具（纯 Python 3.9+ 标准库，严禁输出任何密码、Token 或密钥明文）。离线模式检查 Python/Node 版本、双格式报告导出依赖（本机 Chrome/Chromium 与 Pillow，非阻断）、`.env*` 字段完整性、防误配拦截（非生产文件指向生产域名直接报错）与隔离令牌缓存状态；传 `--env <test|preprod|prod|bloc>` 在线模式额外探活维护窗口、积分余额门槛、长期记忆基线、Langfuse/ELK 连通性及可选外部测试 MCP（`--check-mcp`）。生产在线探活须显式传 `--confirm-prod`。
- **常用命令**：
  ```bash
  python3 tests/scripts/kb_doctor.py --offline
  python3 tests/scripts/kb_doctor.py --env preprod --check-mcp
  ```
- **退出码**：`0` 无阻断项；`1` 存在 `fail`/`blocked`；`2` 参数错误或生产在线未传 `--confirm-prod`。

### [self_test.py](self_test.py)
- **用途**：全仓一键自检总入口，串联 `workspace_lint.py` 与全仓 6 套单元测试（`tests/scripts`、`kb-suite-runner`、`kb-bug-analyse`、`zentao-qa`、`templates/report-base` 及 Node `test_kb_e2e.js`）。
- **常用命令**：
  ```bash
  python3 tests/scripts/self_test.py --fast   # 跳过 .runtime/ 大目录扫描，提交前秒级校验
  python3 tests/scripts/self_test.py          # 含 .runtime/ 全量扫描
  ```
- **退出码**：`0` 全部通过；`1` 任一检查失败。

### [workspace_lint.py](workspace_lint.py)
- **用途**：只读静态检查与运行态目录统计工具（绝不修改或清理 `.runtime/` 与 Git 状态），提供以下子命令：
  - `links`：检查全仓非运行态 Markdown 相对路径链接与禁用 `file://` URL；
  - `git-hygiene`：检查 `.runtime/`、`token-*.json`、真实 `.env*`（非 `.example`）或软链接是否误被 Git 追踪；
  - `report-style`：校验共享 `tokens.css` 与标准 HTML 模板的核心双色 Token 同步、暗色模式声明及零外链离线红线；
  - `candidates`：按[知识积累流程](../../docs/知识积累流程.md)逐项读取各 Run 的 `artifacts/知识沉淀候选.md`，也识别 `scratch/` 下就近记录的同名文件。仅把「待确认」「待验证」列为待办，缺失、重复或未知状态单列待核实。没有标准文件时兼容旧 `result.md` 的知识候选摘要，未标状态的旧摘要保留为待关注项。不会追踪正文链接或软链接。加 `--json` 查看分状态计数、来源和行号；
  - `runtime-stats`：只读统计 `.runtime/` 文件数、体积与 Run 数量；
  - `all`：全量执行五项只读检查（`links` 断链、`git-hygiene` 违规或 `report-style` 异常时退出码为 `1`）。
- **常用命令 & 单元测试**：
  ```bash
  PYTHONDONTWRITEBYTECODE=1 python3 tests/scripts/workspace_lint.py all
  PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests/scripts -p "test_*.py" -v
  ```

> 业务回归执行与报告脚本已集中托管在共享技能中：

### [run_suite.py](../../.agents/skills/kb-suite-runner/scripts/run_suite.py)
- **用途**：`KB-SUITE-001` 模块化跨环境参数化执行入口（支持 `--env test|preprod|prod|bloc`、`--cases` / `--all`、`--parallel` 自动后置串行隔离 `CASE-08`、`--nacos-yaml` 配置提取、`--export-a4` / `--export-dingtalk` / `--export-deliverables` 双格式导出、`--dry-run` 无网络预览，以及生产 `--confirm-prod` 二次确认）。

### [render_suite_report.py](../../.agents/skills/kb-suite-runner/scripts/render_suite_report.py)
- **关联用例**：[KB-SUITE-001.md](../cases/KB-SUITE-001.md)（自动以该 Markdown 为单一事实源解析能力域、标准化能力标签与全部回归用例目录）
- **固定模板**：[kb-suite-001-report.html](../../.agents/skills/kb-suite-runner/assets/kb-suite-001-report.html)
- **用途**：解析 `--suite`（默认 `tests/cases/KB-SUITE-001.md`）并交叉校验 3.1/3.2/第 4 节自洽性，校验 `kb-suite-001-report.v1` JSON 数据（支持单个用例、多用例局部组合、全量用例与 `--compare-envs` 跨环境分栏），并将**目录数据（`#kb-suite-catalog`）**与**运行数据（`#kb-report-data`）**安全注入固定 HTML 模板生成单文件交互报告；同时支持经由 `suite_helper.py check-and-render` 统一导出 A4 正式报告（`--a4-pdf` / `--a4-html`）与钉钉执行战报截图（`--dingtalk-png` / `--dingtalk-html`）。
- **依赖与运行环境**：仅依赖 macOS / Linux `python3`（3.9+ 标准库），无需第三方包。
- **常用命令**：
  ```bash
  # 仅校验 KB-SUITE-001.md 目录结构自洽性
  python3 .agents/skills/kb-suite-runner/scripts/render_suite_report.py --check-suite

  # 基于 Markdown 测试集直接生成交互式浏览 HTML（0 已执行用例）
  python3 .agents/skills/kb-suite-runner/scripts/render_suite_report.py --preview-suite --out .runtime/scratch/suite-view.html

  # 刷新模板默认兜底目录快照
  python3 .agents/skills/kb-suite-runner/scripts/render_suite_report.py --sync-template

  # 仅校验报告数据结构（按当前测试集目录动态验证用例 ID）
  python3 .agents/skills/kb-suite-runner/scripts/render_suite_report.py --data tests/data/kb-suite-001-report-sample.json --validate-only

  # 单次/局部/全量渲染输出至当前 Run 的 artifacts/
  python3 .agents/skills/kb-suite-runner/scripts/render_suite_report.py \
    --data .runtime/requests/<中文请求概要>/<RUN_ID>/artifacts/report-data.json \
    --out  .runtime/requests/<中文请求概要>/<RUN_ID>/artifacts/report.html

  # 多次局部执行结果合并输出为总览面板（后传入的同 Case 覆盖前者）
  python3 .agents/skills/kb-suite-runner/scripts/render_suite_report.py --data runA.json --data runB.json --out merged-report.html
  ```
- **断言与校验依据**：校验 Markdown 测试集 3.1/3.2/第 4 节标签与用例交叉一致性；校验 `schemaVersion == "kb-suite-001-report.v1"`、`meta` 必填字段（`suiteId`/`runId`/`env`）、`cases[*].id` 动态属于当前测试集目录且无重复、`status` 属于 `passed`/`failed`/`blocked`/`not_run`；转义 `</` 防 `<script>` 提前闭合。
- **退出码**：`0` 校验/渲染成功；`1` JSON 或 Schema 校验失败；`2` 参数缺失或模板/文件 I/O 错误。
- **数据清理**：脚本仅读取非敏感结构化数据并写出至指定 `--out`（建议位于 `.runtime/`），不写入任何外部系统或业务数据库。

## 手工创建普通 Run

优先用 [init-run](../../README.md#创建运行目录)。以下 Python 3 标准库示例仅供手工记录普通测试，默认不分配任务编号。复用长期任务时改成已有编号并填写对应概要。创建后补录北京时间、环境、完整 Git 提交号和工作树状态。

核心回归执行器会校验初始化清单。运行 `run_suite.py` 时使用执行器自动建目录或传入由 `init-run` 新建且尚未启动的目录，手工创建的目录不能用于启动回归。

```bash
python3 - <<'PY'
from datetime import datetime, timezone
from pathlib import Path
import re
import secrets

task_id = None  # 单次请求不分配编号；周期归档时填写如 "KB-SUITE-001"（兼容历史 "TASK-005"）
task_summary = "测试环境附件回读验证"
run_summary = "图片附件回读"
for summary in (task_summary, run_summary):
    assert re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9-]{1,40}", summary), "概要应为中文短语，可含字母、数字和连字符，最多 40 字符"
    assert re.search(r"[\u4e00-\u9fff]", summary), "概要须包含中文"
if task_id is None:
    task_dir = Path(".runtime/requests") / task_summary
else:
    assert re.fullmatch(r"(?:TASK-[0-9]{3,}|KB-(?:[A-Z0-9]+-)+[0-9]{3,})", task_id), "归档标识格式错误"
    task_root = Path(".runtime/tasks")
    existing = sorted(
        path for path in task_root.glob(f"{task_id}*")
        if path.is_dir() and (path.name == task_id or path.name.startswith(task_id + "-"))
    )
    assert len(existing) <= 1, "同一任务编号存在多个目录，请先核对，避免拆分历史记录"
    task_dir = existing[0] if existing else task_root / f"{task_id}-{task_summary}"
run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + run_summary + "-" + secrets.token_hex(3)
run = task_dir / run_id
run.mkdir(parents=True, exist_ok=False)
templates = Path(".agents/skills/kb-test-execution/assets")
for name in ("plan.md", "execution.md", "result.md"):
    content = (templates / name).read_text(encoding="utf-8")
    content = content.replace("{{TASK_ID}}", task_id or "无（单次请求）").replace("{{RUN_ID}}", run_id)
    (run / name).write_text(content, encoding="utf-8")
for name in ("logs", "screenshots", "artifacts"):
    (run / name).mkdir()
print(run)
PY
```
