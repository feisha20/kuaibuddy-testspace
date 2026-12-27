#!/usr/bin/env python3
"""kb_doctor.py 与 self_test.py 的离线单元测试（全隔离临时目录，零凭据泄露验证）。"""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kb_doctor  # noqa: E402
import self_test  # noqa: E402


class KbDoctorTest(unittest.TestCase):
    def test_offline_missing_and_valid_configs_and_no_secret_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            secret_pwd = "SUPER_SECRET_PWD_98765"
            secret_lf = "sk-lf-SHOULD_NEVER_PRINT_123456"
            (root / ".env.preprod").write_text(
                f"url=https://test-kuaibuddy.dingningtalk.com/work/chat\n"
                f"companyid=232679\nusrname=tester\npassword={secret_pwd}\n",
                encoding="utf-8",
            )
            (root / ".env.observability").write_text(
                f"KB_LANGFUSE_PRD_URL=https://lf.example.invalid\n"
                f"KB_LANGFUSE_PRD_PUBLIC_KEY=pk-lf-abc\n"
                f"KB_LANGFUSE_PRD_SECRET_KEY={secret_lf}\n"
                f"KB_ELK_PRD_URL=https://elk.example.invalid\n"
                f"KB_ELK_PRD_USER=reader\n"
                f"KB_ELK_PRD_PASSWORD={secret_pwd}\n"
                f"KB_ELK_PRD_INDEX=kst-logs-*\n",
                encoding="utf-8",
            )

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = kb_doctor.main(["--env", "preprod", "--offline", "--root", str(root), "--json"])
            raw_out = buf.getvalue()
            self.assertEqual(rc, 0, raw_out)
            self.assertNotIn(secret_pwd, raw_out)
            self.assertNotIn(secret_lf, raw_out)
            data = json.loads(raw_out)
            self.assertTrue(data["ok"])
            by_name = {c["name"]: c for c in data["checks"]}
            self.assertEqual(by_name[".env.preprod"]["status"], "ok")
            self.assertEqual(by_name["observability[PRD]"]["status"], "ok")

    def test_preprod_pointing_to_prod_host_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.preprod").write_text(
                "url=https://kuaibuddy.kuaishang.cn/work/chat\ncompanyid=1\nusrname=u\npassword=p\n",
                encoding="utf-8",
            )
            report = kb_doctor.run_doctor(root=root, env_name="preprod", offline=True)
            self.assertFalse(report["ok"])
            by_name = {c["name"]: c for c in report["checks"]}
            self.assertEqual(by_name[".env.preprod"]["status"], "fail")
            self.assertIn("防误配", by_name[".env.preprod"]["detail"])

    def test_prod_online_requires_confirm_prod_but_offline_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.prod").write_text(
                "url=https://kuaibuddy.kuaishang.cn/work/chat\ncompanyid=1\nusrname=u\npassword=p\n",
                encoding="utf-8",
            )
            rc_online = kb_doctor.main(["--env", "prod", "--root", str(root)])
            self.assertEqual(rc_online, 2)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc_offline = kb_doctor.main(["--env", "prod", "--offline", "--root", str(root), "--json"])
            self.assertEqual(rc_offline, 0, buf.getvalue())

    def test_online_maintenance_and_points_thresholds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.test").write_text(
                "url=https://tkf-kuaibuddy.kuaishang.cn/work/chat\ncompanyid=1\nusrname=u\npassword=p\n",
                encoding="utf-8",
            )

            def fake_e2e(_root, _env, args, **_kwargs):
                if "/maintenance" in " ".join(args):
                    return 0, {"status": 200, "data": {"code": 8, "data": {"enabled": True}}}
                if "/points/account" in " ".join(args):
                    return 0, {"status": 200, "data": {"code": 8, "data": {"balance": 5}}}
                return 0, {"status": 200, "data": {"code": 8, "data": []}}

            with patch.object(kb_doctor, "_run_kb_e2e", side_effect=fake_e2e):
                report = kb_doctor.run_doctor(root=root, env_name="test", offline=False)
            self.assertFalse(report["ok"])
            by_name = {c["name"]: c for c in report["checks"]}
            self.assertEqual(by_name["maintenance"]["status"], "blocked")
            self.assertEqual(by_name["points"]["status"], "fail")

    def test_report_export_deps_check_non_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.preprod").write_text(
                "url=https://test-kuaibuddy.dingningtalk.com/work/chat\n"
                "companyid=1\nusrname=u\npassword=p\n",
                encoding="utf-8",
            )
            bad_browser = str(root / "missing-chrome")
            with patch.dict(os.environ, {"KB_REPORT_BROWSER": bad_browser}, clear=False):
                report = kb_doctor.run_doctor(root=root, env_name="preprod", offline=True)
            self.assertTrue(report["ok"])
            by_name = {c["name"]: c for c in report["checks"]}
            self.assertEqual(by_name["report_browser"]["status"], "warn")
            self.assertIn("KB_REPORT_BROWSER", by_name["report_browser"]["detail"])
            self.assertIn(by_name["report_pillow"]["status"], ("ok", "info"))

    def test_self_test_suites_point_to_existing_paths(self) -> None:
        suites = self_test.build_suites(self_test.DEFAULT_ROOT, fast=False)
        self.assertGreaterEqual(len(suites), 7)
        for s in suites:
            if "-s" in s.cmd:
                target = self_test.DEFAULT_ROOT / s.cmd[s.cmd.index("-s") + 1]
                self.assertTrue(target.is_dir(), f"缺少测试目录：{target}")
            elif "--test" in s.cmd:
                target = self_test.DEFAULT_ROOT / s.cmd[s.cmd.index("--test") + 1]
                self.assertTrue(target.is_file(), f"缺少 Node 测试文件：{target}")


if __name__ == "__main__":
    unittest.main()
