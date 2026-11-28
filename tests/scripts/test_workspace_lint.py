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


if __name__ == "__main__":
    unittest.main()
