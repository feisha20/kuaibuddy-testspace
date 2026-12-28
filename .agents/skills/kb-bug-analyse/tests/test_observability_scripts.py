#!/usr/bin/env python3
"""kb-bug-analyse 观测脚本离线单元测试（全 Mock，不读本地凭据、不联网）。"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import local_config  # noqa: E402

with mock.patch.object(local_config, "load_local_config", side_effect=AssertionError("导入不得读取本机配置")):
    import elk_search  # noqa: E402
    import langfuse_fetch  # noqa: E402
    import runid_probe  # noqa: E402


FAKE_LF_CFG = {"url": "https://lf.invalid", "public_key": "pk-test", "secret_key": "sk-test"}
FAKE_ES_CFG = {"url": "https://es.invalid", "user": "u", "password": "p", "index": "kb_service_agent-*"}


def setUpModule():
    for target in ("local_config.load_local_config", "urllib.request.OpenerDirector.open"):
        guard = mock.patch(target, side_effect=AssertionError(f"离线测试禁止调用 {target}"))
        guard.start()
        unittest.addModuleCleanup(guard.stop)


class ConfigIsolationTests(unittest.TestCase):
    def test_cli_loads_config_only_after_argument_validation(self):
        class Loaded(Exception):
            pass

        for name, args in [
            ("runid_probe", ["--run-id", "run-1"]),
            ("langfuse_fetch", ["--run-id", "run-1", "--format", "summary"]),
            ("elk_search", ["--output-dir", "unused"]),
        ]:
            script = str(SCRIPTS_DIR / (name + ".py"))
            with self.subTest(name=name), contextlib.redirect_stdout(io.StringIO()):
                with mock.patch.object(local_config, "load_local_config", side_effect=Loaded) as loader:
                    with mock.patch.object(sys, "argv", [script, "--help"]), self.assertRaises(SystemExit) as help_exit:
                        runpy.run_path(script, run_name="__main__")
                    self.assertEqual(help_exit.exception.code, 0)
                    loader.assert_not_called()
                    with mock.patch.object(sys, "argv", [script, "--env", "test", *args]), self.assertRaises(Loaded):
                        runpy.run_path(script, run_name="__main__")
                    loader.assert_called_once_with()

    def test_runner_config_is_resolved_after_import_for_selected_group(self):
        with mock.patch.object(local_config.os, "environ", {"KB_LANGFUSE_TEST_URL": "https://lf.invalid"}):
            self.assertEqual(langfuse_fetch.LANGFUSE_CONFIG["test"]["url"], "https://lf.invalid")
            self.assertEqual(langfuse_fetch.LANGFUSE_CONFIG["prd"]["url"], "")
            self.assertEqual(elk_search.ES_CONFIG["test"]["url"], "")

    def test_bloc_group_supported_and_probe_explains_disabled_langfuse(self):
        with mock.patch.object(local_config.os, "environ", {"KB_ELK_BLOC_URL": "https://elk-bloc.invalid"}):
            self.assertEqual(elk_search.ES_CONFIG["bloc"]["url"], "https://elk-bloc.invalid")
            self.assertEqual(langfuse_fetch.LANGFUSE_CONFIG["bloc"]["url"], "")
        self.assertEqual(
            elk_search.build_parser().parse_args(["--env", "bloc", "--output-dir", "unused"]).env,
            "bloc",
        )
        self.assertEqual(
            langfuse_fetch.build_parser().parse_args(["--env", "bloc", "--run-id", "r1", "--format", "summary"]).env,
            "bloc",
        )
        err_buf = io.StringIO()
        with mock.patch.object(local_config.os, "environ", {}), \
                mock.patch.object(sys, "argv", ["runid_probe.py", "--env", "bloc", "--run-id", "r1"]), \
                contextlib.redirect_stderr(err_buf), \
                self.assertRaises(SystemExit) as ctx:
            runid_probe.main()
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("no-op tracer", err_buf.getvalue())


class LangfuseFetchTests(unittest.TestCase):
    def test_run_filter_and_expanded_trace_counts_are_distinct(self):
        hit = {"traceId": "tr", "id": "tool", "type": "TOOL", "startTime": "2026-11-28T00:00:03Z"}
        root = {"traceId": "tr", "id": "root", "type": "AGENT", "name": "invoke_agent",
                "startTime": "2026-11-28T00:00:00Z"}
        start = "2026-11-28T00:00:02Z"
        end = "2026-11-28T00:00:04Z"
        stdout = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            argv = ["langfuse_fetch.py", "--env", "test", "--run-id", "r", "--format", "all",
                    "--time-from", start, "--time-to", end, "--output-dir", tmp]
            with mock.patch.dict(langfuse_fetch.LANGFUSE_CONFIG, {"test": FAKE_LF_CFG}), \
                    mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(stdout), \
                    mock.patch.object(langfuse_fetch, "fetch_v4_observations",
                                      side_effect=[[hit], [root, hit]]) as fetch:
                self.assertEqual(langfuse_fetch.main(), 0)
            self.assertEqual(fetch.call_args_list[0].args[1]["fromStartTime"], start)
            self.assertEqual(fetch.call_args_list[1].args[1], {"traceId": "tr"})
            prefix = Path(tmp) / "langfuse_runId_r"
            summary = json.loads(Path(f"{prefix}_summary.json").read_text(encoding="utf-8"))
            trace = json.loads(Path(f"{prefix}_tr.json").read_text(encoding="utf-8"))
            expected = {"fromStartTime": start, "toStartTime": end, "matchedObservationCount": 1,
                        "traceObservationCount": 2, "summaryBasis": "expandedTrace"}
            self.assertEqual(summary["queryScope"], expected)
            self.assertEqual(summary["traces"][0]["queryScope"], expected)
            self.assertEqual(trace["summary"]["queryScope"], expected)
            self.assertEqual(trace["observations"], [root, hit])
            for text in [stdout.getvalue(), Path(f"{prefix}_tr.md").read_text(encoding="utf-8")]:
                self.assertIn("命中 1 条", text)
                self.assertIn("补全后 2 条", text)
                self.assertIn("08:00:02+08:00", text)
                self.assertNotIn(FAKE_LF_CFG["url"], text)

    def test_trace_expansion_must_contain_original_hits(self):
        opts = langfuse_fetch.build_parser().parse_args(["--env", "test", "--run-id", "r"])
        match = {"traceId": "tr", "id": "hit"}
        for full in ([], [{"traceId": "other", "id": "hit"}], [{"traceId": "tr", "id": "missing"}]):
            with self.subTest(full=full), mock.patch.object(langfuse_fetch, "fetch_v4_observations",
                                                            side_effect=[[match], full]):
                with self.assertRaisesRegex(langfuse_fetch.LangfuseQueryError, "补全结果"):
                    langfuse_fetch._build_run_id_groups(FAKE_LF_CFG, opts, None)

    def test_http_failure_can_be_caught_without_leaking_url_or_body(self):
        argv = ["langfuse_fetch.py", "--env", "test", "--run-id", "r", "--format", "summary"]
        output = io.StringIO()
        error = HTTPError(FAKE_LF_CFG["url"], 503, "sensitive", {}, io.BytesIO(b"sensitive"))
        with mock.patch.dict(langfuse_fetch.LANGFUSE_CONFIG, {"test": FAKE_LF_CFG}), \
                mock.patch.object(sys, "argv", argv), contextlib.redirect_stderr(output), \
                mock.patch.object(langfuse_fetch.OPENER, "open", side_effect=error):
            with self.assertRaisesRegex(RuntimeError, "503"):
                langfuse_fetch.fetch_v4_observations(FAKE_LF_CFG, {})
            self.assertEqual(langfuse_fetch.main(), 2)
        self.assertIn("HTTP 503", output.getvalue())
        self.assertNotIn(FAKE_LF_CFG["url"], output.getvalue())
        self.assertNotIn("sensitive", output.getvalue())

    def test_merge_fields_and_cache_rate(self) -> None:
        self.assertIsNone(langfuse_fetch.merge_fields())
        self.assertEqual(
            langfuse_fetch.merge_fields(include_usage=True),
            "core,basic,usage,model,time",
        )
        self.assertEqual(
            langfuse_fetch.merge_fields("core, metadata ,core", include_io=True),
            "core,metadata,basic,usage,model,time,io",
        )
        self.assertIsNone(langfuse_fetch.compute_cache_hit_rate(0, 0))
        self.assertEqual(langfuse_fetch.compute_cache_hit_rate(500, 9500), 95.0)

    def test_summarize_trace_usage_silent_tools_and_errors(self) -> None:
        obs = [
            {
                "id": "root-1",
                "traceId": "tr-1",
                "sessionId": "sess-1",
                "type": "AGENT",
                "name": "invoke_agent",
                "isRootObservation": True,
                "startTime": "2026-11-28T00:00:00Z",
                "endTime": "2026-11-28T00:00:10Z",
                "metadata": {"run_id": "run-1"},
            },
            {
                "id": "gen-1",
                "traceId": "tr-1",
                "sessionId": "sess-1",
                "type": "GENERATION",
                "name": "chat",
                "model": "kimi-k2.8-preview",
                "startTime": "2026-11-28T00:00:01Z",
                "endTime": "2026-11-28T00:00:03Z",
                "latency": 2.0,
                "timeToFirstToken": 0.4,
                "usageDetails": {"input": 1000, "input_cached_tokens": 9000, "output": 120},
            },
            {
                "id": "gen-2",
                "traceId": "tr-1",
                "sessionId": "sess-1",
                "type": "GENERATION",
                "name": "chat",
                "model": "kimi-k2.8-preview",
                "startTime": "2026-11-28T00:00:04Z",
                "endTime": "2026-11-28T00:00:05Z",
                "usageDetails": {"input": 0, "input_cached_tokens": 0, "output": 0},
                "level": "ERROR",
                "statusMessage": "cancelled",
            },
            {
                "id": "tool-1",
                "traceId": "tr-1",
                "sessionId": "sess-1",
                "type": "TOOL",
                "name": "load_skill_through_path",
                "startTime": "2026-11-28T00:00:03.5Z",
                "endTime": "2026-11-28T00:00:03.6Z",
                "latency": 0.1,
            },
        ]
        summary = langfuse_fetch.summarize_trace("tr-1", "sess-1", obs, run_id="run-1")
        self.assertTrue(summary["isMain"])
        self.assertTrue(summary["rootEnded"])
        self.assertEqual(summary["models"], ["kimi-k2.8-preview"])
        self.assertEqual(summary["totals"]["generationCount"], 2)
        self.assertEqual(summary["totals"]["validGenerationCount"], 1)
        self.assertEqual(summary["totals"]["overallCacheHitRate"], 90.0)
        self.assertEqual(summary["tools"]["counts"]["load_skill_through_path"], {"total": 1, "errors": 0})
        self.assertEqual(len(summary["errors"]), 1)
        self.assertEqual(summary["errors"][0]["id"], "gen-2")

    def test_extract_finish_reasons_nested_and_flat_metadata(self) -> None:
        nested_list = {"type": "GENERATION", "metadata": {"attributes": {"gen_ai.response.finish_reasons": ["length"]}}}
        nested_json = {"type": "GENERATION", "metadata": {"attributes": {"gen_ai.response.finish_reasons": '["stop"]'}}}
        flat_key = {"type": "GENERATION", "metadata": {"gen_ai.response.finish_reasons": ["length"]}}
        flat_str = {"type": "GENERATION", "metadata": {"finish_reason": "tool_calls"}}
        self.assertEqual(langfuse_fetch.extract_finish_reasons(nested_list), ["length"])
        self.assertEqual(langfuse_fetch.extract_finish_reasons(nested_json), ["stop"])
        self.assertEqual(langfuse_fetch.extract_finish_reasons(flat_key), ["length"])
        self.assertEqual(langfuse_fetch.extract_finish_reasons(flat_str), ["tool_calls"])
        self.assertEqual(langfuse_fetch.extract_finish_reasons({"type": "GENERATION"}), [])

        summary = langfuse_fetch.summarize_trace(
            "tr-fr", "s-1",
            [{"id": "g1", "type": "GENERATION", "startTime": "2026-12-24T00:00:00Z", "metadata": flat_key["metadata"]}],
        )
        self.assertEqual(summary["generations"][0]["finishReasons"], ["length"])
        self.assertIn("- 结束原因: length", langfuse_fetch.format_observation(flat_key))

    def test_run_by_run_id_wait_root_end_and_formats(self) -> None:
        incomplete_obs = [
            {
                "id": "root-1",
                "traceId": "tr-wait",
                "sessionId": "sess-wait",
                "type": "AGENT",
                "name": "invoke_agent",
                "isRootObservation": True,
                "startTime": "2026-11-28T00:00:00Z",
                "endTime": None,
            }
        ]
        complete_obs = [
            {
                **incomplete_obs[0],
                "endTime": "2026-11-28T00:00:05Z",
            },
            {
                "id": "gen-1",
                "traceId": "tr-wait",
                "sessionId": "sess-wait",
                "type": "GENERATION",
                "name": "chat",
                "model": "deepseek-v4-1-flash",
                "startTime": "2026-11-28T00:00:01Z",
                "endTime": "2026-11-28T00:00:04Z",
                "usageDetails": {"input": 200, "input_cached_tokens": 800, "output": 50},
            },
        ]
        calls = {"n": 0}

        def fake_fetch(_cfg, params):
            calls["n"] += 1
            self.assertEqual(params.get("fields"), "core,basic,usage,model,time")
            # First two calls (filter + traceId) are incomplete; next two are complete
            return incomplete_obs if calls["n"] <= 2 else complete_obs

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            opts = langfuse_fetch.build_parser().parse_args([
                "--env", "prd",
                "--run-id", "run-wait",
                "--include-usage",
                "--format", "all",
                "--wait-root-end", "2",
                "--poll-interval", "0.05",
                "--output-dir", str(out_dir),
            ])
            with mock.patch.object(langfuse_fetch, "fetch_v4_observations", side_effect=fake_fetch):
                with mock.patch.object(langfuse_fetch.time, "sleep", return_value=None):
                    rc = langfuse_fetch.run_by_run_id(FAKE_LF_CFG, opts, out_dir)
            self.assertEqual(rc, 0)
            self.assertGreaterEqual(calls["n"], 4)
            md_txt = (out_dir / "langfuse_runId_run-wait_tr-wait.md").read_text(encoding="utf-8")
            self.assertIn("cache_hit=80.00%", md_txt)
            json_doc = json.loads((out_dir / "langfuse_runId_run-wait_tr-wait.json").read_text(encoding="utf-8"))
            self.assertTrue(json_doc["summary"]["rootEnded"])
            sum_doc = json.loads((out_dir / "langfuse_runId_run-wait_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(sum_doc["mainCount"], 1)
            self.assertEqual(sum_doc["traces"][0]["totals"]["totalCached"], 800)

        # summary stdout mode without --output-dir
        opts_sum = langfuse_fetch.build_parser().parse_args([
            "--env", "test",
            "--run-id", "run-wait",
            "--include-usage",
            "--format", "summary",
        ])
        stdout_buf = io.StringIO()
        with mock.patch.object(langfuse_fetch, "fetch_v4_observations", return_value=complete_obs):
            with contextlib.redirect_stdout(stdout_buf):
                rc = langfuse_fetch.run_by_run_id(FAKE_LF_CFG, opts_sum, None)
        self.assertEqual(rc, 0)
        parsed = json.loads(stdout_buf.getvalue())
        self.assertEqual(parsed["traces"][0]["totals"]["overallCacheHitRate"], 80.0)


class ElkAndProbeTests(unittest.TestCase):
    def test_elk_build_query_exclude_and_format_line(self) -> None:
        q = elk_search.build_query(
            ["run-1"],
            "and",
            "2026-11-28T00:00:00Z",
            "2026-11-28T01:00:00Z",
            logger="cn.kst",
            level="WARN",
            exclude=["heartbeat", "ping"],
        )
        self.assertIn("must", q["bool"])
        self.assertEqual(
            q["bool"]["must_not"],
            [{"match_phrase": {"message": "heartbeat"}}, {"match_phrase": {"message": "ping"}}],
        )

        # Graceful formatting with/without optional host/level/logger fields
        self.assertEqual(
            elk_search.format_hit_line({"@timestamp": "2026-11-28T00:00:00Z", "message": "plain"}),
            "[2026-11-28T08:00:00+08:00] plain",
        )
        self.assertEqual(
            elk_search.format_hit_line({
                "@timestamp": "2026-11-28T00:00:00Z",
                "host": {"name": "node-a"},
                "loglevel": "WARN",
                "logger": "CommandExecutor",
                "message": "404",
            }),
            "[2026-11-28T08:00:00+08:00] [node-a] [WARN] [CommandExecutor] 404",
        )

    def test_elk_index_override_and_json_output(self) -> None:
        captured_urls = []

        def fake_es_search(cfg, body, index_override=None):
            captured_urls.append(index_override or cfg["index"])
            self.assertEqual(body["_source"], ["@timestamp", "message", "host", "logger", "loglevel"])
            return {
                "hits": {
                    "total": {"value": 1},
                    "hits": [
                        {
                            "_source": {
                                "@timestamp": "2026-11-28T00:00:00Z",
                                "host": {"name": "job-node-1"},
                                "loglevel": "INFO",
                                "logger": "ColdStore",
                                "message": "skip",
                            }
                        }
                    ],
                }
            }

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(elk_search.ES_CONFIG, {"prd": FAKE_ES_CFG}):
                with mock.patch.object(elk_search, "es_search", side_effect=fake_es_search):
                    argv = [
                        "elk_search.py",
                        "--env", "prd",
                        "--index", "kb_service_job-*",
                        "--keywords", "coldStore",
                        "--exclude", "noise",
                        "--format", "json",
                        "--output-dir", tmp,
                    ]
                    with mock.patch.object(sys, "argv", argv):
                        with contextlib.redirect_stdout(io.StringIO()):
                            rc = elk_search.main()
            self.assertEqual(rc, 0)
            self.assertEqual(captured_urls, ["kb_service_job-*"])
            md_txt = (Path(tmp) / "elk.md").read_text(encoding="utf-8")
            self.assertIn("- index: kb_service_job-*", md_txt)
            self.assertIn("[job-node-1] [INFO] [ColdStore] skip", md_txt)
            j_doc = json.loads((Path(tmp) / "elk.json").read_text(encoding="utf-8"))
            self.assertEqual(j_doc["hosts"], ["job-node-1"])
            self.assertEqual(j_doc["index"], "kb_service_job-*")

    def test_elk_multi_level_host_and_logback_logger_abbreviation(self) -> None:
        self.assertEqual(elk_search.expand_logger_patterns("io.agentscope"), ["io.agentscope*", "i.a.*"])
        self.assertEqual(
            elk_search.expand_logger_patterns("cn.kst.kuaibuddy.agent.config.tracing.RunDiagnostics"),
            ["cn.kst.kuaibuddy.agent.config.tracing.RunDiagnostics*", "c.k.k.a.c.t.*RunDiagnostics*"],
        )
        q = elk_search.build_query(
            None,
            "and",
            None,
            None,
            logger="io.agentscope",
            level="WARN,ERROR",
            host="node-a,node-b",
        )
        must = q["bool"]["must"]
        self.assertIn(
            {"bool": {"should": [{"wildcard": {"logger.keyword": "io.agentscope*"}}, {"wildcard": {"logger.keyword": "i.a.*"}}], "minimum_should_match": 1}},
            must,
        )
        self.assertIn(
            {"bool": {"should": [{"match_phrase": {"loglevel": "WARN"}}, {"match_phrase": {"loglevel": "ERROR"}}], "minimum_should_match": 1}},
            must,
        )
        self.assertIn(
            {"bool": {"should": [{"match_phrase": {"host.name": "node-a"}}, {"match_phrase": {"host.name": "node-b"}}], "minimum_should_match": 1}},
            must,
        )

    def test_elk_tag_output_and_stacktrace_summary(self) -> None:
        noisy_stack = (
            "[RunLifecycle] run 失败，threadId: t1, runId: r1\n"
            "java.lang.IllegalStateException: 模型连续返回空响应\n"
            "\tat io.agentscope.core.tracing.TracerRegistry$1.onComplete(TracerRegistry.java:120)\n"
            "\tat io.agentscope.core.tracing.telemetry.TelemetryTracer.runWithContext(TelemetryTracer.java:233)\n"
            "\tat cn.kst.kuaibuddy.agent.middleware.ModelOutputMiddleware.lambda$retryEmptyReasoning$1(ModelOutputMiddleware.java:69)"
        )
        hits = [
            {
                "_source": {
                    "@timestamp": "2026-12-01T09:46:02.740Z",
                    "host": {"name": "tkf-kuaibuddy-w001"},
                    "loglevel": "ERROR",
                    "logger": "c.k.k.agent.service.run.RunLifecycle",
                    "message": noisy_stack,
                }
            }
        ]
        summary = elk_search.summarize_diagnostic_hits(hits, limit=5)
        self.assertEqual(len(summary), 1)
        self.assertIn("[ERROR]", summary[0])
        self.assertIn("ModelOutputMiddleware.java:69", summary[0])
        self.assertNotIn("TracerRegistry", summary[0])

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(elk_search.ES_CONFIG, {"prd": FAKE_ES_CFG}):
                with mock.patch.object(elk_search, "fetch_logs", return_value=(hits, 1)):
                    out_buf = io.StringIO()
                    argv = [
                        "elk_search.py",
                        "--env", "prd",
                        "--host", "tkf-kuaibuddy-w001",
                        "--level", "WARN,ERROR",
                        "--tag", "warn",
                        "--format", "json",
                        "--output-dir", tmp,
                    ]
                    with mock.patch.object(sys, "argv", argv):
                        with contextlib.redirect_stdout(out_buf):
                            rc = elk_search.main()
                    self.assertEqual(rc, 0)
                    self.assertTrue((Path(tmp) / "elk_warn.md").exists())
                    j_doc = json.loads((Path(tmp) / "elk_warn.json").read_text(encoding="utf-8"))
                    self.assertEqual(j_doc["tag"], "warn")
                    self.assertEqual(j_doc["host"], "tkf-kuaibuddy-w001")
                    self.assertIn("ModelOutputMiddleware.java:69", out_buf.getvalue())

                    bad_argv = ["elk_search.py", "--env", "prd", "--tag", "../bad", "--output-dir", tmp]
                    with mock.patch.object(sys, "argv", bad_argv):
                        with contextlib.redirect_stderr(io.StringIO()):
                            with self.assertRaises(SystemExit) as ctx:
                                elk_search.main()
                            self.assertEqual(ctx.exception.code, 2)

    def test_runid_and_session_probe_report_only_queried_group(self):
        for flag in ("--run-id", "--session-id"):
            for outcome, code, label in [
                (SystemExit(1), 2, "查询失败"),
                (TimeoutError(), 2, "查询失败"),
                ({"error": "denied"}, 2, "查询失败"),
                ({"data": []}, 1, "未命中"),
                ({"data": [{"traceId": "tr-1", "endTime": None}]}, 0, "观测组 test 命中"),
            ]:
                output = io.StringIO()
                argv = ["runid_probe.py", "--env", "test", flag, "id-1"]
                with self.subTest(flag=flag, outcome=outcome), contextlib.redirect_stdout(output), \
                        contextlib.redirect_stderr(io.StringIO()), \
                        mock.patch.object(sys, "argv", argv), \
                        mock.patch.dict(runid_probe.LANGFUSE_CONFIG, {"test": FAKE_LF_CFG}), \
                        mock.patch.object(langfuse_fetch, "api_get", side_effect=[outcome]) as get:
                    self.assertEqual(runid_probe.main(), code)
                    self.assertEqual(get.call_count, 1)
                    self.assertEqual(get.call_args.args[0], FAKE_LF_CFG)
                    text = output.getvalue()
                    self.assertIn(label, text)
                    self.assertIn("观测组 test", text)
                    self.assertNotIn("所有环境", text)
                    if code == 2:
                        self.assertNotIn("未命中", text)

    def test_probe_incomplete_pagination_is_failure(self):
        page = {"data": [{"traceId": "tr-1"}], "meta": {"cursor": "repeat"}}
        with contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.dict(runid_probe.LANGFUSE_CONFIG, {"test": FAKE_LF_CFG}), \
                mock.patch.object(langfuse_fetch, "api_get", return_value=page) as get:
            result = runid_probe.probe_env_by_run_id("test", "run-1")
        self.assertFalse(result["reachable"])
        self.assertEqual(get.call_count, 2)

    def test_runid_probe_prd_prints_k010_reminder(self) -> None:
        hit_result = {
            "reachable": True,
            "hit": True,
            "count": 1,
            "traces": [
                {
                    "id": "tr-1",
                    "name": "invoke_agent",
                    "sessionId": "sess-1",
                    "timestamp": "2026-11-28T00:00:00Z",
                    "endTime": "2026-11-28T00:00:05Z",
                    "observations": 3,
                    "main": True,
                }
            ],
        }
        buf = io.StringIO()
        with mock.patch.dict(runid_probe.LANGFUSE_CONFIG, {"prd": FAKE_LF_CFG}):
            with mock.patch.object(runid_probe, "probe_env_by_run_id", return_value=hit_result):
                argv = ["runid_probe.py", "--env", "prd", "--run-id", "run-123"]
                with mock.patch.object(sys, "argv", argv):
                    with contextlib.redirect_stdout(buf):
                        rc = runid_probe.main()
        self.assertEqual(rc, 0)
        self.assertIn("K-010", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
