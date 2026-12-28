#!/usr/bin/env python3
"""KuaiBuddy 通用 HTML 报告渲染器单测与跨模板 Token 一致性防漂移门禁。"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import render_report as rr  # noqa: E402

SUITE_TEMPLATE = REPO_ROOT / ".agents" / "skills" / "kb-suite-runner" / "assets" / "kb-suite-001-report.html"
TOKENS_CSS = BASE_DIR / "tokens.css"

CORE_TOKENS = (
    "--l-bg",
    "--l-bg-subtle",
    "--l-surface",
    "--l-surface-muted",
    "--l-text-strong",
    "--l-text",
    "--l-text-sec",
    "--l-border",
    "--l-border-strong",
    "--l-brand",
    "--l-brand-hover",
    "--l-ok",
    "--l-ok-bg",
    "--l-fail",
    "--l-fail-bg",
    "--l-block",
    "--l-block-bg",
    "--l-notrun",
    "--d-bg",
    "--d-bg-subtle",
    "--d-surface",
    "--d-surface-muted",
    "--d-text-strong",
    "--d-text",
    "--d-text-sec",
    "--d-border",
    "--d-border-strong",
    "--d-brand",
    "--d-brand-hover",
    "--d-ok",
    "--d-ok-bg",
    "--d-fail",
    "--d-fail-bg",
    "--d-block",
    "--d-block-bg",
    "--d-notrun",
)


def _extract_css_vars(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for m in re.finditer(r"(--(?:l|d)-[a-z0-9-]+)\s*:\s*([^;]+);", text):
        found[m.group(1)] = re.sub(r"\s+", " ", m.group(2).strip())
    return found


class RenderReportTest(unittest.TestCase):
    def setUp(self) -> None:
        self.sample = json.loads((BASE_DIR / "sample.json").read_text(encoding="utf-8"))

    def test_sample_validates_and_renders_offline_single_file(self) -> None:
        errors = rr.validate_payload(self.sample)
        self.assertEqual(errors, [], errors)

        html_out = rr.render_html(self.sample)
        self.assertIn("<!DOCTYPE html>", html_out)
        self.assertIn('meta name="color-scheme" content="light dark"', html_out)
        self.assertIn("kb-report-color-scheme", html_out)
        self.assertIn("--kb-brand", html_out)
        self.assertIn('class="table-wrapper"', html_out)
        self.assertIn('class="compare-grid"', html_out)
        self.assertIn('class="bar-list"', html_out)
        self.assertIn('class="timeline"', html_out)
        self.assertIn('class="callout callout-block"', html_out)
        self.assertIn('class="cards-grid"', html_out)
        self.assertIn('class="fact-list"', html_out)

        # 离线单文件红线：禁止外链 stylesheet / script / @import
        self.assertNotRegex(html_out, r'<link[^>]+href=["\']https?://')
        self.assertNotRegex(html_out, r'<script[^>]+src=["\']https?://')
        self.assertNotRegex(html_out, r"@import\s+url\(['\"]?https?://")

        # 无未替换占位符
        for slot in (
            "__KB_PAGE_TITLE__",
            "/* __KB_TOKENS_CSS__ */",
            "__KB_REPORT_TYPE__",
            "__KB_TOPBAR_BADGES__",
            "<!-- __KB_BODY_HTML__ -->",
            "__KB_REPORT_JSON__",
        ):
            self.assertNotIn(slot, html_out)

    def test_xss_and_script_closing_tags_are_escaped(self) -> None:
        doc = copy.deepcopy(self.sample)
        doc["meta"]["title"] = '<script>alert("xss")</script> & 标题'
        doc["sections"] = [
            {
                "title": "安全转义测试",
                "type": "table",
                "columns": ["字段", "值"],
                "rows": [["</script><img src=x onerror=alert(1)>", "<b>粗体原文</b>"]],
            }
        ]
        html_out = rr.render_html(doc)
        self.assertNotIn('<script>alert("xss")</script>', html_out)
        self.assertNotIn("<img src=x onerror=alert(1)>", html_out)
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", html_out)
        self.assertIn("\\u003c/script\\u003e", html_out)

    def test_bloc_env_supported_in_render_and_export(self) -> None:
        import export_formats as ef

        self.assertIn("bloc", rr.VALID_ENVS)
        self.assertIn("bloc", ef.ENV_DISPLAY_MAP)
        doc = copy.deepcopy(self.sample)
        doc["meta"]["env"] = "bloc"
        self.assertEqual(rr.validate_payload(doc), [])

    def test_credentials_always_blocked_even_with_allow_internal(self) -> None:
        cases = [
            ("Bearer", "Authorization: Bearer abcdefghijklmnopqrstuvwxyz123456"),
            ("JWT", "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"),
            ("Langfuse", "sk-lf-1234567890abcdef"),
        ]
        for label, secret_str in cases:
            doc = copy.deepcopy(self.sample)
            doc["summary"]["headline"] = f"包含泄露 {secret_str}"
            errs_default = rr.validate_payload(doc, allow_internal=False)
            errs_internal = rr.validate_payload(doc, allow_internal=True)
            self.assertTrue(any("凭据红线" in e for e in errs_default), (label, errs_default))
            self.assertTrue(any("凭据红线" in e for e in errs_internal), (label, errs_internal))

    def test_internal_workspace_refs_blocked_by_default_and_allowed_when_opted_in(self) -> None:
        doc = copy.deepcopy(self.sample)
        doc["summary"]["highlights"] = ["详见 .runtime/scratch/demo 与 K-012 经验条目"]

        errs = rr.validate_payload(doc, allow_internal=False)
        self.assertTrue(any(".runtime/" in e for e in errs), errs)
        self.assertTrue(any("K-012" in e for e in errs), errs)

        errs_opt_in = rr.validate_payload(doc, allow_internal=True)
        self.assertEqual(errs_opt_in, [], errs_opt_in)

    def test_cli_check_only_and_output_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "out.html"
            rc_check = rr.main(["--sample", "--check-only"])
            self.assertEqual(rc_check, 0)

            rc_render = rr.main(["--sample", "--out", str(out_file)])
            self.assertEqual(rc_render, 0)
            self.assertTrue(out_file.is_file())
            self.assertGreater(out_file.stat().st_size, 5000)

    def test_token_parity_across_tokens_css_and_suite_template(self) -> None:
        base_vars = _extract_css_vars(TOKENS_CSS.read_text(encoding="utf-8"))
        suite_vars = _extract_css_vars(SUITE_TEMPLATE.read_text(encoding="utf-8"))

        for tok in CORE_TOKENS:
            self.assertIn(tok, base_vars, f"tokens.css 缺少核心 Token {tok}")
            self.assertEqual(
                base_vars[tok],
                suite_vars.get(tok),
                f"tokens.css 与 kb-suite-001-report.html 在 {tok} 不一致",
            )

    def test_a4_and_dingtalk_html_structure_and_security(self) -> None:
        import export_formats as ef  # noqa: PLC0415

        doc = copy.deepcopy(self.sample)
        doc["meta"]["title"] = '<script>alert("xss")</script> 正式测试'
        a4_html = ef.render_generic_a4_html(doc)
        dt_html = ef.render_generic_dingtalk_html(doc)

        self.assertIn("size: A4 portrait", a4_html)
        self.assertIn("评审签核栏", a4_html)
        self.assertNotIn('<script>alert("xss")</script>', a4_html)
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", a4_html)
        self.assertNotRegex(a4_html, r'<link[^>]+href=["\']https?://')

        self.assertIn("dt-capture", dt_html)
        self.assertIn("rgb(1, 254, 2)", dt_html)
        self.assertNotIn('<script>alert("xss")</script>', dt_html)
        self.assertNotRegex(dt_html, r'<script[^>]+src=["\']https?://')

        # 凭据红线仍阻断导出
        bad = copy.deepcopy(self.sample)
        bad["summary"]["headline"] = "Bearer abcdefghijklmnopqrstuvwxyz123456"
        with tempfile.TemporaryDirectory() as tmp:
            rc = rr.main([
                "--data", str(_write_json(Path(tmp) / "bad.json", bad)),
                "--a4-html", str(Path(tmp) / "a4.html"),
                "--dingtalk-html", str(Path(tmp) / "dt.html"),
            ])
            self.assertEqual(rc, 1)
            self.assertFalse((Path(tmp) / "a4.html").exists())
            self.assertFalse((Path(tmp) / "dt.html").exists())

    def test_export_browser_override_error_and_real_render(self) -> None:
        import os
        import export_formats as ef  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("KB_REPORT_BROWSER")
            os.environ["KB_REPORT_BROWSER"] = str(Path(tmp) / "nonexistent-chrome")
            try:
                rc = rr.main(["--sample", "--a4-pdf", str(Path(tmp) / "fail.pdf")])
                self.assertEqual(rc, 2)
            finally:
                if old is None:
                    os.environ.pop("KB_REPORT_BROWSER", None)
                else:
                    os.environ["KB_REPORT_BROWSER"] = old

            if ef.find_chromium_binary():
                pdf_out = Path(tmp) / "sample-a4.pdf"
                png_out = Path(tmp) / "sample-dingtalk.png"
                rc = rr.main(["--sample", "--a4-pdf", str(pdf_out), "--dingtalk-png", str(png_out)])
                self.assertEqual(rc, 0)
                self.assertTrue(pdf_out.read_bytes().startswith(b"%PDF-"))
                png_bytes = png_out.read_bytes()
                self.assertTrue(png_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
                import struct
                w, h = struct.unpack(">II", png_bytes[16:24])
                self.assertEqual(w, 1440)
                self.assertGreater(h, 400)
                self.assertLess(h, 3600)


def _write_json(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


if __name__ == "__main__":
    unittest.main()
