#!/usr/bin/env python3
"""workspace_lint.py 只读检查与统计工具离线单元测试。"""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import workspace_lint as wl  # noqa: E402


class WorkspaceLintTest(unittest.TestCase):
    def _setup_minimal_repo(self, root: Path) -> None:
        (root / ".gitignore").write_text("/.runtime/\n.env*\n!.env.example\n", encoding="utf-8")
        (root / ".env.example").write_text("KB_URL=\n", encoding="utf-8")
        (root / "docs").mkdir(parents=True, exist_ok=True)
        (root / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
        (root / "README.md").write_text("# Repo\n\n参见 [指南](docs/guide.md)。\n", encoding="utf-8")

    def test_links_clean_and_broken_and_file_scheme(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._setup_minimal_repo(root)
            # 代码块中的伪链接与外部链接不误报
            (root / "docs" / "code.md").write_text(
                "```markdown\n[ignored](does-not-exist.md)\n```\n[web](https://example.com)\n",
                encoding="utf-8",
            )
            res_ok = wl.check_links(root)
            self.assertTrue(res_ok["ok"], res_ok)
            self.assertEqual(res_ok["brokenCount"], 0)

            (root / "docs" / "bad.md").write_text(
                "[断链](../not-found.md)\n[禁止](file:///Users/demo/x.md)\n",
                encoding="utf-8",
            )
            res_bad = wl.check_links(root)
            self.assertFalse(res_bad["ok"])
            self.assertEqual(res_bad["brokenCount"], 2)

    def test_git_hygiene_detects_tracked_env_and_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._setup_minimal_repo(root)
            subprocess.run(["git", "init"], cwd=str(root), check=True, capture_output=True)
            subprocess.run(["git", "add", ".gitignore", ".env.example", "README.md", "docs/guide.md"], cwd=str(root), check=True, capture_output=True)

            res_clean = wl.check_git_hygiene(root)
            self.assertTrue(res_clean["ok"], res_clean)

            # 强制追踪 .env.preprod 与 token-123.json 应被拦截
            (root / ".env.preprod").write_text("SECRET=placeholder\n", encoding="utf-8")
            (root / ".runtime" / "cache").mkdir(parents=True, exist_ok=True)
            (root / ".runtime" / "cache" / "token-123.json").write_text("{}", encoding="utf-8")
            subprocess.run(["git", "add", "-f", ".env.preprod", ".runtime/cache/token-123.json"], cwd=str(root), check=True, capture_output=True)

            res_bad = wl.check_git_hygiene(root)
            self.assertFalse(res_bad["ok"])
            self.assertGreaterEqual(res_bad["violationCount"], 2)

    def test_standard_candidates_take_precedence_and_count_each_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / ".runtime" / "requests" / "复核" / "本次"
            (run / "artifacts").mkdir(parents=True)
            (run / "result.md").write_text(
                "## 可沉淀资产建议\n[候选](artifacts/知识沉淀候选.md)\n## 知识候选\n- 旧摘要待确认\n",
                encoding="utf-8",
            )
            candidate = run / "artifacts" / "知识沉淀候选.md"
            candidate.write_text(
                "## 候选：甲\n- 状态：待验证；记录日期与时区：2026-12-13 +08:00\n- 观察：已采纳\n"
                "## 候选：乙\n- 状态：已采纳\n- 后续动作：待确认\n"
                "## 候选：丙\n- 状态: 待确认; 记录日期与时区：2026-12-13 +08:00\n"
                "## 候选：丁\n- 状态：不采纳\n"
                "## 候选：戊\n- 状态：已采纳（写入 K-008）\n"
                "## 候选：己\n- 状态：待确认。\n"
                "```markdown\n## 候选：示例\n- 状态：待确认\n```\n",
                encoding="utf-8",
            )
            before = candidate.stat().st_mtime_ns
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(wl.main(["candidates", "--root", tmp, "--json"]), 0)
            summary = json.loads(buf.getvalue())["candidates"]
            self.assertEqual(summary["pendingCount"], 3)
            self.assertEqual(summary["statusCounts"], {"待验证": 1, "待确认": 2, "已采纳": 2, "不采纳": 1})
            self.assertEqual([(i["preview"], i["line"]) for i in summary["items"]], [("甲", 1), ("丙", 7), ("己", 13)])
            self.assertEqual(summary["items"][0]["sourcePath"], str(candidate.relative_to(root)))
            self.assertEqual(candidate.stat().st_mtime_ns, before)

    def test_scratch_invalid_status_and_symlink_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scratch = root / ".runtime" / "scratch"
            scratch.mkdir(parents=True)
            (scratch / "知识沉淀候选.md").write_text(
                "## 候选：甲\n- 状态：待验证／待确认／已采纳／不采纳\n## 候选：乙\n"
                "## 候选：丙\n- 状态：待确认\n- 状态：已采纳\n## 候选：丁\n- 状态：待确认\n",
                encoding="utf-8",
            )
            external = root / "外部"
            external.mkdir()
            (external / "知识沉淀候选.md").write_text("## 候选：外部\n- 状态：待确认\n", encoding="utf-8")
            linked = scratch / "链接"
            linked.mkdir()
            (linked / "artifacts").symlink_to(external, target_is_directory=True)
            (scratch / "文件链接").mkdir()
            (scratch / "文件链接" / "知识沉淀候选.md").symlink_to(external / "知识沉淀候选.md")
            summary = wl.collect_candidates(root)
            self.assertEqual([i["preview"] for i in summary["invalid"]], ["甲", "乙", "丙"])
            self.assertEqual([i["preview"] for i in summary["items"]], ["丁"])

    def test_legacy_candidates_exclude_closed_and_empty_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / ".runtime" / "tasks" / "回归"
            run.mkdir(parents=True)
            (run / "result.md").write_text(
                "## 知识候选\n- 已采纳\n- 甲\n  - 状态：不采纳\n- 乙（待确认）\n- 无新增。\n"
                "## 其他\n- 知识候选：丙\n- 无关正文\n"
                "## 3. 限制、合规与知识候选\n- **留存测试数据**：保留附件\n- **禅道与 Git**：已关闭\n- **知识候选**：无（单次验证）。\n"
                "## 4. 证据缺口与知识候选\n- **证据缺口**：未查网关\n- **知识候选**：k3.2-flash 32K 触顶待确认。\n"
                "## 知识积累候选\n无；仅本次观察。\n"
                "- 知识候选：本次为单次排查，无新增待沉淀规则（某现象待确认后再提议）。\n",
                encoding="utf-8",
            )
            summary = wl.collect_candidates(root)
            self.assertEqual([i["preview"] for i in summary["items"]], ["乙（待确认）", "丙", "k3.2-flash 32K 触顶待确认。"])

    def test_runtime_stats_reports_top_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            big = root / ".runtime" / "requests" / "大目录" / "r1"
            small = root / ".runtime" / "scratch" / "小目录"
            big.mkdir(parents=True)
            small.mkdir(parents=True)
            (big / "blob.bin").write_bytes(b"x" * 2048)
            (small / "note.txt").write_bytes(b"y" * 16)
            stats = wl.collect_runtime_stats(root)
            self.assertEqual(stats["topDirs"][0]["path"], "requests/大目录")
            self.assertEqual(stats["topDirs"][0]["bytes"], 2048)
            self.assertEqual(stats["topDirs"][1]["path"], "scratch/小目录")

    def test_candidates_and_runtime_stats_are_strictly_readonly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._setup_minimal_repo(root)
            run_with_cand = root / ".runtime" / "requests" / "验证A" / "20261128T010000Z-验证A-aaa111"
            run_with_cand.mkdir(parents=True, exist_ok=True)
            res1 = run_with_cand / "result.md"
            res1.write_text("# 结果\n\n## 知识候选\n- 发现新环境配置边界待确认\n", encoding="utf-8")
            (run_with_cand / "artifacts").mkdir()
            art = run_with_cand / "artifacts" / "data.bin"
            art.write_bytes(b"0123456789")

            run_no_cand = root / ".runtime" / "tasks" / "TASK-005" / "20261128T020000Z-回归-bbb222"
            run_no_cand.mkdir(parents=True, exist_ok=True)
            res2 = run_no_cand / "result.md"
            res2.write_text("# 结果\n\n## 知识候选\n- 无新增。\n", encoding="utf-8")

            before_mtime1 = res1.stat().st_mtime_ns
            before_bytes = art.read_bytes()

            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc = wl.main(["all", "--root", str(root), "--json"])
            self.assertEqual(rc, 0)
            summary = json.loads(out_buf.getvalue())
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["candidates"]["runsScanned"], 2)
            self.assertEqual(summary["candidates"]["pendingCount"], 1)
            self.assertEqual(summary["runtimeStats"]["runDirsCount"], 2)
            self.assertEqual(summary["runtimeStats"]["totalBytes"], len(res1.read_bytes()) + len(res2.read_bytes()) + 10)

            # 严格只读验证：文件未增删改
            self.assertEqual(res1.stat().st_mtime_ns, before_mtime1)
            self.assertEqual(art.read_bytes(), before_bytes)

    def test_report_style_detects_token_drift_and_external_cdn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tokens_dir = root / "templates" / "report-base"
            suite_dir = root / ".agents" / "skills" / "kb-suite-runner" / "assets"
            tokens_dir.mkdir(parents=True)
            suite_dir.mkdir(parents=True)
            css = ":root {\n" + "\n".join(f"  {t}: #123456;" for t in wl.REPORT_CORE_TOKENS) + "\n}\n"
            (tokens_dir / "tokens.css").write_text(css, encoding="utf-8")
            (tokens_dir / "report.html").write_text(
                '<!DOCTYPE html><html><head><meta name="color-scheme" content="light dark"></head></html>',
                encoding="utf-8",
            )
            (suite_dir / "kb-suite-001-report.html").write_text(
                f'<!DOCTYPE html><html><head><meta name="color-scheme" content="light dark"><style>{css}</style></head></html>',
                encoding="utf-8",
            )
            res_ok = wl.check_report_style(root)
            self.assertTrue(res_ok["ok"], res_ok)

            # 破坏一个 Token 并注入外链脚本应被拦截
            bad_css = css.replace("--l-brand: #123456;", "--l-brand: #164c38;")
            (suite_dir / "kb-suite-001-report.html").write_text(
                f'<!DOCTYPE html><html><head><meta name="color-scheme" content="light dark">'
                f'<script src="https://cdn.example.com/x.js"></script><style>{bad_css}</style></head></html>',
                encoding="utf-8",
            )
            res_bad = wl.check_report_style(root)
            self.assertFalse(res_bad["ok"])
            self.assertGreaterEqual(res_bad["issueCount"], 2)


if __name__ == "__main__":
    unittest.main()
