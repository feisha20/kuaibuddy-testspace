#!/usr/bin/env python3
"""CASE-06 纯离线执行测试。只使用临时目录、内存任务和模拟观测。"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from runner import cases_platform as platform  # noqa: E402


class FakeRunner:
    allow_manual_schedule_trigger = False

    def __init__(self, root, fault):
        self.artifacts_dir = root
        self.fault = fault
        self.asks = []
        self.deletes = []
        self.pages = []
        # 第二页已有同名任务且 ID 为字符串；首轮另有第三方并发新增同名任务。
        self.tasks = {
            1: {"taskId": 1, "name": "其他任务", "triggerStatus": "RUNNING"},
            2: {"taskId": "2", "name": "KB-SUITE-06-初版", "triggerStatus": "PAUSED"},
        }

    def api_json(self, method, path, body):
        if path.endswith("/scheduled"):
            if self.fault == "baseline-error" and body["pageNum"] == 2:
                return {"code": 8, "httpStatus": 503, "data": {"resultlist": []}}
            if self.fault == "cleanup-error" and len(self.asks) == 4:
                return {"code": 8, "data": {}}
            if self.fault == "repeat-page":
                return {"code": 8, "data": {"total": 2, "resultlist": [self.tasks[1]]}}
            rows = list(self.tasks.values())
        elif path.endswith("/executions"):
            rows = [{"taskId": 1, "status": "success", "threadId": "sched_existing"}]
            if self.fault != "cron-timeout":
                rows.append({"taskId": "4", "status": "success", "threadId": "sched_04"})
        elif path.endswith("/messages/list"):
            role = "user" if self.fault == "wrong-role" else "assistant"
            return {"code": 8, "data": {"messages": [{"role": role, "content": "KB-SUITE-SCHED-OK-8848"}]}}
        elif "/delete?taskId=" in path:
            key = int(path.split("=")[-1])
            self.deletes.append(key)
            if self.fault == "delete-error":
                return {"code": 9001}
            self.tasks.pop(key)
            return {"code": 8}
        else:
            raise AssertionError("意外接口")
        page = body["pageNum"]
        self.pages.append((path.split("/")[-1], page))
        return {"code": 8, "data": {"total": len(rows), "resultlist": rows[page - 1:page]}}

    def run_ask(self, prompt, out, session=None):
        self.asks.append(prompt)
        index = len(self.asks)
        if index == 1:
            if self.fault == "failed":
                return {"ok": False}
            self.tasks[3] = dict(self.tasks[2], taskId=3)
            self.tasks[4] = dict(self.tasks[2], taskId=4, triggerStatus="RUNNING")
            if self.fault == "timeout":
                raise TimeoutError("不应写入报告的响应原文")
            if self.fault == "wrong-name":
                self.tasks[4]["name"] = "并发任务"
        elif index == 2:
            self.tasks[4]["name"] = "KB-SUITE-06-更新版"
            if self.fault in ("interrupted", "delete-error", "ownership-lost"):
                if self.fault == "ownership-lost":
                    self.tasks[4]["name"] = "归属未知"
                raise TimeoutError()
        elif index == 4 and self.fault != "stale":
            self.tasks.pop(4)
            if self.fault == "drift":
                self.tasks[2]["triggerStatus"] = "RUNNING"
        return {"ok": True, "runId": str(index), "threadId": session or "test_thread"}

    def fetch_langfuse_run(self, run_id, out_file):
        if run_id == "1" and self.fault == "trace-timeout":
            return {"rootEnded": False}
        created = {
            "old-id": "✅ 创建成功，任务ID：2",
            "negative": "创建失败，任务ID：4",
            "ambiguous": "创建成功，任务ID：3，任务ID：4",
            "no-id": "创建成功",
            "no-success": "任务ID：4",
        }.get(self.fault, "✅ 创建成功，任务ID：4")
        inputs = {"taskId": 2 if self.fault == "other-target" else 4}
        turns = {
            "1": [("create_schedule", created), ("list_schedules", "任务ID：4 运行中")],
            "2": [("update_schedule_info", "已更新"), ("pause_schedule", "已暂停"),
                  ("list_schedules", "任务ID：4 已暂停"), ("resume_schedule", "已恢复")],
            "3": [("update_schedule_frequency", "✅ 频率已更新")],
            "4": [("delete_schedule", "已删除"), ("list_schedules", "任务ID：2 已暂停")],
        }
        if self.fault == "wrong-pause":
            turns["2"][2] = ("list_schedules", "任务ID：2 已暂停")
        if self.fault == "unsuccessful":
            turns["2"][1] = ("pause_schedule", "暂停失败")
        if self.fault == "extra-trailing-list":
            turns["2"].append(("list_schedules", "任务ID：4 运行中"))
            turns["3"].append(("list_schedules", "任务ID：4 运行中"))
        if self.fault == "v2-double-escaped-list":
            def wrap_v2(msg: str) -> str:
                return json.dumps([{"text": json.dumps(msg, ensure_ascii=False)}], ensure_ascii=False)

            turns["1"][0] = ("create_schedule", wrap_v2("✅ 定时任务已创建\n- 任务ID: 4\n- 名称: KB-SUITE-06-初版"))
            turns["2"][2] = ("list_schedules", wrap_v2(
                "定时任务列表（第 1 页，共 2 条）\n\n"
                "ID:4 | KB-SUITE-06-更新版 | 每天 23:59 | 已暂停 | 下次: 2026-12-25 23:59\n"
                "ID:2 | 其他任务 | 每天 17:00 | 运行中 | 下次: 2026-12-25 17:00"
            ))
            turns["2"].append(("list_schedules", wrap_v2(
                "定时任务列表（第 1 页，共 2 条）\n\n"
                "ID:4 | KB-SUITE-06-更新版 | 每天 23:59 | 运行中 | 下次: 2026-12-25 23:59\n"
                "ID:2 | 其他任务 | 每天 17:00 | 运行中 | 下次: 2026-12-25 17:00"
            )))
        if self.fault == "v2-double-escaped-wrong-pause":
            turns["2"][2] = ("list_schedules", json.dumps([{"text": json.dumps(
                "定时任务列表（第 1 页，共 2 条）\n\n"
                "ID:4 | KB-SUITE-06-更新版 | 每天 23:59 | 运行中\n"
                "ID:2 | 其他任务 | 每天 17:00 | 已暂停",
                ensure_ascii=False,
            )}], ensure_ascii=False))
        tools = [{"name": name, "input": inputs, "output": out} for name, out in turns[run_id]]
        if self.fault == "tool-error":
            tools[0]["level"] = "ERROR"
        return {"rootEnded": True, "tools": tools}

    def fetch_langfuse_session(self, session_id, out_file):
        if self.fault == "v2-empty-placeholder":
            payload = {
                "messages": [
                    {"role": "system", "parts": [{"type": "text", "content": "定时系统提示词"}]},
                    {"role": "user", "parts": [{"type": "text", "content": (
                        "<account_context_snapshot>\n"
                        "## 长期记忆索引\n"
                        "当前无可见的长期记忆索引。\n\n"
                        "个人连接器使用状态：\n"
                        "工具前缀 personal_mcp_demo__ 属于连接器 #9。\n"
                        "钉钉工作台连接器（已授权）：组织「测试企业」。\n"
                        "</account_context_snapshot>"
                    )}]},
                ],
                "tools": [],
            }
            return {"rootEnded": True, "raw": [{"type": "GENERATION", "input": json.dumps(payload, ensure_ascii=False)}]}
        if self.fault in ("v2-readonly-mem-empty", "v2-mem-write-leak", "v2-sched-tool-leak"):
            tools_map = {
                "v2-readonly-mem-empty": [{"name": "memory_read"}],
                "v2-mem-write-leak": [{"name": "memory_read"}, {"name": "memory_save"}],
                "v2-sched-tool-leak": [{"name": "memory_read"}, {"name": "create_schedule"}],
            }
            payload = {
                "messages": [
                    {"role": "system", "parts": [{"type": "text", "content": "定时系统提示词"}]},
                    {"role": "user", "parts": [{"type": "text", "content": (
                        "<account_context_snapshot>\n"
                        "## 长期记忆索引\n"
                        "当前无可见的长期记忆索引。\n\n"
                        "</account_context_snapshot>"
                    )}]},
                ],
                "tools": tools_map[self.fault],
            }
            return {"rootEnded": True, "raw": [{"type": "GENERATION", "input": json.dumps(payload, ensure_ascii=False)}]}
        if self.fault == "v2-readonly-mem-with-index":
            payload = {
                "messages": [
                    {"role": "system", "parts": [{"type": "text", "content": "定时系统提示词"}]},
                    {"role": "user", "parts": [{"type": "text", "content": (
                        "<account_context_snapshot>\n"
                        "## 长期记忆索引\n"
                        "- [534] feedback：只读可见的长期记忆\n\n"
                        "</account_context_snapshot>"
                    )}]},
                ],
                "tools": [{"name": "memory_read"}],
            }
            return {"rootEnded": True, "raw": [{"type": "GENERATION", "input": json.dumps(payload, ensure_ascii=False)}]}
        if self.fault == "v2-real-mem-leak":
            payload = {
                "messages": [
                    {"role": "system", "parts": [{"type": "text", "content": "定时系统提示词"}]},
                    {"role": "user", "parts": [{"type": "text", "content": (
                        "<account_context_snapshot>\n"
                        "## 长期记忆索引\n"
                        "- [534] feedback：泄露的长期记忆\n\n"
                        "个人连接器使用状态：\n"
                        "工具前缀 personal_mcp_demo__ 属于连接器 #9。\n"
                        "</account_context_snapshot>"
                    )}]},
                ],
                "tools": [],
            }
            return {"rootEnded": True, "raw": [{"type": "GENERATION", "input": json.dumps(payload, ensure_ascii=False)}]}
        tools = [{"name": "memory_list"}] if self.fault == "leak" else []
        data = {"sysPrompt": "测试系统提示", "tools": tools}
        if self.fault == "missing-tools":
            del data["tools"]
        return {"rootEnded": True, "raw": [{"type": "GENERATION", "input": data}]}


class ScheduleOwnershipTest(unittest.TestCase):
    def exercise(self, fault=""):
        with tempfile.TemporaryDirectory() as directory:
            ctx = FakeRunner(Path(directory), fault)
            before = {k: dict(v) for k, v in ctx.tasks.items()}
            # 不实际睡眠。第二次轮询按模拟时间越过截止分钟。
            now = datetime(2026, 1, 1, 11, 0, tzinfo=platform.CST)
            with patch.object(platform, "datetime") as clock, patch.object(platform.time, "sleep"):
                clock.now.side_effect = [now, now + timedelta(minutes=2), now + timedelta(minutes=4)]
                result = platform.run_case06(ctx)
            raw = json.loads((ctx.artifacts_dir / "case06" / "summary.json").read_text(encoding="utf-8"))
            self.assertNotIn("不应写入报告的响应原文", str(raw))
            if fault != "drift":
                self.assertEqual({k: ctx.tasks[k] for k in before}, before)
            if len(ctx.asks) and fault != "failed":
                self.assertEqual(ctx.tasks[3], dict(before[2], taskId=3))
            for prompt in ctx.asks[1:]:
                self.assertIn("任务 ID 4", prompt)
            return ctx, result, raw

    def test_creation_receipt_requires_explicit_success_and_task_id(self):
        def parse(output):
            return platform.created_schedule_id([{"name": "create_schedule", "output": output}])

        self.assertEqual(parse({"code": 8, "data": {"taskId": "40"}}), 40)
        self.assertEqual(parse('{"success": true, "taskId": 40}'), 40)
        for value in ("创建成功，用户ID：4", "创建成功，任务ID：4.5", "创建成功，任务ID：0",
                      {"code": 8001, "taskId": 4}, '{"success": false, "msg": "创建成功，任务ID：4"}'):
            with self.subTest(value=value), self.assertRaises((platform._ScheduleBlocked, platform._ScheduleFailure)):
                parse(value)

    def test_no_action_without_complete_baseline(self):
        for fault in ("baseline-error", "repeat-page"):
            with self.subTest(fault=fault):
                ctx, result, _ = self.exercise(fault)
                self.assertEqual((ctx.asks, ctx.deletes), ([], []))
                self.assertEqual(result["cleanup"]["status"], "not_needed")
                self.assertEqual(result["status"], "blocked")

    def test_never_claim_existing_or_concurrent_task_from_name(self):
        for fault in ("failed", "timeout", "old-id", "trace-timeout", "negative", "ambiguous",
                      "tool-error", "no-id", "no-success", "wrong-name"):
            with self.subTest(fault=fault):
                ctx, result, raw = self.exercise(fault)
                self.assertEqual((len(ctx.asks), ctx.deletes), (1, []))
                self.assertNotIn("taskId", raw)
                self.assertNotEqual(result["status"], "passed")
                self.assertEqual(result["cleanup"]["status"], "partial")
                self.assertNotIn("已清理", result["cleanup"]["note"])

    def test_read_all_pages_and_protect_unrelated_additions(self):
        ctx, result, raw = self.exercise()
        self.assertEqual(result["status"], "passed", raw)
        self.assertEqual(raw["createdTaskId"], 4)
        self.assertEqual(raw["cleanup"]["otherNewCount"], 1)
        self.assertIn(("scheduled", 4), ctx.pages)
        self.assertIn(("executions", 2), ctx.pages)
        self.assertEqual(ctx.deletes, [])
        self.assertNotIn(4, ctx.tasks)

    def test_fallback_only_after_ownership_and_cannot_mask_failed_turn(self):
        for fault in ("interrupted", "other-target", "wrong-pause", "unsuccessful", "stale", "missing-tools"):
            with self.subTest(fault=fault):
                ctx, result, raw = self.exercise(fault)
                self.assertEqual(ctx.deletes, [4], raw)
                self.assertEqual(result["cleanup"]["status"], "passed")
                self.assertNotEqual(result["status"], "passed")
                if fault in ("unsuccessful", "other-target", "stale"):
                    self.assertEqual(result["status"], "failed")

    def test_partial_cleanup_when_unverified_or_baseline_changed(self):
        for fault in ("ownership-lost", "delete-error", "drift", "cleanup-error"):
            with self.subTest(fault=fault):
                ctx, result, raw = self.exercise(fault)
                self.assertEqual(ctx.deletes, [4] if fault == "delete-error" else [], raw)
                self.assertEqual(result["cleanup"]["status"], "partial")
                self.assertNotIn("已清理", result["cleanup"]["note"])
                self.assertNotEqual(result["status"], "passed")

    def test_cron_timeout_and_isolation_evidence(self):
        for fault in ("cron-timeout", "leak", "wrong-role"):
            with self.subTest(fault=fault):
                ctx, result, raw = self.exercise(fault)
                self.assertEqual(result["status"], "blocked" if fault == "cron-timeout" else "failed", raw)
                self.assertEqual(result["cleanup"]["status"], "passed")
                self.assertNotIn(4, ctx.tasks)

    def test_v2_placeholder_and_optional_trailing_list_pass_while_real_leak_fails(self):
        ctx_ok, res_ok, raw_ok = self.exercise("v2-empty-placeholder")
        self.assertEqual(res_ok["status"], "passed", raw_ok)
        self.assertFalse(raw_ok["step4"]["hasMemoryIndex"])
        self.assertEqual(ctx_ok.deletes, [])

        _, res_extra, raw_extra = self.exercise("extra-trailing-list")
        self.assertEqual(res_extra["status"], "passed", raw_extra)

        _, res_leak, raw_leak = self.exercise("v2-real-mem-leak")
        self.assertEqual(res_leak["status"], "failed", raw_leak)
        self.assertTrue(raw_leak["step4"]["hasMemoryIndex"])

    def test_readonly_memory_allowed_while_write_and_schedule_tools_rejected(self):
        _, res_ro_empty, raw_ro_empty = self.exercise("v2-readonly-mem-empty")
        self.assertEqual(res_ro_empty["status"], "passed", raw_ro_empty)
        self.assertFalse(raw_ro_empty["step4"]["hasMemoryIndex"])
        self.assertEqual(raw_ro_empty["step4"]["mountedMemoryTools"], ["memory_read"])

        _, res_ro_idx, raw_ro_idx = self.exercise("v2-readonly-mem-with-index")
        self.assertEqual(res_ro_idx["status"], "passed", raw_ro_idx)
        self.assertTrue(raw_ro_idx["step4"]["hasMemoryIndex"])
        self.assertEqual(raw_ro_idx["step4"]["mountedMemoryTools"], ["memory_read"])

        for fault in ("v2-mem-write-leak", "v2-sched-tool-leak"):
            with self.subTest(fault=fault):
                _, res_bad, raw_bad = self.exercise(fault)
                self.assertEqual(res_bad["status"], "failed", raw_bad)

    def test_v2_double_escaped_multiline_list_schedules(self):
        ctx_ok, res_ok, raw_ok = self.exercise("v2-double-escaped-list")
        self.assertEqual(res_ok["status"], "passed", raw_ok)
        self.assertEqual(res_ok["cleanup"]["status"], "passed")
        self.assertEqual(ctx_ok.deletes, [])

        ctx_bad, res_bad, raw_bad = self.exercise("v2-double-escaped-wrong-pause")
        self.assertEqual(res_bad["status"], "blocked", raw_bad)
        self.assertEqual(raw_bad.get("blockedReason"), "列表未确认暂停")
        self.assertEqual(ctx_bad.deletes, [4])

        wrapped_receipt = json.dumps([{"text": '{"code": 8, "data": {"taskId": "42"}}'}])
        self.assertEqual(platform.created_schedule_id([{"name": "create_schedule", "output": wrapped_receipt}]), 42)


if __name__ == "__main__":
    unittest.main()
