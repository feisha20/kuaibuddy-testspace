#!/usr/bin/env python3
"""KB-SUITE-001 执行工作流辅助与外发报告门禁脚本。

提供两个子命令（纯 Python 3.9+ 标准库实现）：
  1. init-run          按 AGENTS.md / README.md 创建独立 Run 目录与报告初始骨架
  2. check-and-render  执行三道门禁检查并调用 render_suite_report.py 渲染或合并 HTML 报告
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_ROOT = Path(__file__).resolve().parents[4]

SUMMARY_ALLOWED_RE = re.compile(r"^[\u4e00-\u9fffA-Za-z0-9-]{1,40}$")
SUMMARY_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
TASK_ID_RE = re.compile(r"^(?:TASK-[0-9]{3,}|KB-(?:[A-Z0-9]+-)+[0-9]{3,})$")

VALID_ENVS = {"test", "preprod", "prod", "bloc"}
VALID_CLEANUP_STATUSES = {"passed", "failed", "partial", "not_needed", "unknown"}

BANNED_EXTERNAL_TOKENS = (
    "KB-SUITE-001.md",
    "docs/已确认经验.md",
    "docs/knowledge.md",
    "render_suite_report",
    ".runtime/",
    "AGENTS.md",
    "Agent 实测归纳",
    ".agents/skills/",
)

BANNED_EXTERNAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("工作区知识条目编号", re.compile(r"(?<![A-Za-z0-9_])K-\d{3,}(?!\d)")),
)

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Bearer Token", re.compile(r"Bearer\s+[A-Za-z0-9._\-]{16,}")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")),
    ("Langfuse Key", re.compile(r"\b(?:sk|pk)-lf-[A-Za-z0-9_\-]{8,}\b")),
    (
        "明文敏感凭据字段",
        re.compile(
            r'"(?:accessToken|refreshToken|password|secretKey|apiKey|authorization)"\s*:\s*"(?![\s*<])[^"]{6,}"',
            re.IGNORECASE,
        ),
    ),
)


def load_render_module(root: Path | None = None):
    """加载同目录 render_suite_report.py，不复制逻辑。"""
    candidate = SCRIPT_DIR / "render_suite_report.py"
    if not candidate.is_file():
        raise FileNotFoundError(f"找不到报告渲染脚本：{candidate}")
    spec = importlib.util.spec_from_file_location("kb_render_suite_report", str(candidate))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载模块 spec：{candidate}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def validate_summary_text(value: str, label: str) -> None:
    """校验中文概要字符范围（仅中文、英文字母、数字和连字符，1-40 字且含中文）。"""
    if not SUMMARY_ALLOWED_RE.fullmatch(value):
        raise ValueError(f"{label} 格式非法（仅允许 1~40 位中文/英文字母/数字/连字符）：{value!r}")
    if not SUMMARY_CJK_RE.search(value):
        raise ValueError(f"{label} 必须包含至少一个中文字符：{value!r}")


def collect_git_info(root: Path) -> tuple[str, bool | None]:
    """只读采集目标工作区当前完整 Git 提交号与工作树脏状态。"""
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            check=False,
        )
        if head.returncode != 0 or not head.stdout.strip():
            return "unknown", None
        commit = head.stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(root),
            capture_output=True,
            text=True,
            check=False,
        )
        dirty = bool(status.stdout.strip()) if status.returncode == 0 else None
        return commit, dirty
    except OSError:
        return "unknown", None


def format_local_timestamp() -> str:
    """展示时间固定为北京时间。Run ID 的前缀仍使用 UTC。"""
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S +08:00")


def _initial_files(run_dir: Path, with_report: bool) -> dict[str, str]:
    """计划允许人工补全，执行、结果和原始报告骨架须仍未使用。"""
    paths = ["execution.md", "result.md"]
    if with_report:
        paths.append("artifacts/report-data.json")
    return {name: hashlib.sha256((run_dir / name).read_bytes()).hexdigest() for name in paths}


def claim_run(root: Path, run_dir: Path, env: str, task_id: str | None, suite_version: str) -> None:
    """核对 init-run 留下的身份与初始内容，在登录前排他占用且不回收启动标记。"""
    root = root.resolve()
    run_dir = run_dir.absolute()
    base = root / ".runtime" / ("tasks" if task_id else "requests")
    if run_dir.resolve() != run_dir or run_dir.parent.parent != base:
        raise ValueError("须使用当前工作区内与任务对应的原始 Run 目录")
    manifest = run_dir / ".run-init.json"
    allowed = {"plan.md", "execution.md", "result.md", "logs", "screenshots", "artifacts", manifest.name}
    if not run_dir.is_dir() or {p.name for p in run_dir.iterdir()} != allowed:
        raise ValueError("目录未初始化、已启动或包含其他文件，须新建独立 Run")
    for item in run_dir.iterdir():
        if item.name in {"logs", "artifacts", "screenshots"}:
            if not item.is_dir() or item.is_symlink():
                raise ValueError("Run 子目录无效")
        elif item.is_symlink() or not item.is_file() or item.stat().st_nlink != 1:
            raise ValueError("Run 不允许链接到其他运行记录")
    init = json.loads(manifest.read_text(encoding="utf-8"))
    expected = {
        "runId": run_dir.name, "runDirRelative": str(run_dir.relative_to(root)),
        "env": env, "taskId": task_id or "无（单次请求）",
    }
    if not isinstance(init, dict) or any(init.get(k) != v for k, v in expected.items()):
        raise ValueError("Run 与本次环境、任务或目录不匹配")
    use_report = bool(init.get("reportDataPath"))
    if use_report and init.get("suiteVersion") != suite_version:
        raise ValueError("测试集版本与初始化骨架不匹配")
    for name in ("logs", "screenshots", "artifacts"):
        entries = list((run_dir / name).iterdir())
        if name == "artifacts" and use_report:
            if (len(entries) != 1 or entries[0].name != "report-data.json"
                    or entries[0].is_symlink() or not entries[0].is_file() or entries[0].stat().st_nlink != 1):
                raise ValueError("报告目录必须只有原始骨架")
        elif entries:
            raise ValueError("Run 内已有运行证据，须新建独立 Run")
    if _initial_files(run_dir, use_report) != init.get("initialFiles"):
        raise ValueError("执行记录、结果或报告已改动，禁止覆盖")
    (run_dir / ".suite-started").touch(exist_ok=False)


def cmd_init_run(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve() if args.root else DEFAULT_ROOT
    summary = args.summary.strip()
    run_summary = (args.run_summary or summary).strip()

    try:
        validate_summary_text(summary, "--summary")
        validate_summary_text(run_summary, "--run-summary")
    except ValueError as exc:
        print(f"[suite_helper] 参数错误：{exc}", file=sys.stderr)
        return 2

    if (root / ".runtime").resolve() != root / ".runtime":
        print("[suite_helper] 不允许跨目录链接 .runtime", file=sys.stderr)
        return 2
    task_id = args.task_id.strip() if args.task_id else None
    if task_id is None:
        task_dir = root / ".runtime" / "requests" / summary
        task_id_label = "无（单次请求）"
    else:
        if not TASK_ID_RE.fullmatch(task_id):
            print(f"[suite_helper] 参数错误：--task-id 格式非法（应如 KB-SUITE-001 或 TASK-005）：{task_id!r}", file=sys.stderr)
            return 2
        task_root = root / ".runtime" / "tasks"
        if task_root.is_symlink():
            print("[suite_helper] 不允许跨目录链接任务根目录", file=sys.stderr)
            return 2
        existing = sorted(
            p
            for p in task_root.glob(f"{task_id}*")
            if p.is_dir() and (p.name == task_id or p.name.startswith(task_id + "-"))
        )
        if len(existing) > 1:
            print(f"[suite_helper] 错误：存在多个同编号目录，请先人工核对：{existing}", file=sys.stderr)
            return 2
        task_dir = existing[0] if existing else (task_root / f"{task_id}-{summary}")
        task_id_label = task_id

    if task_dir.resolve() != task_dir:
        print("[suite_helper] 不允许跨目录链接 Run 父目录", file=sys.stderr)
        return 2
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + run_summary + "-" + secrets.token_hex(3)
    run_dir = task_dir / run_id
    try:
        run_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        print(f"[suite_helper] 错误：Run 目录已存在，禁止覆盖：{run_dir}", file=sys.stderr)
        return 2

    template_dir = root / ".agents" / "skills" / "kb-test-execution" / "assets"
    if not template_dir.is_dir():
        template_dir = DEFAULT_ROOT / ".agents" / "skills" / "kb-test-execution" / "assets"

    git_commit, worktree_dirty = collect_git_info(root)
    started_at = format_local_timestamp()
    langfuse_env = {"test": "test", "bloc": "bloc"}.get(args.env, "prd")
    if worktree_dirty is True:
        dirty_label = "有未提交改动（dirty）"
    elif worktree_dirty is False:
        dirty_label = "干净（clean）"
    else:
        dirty_label = "未知"

    for name in ("plan.md", "execution.md", "result.md"):
        src = template_dir / name
        if not src.is_file():
            print(f"[suite_helper] 错误：缺少 Run 模板文件 {src}", file=sys.stderr)
            return 2
        content = src.read_text(encoding="utf-8")
        content = content.replace("{{TASK_ID}}", task_id_label).replace("{{RUN_ID}}", run_id)
        if name == "plan.md":
            content = (
                content.replace("- 创建时间与时区：待填写", f"- 创建时间与时区：{started_at}")
                .replace("- 工作区 Git Commit：待填写", f"- 工作区 Git Commit：{git_commit}")
                .replace("- 工作树状态及使用的未提交资产：待填写", f"- 工作树状态及使用的未提交资产：{dirty_label}")
            )
        elif name == "result.md":
            content = (
                content.replace("- 开始／结束时间与时区：待填写", f"- 开始／结束时间与时区：{started_at} ／ 待填写")
                .replace("- 工作区 Git Commit：待填写", f"- 工作区 Git Commit：{git_commit}")
                .replace("- 工作树状态及使用的未提交资产：待填写", f"- 工作树状态及使用的未提交资产：{dirty_label}")
            )
        (run_dir / name).write_text(content, encoding="utf-8")

    for sub in ("logs", "screenshots", "artifacts"):
        (run_dir / sub).mkdir()

    report_data_rel: str | None = None
    suite_version = None
    if args.init_report_json:
        render_mod = load_render_module(root)
        suite_version = render_mod.parse_suite_catalog()["suiteVersion"]
        skeleton = {
            "schemaVersion": render_mod.SCHEMA_VERSION,
            "isPlaceholderDemo": False,
            "meta": {
                "suiteId": "KB-SUITE-001",
                "suiteVersion": suite_version,
                "taskId": task_id_label,
                "runId": run_id,
                "env": args.env,
                "langfuseEnv": langfuse_env,
                "startedAt": started_at,
                "gitCommit": git_commit,
                "worktreeDirty": worktree_dirty,
                "cleanupStatus": "unknown",
                "cleanupNote": "初始化骨架，待执行并填充实测结果后覆盖",
            },
            "cases": [],
            "envConfig": {
                "source": f"{args.env.upper()} 环境配置（待采集）",
                "primaryModel": "未采集",
                "fallbackModel": "未采集",
                "imageGenModel": "未采集",
                "visionFollowupModel": "未采集",
                "compactionThreshold": "未采集",
                "toolLimits": "未采集",
            },
            "notes": {
                "facts": [],
                "inferences": [],
                "gaps": [],
                "calibrations": [],
            },
        }
        render_mod.validate_payload(skeleton, "init-skeleton")
        report_file = run_dir / "artifacts" / "report-data.json"
        report_file.write_text(json.dumps(skeleton, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        report_data_rel = str(report_file.relative_to(root))

    result = {
        "taskId": task_id_label,
        "runId": run_id,
        "env": args.env,
        "langfuseEnv": langfuse_env,
        "startedAt": started_at,
        "gitCommit": git_commit,
        "worktreeDirty": worktree_dirty,
        "runDirRelative": str(run_dir.relative_to(root)),
        "runDir": str(run_dir),
        "reportDataPath": report_data_rel,
        "suiteVersion": suite_version,
    }
    manifest = {**result, "initialFiles": _initial_files(run_dir, args.init_report_json)}
    (run_dir / ".run-init.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _valid_evidence(ref: object, run_dir: Path | None, case_id: str) -> bool:
    """门禁只核对本 Run 的非空证据，不把路径存在当作业务验收。"""
    if not isinstance(ref, str) or not ref.strip():
        return False
    rel = Path(ref)
    if (len(rel.parts) < 2 or rel.parts[0] not in {"artifacts", "logs", "screenshots"}
            or ".." in rel.parts
            or rel.name in {
                "report-data.json",
                "report.html",
                "report-a4.pdf",
                "report-a4.html",
                "report-dingtalk.png",
                "report-dingtalk.html",
            }):
        return False
    if re.fullmatch(r"case[0-9]+", rel.parts[1]) and rel.parts[1] != case_id.lower().replace("-", ""):
        return False
    if run_dir is None:  # 仅对内存结构做校验，命令入口总会传入目录。
        return True
    path = run_dir.resolve() / rel
    try:
        if path.resolve() != path or not path.is_file():
            return False
        info = path.stat()
        if not info.st_size or info.st_nlink != 1:
            return False
        if path.suffix.lower() == ".json":
            data = json.loads(path.read_text(encoding="utf-8"))
            return isinstance(data, (list, dict)) and bool(data)
        return True
    except (OSError, ValueError, RuntimeError):
        return False


def run_quality_gates(
    doc: dict, source_label: str, render_mod, catalog: dict | None = None, *, run_dir: Path | None = None,
) -> list[str]:
    """对单份报告 JSON 执行三道门禁检查，返回问题描述列表（空列表表示通过）。"""
    errors: list[str] = []

    # Gate 1：Schema 结构校验（复用 render_suite_report.py）
    try:
        render_mod.validate_payload(doc, source_label, catalog=catalog)
    except render_mod.ValidationError as exc:
        errors.append(f"[Schema] {exc}")
        return errors

    # Gate 2：外发板块（aiSummary / envConfig）内部引用拦截 + 全文件凭据正则拦截
    for section_key in ("aiSummary", "envConfig"):
        section_val = doc.get(section_key)
        if section_val is not None:
            section_text = json.dumps(section_val, ensure_ascii=False)
            for token in BANNED_EXTERNAL_TOKENS:
                if token in section_text:
                    errors.append(
                        f"[外发脱敏][{source_label}] {section_key} 禁止包含工作区内部引用 {token!r}"
                    )
            for label, pattern in BANNED_EXTERNAL_PATTERNS:
                matched = pattern.search(section_text)
                if matched:
                    errors.append(
                        f"[外发脱敏][{source_label}] {section_key} 禁止包含{label} {matched.group(0)!r}"
                    )

    full_text = json.dumps(doc, ensure_ascii=False)
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(full_text):
            errors.append(f"[凭据红线][{source_label}] 检测到疑似 {label}，禁止写入报告数据")

    # Gate 3：业务状态与枚举一致性校验
    meta = doc.get("meta") or {}
    env_val = meta.get("env")
    if env_val not in VALID_ENVS:
        errors.append(
            f"[状态一致性][{source_label}] meta.env 必须为小写 {sorted(VALID_ENVS)} 之一，实际为 {env_val!r}"
        )

    cleanup_status = meta.get("cleanupStatus")
    if not isinstance(cleanup_status, str) or cleanup_status not in VALID_CLEANUP_STATUSES:
        errors.append(
            f"[状态一致性][{source_label}] meta.cleanupStatus 无效：{cleanup_status!r}（仅允许 {sorted(VALID_CLEANUP_STATUSES)}）"
        )

    for case in doc.get("cases") or []:
        cid = case.get("id")
        cst = case.get("status")
        steps = case.get("steps") or []
        step_statuses = [s.get("status") for s in steps if isinstance(s, dict) and s.get("status") is not None]
        prefix = f"[状态一致性][{source_label}] {cid}"
        cleanup = (case.get("cleanup") or {}).get("status")
        if cst == "passed" and cleanup is None:
            errors.append(f"{prefix} 缺少清理状态，请明确填写或标为 unknown")
        severity = render_mod.CLEANUP_SEVERITY
        if cleanup and isinstance(cleanup_status, str) and severity[cleanup] > severity.get(cleanup_status, -1):
            errors.append(f"{prefix} 清理总态优于用例清理状态")
        if cst == "passed":
            # 默认每一步必验。只有明确标为可选的步骤可以跳过，且不得掩盖失败或阻塞。
            if not any(step.get("required", True) is True for step in steps):
                errors.append(f"{prefix} 通过用例至少要有一个必验步骤")
            for index, step in enumerate(steps, start=1):
                required = step.get("required", True)
                if required is False and step.get("status") == "not_run":
                    continue
                if type(required) is not bool or step.get("status") != "passed":
                    errors.append(f"{prefix} 第 {index} 步未通过或必验标记无效")
                    continue
                if not all(isinstance(step.get(k), str) and step[k].strip() for k in ("name", "expected", "actual", "evidence")):
                    errors.append(f"{prefix} 第 {index} 步缺失名称、预期、实际或证据")
                elif not doc["isPlaceholderDemo"] and not _valid_evidence(step["evidence"], run_dir, cid):
                    errors.append(f"{prefix} 第 {index} 步证据不在本次运行内、为空或不可读")
            paths = case.get("evidencePaths", [])
            if not doc["isPlaceholderDemo"] and (
                not isinstance(paths, list) or any(not _valid_evidence(ref, run_dir, cid) for ref in paths)
            ):
                errors.append(f"{prefix} 证据索引中有无效或缺失的文件")
        if cst == "not_run" and any(st in {"passed", "failed", "blocked"} for st in step_statuses):
            errors.append(
                f"[状态一致性][{source_label}] {cid}.status='not_run' 但 steps 存在已执行结果，逻辑矛盾"
            )

    if doc.get("isPlaceholderDemo") is True:
        print(
            f"[WARN] [{source_label}] isPlaceholderDemo=true（仅适用于结构演示样例，不作为实测报告交付）",
            file=sys.stderr,
        )

    return errors


def review_summary(report: dict, catalog: dict) -> str:
    """报告可生成、功能实测通过、可供发版复核是三个不同结论。"""
    cases = report["cases"]
    meta = report["meta"]
    counts = {status: sum(c["status"] == status for c in cases) for status in ("passed", "failed", "blocked")}
    missing = len(catalog["cases"]) - sum(counts.values())
    cleanup = meta.get("cleanupStatus", "unknown")
    review = "条件未满足"
    if report["isPlaceholderDemo"]:
        review = "演示数据，不参与发版评审"
    elif not missing and counts["passed"] == len(catalog["cases"]) and cleanup in ("passed", "not_needed"):
        review = "全量通过，仍须按正式依据人工复核"
    return (f"{meta['env']} 功能通过 {counts['passed']}、失败 {counts['failed']}、阻塞 {counts['blocked']}、"
            f"未执行 {missing}，清理 {cleanup}，发版评审 {review}")


def load_export_module(root: Path | None = None):
    """加载 templates/report-base/export_formats.py，复用双格式导出引擎。"""
    base = root if root is not None else DEFAULT_ROOT
    candidate = base / "templates" / "report-base" / "export_formats.py"
    if not candidate.is_file():
        candidate = DEFAULT_ROOT / "templates" / "report-base" / "export_formats.py"
    if not candidate.is_file():
        raise FileNotFoundError(f"找不到多格式导出脚本：{candidate}")
    spec = importlib.util.spec_from_file_location("kb_report_export_formats", str(candidate))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载模块 spec：{candidate}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def cmd_check_and_render(args: argparse.Namespace) -> int:
    a4_html_out = getattr(args, "a4_html", None)
    a4_pdf_out = getattr(args, "a4_pdf", None)
    dingtalk_html_out = getattr(args, "dingtalk_html", None)
    dingtalk_png_out = getattr(args, "dingtalk_png", None)
    has_output = any((args.out, a4_html_out, a4_pdf_out, dingtalk_html_out, dingtalk_png_out))
    if not args.check_only and not has_output:
        print(
            "[suite_helper] 错误：未设 --check-only 时必须至少提供 --out / --a4-html / --a4-pdf / --dingtalk-html / --dingtalk-png 之一",
            file=sys.stderr,
        )
        return 2

    try:
        render_mod = load_render_module(DEFAULT_ROOT)
    except Exception as exc:  # noqa: BLE001
        print(f"[suite_helper] 错误：{exc}", file=sys.stderr)
        return 2

    suite_path = Path(args.suite) if args.suite else render_mod.DEFAULT_SUITE
    try:
        catalog = render_mod.parse_suite_catalog(suite_path)
    except render_mod.ValidationError as exc:
        print(f"[suite_helper] 测试集解析/校验失败：{exc}", file=sys.stderr)
        return 1

    payloads: list[dict] = []
    all_errors: list[str] = []

    for raw_path in args.data:
        path = Path(raw_path)
        if not path.is_file():
            print(f"[suite_helper] 错误：找不到数据文件 {path}", file=sys.stderr)
            return 2
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            all_errors.append(f"[JSON解析][{path}] 第 {exc.lineno} 行解析失败：{exc.msg}")
            continue
        run_dir = path.parent.parent if path.parent.name == "artifacts" else path.parent
        errs = run_quality_gates(doc, str(path), render_mod, catalog=catalog, run_dir=run_dir)
        if errs:
            all_errors.extend(errs)
        else:
            payloads.append(doc)

    if all_errors:
        print(f"[suite_helper] 门禁校验失败（共 {len(all_errors)} 项问题）：", file=sys.stderr)
        for item in all_errors:
            print(f"  - {item}", file=sys.stderr)
        return 1

    try:
        merged = render_mod.merge_payloads(payloads, compare_envs=args.compare_envs)
    except render_mod.ValidationError as exc:
        print(f"[suite_helper] 报告合并失败：{exc}", file=sys.stderr)
        return 1
    reports = merged.get("environmentReports", [merged])
    cases = [c for report in reports for c in report["cases"]]
    executed = sum(1 for c in cases if c.get("status") in ("passed", "failed"))
    for report in reports:
        print(f"[suite_helper] {review_summary(report, catalog)}")

    if args.check_only:
        print(
            f"[suite_helper] 三道门禁全部通过：{len(args.data)} 份输入，"
            f"共 {len(cases)} 条用例记录（已执行 {executed} 项）"
        )
        return 0

    if args.out:
        tpl_path = Path(args.template) if args.template else render_mod.DEFAULT_TEMPLATE
        if not tpl_path.is_file():
            print(f"[suite_helper] 错误：找不到 HTML 模板 {tpl_path}", file=sys.stderr)
            return 2

        template_text = tpl_path.read_text(encoding="utf-8")
        try:
            rendered_html = render_mod.render_html(template_text, merged, catalog=catalog)
        except ValueError as exc:
            print(f"[suite_helper] 渲染失败：{exc}", file=sys.stderr)
            return 2

        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered_html, encoding="utf-8")

        # 回读落盘 HTML 并校验目录与报告数据双槽位 JSON 完整性
        written_text = out_path.read_text(encoding="utf-8")
        cat_match = render_mod.CATALOG_SLOT_PATTERN.search(written_text)
        if not cat_match:
            print(f"[suite_helper] 错误：落盘回读未找到测试集目录槽位：{out_path}", file=sys.stderr)
            return 2
        match = render_mod.SLOT_PATTERN.search(written_text)
        if not match:
            print(f"[suite_helper] 错误：落盘回读未找到报告数据槽位：{out_path}", file=sys.stderr)
            return 2
        try:
            embedded_cat = json.loads(cat_match.group(2))
            if not isinstance(embedded_cat, dict) or not isinstance(embedded_cat.get("cases"), list):
                raise render_mod.ValidationError("内嵌目录缺少 cases 数组")
            embedded = json.loads(match.group(2))
            render_mod.validate_payload(embedded, f"{out_path}#embedded", catalog=catalog, allow_comparison=args.compare_envs)
        except (json.JSONDecodeError, render_mod.ValidationError) as exc:
            print(f"[suite_helper] 错误：落盘 HTML 内嵌 JSON 校验失败：{exc}", file=sys.stderr)
            return 1

        print(
            f"[suite_helper] 门禁校验与 HTML 渲染成功：{out_path} "
            f"({out_path.stat().st_size} bytes, 用例={len(cases)}, 已执行={executed})"
        )

    if any((a4_html_out, a4_pdf_out, dingtalk_html_out, dingtalk_png_out)):
        try:
            ef = load_export_module(DEFAULT_ROOT)
            if a4_html_out or a4_pdf_out:
                a4_html = ef.render_suite_a4_html(merged, catalog)
                if a4_html_out:
                    p = Path(a4_html_out)
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(a4_html, encoding="utf-8")
                    print(f"[suite_helper] 已生成 A4 正式测试报告 HTML：{p} ({len(a4_html.encode('utf-8'))} bytes)")
                if a4_pdf_out:
                    p = ef.export_a4_pdf(a4_html, Path(a4_pdf_out))
                    print(f"[suite_helper] 已生成 A4 正式测试报告 PDF：{p} ({p.stat().st_size} bytes)")

            if dingtalk_html_out:
                dt_preview = ef.render_suite_dingtalk_html(merged, catalog, standalone_preview=True)
                p = Path(dingtalk_html_out)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(dt_preview, encoding="utf-8")
                print(f"[suite_helper] 已生成钉钉简报 HTML：{p} ({len(dt_preview.encode('utf-8'))} bytes)")

            if dingtalk_png_out:
                dt_capture = ef.render_suite_dingtalk_html(merged, catalog, standalone_preview=False)
                p, dims = ef.export_dingtalk_png(dt_capture, Path(dingtalk_png_out))
                print(f"[suite_helper] 已生成钉钉简报 PNG：{p} ({dims[0]}x{dims[1]} px, {p.stat().st_size} bytes)")
        except Exception as exc:  # noqa: BLE001
            print(f"[suite_helper] 双格式报告导出失败：{exc}", file=sys.stderr)
            return 2

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="suite_helper.py",
        description="KB-SUITE-001 回归执行辅助与报告门禁工具",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init-run", help="按 AGENTS.md 规范创建独立 Run 目录与报告初始骨架")
    p_init.add_argument("--summary", required=True, help="任务/请求中文概要（1-40字，含中文，仅中英文数字连字符）")
    p_init.add_argument("--run-summary", help="本次 Run 中文概要（默认复用 --summary）")
    p_init.add_argument("--task-id", help="周期回归归档标识（如 KB-SUITE-001，兼容历史 TASK-005）；未传则为单次请求")
    p_init.add_argument("--env", default="preprod", choices=sorted(VALID_ENVS), help="目标环境（默认 preprod）")
    p_init.add_argument("--init-report-json", action="store_true", help="同时生成 artifacts/report-data.json 初始骨架")
    p_init.add_argument("--root", help="工作区根目录覆盖（用于隔离测试）")

    p_render = sub.add_parser("check-and-render", help="三道门禁校验并渲染/合并生成标准化报告（交互 HTML / A4 PDF / 钉钉截图）")
    p_render.add_argument("--data", action="append", required=True, help="report-data JSON 路径（可重复传入合并）")
    p_render.add_argument("--suite", help="测试集 Markdown 真源路径覆盖（默认 tests/cases/KB-SUITE-001.md）")
    p_render.add_argument("--out", help="输出交互式 HTML 报告路径")
    p_render.add_argument("--a4-html", help="输出 A4 纸正式测试报告 HTML 路径")
    p_render.add_argument("--a4-pdf", help="输出 A4 纸正式测试报告 PDF 路径")
    p_render.add_argument("--dingtalk-html", help="输出钉钉执行结果简报卡片 HTML 路径")
    p_render.add_argument("--dingtalk-png", help="输出钉钉执行结果简报 @2x 自动裁边 PNG 路径")
    p_render.add_argument("--template", help="HTML 模板路径覆盖")
    p_render.add_argument("--compare-envs", action="store_true", help="相同版本的实测报告按环境独立分栏")
    p_render.add_argument("--check-only", action="store_true", help="仅执行门禁校验，不写出任何输出文件")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    if args.command == "init-run":
        return cmd_init_run(args)
    if args.command == "check-and-render":
        return cmd_check_and_render(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
