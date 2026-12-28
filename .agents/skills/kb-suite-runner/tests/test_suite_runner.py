#!/usr/bin/env python3
"""KB-SUITE-001 执行引擎、Nacos YAML 解析与报告聚合的纯离线单元测试。"""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
if str(SKILL_DIR / "tests") not in sys.path:
    sys.path.insert(0, str(SKILL_DIR / "tests"))

import render_suite_report as rsr  # noqa: E402
import run_suite  # noqa: E402
import suite_helper  # noqa: E402
from test_core_cleanup import sample_case03, sample_case04  # noqa: E402
from runner import (  # noqa: E402
    ALL_CASE_IDS,
    evaluate_case01,
    evaluate_case02,
    evaluate_case03,
    evaluate_case04,
    evaluate_case05,
    evaluate_case06,
    evaluate_case07,
    evaluate_case08,
    evaluate_case09,
    evaluate_case10,
    parse_env_config_yaml,
    parse_yaml_lite,
)


SAMPLE_PREPROD_YAML = """
kuaibuddy:
  model:
    definitions:
      deepseek-v4-1-flash-zimao:
        context-window-size: 1048576
      MiniMax-M3:
        context-window-size: 1000000
    defaults:
      main:
        candidates:
          - deepseek-v4-1-flash-zimao
      fallback:
        candidates: [MiniMax-M3]
      text-to-image:
        candidates:
          - gpt-image-26-sunburst
          - gemini-3-pro-image
      vision:
        candidates:
          - MiniMax-M3
      followup:
        model: MiniMax-M3
  agent:
    compaction:
      trigger-tokens: 400000
      trigger-messages: 0
    tools:
      read-file:
        max-chars: 64000
"""


class SuiteRunnerTest(unittest.TestCase):
    def test_parse_yaml_lite_and_env_config_preprod(self) -> None:
        tree = parse_yaml_lite(SAMPLE_PREPROD_YAML)
        self.assertEqual(tree["kuaibuddy"]["agent"]["compaction"]["trigger-tokens"], 400000)

        env_cfg, meta = parse_env_config_yaml(SAMPLE_PREPROD_YAML, env_name="preprod")
        self.assertEqual(env_cfg["source"], "Nacos service-agent.yaml (preprod)")
        self.assertIn("deepseek-v4-1-flash-zimao (1,048,576)", env_cfg["primaryModel"])
        self.assertIn("MiniMax-M3 (1,000,000)", env_cfg["fallbackModel"])
        self.assertIn("gpt-image-26-sunburst / gemini-3-pro-image", env_cfg["imageGenModel"])
        self.assertEqual(env_cfg["visionFollowupModel"], "MiniMax-M3 (vision) / MiniMax-M3 (followup)")
        self.assertEqual(env_cfg["compactionThreshold"], "400,000 tokens · trigger-messages=0")
        self.assertEqual(meta["compactionTriggerTokens"], 400000)
        self.assertEqual(meta["compactionTriggerMessages"], 0)

    def test_parse_env_config_defaults_when_compaction_omitted(self) -> None:
        minimal_yaml = "model:\n  defaults:\n    main:\n      candidates: [qwen-plus]\n"
        env_cfg, meta = parse_env_config_yaml(minimal_yaml, env_name="test")
        self.assertEqual(env_cfg["primaryModel"], "qwen-plus")
        self.assertEqual(meta["compactionTriggerTokens"], 240000)
        self.assertIn("240,000 tokens", env_cfg["compactionThreshold"])

    def test_resolve_case_list_and_stage_planning_isolates_case08(self) -> None:
        self.assertEqual(run_suite.resolve_case_list(["case-1, CASE-08 ,CASE-1"], False), ["CASE-01", "CASE-08"])
        self.assertEqual(run_suite.resolve_case_list(None, True), ALL_CASE_IDS)
        with self.assertRaises(ValueError):
            run_suite.resolve_case_list(["CASE-99"], False)

        serial = run_suite.plan_execution_stages(ALL_CASE_IDS, parallel=False)
        self.assertEqual(len(serial), 1)
        self.assertEqual(serial[0]["mode"], "serial")

        stages = run_suite.plan_execution_stages(ALL_CASE_IDS, parallel=True)
        self.assertEqual(len(stages), 3)
        self.assertEqual(stages[0]["mode"], "parallel_lanes")
        stage1_cases = [c for lane in stages[0]["lanes"] for c in lane["cases"]]
        for isolated in ("CASE-03", "CASE-05", "CASE-06", "CASE-08", "CASE-09"):
            self.assertNotIn(isolated, stage1_cases)
        self.assertEqual(len(stage1_cases), 5)
        self.assertEqual(stages[1]["mode"], "serial_state_mutating")
        self.assertEqual(stages[1]["lanes"][0]["cases"], ["CASE-03", "CASE-05", "CASE-06", "CASE-09"])
        self.assertEqual(stages[2]["mode"], "serial_exclusive")
        self.assertEqual(stages[2]["lanes"][0]["cases"], ["CASE-08"])

        c01_c05 = run_suite.plan_execution_stages(["CASE-01", "CASE-05"], parallel=True)
        self.assertEqual(len(c01_c05), 2)
        self.assertEqual([c for lane in c01_c05[0]["lanes"] for c in lane["cases"]], ["CASE-01"])
        self.assertEqual(c01_c05[1]["lanes"][0]["cases"], ["CASE-05"])

    def test_prod_guard_and_dry_run_cli(self) -> None:
        err_buf = io.StringIO()
        old_err = sys.stderr
        try:
            sys.stderr = err_buf
            rc = run_suite.main(["--env", "prod", "--all", "--dry-run"])
        finally:
            sys.stderr = old_err
        self.assertEqual(rc, 2)
        self.assertIn("--confirm-prod", err_buf.getvalue())

        with tempfile.TemporaryDirectory() as tmp:
            ypath = Path(tmp) / "service-agent.yaml"
            ypath.write_text(SAMPLE_PREPROD_YAML, encoding="utf-8")
            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc = run_suite.main(
                    [
                        "--env",
                        "preprod",
                        "--all",
                        "--parallel",
                        "--nacos-yaml",
                        str(ypath),
                        "--dry-run",
                    ]
                )
            self.assertEqual(rc, 0)
            preview = json.loads(out_buf.getvalue())
            self.assertTrue(preview["dryRun"])
            self.assertEqual(preview["compactionTriggerTokens"], 400000)
            self.assertEqual(preview["stages"][-1]["lanes"][0]["cases"], ["CASE-08"])

        bloc_buf = io.StringIO()
        with redirect_stdout(bloc_buf):
            rc_bloc = run_suite.main(["--env", "bloc", "--cases", "CASE-01", "--dry-run"])
        self.assertEqual(rc_bloc, 0)
        bloc_preview = json.loads(bloc_buf.getvalue())
        self.assertEqual(bloc_preview["env"], "bloc")
        self.assertEqual(bloc_preview["envFile"], ".env.bloc")
        self.assertEqual(bloc_preview["langfuseEnv"], "bloc")

    def _sample_passed_cases(self) -> list[dict]:
        c01 = evaluate_case01(
            {
                "startedAt": "2026-11-28 09:00:00 +08:00",
                "durationMs": 5000,
                "threadId": "t01",
                "totalPoints": 1.2,
                "turns": [
                    {"ok": True, "runId": "r1", "lfTools": [{"name": "load_skill_through_path"}], "generations": [{"hit_rate": 90.0, "cached": 1000}]},
                    {"ok": True, "runId": "r2", "lfTools": [{"name": "execute"}], "generations": [{"hit_rate": 97.1, "cached": 2000}]},
                    {"ok": True, "runId": "r3", "lfTools": [], "generations": [{"hit_rate": 96.5, "cached": 3000}]},
                    {"ok": True, "runId": "r4", "lfTools": [{"name": "execute"}], "generations": [{"hit_rate": 97.5, "cached": 4000}]},
                    {"ok": True, "runId": "r5", "lfTools": [], "generations": [{"hit_rate": 96.8, "cached": 5000}]},
                ],
            }
        )
        c02 = evaluate_case02(
            {
                "startedAt": "2026-11-28 09:00:00 +08:00",
                "durationMs": 8000,
                "threadId": "t02",
                "totalPoints": 20.0,
                "triggerTokens": 400000,
                "triggerMessages": 0,
                "estBase": 24000,
                "compactedBatch": 19,
                "peakTotalInAtCompaction": 502000,
                "turns": [
                    {"type": "pad-18", "runId": "rp18", "estHist": 399000},
                    {"type": "pad-19", "runId": "rp19", "estHist": 26000, "generations": [{"total_in": 52000}]},
                ],
                "verifyA": {"ok": True, "runId": "rva", "answer": "CUST-20261125 / ORD-998877 / 3480.00元", "generations": [{"total_in": 30000}]},
                "verifyB": {"ok": True, "runId": "rvb", "answer": "完成压缩验证", "generations": [{"hit_rate": 99.1}]},
            }
        )
        c03, c04 = sample_case03(), sample_case04()
        c05 = evaluate_case05(
            {
                "startedAt": "2026-11-28 09:00:00 +08:00",
                "durationMs": 5000,
                "totalPoints": 3.0,
                "step0_ssrf": {"code": 8004},
                "step0_urlSecret": {"code": 8004},
                "step1_test": {"code": 8},
                "step1_save": {"code": 8, "id": 17},
                "step1_listItem": {"toolSyncStatus": "SUCCESS", "tools": ["add", "echo", "fail"]},
                "step2_turn1": {"ok": True, "threadId": "t5a", "runId": "r51", "whoamiInGenInput": False, "answer": "6912 KB-SUITE-CASE05-8848", "lfTools": [{"name": "personal_mcp_1__add"}, {"name": "personal_mcp_1__echo"}]},
                "step3_turn2": {"ok": True, "threadId": "t5a", "runId": "r52", "lfTools": [{"name": "personal_mcp_1__fail"}], "generations": [{"hit_rate": 98.5}]},
                "step4_turn3": {"disableCode": 8, "ok": True, "threadId": "t5b", "runId": "r53", "hasDisabledNotice": True, "prefixToolsCalled": [], "answer": "连接器已停用，不可用。"},
                "step5_cleanup": {"targetAbsent": True, "existingIntact": True},
            }
        )
        c06_base = {
            "startedAt": "2026-11-28 09:00:00 +08:00",
            "durationMs": 6000,
            "taskId": 586, "ownershipVerified": True,
            "totalPoints": 2.0,
            "turn1": {"ok": True, "verified": True, "threadId": "t06", "runId": "r61", "tools": ["create_schedule", "list_schedules"]},
            "turn2": {"ok": True, "verified": True, "runId": "r62", "tools": ["update_schedule_info", "pause_schedule", "list_schedules", "resume_schedule"]},
            "turn3": {"ok": True, "verified": True, "runId": "r63", "tools": ["update_schedule_frequency"]},
            "turn4": {"ok": True, "verified": True, "runId": "r64", "tools": ["delete_schedule", "list_schedules"]},
            "step4": {"cronTriggered": True, "execStatus": "success", "schedThreadId": "sched_abc", "answerMatched": True, "hasMemoryIndex": False, "mountedScheduleTools": [], "mountedMemoryTools": []},
            "cleanup": {"absentAfter": True, "baselineIntact": True},
        }
        c06 = evaluate_case06(c06_base)
        c06_ro = evaluate_case06({
            **c06_base,
            "step4": {**c06_base["step4"], "hasMemoryIndex": True, "mountedMemoryTools": ["memory_read"]},
        })
        self.assertEqual(c06_ro["status"], "passed")
        c06_wr = evaluate_case06({
            **c06_base,
            "step4": {**c06_base["step4"], "mountedMemoryTools": ["memory_read", "memory_save"]},
        })
        self.assertEqual(c06_wr["status"], "failed")
        c07 = evaluate_case07(
            {
                "startedAt": "2026-11-28 09:00:00 +08:00",
                "durationMs": 5000,
                "threadId": "t07",
                "totalPoints": 4.0,
                "turn1": {"ok": True, "runId": "r71", "toolNames": ["todo_write", "web_fetch", "write_file", "edit_file", "list_files", "glob_files", "grep_files"], "webSearchInGenInput": False, "answer": "Example Domain DONE-2002 info.txt"},
                "turn2": {"ok": True, "runId": "r72", "answer": "已卸载至 large_tool_results/，timeout 超过上限 570", "lfTools": [{"name": "execute", "output": "EVICT-HEAD-8848 large_tool_results/out.txt"}, {"name": "execute", "output": "命令未启动：超过上限 570 秒"}], "generations": [{"hit_rate": 97.1}]},
                "turn3": {"ok": True, "runId": "r73", "lfTools": [{"name": "list_files"}]},
            }
        )
        c08 = evaluate_case08(
            {
                "startedAt": "2026-11-28 09:00:00 +08:00",
                "durationMs": 7000,
                "threadId": "t08",
                "step1": {"run1": "r81", "run4006": "r8x", "threadInActiveDuring": True, "concErrors": [{"code": 4006}], "observeReplayedStarted": True, "observeFinished": True, "observeAnswer": "CASE08-OBSERVE-OK-8848", "threadInActiveAfter": False},
                "step2": {"run2": "r82", "cancelCode": 8, "hasCancelled": True, "hasRunFinished": False, "sseToolStarts": ["execute"], "threadInActiveAfter": False},
                "step3": {"run3": "r83", "finished": True, "errors": [], "toolOut": "ABSENT", "answer": "未生成且会话正常"},
                "step4_reconcile": {
                    "balanceDelta": "0.51",
                    "todayConsumedDelta": "0.51",
                    "perRun": {
                        "RUN_1": {"consumeCount": 1, "consumePoints": "0.17", "lfGenerations": [{"hit_rate": 99.0}]},
                        "RUN_2": {"consumeCount": 1, "consumePoints": "0.10", "lfGenerations": []},
                        "RUN_3": {"consumeCount": 1, "consumePoints": "0.24", "lfGenerations": []},
                        "RUN_4006": {"consumeCount": 0, "deductCount": 0, "lfObsCount": 0},
                    },
                },
            }
        )
        c09 = evaluate_case09(
            {
                "startedAt": "2026-11-28 09:00:00 +08:00",
                "durationMs": 5000,
                "skillName": "kb-suite-09-abc",
                "totalPoints": 3.0,
                "step0": {"badTxtCode": 4102, "globalSkill": "sys-demo", "globalDupCode": 4104},
                "step1": {"ok": True, "threadId": "t9a", "runId": "r91", "skillId": 12, "foundInUserList": True, "visibleInRuntime": True, "v1ZipOk": True, "lfTools": [{"name": "query_skill", "input": "sys-demo", "output": "Skill 不存在", "level": "ERROR"}]},
                "step2": {"ok": True, "threadId": "t9b", "runId": "r92", "answer": "KB-CASE09-SKILL-V1-8848", "lfTools": [{"name": "load_skill_through_path", "input": "kb-suite-09-abc_import"}]},
                "step3": {"ok": True, "runId": "r93", "sameId": True, "descUpdated": True, "v2ZipOk": True},
                "step4": {"disableOk": True, "enableOk": True},
                "cleanup": {"removedOk": True, "baselineIntact": True},
            }
        )
        c10 = evaluate_case10(
            {
                "startedAt": "2026-11-28 09:00:00 +08:00",
                "durationMs": 6000,
                "totalPoints": 124.5,
                "step1": {"ok": True, "threadId": "t10", "runId": "r101", "points": 62.1, "lfTools": ["text_to_image"], "http1Status": 200, "http1Bytes": 102400, "http1Head": "89504e470d0a1a0a", "deductCount": 2},
                "step2": {"ok": True, "runId": "r102", "points": 62.4, "lfTools": ["image_to_image", "list_attachments"], "i2iInputHasUrl1": True, "http2Status": 200, "http2Bytes": 120000, "http2Head": "89504e470d0a1a0a", "libCount": 2, "deductCount": 2},
                "step3_cleanup": {"deleted": [{"attachmentId": "1"}, {"attachmentId": "2"}], "remainingCount": 0, "recheck404": [404, 404]},
            }
        )
        return [c01, c02, c03, c04, c05, c06, c07, c08, c09, c10]

    def test_all_evaluators_pass_fail_blocked_branches(self) -> None:
        passed_cases = self._sample_passed_cases()
        for c in passed_cases:
            self.assertEqual(c["status"], "passed", f"{c['id']} 预期 passed，实际 {c}")

        # 失败分支抽检（含 CASE-04 常见识图失败）
        self.assertEqual(
            evaluate_case04(
                {
                    "threadId": "t04",
                    "turn1": {"ok": True, "runId": "r1", "hasAgentSpawn": False, "lfTools": [{"name": "save_to_library"}, {"name": "save_to_library"}]},
                    "turn2": {"ok": True, "runId": "r2", "answer": "模型未返回内容", "lfTools": [{"name": "analyze_image", "level": "ERROR", "output": "识图模型未返回内容"}]},
                    "libraryItems": [{"_downloadStatus": 200, "_downloadBytes": 100}, {"_downloadStatus": 200, "_downloadBytes": 50}],
                    "cleanup": [{"attachmentId": "1"}],
                    "libraryAfter": {"data": []},
                }
            )["status"],
            "failed",
        )
        self.assertEqual(evaluate_case01({"turns": []})["status"], "failed")
        self.assertEqual(evaluate_case02({"turns": [], "compactedBatch": None})["status"], "failed")
        self.assertEqual(evaluate_case03({"turns": []})["status"], "failed")
        self.assertEqual(evaluate_case05({})["status"], "failed")
        self.assertEqual(evaluate_case07({})["status"], "failed")
        self.assertEqual(evaluate_case09({})["status"], "failed")

        # 阻塞分支抽检（CASE-06 / CASE-08 / CASE-10）
        self.assertEqual(
            evaluate_case06(
                {
                    "taskId": 101, "ownershipVerified": True,
                    "turn1": {"ok": True, "verified": True, "tools": ["create_schedule", "list_schedules"]},
                    "turn2": {"ok": True, "verified": True, "tools": ["update_schedule_info", "pause_schedule", "list_schedules", "resume_schedule"]},
                    "turn3": {"ok": True, "verified": True, "tools": ["update_schedule_frequency"]},
                    "turn4": {"ok": True, "verified": True, "tools": ["delete_schedule", "list_schedules"]},
                    "step4": {"cronTriggered": False},
                    "cleanup": {"absentAfter": True, "baselineIntact": True},
                }
            )["status"],
            "blocked",
        )
        self.assertEqual(evaluate_case08({"blockedReason": "余额 <= 10"})["status"], "blocked")
        self.assertEqual(evaluate_case10({"blockedReason": "余额 <= 150"})["status"], "blocked")

    def test_case08_leak_detection_ignores_quoted_command_text(self) -> None:
        from runner.cases_platform import _detect_case08_leak

        quoted_ans = (
            "实际执行 `python3 -c \"import os; print('ABSENT' if not os.path.exists('x') else 'LEAKED')\"`，"
            "输出为 `ABSENT`。未生成且会话正常。"
        )
        self.assertFalse(_detect_case08_leak("Exit code: 0\n\nABSENT\n", quoted_ans))
        self.assertTrue(_detect_case08_leak("Exit code: 0\n\nLEAKED\n", "检测到残留"))
        self.assertFalse(_detect_case08_leak("", quoted_ans))
        self.assertTrue(_detect_case08_leak("", "检查结果为 LEAKED，文件已生成"))

        leaked_eval = evaluate_case08(
            {
                "startedAt": "2026-12-09 18:00:00 +08:00",
                "durationMs": 5000,
                "threadId": "t08_leak",
                "leakedCleanupTriggered": True,
                "step1": {"run1": "r81", "run4006": "r8x", "threadInActiveDuring": True, "concErrors": [{"code": 4006}], "observeReplayedStarted": True, "observeFinished": True, "observeAnswer": "CASE08-OBSERVE-OK-8848", "threadInActiveAfter": False},
                "step2": {"run2": "r82", "cancelCode": 8, "hasCancelled": True, "hasRunFinished": False, "sseToolStarts": ["运行命令"], "threadInActiveAfter": False},
                "step3": {"run3": "r83", "finished": True, "errors": [], "toolOut": "ABSENT", "answer": "未生成且会话正常"},
                "step4_reconcile": {
                    "balanceDelta": "0.51",
                    "todayConsumedDelta": "0.51",
                    "perRun": {
                        "RUN_1": {"consumeCount": 1, "consumePoints": "0.17", "lfGenerations": []},
                        "RUN_2": {"consumeCount": 1, "consumePoints": "0.10", "lfGenerations": []},
                        "RUN_3": {"consumeCount": 1, "consumePoints": "0.24", "lfGenerations": []},
                        "RUN_4006": {"consumeCount": 0, "deductCount": 0, "lfObsCount": 0},
                    },
                },
            }
        )
        self.assertEqual(leaked_eval["status"], "failed")
        self.assertIn("残留测试文件", leaked_eval["summary"])

    def test_build_report_payload_passes_all_quality_gates(self) -> None:
        env_cfg, meta = parse_env_config_yaml(SAMPLE_PREPROD_YAML, env_name="preprod")
        cases = self._sample_passed_cases()
        payload = run_suite.build_report_payload(
            meta_info={
                "taskId": "TASK-005",
                "runId": "20261128T010000Z-核心能力跨环境回归-abc123",
                "env": "preprod",
                "langfuseEnv": "prd",
                "startedAt": "2026-11-28 09:00:00 +08:00",
                "finishedAt": "2026-11-28 09:10:00 +08:00",
                "gitCommit": "de623e631230391930f6d36cf296bf9f77e96860",
                "worktreeDirty": False,
            },
            cases=cases,
            env_config=env_cfg,
            model_summary=meta["modelSummary"],
            points_before=1000.0,
            points_after=839.0,
        )
        catalog = rsr.parse_suite_catalog(rsr.DEFAULT_SUITE)
        rsr.validate_payload(payload, "runner-output", catalog=catalog)
        gate_errors = suite_helper.run_quality_gates(payload, "runner-output", rsr, catalog=catalog)
        self.assertEqual(gate_errors, [], f"门禁检查应全通过，实际错误：{gate_errors}")

    def test_case05_external_mcp_unavailable_is_blocked_with_clean_cleanup(self) -> None:
        blocked = evaluate_case05(
            {
                "startedAt": "2026-12-24 18:24:11 +08:00",
                "durationMs": 1200,
                "step0_ssrf": {"code": 8004},
                "step0_urlSecret": {"code": 8004},
                "step1_test": {"code": 8009, "draftId": None},
                "blockedReason": "外部测试 MCP 端点不可达或超时（code=8009），SSRF/凭据 8004 拦截已通过，后续步骤未执行。",
                "step5_cleanup": {"attempted": False},
            }
        )
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(blocked["cleanup"]["status"], "not_needed")
        self.assertEqual([s["status"] for s in blocked["steps"]], ["blocked", "not_run", "not_run"])

        # 未创建临时连接器时的其他失败也不应误标清理失败
        pre_save_fail = evaluate_case05(
            {
                "step0_ssrf": {"code": 8004},
                "step0_urlSecret": {"code": 8004},
                "step1_test": {"code": 9001},
                "error": "RuntimeError",
                "step5_cleanup": {"attempted": False},
            }
        )
        self.assertEqual(pre_save_fail["status"], "failed")
        self.assertEqual(pre_save_fail["cleanup"]["status"], "not_needed")

    def test_case01_prefix_hash_diagnostics(self) -> None:
        base_turns = [
            {"ok": True, "runId": f"r{i}", "lfTools": [{"name": "load_skill_through_path"}] if i == 1 else [],
             "generations": [{"hit_rate": 59.67 if i == 3 else 98.0, "cached": 1000 * i}],
             "model": "deepseek-v4-1-flash", "sysHash": "aaaa1111bbbb", "toolsHash": "cccc2222dddd", "snapshotHash": "eeee3333ffff"}
            for i in range(1, 6)
        ]
        evicted = evaluate_case01({"turns": base_turns})
        self.assertEqual(evicted["status"], "failed")
        self.assertIn("均未变更", evicted["summary"])

        mutated = [dict(t) for t in base_turns]
        mutated[2]["toolsHash"] = "999988887777"
        drifted = evaluate_case01({"turns": mutated})
        self.assertEqual(drifted["status"], "failed")
        self.assertIn("Turn2→Turn3(tools)", drifted["summary"])

    def test_model_config_override_and_observed_model_backfill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "managed.json"
            cfg_path.write_text(
                json.dumps({"primaryModel": "deepseek-v4-1-flash (受管)", "fallbackModel": "kimi-k2.8-preview"}),
                encoding="utf-8",
            )
            env_cfg = {"source": "Nacos (preprod)", "primaryModel": "未采集", "fallbackModel": "未采集"}
            meta = {"modelSummary": "未采集"}
            run_suite._apply_model_config_override(env_cfg, meta, cfg_path)
            self.assertEqual(env_cfg["primaryModel"], "deepseek-v4-1-flash (受管)")
            self.assertEqual(env_cfg["fallbackModel"], "kimi-k2.8-preview")

            # 未传 JSON 时从 Langfuse 观测文件自动回补主模型
            run_dir = root / "run1"
            lf_dir = run_dir / "artifacts" / "case01" / "turn-1"
            lf_dir.mkdir(parents=True)
            (lf_dir / "langfuse.json").write_text(
                json.dumps({"raw": [{"type": "GENERATION", "model": "deepseek-v4-1-flash"}]}),
                encoding="utf-8",
            )
            env_cfg2 = {"source": "Nacos (preprod)", "primaryModel": "未采集"}
            meta2 = {"modelSummary": "备 MiniMax-M3"}
            run_suite._backfill_observed_models(run_dir, env_cfg2, meta2)
            self.assertEqual(env_cfg2["primaryModel"], "deepseek-v4-1-flash（观测回补）")
            self.assertIn("主 deepseek-v4-1-flash", meta2["modelSummary"])


if __name__ == "__main__":
    unittest.main()
