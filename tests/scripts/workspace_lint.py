#!/usr/bin/env python3
"""KuaiBuddy 工作区只读静态检查与观测统计工具。

严格只读约束：仅检查 Markdown 链接、Git 敏感凭据卫生、Run 知识候选与 .runtime/ 体量统计，
绝不删除、移动、改名或写入任何 .runtime/ 数据或 Git 状态。

子命令：
  links          检查工作区 Markdown 相对链接是否断链或误用 file:// URL
  git-hygiene    检查是否存在 .runtime/、token-*.json、真实 .env* 等被 Git 追踪
  report-style   检查共享 Token 库与 HTML 报告模板的视觉 Token 一致性及离线无外链红线
  candidates     汇总 .runtime/ 各 Run 中尚待沉淀的知识候选条目（只读信息汇总）
  runtime-stats  统计 .runtime/ 目录树体积、文件数与 Run 数量（只读信息汇总）
  all            顺序执行以上全部检查；links、git-hygiene 或 report-style 违规时返回非零退出码
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
import urllib.parse

DEFAULT_ROOT = Path(__file__).resolve().parents[2]
EXCLUDED_MD_DIRS = {".git", ".runtime", "node_modules", "__pycache__", ".venv", ".pytest_cache"}
MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\n]+)\)")
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
ALLOWED_EXTERNAL_SCHEMES = ("http://", "https://", "mailto:", "tel:", "data:", "javascript:", "conversation://")
SENSITIVE_TRACKED_BASENAME_RE = re.compile(r"^(token(-[a-z0-9_-]+)?\.json|cookies.*\.json|.*\.pem|.*\.key)$", re.I)


def _iter_workspace_markdown(root: Path) -> list[Path]:
    """收集工作区内所有非运行态 Markdown 文件。"""
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_MD_DIRS and not d.startswith(".git"))
        for fname in sorted(filenames):
            if fname.endswith(".md"):
                files.append(Path(dirpath) / fname)
    return files


def _clean_link_target(raw_target: str) -> str:
    """规范化 Markdown 链接目标，剥离尖括号、title 与首尾空白。"""
    t = raw_target.strip()
    if t.startswith("<") and ">" in t:
        t = t[1 : t.index(">")].strip()
    else:
        # 剥离可选空格 + "..." 或 '...' title
        m_title = re.match(r'^(\S+)\s+(?:"[^"]*"|\'[^\']*\')\s*$', t)
        if m_title:
            t = m_title.group(1)
    return t


def check_links(root: Path) -> dict[str, Any]:
    """扫描 Markdown 相对路径链接并报告断链或禁用 file:// 协议。"""
    md_files = _iter_workspace_markdown(root)
    checked_links = 0
    broken: list[dict[str, str]] = []

    for md_path in md_files:
        rel_src = str(md_path.relative_to(root))
        in_fence = False
        lines = md_path.read_text(encoding="utf-8", errors="replace").splitlines()
        for lineno, line in enumerate(lines, 1):
            stripped = line.lstrip()
            if stripped.startswith("```") or stripped.startswith("~~~"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            scan_line = INLINE_CODE_RE.sub("", line)
            for match in MD_LINK_RE.finditer(scan_line):
                target = _clean_link_target(match.group(1))
                if not target or target.startswith("#"):
                    continue
                lower_t = target.lower()
                if lower_t.startswith("file://"):
                    checked_links += 1
                    broken.append(
                        {
                            "file": rel_src,
                            "line": str(lineno),
                            "target": target,
                            "reason": "禁止使用 file:// 链接，请改用相对工作区路径",
                        }
                    )
                    continue
                if any(lower_t.startswith(scheme) for scheme in ALLOWED_EXTERNAL_SCHEMES):
                    continue
                # 跳过包含未替换占位符（如 <TASK_ID>）的模板示例链接
                if "<" in target and ">" in target:
                    continue
                checked_links += 1
                path_part = target.split("#", 1)[0].split("?", 1)[0]
                if not path_part:
                    continue
                unquoted = urllib.parse.unquote(path_part)
                resolved = (md_path.parent / unquoted).resolve()
                if not resolved.exists():
                    broken.append(
                        {
                            "file": rel_src,
                            "line": str(lineno),
                            "target": target,
                            "reason": "目标文件或目录不存在",
                        }
                    )

    return {
        "ok": len(broken) == 0,
        "filesScanned": len(md_files),
        "linksChecked": checked_links,
        "brokenCount": len(broken),
        "broken": broken,
    }


def _is_forbidden_tracked_env(rel_path: str) -> bool:
    name = Path(rel_path).name
    if not name.startswith(".env"):
        return False
    if name in (".env.example", ".env.observability.example") or name.endswith(".example"):
        return False
    return True


def check_git_hygiene(root: Path) -> dict[str, Any]:
    """检查 Git 追踪清单与 .runtime 软链边界，严禁读取凭据文件正文。"""
    violations: list[dict[str, str]] = []
    tracked_count = 0
    git_dir = root / ".git"

    if git_dir.exists():
        proc = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=str(root),
            capture_output=True,
            check=False,
        )
        if proc.returncode == 0:
            raw_items = [p.decode("utf-8", errors="replace") for p in proc.stdout.split(b"\x00") if p]
            tracked_count = len(raw_items)
            for rel in raw_items:
                norm = rel.replace("\\", "/")
                name = Path(norm).name
                if norm == ".runtime" or norm.startswith(".runtime/"):
                    violations.append({"path": norm, "reason": "运行目录 .runtime/ 禁止纳入 Git 追踪"})
                elif _is_forbidden_tracked_env(norm):
                    violations.append({"path": norm, "reason": "真实环境配置文件 .env* 禁止纳入 Git 追踪"})
                elif SENSITIVE_TRACKED_BASENAME_RE.match(name):
                    violations.append({"path": norm, "reason": "敏感令牌/密钥/Cookie 文件禁止纳入 Git 追踪"})
                full = root / norm
                if full.is_symlink():
                    violations.append({"path": norm, "reason": "存在被 Git 追踪的软链接"})
    else:
        # 无 .git 的临时测试目录兜底扫描敏感路径
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            rel_dir = Path(dirpath).relative_to(root)
            for d in list(dirnames):
                p = Path(dirpath) / d
                if p.is_symlink():
                    violations.append({"path": str(p.relative_to(root)), "reason": "工作区存在软链接目录"})
            for fname in filenames:
                rel_p = str((rel_dir / fname) if str(rel_dir) != "." else Path(fname))
                if SENSITIVE_TRACKED_BASENAME_RE.match(fname):
                    violations.append({"path": rel_p, "reason": "检测到未隔离敏感凭据文件"})

    rt_path = root / ".runtime"
    if rt_path.is_symlink():
        violations.append({"path": ".runtime", "reason": ".runtime 目录不得为软链接"})

    gitignore = root / ".gitignore"
    if gitignore.is_file():
        gi_lines = {
            ln.strip().strip("/")
            for ln in gitignore.read_text(encoding="utf-8", errors="replace").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        }
        if ".runtime" not in gi_lines and ".runtime/*" not in gi_lines:
            violations.append({"path": ".gitignore", "reason": ".gitignore 缺少 .runtime 忽略规则"})
    else:
        violations.append({"path": ".gitignore", "reason": "工作区缺少 .gitignore"})

    return {
        "ok": len(violations) == 0,
        "gitRepoPresent": git_dir.exists(),
        "trackedFilesCount": tracked_count,
        "violationCount": len(violations),
        "violations": violations,
    }


CANDIDATE_FILE = "知识沉淀候选.md"
CANDIDATE_STATUSES = ("待验证", "待确认", "已采纳", "不采纳")


def _candidate_lines(path: Path):
    """忽略代码块内的示例标题、状态。"""
    fence = ""
    for number, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        line = raw.strip()
        if fence:
            if line.startswith(fence):
                fence = ""
        elif line.startswith(("```", "~~~")):
            fence = line[:3]
        elif line:
            yield number, line


def _standard_candidates(path: Path):
    """以二级标题划分条目，只从该条目的状态字段取值。"""
    title, number, statuses = "", 0, []
    for lineno, line in _candidate_lines(path):
        if re.match(r"^#{1,2}\s", line):
            if title:
                yield number, title, statuses[0] if len(statuses) == 1 else ""
            header = re.fullmatch(r"##\s+候选[：:]\s*(.+)", line)
            title, number, statuses = header[1] if header else "", lineno, []
        elif title:
            field = re.match(r"^(?:[-*]\s*)?状态[：:]\s*([^；;，,。.\s（(]*)", line)
            if field:
                statuses.append(field[1])
    if title:
        yield number, title, statuses[0] if len(statuses) == 1 else ""


def _legacy_candidates(path: Path):
    """无标准文件时兼容旧结果中的逐条摘要与行内写法。"""
    in_section = False
    previous = None
    for lineno, line in _candidate_lines(path):
        if re.match(r"^#{1,6}\s", line):
            if previous:
                yield previous
                previous = None
            heading = re.sub(r"^#{1,6}\s+", "", line).strip()
            # 仅纯知识候选章节整节扫描；复合标题（如「限制、合规与知识候选」）下仅抓显式前缀行，防误报无关条目。
            in_section = bool(
                re.fullmatch(
                    r"(?:[0-9一二三四五六七八九十]+[、.．]\s*)?(?:知识候选|候选知识|知识积累候选|知识沉淀候选)",
                    heading,
                )
            )
            continue
        text = re.sub(r"^[-*]\s*", "", line)
        # 剥离 Markdown 粗体前缀（如 **知识候选**：无），确保行内标签与空值判定准确生效。
        plain = re.sub(r"^\*{1,2}([^*]+?)\*{1,2}(?=[：:])", r"\1", text)
        inline = re.match(r"^(?:知识候选|候选知识|知识积累候选|知识沉淀候选|候选经验(?:（[^）]*）)?)[：:]\s*(.*)", plain)
        if inline:
            text = inline[1].strip()
        elif not in_section:
            continue
        if not text or CANDIDATE_FILE in text or re.match(
            r"^(?:无候选|暂无候选|无新增|无新候选|无新沉淀|无额外候选|无强制新增|暂无待沉淀|暂无经复核的新增长期知识|无须另行新增|无需另行新增|无[（(；;。，,、]|暂无[（(；;。，,、]|(?:无|暂无|略)[。；;]?$|对照.*现有资产[：:]$|以上候选.*写入|本次(?:为单次|跨网关对比|修正已有探索候选)[^。\n]*(?:无新增|暂无|暂无需|留存于当前\s*Run|不将一次观察))",
            text,
        ):
            continue
        status = re.search(r"待验证|待确认|已采纳|不采纳", text)
        if plain.startswith(("状态：", "状态:")) and previous:
            previous = (previous[0], previous[1], status[0] if status else "")
        else:
            if previous:
                yield previous
            previous = (lineno, text, status[0] if status else "旧格式未标状态")
    if previous:
        yield previous


def collect_candidates(root: Path) -> dict[str, Any]:
    """只读汇总规范候选，绝不跟随结果正文中的链接或文件系统软链接。"""
    runtime_dir = root / ".runtime"
    pending_items = []
    invalid = []
    counts = dict.fromkeys(CANDIDATE_STATUSES, 0)
    runs_scanned = 0
    for sub in ("tasks", "requests", "scratch"):
        base = runtime_dir / sub
        if runtime_dir.is_symlink() or base.is_symlink() or not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames.sort()
            run = Path(dirpath)
            result = run / "result.md"
            candidate = run / "artifacts" / CANDIDATE_FILE
            if sub == "scratch" and CANDIDATE_FILE in filenames and run.name != "artifacts":
                candidate = run / CANDIDATE_FILE
            if candidate.parent.is_symlink() or candidate.is_symlink() or result.is_symlink():
                continue
            if candidate.is_file():
                source = candidate
                entries = _standard_candidates(candidate)
            elif result.is_file():
                source = result
                entries = _legacy_candidates(result)
            else:
                continue
            runs_scanned += 1
            for line, title, status in entries:
                item = {
                    "resultPath": str((result if result.is_file() else source).relative_to(root)),
                    "sourcePath": str(source.relative_to(root)), "line": line,
                    "preview": title[:120], "status": status,
                }
                if status in counts:
                    counts[status] += 1
                elif source == candidate or not status:
                    invalid.append(item)
                    continue
                if status not in ("已采纳", "不采纳"):
                    pending_items.append(item)
    return {
        "ok": not invalid, "runsScanned": runs_scanned, "statusCounts": counts,
        "pendingCount": len(pending_items), "items": pending_items, "invalid": invalid,
    }


def collect_runtime_stats(root: Path) -> dict[str, Any]:
    """纯只读统计 .runtime/ 体积、文件数与 Run 数量（不移动、不清理任何文件）。"""
    runtime_dir = root / ".runtime"
    if not runtime_dir.is_dir():
        return {
            "ok": True,
            "exists": False,
            "totalFiles": 0,
            "totalBytes": 0,
            "runDirsCount": 0,
            "buckets": {},
        }

    buckets: dict[str, dict[str, int]] = {}
    dir_stats: dict[str, dict[str, int]] = {}
    run_dirs_count = 0
    total_files = 0
    total_bytes = 0

    for dirpath, dirnames, filenames in os.walk(runtime_dir, followlinks=False):
        dirnames.sort()
        cur = Path(dirpath)
        rel = cur.relative_to(runtime_dir)
        bucket = rel.parts[0] if rel.parts else "_root"
        sub_key = "/".join(rel.parts[:2]) if len(rel.parts) >= 2 else bucket
        if bucket not in buckets:
            buckets[bucket] = {"files": 0, "bytes": 0, "runs": 0}
        if sub_key not in dir_stats:
            dir_stats[sub_key] = {"files": 0, "bytes": 0}
        if any(marker in filenames for marker in ("plan.md", "result.md", "report-data.json")):
            run_dirs_count += 1
            buckets[bucket]["runs"] += 1
        for fname in filenames:
            fpath = cur / fname
            if fpath.is_symlink():
                continue
            try:
                sz = fpath.stat().st_size
            except OSError:
                sz = 0
            total_files += 1
            total_bytes += sz
            buckets[bucket]["files"] += 1
            buckets[bucket]["bytes"] += sz
            dir_stats[sub_key]["files"] += 1
            dir_stats[sub_key]["bytes"] += sz

    top_dirs = [
        {
            "path": path_key,
            "files": info["files"],
            "bytes": info["bytes"],
            "mb": round(info["bytes"] / (1024 * 1024), 2),
        }
        for path_key, info in sorted(dir_stats.items(), key=lambda kv: (-kv[1]["bytes"], kv[0]))[:10]
        if info["bytes"] > 0
    ]

    return {
        "ok": True,
        "exists": True,
        "totalFiles": total_files,
        "totalBytes": total_bytes,
        "totalMB": round(total_bytes / (1024 * 1024), 2),
        "runDirsCount": run_dirs_count,
        "buckets": buckets,
        "topDirs": top_dirs,
    }


REPORT_CORE_TOKENS = (
    "--l-bg", "--l-surface", "--l-text-strong", "--l-text", "--l-border", "--l-brand",
    "--l-ok", "--l-fail", "--l-block", "--l-notrun",
    "--d-bg", "--d-surface", "--d-text-strong", "--d-text", "--d-border", "--d-brand",
    "--d-ok", "--d-fail", "--d-block", "--d-notrun",
)
EXTERNAL_ASSET_RE = re.compile(
    r"""(?:<link[^>]+href=["']https?://|<script[^>]+src=["']https?://|@import\s+url\(['"]?https?://)""",
    re.IGNORECASE,
)


def _extract_token_map(text: str) -> dict[str, str]:
    return {
        m.group(1): re.sub(r"\s+", " ", m.group(2).strip())
        for m in re.finditer(r"(--(?:l|d)-[a-z0-9-]+)\s*:\s*([^;]+);", text)
    }


def check_report_style(root: Path) -> dict[str, Any]:
    """校验共享 tokens.css 与工作区标准 HTML 模板的 Token 同步及零外链红线。"""
    tokens_file = root / "templates" / "report-base" / "tokens.css"
    if not tokens_file.is_file():
        return {"ok": True, "skipped": True, "filesChecked": 0, "issueCount": 0, "issues": []}

    issues: list[dict[str, str]] = []
    base_tokens = _extract_token_map(tokens_file.read_text(encoding="utf-8", errors="replace"))
    for tok in REPORT_CORE_TOKENS:
        if tok not in base_tokens:
            issues.append({"file": "templates/report-base/tokens.css", "reason": f"缺少核心样式 Token {tok}"})

    targets = [
        root / "templates" / "report-base" / "report.html",
        root / "templates" / "badcase" / "index.html",
        root / ".agents" / "skills" / "kb-suite-runner" / "assets" / "kb-suite-001-report.html",
    ]
    checked = 1  # tokens.css
    for path in targets:
        if not path.is_file():
            continue
        checked += 1
        rel = str(path.relative_to(root))
        content = path.read_text(encoding="utf-8", errors="replace")
        if EXTERNAL_ASSET_RE.search(content):
            issues.append({"file": rel, "reason": "检测到外部 HTTP(S) 样式或脚本外链，违反离线单文件规范"})
        if 'name="color-scheme"' not in content:
            issues.append({"file": rel, "reason": '缺少 <meta name="color-scheme" content="light dark"> 声明'})
        if path.name != "report.html":
            tpl_tokens = _extract_token_map(content)
            for tok in REPORT_CORE_TOKENS:
                expected = base_tokens.get(tok)
                actual = tpl_tokens.get(tok)
                if expected and actual != expected:
                    issues.append({"file": rel, "reason": f"Token {tok} 漂移（期望 {expected}，实际 {actual}）"})

    return {
        "ok": len(issues) == 0,
        "skipped": False,
        "filesChecked": checked,
        "issueCount": len(issues),
        "issues": issues,
    }


def run_command_action(action: str, root: Path) -> tuple[dict[str, Any], int]:
    """执行只读子命令并返回结构化结果与退出码。"""
    if action == "links":
        res = check_links(root)
        return {"links": res}, (0 if res["ok"] else 1)
    if action == "git-hygiene":
        res = check_git_hygiene(root)
        return {"gitHygiene": res}, (0 if res["ok"] else 1)
    if action == "report-style":
        res = check_report_style(root)
        return {"reportStyle": res}, (0 if res["ok"] else 1)
    if action == "candidates":
        return {"candidates": collect_candidates(root)}, 0
    if action == "runtime-stats":
        return {"runtimeStats": collect_runtime_stats(root)}, 0
    if action == "all":
        links_res = check_links(root)
        hygiene_res = check_git_hygiene(root)
        style_res = check_report_style(root)
        cand_res = collect_candidates(root)
        stats_res = collect_runtime_stats(root)
        ok = bool(links_res["ok"] and hygiene_res["ok"] and style_res["ok"])
        return (
            {
                "ok": ok,
                "links": links_res,
                "gitHygiene": hygiene_res,
                "reportStyle": style_res,
                "candidates": cand_res,
                "runtimeStats": stats_res,
            },
            (0 if ok else 1),
        )
    raise ValueError(f"未知子命令：{action}")


def _print_human_report(payload: dict[str, Any]) -> None:
    if "links" in payload:
        lk = payload["links"]
        print(f"[links] 扫描 {lk['filesScanned']} 个 Markdown，校验 {lk['linksChecked']} 条相对链接，异常 {lk['brokenCount']} 条")
        for b in lk["broken"]:
            print(f"  - {b['file']}:{b['line']} -> {b['target']} ({b['reason']})")
    if "gitHygiene" in payload:
        gh = payload["gitHygiene"]
        print(f"[git-hygiene] 已追踪 {gh['trackedFilesCount']} 个文件，违规 {gh['violationCount']} 项")
        for v in gh["violations"]:
            print(f"  - {v['path']} ({v['reason']})")
    if "reportStyle" in payload:
        rs_style = payload["reportStyle"]
        if rs_style.get("skipped"):
            print("[report-style] 跳过（当前目录未包含 templates/report-base/tokens.css）")
        else:
            print(f"[report-style] 检查 {rs_style['filesChecked']} 个模板/样式文件，异常 {rs_style['issueCount']} 项")
            for issue in rs_style["issues"]:
                print(f"  - {issue['file']} ({issue['reason']})")
    if "candidates" in payload:
        cd = payload["candidates"]
        print(f"[candidates] 只读扫描 {cd['runsScanned']} 个运行目录，待关注候选 {cd['pendingCount']} 项")
        for it in cd["items"]:
            print(f"  - {it['sourcePath']}:{it['line']} [{it['status']}] {it['preview']}")
        for it in cd["invalid"]:
            print(f"  - {it['sourcePath']}:{it['line']} [状态需核实] {it['preview']}")
    if "runtimeStats" in payload:
        rs = payload["runtimeStats"]
        print(
            f"[runtime-stats] .runtime/ 共 {rs['totalFiles']} 个文件 / "
            f"{rs.get('totalMB', 0.0)} MB / {rs['runDirsCount']} 个 Run 目录"
        )
        for name, info in sorted(rs.get("buckets", {}).items()):
            mb = round(info["bytes"] / (1024 * 1024), 2)
            print(f"  - {name}: {info['files']} files, {mb} MB, {info['runs']} runs")
        top_dirs = rs.get("topDirs") or []
        if top_dirs:
            print("  [top-dirs]")
            for item in top_dirs[:5]:
                print(f"    * {item['path']}: {item['mb']} MB ({item['files']} files)")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="KuaiBuddy 工作区只读检查与运行目录统计工具")
    parser.add_argument(
        "action",
        choices=("links", "git-hygiene", "report-style", "candidates", "runtime-stats", "all"),
        help="要执行的只读检查子命令",
    )
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="工作区根目录（默认当前仓库根）")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON 结果")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    root = Path(args.root).resolve()
    payload, rc = run_command_action(args.action, root)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_human_report(payload)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
