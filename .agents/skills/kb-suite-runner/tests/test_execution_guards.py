"""离线走 init-run、run_suite 和报告门禁入口，所有业务边界均用模拟替代。"""

from __future__ import annotations

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

SKILL = Path(__file__).resolve().parents[1]
for folder in (SKILL / "scripts", SKILL / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import run_suite  # noqa: E402
import suite_helper  # noqa: E402
from runner import common  # noqa: E402
from test_suite_helper import make_valid_payload  # noqa: E402


def snapshot(directory):
    return {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}


class ExecutionGuards(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(patch.object(run_suite, "ROOT", self.root))
        stack.enter_context(patch.object(suite_helper, "collect_git_info", return_value=("0" * 40, False)))
        stack.enter_context(patch.object(run_suite.time, "sleep"))
        # 若误走其他业务路径，仍不允许启动 Node 或访问本机配置。
        stack.enter_context(patch.object(common.RunnerContext, "_run_kb_e2e", side_effect=AssertionError))
        self.login = stack.enter_context(patch.object(common.RunnerContext, "login_force"))
        self.api = stack.enter_context(patch.object(common.RunnerContext, "api_json"))
        self.maintenance = {"code": 8, "data": {"enabled": False}}
        self.balance = {"code": 8, "data": {"balance": 20}}
        self.case = Mock()
        stack.enter_context(patch.dict(run_suite.CASE_RUNNERS, {"CASE-01": self.case}, clear=True))

    def init(self, *extra):
        output = io.StringIO()
        with redirect_stdout(output):
            rc = suite_helper.main(["init-run", "--root", str(self.root), "--env", "test",
                                    "--summary", "离线启动隔离验证", "--init-report-json", *extra])
        self.assertEqual(rc, 0)
        return Path(json.loads(output.getvalue())["runDir"])

    def execute(self, directory, *extra, env="test"):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            rc = run_suite.main(["--env", env, "--cases", "CASE-01", "--run-dir", str(directory), *extra])
        return rc, output.getvalue()

    def test_maintenance_must_be_explicitly_disabled_before_balance_or_dispatch(self):
        for response in (
            {"httpStatus": 503, **self.maintenance}, {"code": -1, "data": {"enabled": False}},
            {**self.maintenance, "success": False}, {**self.maintenance, "ok": False},
            None, {"code": 8}, {"code": 8, "data": {}},
            *({"code": 8, "data": {"enabled": value}} for value in (None, 0, "false", True)),
            TimeoutError("模拟响应原文"),
        ):
            with self.subTest(response=response):
                directory = self.init()
                self.api.reset_mock()
                self.api.side_effect = [response, self.balance, self.balance]
                rc, output = self.execute(directory, "--no-render")
                self.assertEqual(rc, 2, output)
                self.api.assert_called_once_with("GET", "/service/agent/api/v1/agent/maintenance")
                self.case.assert_not_called()
                report = (directory / "artifacts/report-data.json").read_text(encoding="utf-8")
                case, = json.loads(report)["cases"]
                self.assertEqual((case["id"], case["status"]), ("CASE-01", "blocked"))
                self.assertIn("维护", case["summary"])
                log = (directory / "execution.md").read_text(encoding="utf-8")
                self.assertIn(case["summary"], log)
                result = (directory / "result.md").read_text(encoding="utf-8")
                self.assertIn("- 阻塞：1", result)
                self.assertIn("- 通过：0", result)
                self.assertNotIn("尚未执行，不构成通过结论", result)
                self.assertNotIn("模拟响应原文", output + report + log)

    def test_case08_rechecks_maintenance_before_spending_points(self):
        directory = self.init()
        ctx = common.RunnerContext("test", directory)
        self.api.return_value = {"httpStatus": 503, **self.maintenance}
        with patch.object(ctx, "open_sse", side_effect=AssertionError) as stream:
            result = run_suite.run_case08(ctx)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("维护", result["summary"])
        self.api.assert_called_once_with("GET", "/service/agent/api/v1/agent/maintenance")
        stream.assert_not_called()

    def test_wrong_environment_task_and_edited_artifacts_rejected_before_login(self):
        (self.root / "tasks").mkdir()
        (self.root / "tasks/TASK-005-离线验证.md").touch()
        for scenario in ("env", "task", "report", "execution", "evidence", "startup"):
            with self.subTest(scenario=scenario):
                directory = self.init("--task-id", "TASK-005")
                if scenario == "startup":
                    # 第一次启动尚未落下任何日志，第二次启动也不得进入预检。
                    version = run_suite.render.parse_suite_catalog()["suiteVersion"]
                    suite_helper.claim_run(self.root, directory, "test", "TASK-005", version)
                target = {"report": "artifacts/report-data.json", "execution": "execution.md",
                          "evidence": "logs/existing.txt"}.get(scenario)
                if target:
                    (directory / target).write_text("已有内容", encoding="utf-8")
                before = snapshot(directory)
                task = "TASK-006" if scenario == "task" else "TASK-005"
                rc, output = self.execute(directory, "--task-id", task, env="preprod" if scenario == "env" else "test")
                self.assertEqual(rc, 2, output)
                self.assertEqual(snapshot(directory), before)
                self.login.assert_not_called()
                self.api.assert_not_called()
                self.case.assert_not_called()

    def test_one_start_only_even_after_blocked_preflight(self):
        for response, expected in ((self.maintenance, 0), ({"httpStatus": 503}, 2)):
            with self.subTest(response=response):
                directory = self.init()
                (directory / "plan.md").write_text("人工补全的本次范围", encoding="utf-8")
                self.api.side_effect = [response, self.balance, self.balance]
                self.case.side_effect = lambda ctx: make_valid_payload(ctx.run_dir)["cases"][0]
                rc, output = self.execute(directory)
                self.assertEqual(rc, expected, output)
                self.assertIn("发版评审 条件未满足", output)
                self.assertTrue((directory / "artifacts/report.html").is_file())
                before = snapshot(directory)
                self.login.reset_mock()
                self.api.reset_mock()
                self.case.reset_mock()
                rc, output = self.execute(directory)
                self.assertEqual(rc, 2, output)
                self.assertEqual(snapshot(directory), before)
                self.login.assert_not_called()
                self.api.assert_not_called()
                self.case.assert_not_called()

    def test_business_failure_and_uncertain_cleanup_keep_reports_but_exit_nonzero(self):
        for status, cleanup in (("failed", "not_needed"), ("blocked", "not_needed"), ("passed", "partial")):
            with self.subTest(status=status, cleanup=cleanup):
                directory = self.init()
                self.api.side_effect = [self.maintenance, self.balance, self.balance]

                def result(ctx):
                    case = make_valid_payload(ctx.run_dir)["cases"][0]
                    case.update(status=status, cleanup={"status": cleanup}, summary="模拟结果")
                    case["steps"][0]["status"] = status
                    return case

                self.case.side_effect = result
                rc, output = self.execute(directory)
                self.assertEqual(rc, 3, output)
                self.case.assert_called_once()
                self.case.reset_mock()
                data = json.loads((directory / "artifacts/report-data.json").read_text(encoding="utf-8"))
                self.assertEqual(data["cases"][0]["status"], status)
                self.assertEqual(data["meta"]["cleanupStatus"], cleanup)
                html = (directory / "artifacts/report.html").read_text(encoding="utf-8")
                embedded = json.loads(run_suite.render.SLOT_PATTERN.search(html).group(2))
                self.assertEqual(embedded["cases"][0]["status"], status)
                self.assertIn("发版评审 条件未满足", output)
                result_md = (directory / "result.md").read_text(encoding="utf-8")
                self.assertIn("数据清理实际情况：" + cleanup, result_md)
                if cleanup == "partial":
                    self.assertIn("暂不放行", result_md)
                    self.assertNotIn("资源已清理", json.dumps(data["aiSummary"], ensure_ascii=False))

    def test_missing_evidence_rejects_html_but_preserves_local_result_for_diagnosis(self):
        directory = self.init()
        self.api.side_effect = [self.maintenance, self.balance, self.balance]

        def incomplete(ctx):
            case = make_valid_payload(ctx.run_dir)["cases"][0]
            case["steps"][0]["evidence"] = "logs/missing.json"
            return case

        self.case.side_effect = incomplete
        rc, output = self.execute(directory)
        self.assertEqual(rc, 1, output)
        self.assertIn("证据", output)
        report = json.loads((directory / "artifacts/report-data.json").read_text(encoding="utf-8"))
        self.assertEqual(report["cases"][0]["steps"][0]["evidence"], "logs/missing.json")
        self.assertFalse((directory / "artifacts/report.html").exists())
        self.assertIn("不作为验收结论", (directory / "result.md").read_text(encoding="utf-8"))

    def test_display_uses_beijing_time_across_midnight_but_run_id_uses_utc(self):
        class UtcClock(datetime):
            @classmethod
            def now(cls, tz=None):
                instant = cls(2026, 12, 31, 17, 2, 3, tzinfo=timezone.utc)
                return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

        with patch.object(suite_helper, "datetime", UtcClock), patch.object(common, "datetime", UtcClock):
            directory = self.init()
            expected = "2027-01-01 01:02:03 +08:00"
            self.assertTrue(directory.name.startswith("20261231T170203Z-"))
            self.assertIn(expected, (directory / "plan.md").read_text(encoding="utf-8"))
            self.assertEqual(common.now_local_str(), expected)


class AskReceipts(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name).resolve()
        self.ctx = common.RunnerContext("test", root / "run", root=root)
        self.ids = {"runId": "run-1", "threadId": "thread-1"}
        self.receipt = {"ok": True, "exitCode": 0, **self.ids}
        self.result = {"ok": True, **self.ids}
        self.events = {**self.ids, "events": [{"type": "CUSTOM", "name": "usage", "value": {"points": 2}}]}
        self.ctx._run_kb_e2e = Mock(side_effect=self.write_turn)

    def write_turn(self, args):
        directory = Path(args[args.index("--out") + 1])
        for name, value in (("result.json", self.result), ("events.json", self.events)):
            if value is not None:
                (directory / name).write_text(json.dumps(value), encoding="utf-8")
        return self.receipt

    def assert_no_success(self, result):
        self.assertIs(result["ok"], False)
        self.assertNotIn("runId", result)
        self.assertNotIn("threadId", result)

    def test_failed_retry_cannot_reuse_a_successful_turn(self):
        first = self.ctx.artifacts_dir / "turn-1"
        success = self.ctx.run_ask("首轮", first)
        self.assertTrue(success["ok"])
        self.assertEqual(success["sseUsagePoints"], 2)
        prior = snapshot(first)
        self.ctx._run_kb_e2e.reset_mock()
        self.ctx._run_kb_e2e.side_effect = None
        self.ctx._run_kb_e2e.return_value = {**self.receipt, "exitCode": 1}
        self.assert_no_success(self.ctx.run_ask("重复启动", first))
        self.ctx._run_kb_e2e.assert_not_called()
        retry = self.ctx.artifacts_dir / "retry"
        self.assert_no_success(self.ctx.run_ask("重试", retry))
        self.ctx._run_kb_e2e.assert_called_once()
        self.assertFalse((retry / "result.json").exists())
        self.assertEqual(snapshot(first), prior)

    def test_exit_code_receipt_artifacts_and_session_must_agree(self):
        for index, (field, value) in enumerate((
            ("receipt", {**self.receipt, "exitCode": 1}),
            ("receipt", {**self.receipt, "ok": False}),
            ("receipt", {**self.receipt, "runId": "other"}),
            ("result", {**self.result, "threadId": "other"}),
            ("result", {**self.result, "ok": False}),
            ("result", None),
            ("events", {**self.events, "runId": "other"}),
            ("events", {**self.events, "events": []}),
            ("events", None),
        )):
            with self.subTest(field=field, index=index), patch.object(self, field, value):
                self.assert_no_success(self.ctx.run_ask("测试", self.ctx.artifacts_dir / str(index)))
        self.assert_no_success(self.ctx.run_ask("续接", self.ctx.artifacts_dir / "resume", session="other"))


class ReportEvidence(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name).resolve()
        self.data = make_valid_payload(self.root)
        self.case = self.data["cases"][0]
        self.step = self.case["steps"][0]
        self.catalog = run_suite.render.parse_suite_catalog()

    def errors(self):
        return suite_helper.run_quality_gates(
            self.data, "offline", run_suite.render, catalog=self.catalog, run_dir=self.root,
        )

    def test_pass_requires_a_verified_step_and_each_mandatory_step(self):
        optional = dict(self.step, status="not_run", required=False)
        self.case["steps"] = [self.step, optional]
        self.assertEqual(self.errors(), [])
        for steps in (
            [], [optional], [dict(self.step, status="not_run")], [dict(self.step, required=1)],
            [self.step, dict(optional, required=True)], [self.step, dict(optional, status="failed")],
            [dict(self.step, actual=" ")], [dict(self.step, evidence="")],
        ):
            with self.subTest(steps=steps):
                self.case["steps"] = steps
                self.assertTrue(self.errors())

    def test_evidence_must_be_readable_and_belong_to_this_run_and_case(self):
        other = self.root / "artifacts/case02/summary.json"
        other.parent.mkdir(parents=True)
        other.write_text('{"ok":true}', encoding="utf-8")
        logs = self.root / "logs"
        (logs / "link").symlink_to(other)
        prior = self.root / "prior.txt"
        prior.write_text("其他运行的证据", encoding="utf-8")
        os.link(prior, logs / "hardlink")
        (logs / "empty").touch()
        (logs / "invalid.json").write_text("...", encoding="utf-8")
        (logs / "empty.json").write_text("[]", encoding="utf-8")
        valid = self.step["evidence"]
        self.case["evidencePaths"] = [valid]
        self.assertEqual(self.errors(), [])
        for path in ("artifacts/case02/summary.json", "logs/missing", "logs/empty", "logs/empty.json",
                     "logs/invalid.json", "logs/link", "logs/hardlink", "logs/../" + valid, str(self.root / valid)):
            with self.subTest(path=path):
                with patch.dict(self.step, evidence=path):
                    self.assertTrue(self.errors())
                with patch.dict(self.case, evidencePaths=[path]):
                    self.assertTrue(self.errors())


if __name__ == "__main__":
    unittest.main()
