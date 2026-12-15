"""使用合成结果验证合并、分栏、来源和清理提示。全程离线。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import render_suite_report as renderer  # noqa: E402


CATALOG = renderer.parse_suite_catalog()


def report(run: str, env: str = "test", case: str = "CASE-01", cleanup: str = "passed") -> dict:
    return {
        "schemaVersion": renderer.SCHEMA_VERSION,
        "isPlaceholderDemo": False,
        "meta": {
            "suiteId": CATALOG["suiteId"], "suiteVersion": CATALOG["suiteVersion"],
            "runId": run, "env": env, "cleanupStatus": cleanup, "pointsConsumed": 1,
        },
        "cases": [{
            "id": case, "status": "passed", "cleanup": {"status": cleanup},
            "steps": [{
                "name": "合成检查", "status": "passed", "expected": "ok", "actual": "ok",
                "evidence": "logs/evidence.txt",
            }],
        }],
    }


class TestReportMerge(unittest.TestCase):
    def test_version_matches_source_and_legacy_is_single_only(self):
        self.assertEqual(CATALOG["suiteVersion"], hashlib.sha256(
            renderer.DEFAULT_SUITE.read_text(encoding="utf-8").encode("utf-8")
        ).hexdigest())
        old = report("old")
        old["meta"].pop("suiteVersion")
        renderer.validate_payload(old)
        self.assertEqual(renderer.merge_payloads([old])["cases"][0]["sourceRunId"], "old")
        with self.assertRaises(renderer.ValidationError):
            renderer.merge_payloads([old, report("new")])

    def test_reject_incompatible_inputs(self):
        for key, value in (("suiteId", "OTHER"), ("suiteVersion", "changed"), ("env", "preprod"), ("runId", "a")):
            with self.subTest(field=key):
                other = report("b")
                other["meta"][key] = value
                with self.assertRaises(renderer.ValidationError):
                    renderer.merge_payloads([report("a"), other])
        for value in (None, 0, "false", True):
            other = report("b")
            other["isPlaceholderDemo"] = value
            with self.assertRaises(renderer.ValidationError):
                renderer.merge_payloads([report("a"), other])

    def test_demo_stays_demo_and_never_enters_comparison(self):
        inputs = [report("a"), report("b")]
        for p in inputs:
            p["isPlaceholderDemo"] = True
        self.assertIs(renderer.merge_payloads(inputs)["isPlaceholderDemo"], True)
        inputs[1]["meta"]["env"] = "preprod"
        with self.assertRaises(renderer.ValidationError):
            renderer.merge_payloads(inputs, compare_envs=True)

    def test_latest_case_keeps_origin_and_worst_cleanup(self):
        old = report("old", cleanup="partial")
        merged = renderer.merge_payloads([old, report("other", case="CASE-02"), report("retry")])
        renderer.validate_payload(merged)
        self.assertEqual([c["sourceRunId"] for c in merged["cases"]], ["retry", "other"])
        self.assertEqual(merged["meta"]["cleanupStatus"], "partial")
        self.assertEqual(merged["meta"]["pointsConsumed"], 3)
        self.assertNotIn("sourceRunId", old["cases"][0])
        merged["cases"][0]["sourceRunId"] = "unrelated"
        with self.assertRaises(renderer.ValidationError):
            renderer.validate_payload(merged)

    def test_comparison_separates_totals_and_is_not_an_input(self):
        inputs = [report("a"), report("b", env="preprod"), report("c", case="CASE-02")]
        view = renderer.merge_payloads(inputs, compare_envs=True)
        self.assertEqual(view["cases"], [])
        a, b = view["environmentReports"]
        self.assertEqual([a["meta"]["pointsConsumed"], b["meta"]["pointsConsumed"]], [2, 1])
        self.assertEqual([c["sourceRunId"] for c in a["cases"]], ["a", "c"])
        self.assertEqual(b["cases"][0]["sourceRunId"], "b")
        renderer.validate_payload(view, allow_comparison=True)
        with self.assertRaises(renderer.ValidationError):
            renderer.validate_payload(view)
        view["environmentReports"][1]["isPlaceholderDemo"] = True
        with self.assertRaises(renderer.ValidationError):
            renderer.validate_payload(view, allow_comparison=True)

    def test_both_cli_paths_and_comparison(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = []
            first, second = report("run-a", cleanup="partial"), report("run-b", env="preprod")
            first["aiSummary"] = {"recommendation": "无条件通过", "headline": "已清理"}
            second["cases"][0]["status"] = "failed"
            second["cases"][0]["steps"][0].update(status="failed", actual="error")
            for p in (first, second):
                run = root / p["meta"]["runId"]
                (run / "logs").mkdir(parents=True)
                (run / "logs" / "evidence.txt").write_text("synthetic fixture", encoding="utf-8")
                path = run / "report-data.json"
                path.write_text(json.dumps(p), encoding="utf-8")
                args.extend(["--data", str(path)])
            for entry in (["suite_helper.py", "check-and-render"], ["render_suite_report.py"]):
                out = root / f"{entry[0]}.html"
                cmd = [sys.executable, "-B", str(SCRIPTS / entry[0]), *entry[1:], *args, "--out", str(out)]
                bad = subprocess.run(cmd, cwd=root, capture_output=True, text=True)
                self.assertEqual(bad.returncode, 1, bad.stderr)
                self.assertNotIn("Traceback", bad.stderr)
                self.assertFalse(out.exists())
                ok = subprocess.run([*cmd, "--compare-envs"], cwd=root, capture_output=True, text=True)
                self.assertEqual(ok.returncode, 0, ok.stderr)
                html = out.read_text(encoding="utf-8")
                embedded = json.loads(renderer.SLOT_PATTERN.search(html).group(2))
                self.assertEqual([r["meta"]["env"] for r in embedded["environmentReports"]], ["test", "preprod"])
                self.assertNotIn("满足发布放行条件", html)
            if shutil.which("node"):
                self.check_template_interactions(html)

    def check_template_interactions(self, html: str):
        # 运行生成的真实模板脚本，以最小 DOM 替身验证环境切换与提示，不启动浏览器。
        node_script = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const elements = new Map();
function get(id) {
  if (!elements.has(id)) elements.set(id, {
    textContent: input[id] || '', style: {}, setAttribute() {}, focus() {}, querySelectorAll() {return [];},
    addEventListener(event, callback) {this[event] = callback;}
  });
  return elements.get(id);
}
const document = {getElementById:get, querySelector:get, querySelectorAll:()=>[], addEventListener(){}};
vm.runInNewContext(input.script, {
  document, window:{addEventListener(){}}, HTMLDialogElement:class{}, HTMLElement:class{}, HTMLButtonElement:class{}
});
assert.match(get('comparison').innerHTML, /run-a/);
assert.match(get('comparison').innerHTML, /run-b/);
assert.match(get('case-accordion').innerHTML, /run-a/);
assert.match(get('ai-summary-rec').textContent, /部分清理/);
assert.doesNotMatch(get('ai-summary-headline').textContent, /已清理/);
get('comparison').click({target:{closest:()=>({dataset:{envIndex:'1'}})}});
assert.match(get('case-accordion').innerHTML, /run-b/);
assert.doesNotMatch(get('case-accordion').innerHTML, /run-a/);
assert.match(get('verdict-title').textContent, /失败/);
assert.match(get('ai-summary-rec').textContent, /复测/);
"""
        result = subprocess.run(["node", "-e", node_script], input=json.dumps({
            "kb-suite-catalog": renderer.CATALOG_SLOT_PATTERN.search(html).group(2),
            "kb-report-data": renderer.SLOT_PATTERN.search(html).group(2),
            "script": re.findall(r"<script>(.*?)</script>", html, re.S)[-1],
        }), text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
