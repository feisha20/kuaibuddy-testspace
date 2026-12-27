#!/usr/bin/env python3
"""KuaiBuddy 测试工作区一键自检总入口（纯 Python 3.9+ 标准库）。

串联执行工作区静态门禁与全仓 6 套单元测试（5 套 Python unittest + 1 套 Node node:test）。
传 --fast 可跳过 .runtime/ 大目录扫描，适合日常提交前秒级校验。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
import time

DEFAULT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class SuiteSpec:
    name: str
    cmd: list[str]


def build_suites(root: Path, *, fast: bool) -> list[SuiteSpec]:
    py = sys.executable
    suites: list[SuiteSpec] = []
    if fast:
        suites.append(
            SuiteSpec(
                name="workspace_lint_fast",
                cmd=[
                    py,
                    "-c",
                    (
                        "import sys; sys.path.insert(0, 'tests/scripts'); import workspace_lint as wl; "
                        "from pathlib import Path; r = Path('.'); "
                        "res = [wl.check_links(r), wl.check_git_hygiene(r), wl.check_report_style(r)]; "
                        "ok = all(x['ok'] for x in res); "
                        "print(f\"links={res[0]['brokenCount']} git={res[1]['violationCount']} style={res[2]['issueCount']}\"); "
                        "raise SystemExit(0 if ok else 1)"
                    ),
                ],
            )
        )
    else:
        suites.append(SuiteSpec(name="workspace_lint_all", cmd=[py, "tests/scripts/workspace_lint.py", "all"]))

    suites.extend(
        [
            SuiteSpec(name="tests_scripts", cmd=[py, "-m", "unittest", "discover", "-s", "tests/scripts", "-p", "test_*.py"]),
            SuiteSpec(
                name="kb_suite_runner",
                cmd=[py, "-m", "unittest", "discover", "-s", ".agents/skills/kb-suite-runner/tests", "-p", "test_*.py"],
            ),
            SuiteSpec(
                name="kb_bug_analyse",
                cmd=[py, "-m", "unittest", "discover", "-s", ".agents/skills/kb-bug-analyse/tests", "-p", "test_*.py"],
            ),
            SuiteSpec(
                name="zentao_qa",
                cmd=[py, "-m", "unittest", "discover", "-s", ".agents/skills/zentao-qa/tests", "-p", "test_*.py"],
            ),
            SuiteSpec(
                name="report_base",
                cmd=[py, "-m", "unittest", "discover", "-s", "templates/report-base", "-p", "test_*.py"],
            ),
            SuiteSpec(
                name="kb_e2e_node",
                cmd=["node", "--test", ".agents/skills/kb-test-execution/tests/test_kb_e2e.js"],
            ),
        ]
    )
    return suites


def run_all(root: Path, *, fast: bool) -> dict:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    results = []
    wall_start = time.monotonic()
    for spec in build_suites(root, fast=fast):
        t0 = time.monotonic()
        try:
            proc = subprocess.run(spec.cmd, cwd=str(root), env=env, capture_output=True, text=True, check=False)
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            results.append(
                {
                    "name": spec.name,
                    "ok": proc.returncode == 0,
                    "exitCode": proc.returncode,
                    "elapsedMs": elapsed_ms,
                    "stdout": proc.stdout.strip() if proc.returncode != 0 else "",
                    "stderr": proc.stderr.strip() if proc.returncode != 0 else "",
                }
            )
        except OSError as exc:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            results.append(
                {
                    "name": spec.name,
                    "ok": False,
                    "exitCode": 127,
                    "elapsedMs": elapsed_ms,
                    "stdout": "",
                    "stderr": f"无法启动命令：{exc}",
                }
            )
    total_ms = int((time.monotonic() - wall_start) * 1000)
    passed = sum(1 for r in results if r["ok"])
    return {
        "ok": passed == len(results),
        "fast": fast,
        "totalSuites": len(results),
        "passedSuites": passed,
        "failedSuites": len(results) - passed,
        "elapsedMs": total_ms,
        "suites": results,
    }


def _print_report(report: dict) -> None:
    mode = "fast（跳过 .runtime/ 大目录）" if report["fast"] else "full（含 .runtime/ 全量扫描）"
    print(f"[self_test] 模式：{mode}，共 {report['totalSuites']} 项检查")
    for s in report["suites"]:
        mark = "PASS" if s["ok"] else "FAIL"
        print(f"  [{mark}] {s['name']:<20} {s['elapsedMs']}ms (exit={s['exitCode']})")
        if not s["ok"]:
            if s["stdout"]:
                print(f"    stdout:\n{s['stdout']}")
            if s["stderr"]:
                print(f"    stderr:\n{s['stderr']}")
    print(
        f"[self_test] 汇总：{report['passedSuites']}/{report['totalSuites']} 通过，"
        f"耗时 {report['elapsedMs']}ms"
    )


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="KuaiBuddy 测试工作区一键自检总入口")
    parser.add_argument("--fast", action="store_true", help="跳过 .runtime/ 候选与体积扫描，秒级执行静态门禁与全部单测")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON 结果")
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="工作区根目录覆盖")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    report = run_all(Path(args.root).resolve(), fast=args.fast)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_report(report)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
