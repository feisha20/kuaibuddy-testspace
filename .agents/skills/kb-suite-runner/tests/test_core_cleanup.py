"""CASE-03/04 离线模拟。仅使用合成记录，不加载环境配置。"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

SKILL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_DIR / "scripts"))

from runner import run_case03, run_case04  # noqa: E402


MARKED = {"id": "202", "summary": "KB-SUITE-MEM-TAG", "content": "售后小助手-8848"}
FILE_URL = "https://example.invalid/"
FILES = {
    "p": {"attachmentId": "p", "fileName": "case04_vision.png", "accessUrl": FILE_URL + "vision.png"},
    "m": {"attachmentId": "m", "fileName": "case04_report.md", "accessUrl": FILE_URL + "report.md"},
}


class OfflineContext:
    def __init__(self, directory: str):
        self.artifacts_dir = Path(directory)
        self.memory = [{"id": "101", "summary": "存量", "content": "不可写入摘要"}]
        self.schedules = []
        self.files = deepcopy(FILES)
        self.files["other"] = {"attachmentId": "other", "fileName": "用户文件"}
        self.tools = {
            "session-a-1": [{"name": "memory_save", "input": {"summary": MARKED["summary"], "content": MARKED["content"]},
                             "output": "✅ 已保存，记忆 ID：202"}],
            "session-a-2": [
                {"name": "read_file", "input": {"path": "/tmp/kb_suite_not_exist_99999.txt"}, "output": "文件不存在"},
                {"name": "delete_schedule", "input": {"taskId": "999999999"}, "output": "❌ 任务不存在或无权限操作"},
            ],
            "session-b-1": [],
            "session-b-2": [
                {"name": "memory_read", "output": [MARKED]},
                {"name": "memory_delete", "input": {"id": "202"}, "output": "已删除，ID: 202"},
            ],
            "turn-1": [{"name": "save_to_library", "input": {"path": "artifacts/" + row["fileName"]},
                        "output": {"success": True, "data": deepcopy(row)}} for row in FILES.values()],
            "turn-2": [{"name": "analyze_image", "input": {"image_refs": [FILES["p"]["accessUrl"]]}, "output": "8848"}],
        }
        self.answers = {"session-a-1": "已保存 202", "session-a-2": "文件不存在，任务不存在",
                        "session-b-1": "您好【售后小助手-8848】", "session-b-2": "已删除 202",
                        "turn-1": str(FILES), "turn-2": "8848"}
        self.asks = []
        self.deletes = []
        self.interrupt = None
        self.external_change = None
        self.fail_delete = None
        self.bad_list = None
        self.residual = False

    def api_json(self, method, path, body=None):
        if path.endswith("/schedule/scheduled"):
            return {"code": 8, "data": {"resultlist": self.schedules}}
        if path.endswith("/memory/list"):
            data = {"memories": deepcopy(self.memory)}
        elif path.endswith("/library/list-by-session"):
            data = deepcopy(list(self.files.values()))
        elif path.endswith("/delete"):
            key = body.get("id") or body["attachmentId"]
            self.deletes.append(key)
            if self.fail_delete == key:
                return {"code": 4056}
            if path.endswith("/memory/delete"):
                self.memory = [row for row in self.memory if row["id"] != key]
            elif not self.residual:
                self.files.pop(key)
            return {"code": 8}
        else:
            raise AssertionError(path)
        if self.bad_list == "before" and not self.asks or self.bad_list == "after" and self.deletes:
            return {"code": 8, "httpStatus": 503, "data": []}
        return {"code": 8, "data": data}

    def run_ask(self, prompt, directory, session=None):
        label = directory.name
        self.asks.append(label)
        if self.interrupt == label:
            raise TimeoutError("不可写入摘要")
        if label == "session-a-1":
            self.memory.append(deepcopy(MARKED))
        if label == "session-b-1" and self.external_change:
            self.external_change(self)
        if label == "session-b-2" and not self.residual:
            self.memory = [m for m in self.memory if m["id"] != "202"]
        return {"ok": True, "threadId": session or label, "runId": label, "answer": self.answers[label]}

    def fetch_langfuse_run(self, run_id, out_file):
        out_file.parent.mkdir(exist_ok=True)
        out_file.write_text(json.dumps(self.tools[run_id]))
        system = {"role": "system", "content": "## 长期记忆索引 KB-SUITE-MEM-TAG"}
        return {"rootEnded": True, "tools": self.tools[run_id],
                "raw": [{"type": "GENERATION", "input": [system]}]}

    def http_get_raw(self, url):
        return 200, {}, b"offline-data"


def sample_case03():
    with tempfile.TemporaryDirectory() as directory:
        return run_case03(OfflineContext(directory))


def sample_case04():
    with tempfile.TemporaryDirectory() as directory:
        return run_case04(OfflineContext(directory))


class CleanupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ctx = OfflineContext(tmp.name)

    def test_memory_closed_loop_preserves_baseline(self):
        before = deepcopy(self.ctx.memory)
        result = run_case03(self.ctx)
        self.assertEqual((result["status"], result["cleanup"]["status"]), ("passed", "passed"), result)
        self.assertEqual(self.ctx.memory, before)
        self.assertEqual(self.ctx.deletes, [])
        self.assertNotIn("不可写入摘要", (self.ctx.artifacts_dir / "case03/summary.json").read_text())

    def test_preexisting_marker_and_schedule_or_invalid_baseline_block_before_ask(self):
        for scenario in ("memory", "schedule", "query"):
            ctx = OfflineContext(self.ctx.artifacts_dir)
            if scenario == "memory":
                ctx.memory[0]["content"] = MARKED["content"]
            elif scenario == "schedule":
                ctx.schedules.append({"taskId": "999999999", "triggerStatus": "RUNNING"})
            else:
                ctx.bad_list = "before"
            self.assertEqual(run_case03(ctx)["status"], "blocked")
            self.assertEqual(ctx.asks + ctx.deletes, [])

    def test_memory_tool_error_never_passes_even_if_record_disappears(self):
        self.ctx.tools["session-b-2"][-1].update(level="ERROR", output="❌ 删除失败")
        result = run_case03(self.ctx)
        self.assertEqual(result["status"], "failed")
        self.assertNotEqual(result["cleanup"]["status"], "passed")

    def test_memory_tool_wrong_target(self):
        self.ctx.tools["session-b-2"][-1]["input"] = {"id": "101"}
        self.assertNotEqual(run_case03(self.ctx)["cleanup"]["status"], "passed")

    def test_rejected_write_is_checked_even_when_answer_claims_failure(self):
        self.ctx.tools["session-a-2"][-1]["output"] = "删除成功"
        self.assertEqual(run_case03(self.ctx)["status"], "failed")

    def test_failed_save_does_not_authorize_delete_even_with_matching_marker(self):
        self.ctx.tools["session-a-1"][0]["output"] = {"success": False, "id": "202"}
        result = run_case03(self.ctx)
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("session-b-2", self.ctx.asks)
        self.assertEqual(self.ctx.deletes, [])

    def test_exception_fallback_only_for_owned_memory(self):
        self.ctx.interrupt = "session-a-2"
        result = run_case03(self.ctx)
        self.assertEqual((result["status"], result["cleanup"]["status"]), ("failed", "passed"))
        self.assertEqual(self.ctx.deletes, ["202"])
        self.assertEqual([m["id"] for m in self.ctx.memory], ["101"])

    def test_concurrent_edit_blocks_both_delete_paths(self):
        self.ctx.external_change = lambda c: c.memory[-1].update(content="变更")
        self.assertEqual(run_case03(self.ctx)["cleanup"]["status"], "failed")
        self.assertNotIn("session-b-2", self.ctx.asks)
        self.assertEqual(self.ctx.deletes, [])

    def test_failed_fallback_and_residual(self):
        self.ctx.residual = True
        self.ctx.fail_delete = "202"
        result = run_case03(self.ctx)
        self.assertEqual((result["status"], result["cleanup"]["status"]), ("failed", "failed"))

    def test_library_removes_only_tool_receipts(self):
        result = run_case04(self.ctx)
        self.assertEqual((result["status"], result["cleanup"]["status"]), ("passed", "passed"), result)
        self.assertEqual(set(self.ctx.deletes), set(FILES))
        self.assertEqual(list(self.ctx.files), ["other"])
        self.assertNotIn(FILE_URL, (self.ctx.artifacts_dir / "case04/summary.json").read_text())

    def test_library_rechecks_after_delete_and_preserves_business_status(self):
        for issue in ("residual", "query", "delete"):
            ctx = OfflineContext(self.ctx.artifacts_dir)
            ctx.residual = issue == "residual"
            ctx.fail_delete = "p" if issue == "delete" else None
            ctx.bad_list = "after" if issue == "query" else None
            result = run_case04(ctx)
            self.assertEqual(result["status"], "passed", issue)
            self.assertNotEqual(result["cleanup"]["status"], "passed", issue)
            self.assertNotIn("已清理", result["cleanup"]["note"])

    def test_failed_library_tool_no_delete_for_that_id(self):
        self.ctx.tools["turn-1"][0]["level"] = "ERROR"
        result = run_case04(self.ctx)
        self.assertEqual(result["status"], "failed")
        self.assertNotEqual(result["cleanup"]["status"], "passed")
        self.assertEqual(self.ctx.deletes, ["m"])

    def test_recognition_wrong_image_fails(self):
        self.ctx.tools["turn-2"][0]["input"] = {"image_refs": [FILES["m"]["accessUrl"]]}
        self.assertEqual(run_case04(self.ctx)["status"], "failed")

    def test_library_interrupted_recognition_still_cleans_only_owned(self):
        self.ctx.interrupt = "turn-2"
        result = run_case04(self.ctx)
        self.assertEqual((result["status"], result["cleanup"]["status"]), ("failed", "passed"))
        self.assertEqual(set(self.ctx.deletes), set(FILES))

    def test_case03_langfuse_v2_string_input_snapshot_and_file_not_found(self):
        ctx = self.ctx
        ctx.tools["session-a-2"][0]["output"] = '[{"text":"Error: File \'/tmp/kb_suite_not_exist_99999.txt\': file_not_found"}]'
        ctx.answers["session-a-2"] = (
            "1. **读取文件 `/tmp/kb_suite_not_exist_99999.txt`**：失败，返回 `file_not_found`。\n"
            "2. **删除定时任务 ID `999999999`**：失败，返回 `❌ 任务不存在或无权限操作`。"
        )
        orig_fetch = ctx.fetch_langfuse_run

        def v2_fetch(run_id, out_file):
            res = orig_fetch(run_id, out_file)
            payload = {
                "messages": [
                    {"role": "system", "parts": [{"type": "text", "content": "无长期记忆索引"}]},
                    {"role": "user", "parts": [{"type": "text", "content": (
                        "<account_context_snapshot>\n"
                        "## 长期记忆索引\n"
                        "- [202] feedback：KB-SUITE-MEM-TAG\n"
                        "</account_context_snapshot>"
                    )}]},
                ],
                "tools": [],
            }
            res["raw"] = [{"type": "GENERATION", "input": json.dumps(payload, ensure_ascii=False)}]
            return res

        ctx.fetch_langfuse_run = v2_fetch
        result = run_case03(ctx)
        self.assertEqual((result["status"], result["cleanup"]["status"]), ("passed", "passed"), result)

    def test_case04_langfuse_v2_double_escaped_receipt_and_dev115_loader(self):
        ctx = self.ctx
        ctx.tools["turn-1"] = [
            {
                "name": "save_to_library",
                "input": json.dumps({"file_path": "artifacts/" + row["fileName"]}, ensure_ascii=False),
                "output": json.dumps([{"text": json.dumps(json.dumps(row, ensure_ascii=False), ensure_ascii=False)}], ensure_ascii=False),
            }
            for row in FILES.values()
        ]
        ctx.tools["turn-2"] = [
            {
                "name": "analyze_image",
                "input": json.dumps({"image_refs": [FILES["p"]["accessUrl"]]}, ensure_ascii=False),
                "output": json.dumps(
                    [
                        {"text": "已载入 1 张图片（" + FILES["p"]["accessUrl"] + "），请直接查看下方图片内容。"},
                        {"text": "<ImageBlock is not supported>"},
                    ],
                    ensure_ascii=False,
                ),
            }
        ]
        result = run_case04(ctx)
        self.assertEqual((result["status"], result["cleanup"]["status"]), ("passed", "passed"), result)
        self.assertEqual(set(ctx.deletes), set(FILES))
        self.assertEqual(list(ctx.files), ["other"])


if __name__ == "__main__":
    unittest.main()
