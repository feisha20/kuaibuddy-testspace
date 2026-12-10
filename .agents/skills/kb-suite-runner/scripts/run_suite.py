#!/usr/bin/env python3
"""KB-SUITE-001 统一跨环境参数化执行入口。

支持：
- 多环境目标（test / preprod / prod），其中 --env prod 强制要求 --confirm-prod
- 全部或局部 CASE 调度（--all 或 --cases CASE-01,CASE-03）
- 并行阶段调度（--parallel 时非排他组并发、CASE-08 独立串行收尾防余额污染）
- Nacos service-agent.yaml 自动解析（--nacos-yaml），提取 envConfig 6 项与压缩阈值
- 无网络/无副作用 --dry-run 执行计划预览
- 自动产生成品报告 JSON 并调用 suite_helper.py check-and-render 校验渲染

用法示例：
  python3 .agents/skills/kb-suite-runner/scripts/run_suite.py --env preprod --all --parallel --dry-run
  python3 .agents/skills/kb-suite-runner/scripts/run_suite.py --env test --cases CASE-01,CASE-03 --summary 测试环境核心对话验证
  python3 .agents/skills/kb-suite-runner/scripts/run_suite.py --env preprod --all --nacos-yaml .runtime/.../service-agent.yaml
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
ROOT = Path(__file__).resolve().parents[4]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from runner import (  # noqa: E402
    ALL_CASE_IDS,
    ENV_TO_LANGFUSE,
    RunnerContext,
    load_env_config_from_yaml_file,
    now_local_str,
    run_case01,
    run_case02,
    run_case03,
    run_case04,
    run_case05,
    run_case06,
    run_case07,
    run_case08,
    run_case09,
    run_case10,
)

SUITE_HELPER = SCRIPT_DIR / "suite_helper.py"
CLEANUP_SEVERITY = {"failed": 4, "partial": 3, "unknown": 2, "passed": 1, "not_needed": 0}

PARALLEL_LANES: list[tuple[str, list[str]]] = [
    ("lane_core", ["CASE-01", "CASE-07"]),
    ("lane_compaction", ["CASE-02"]),
    ("lane_async_media", ["CASE-04", "CASE-06", "CASE-10"]),
]
GLOBAL_STATE_SERIAL_CASES = ["CASE-03", "CASE-05", "CASE-09"]
EXCLUSIVE_SERIAL_CASES = ["CASE-08"]

CASE_RUNNERS: dict[str, Callable[[RunnerContext], dict[str, Any]]] = {
    "CASE-01": run_case01,
    "CASE-02": run_case02,
    "CASE-03": run_case03,
    "CASE-04": run_case04,
    "CASE-05": run_case05,
    "CASE-06": run_case06,
    "CASE-07": run_case07,
    "CASE-08": run_case08,
    "CASE-09": run_case09,
    "CASE-10": run_case10,
}


def case_sort_key(case_id: str) -> tuple[int, str]:
    m = re.match(r"^CASE-(\d+)$", str(case_id))
    return (int(m.group(1)) if m else 10**9, str(case_id))


def normalize_case_id(token: str) -> str:
    """将用户输入标准化为 CASE-XX（支持 CASE-1 或 case-01）。"""
    raw = token.strip().upper()
    m = re.fullmatch(r"CASE-(\d+)", raw)
    if not m:
        raise ValueError(f"无效用例编号 {token!r}（仅允许 CASE-01 ~ CASE-10）")
    num = int(m.group(1))
    cid = f"CASE-{num:02d}"
    if cid not in CASE_RUNNERS:
        raise ValueError(f"未知用例编号 {cid}（允许范围：CASE-01 ~ CASE-10）")
    return cid


def resolve_case_list(cases_args: list[str] | None, select_all: bool) -> list[str]:
    """解析并去重排序待执行用例列表。"""
    if select_all:
        return list(ALL_CASE_IDS)
    if not cases_args:
        raise ValueError("必须指定 --all 或 --cases CASE-xx")
    selected: list[str] = []
    seen: set[str] = set()
    for arg in cases_args:
        for part in re.split(r"[\s,]+", arg.strip()):
            if not part:
                continue
            cid = normalize_case_id(part)
            if cid not in seen:
                seen.add(cid)
                selected.append(cid)
    if not selected:
        raise ValueError("未解析到有效用例编号")
    return sorted(selected, key=case_sort_key)


def plan_execution_stages(selected_cases: list[str], parallel: bool) -> list[dict[str, Any]]:
    """生成执行阶段计划；--parallel 时非全局变更组并发、全局状态变更组串行隔离、CASE-08 独占收尾。"""
    selected_set = set(selected_cases)
    if not parallel:
        return [
            {
                "stage": 1,
                "mode": "serial",
                "reason": "顺序执行全部已选用例，不产生跨组并发干扰",
                "lanes": [{"name": "serial_all", "cases": sorted(selected_cases, key=case_sort_key)}],
            }
        ]

    stages: list[dict[str, Any]] = []
    active_lanes: list[dict[str, Any]] = []
    assigned: set[str] = set()
    for lane_name, lane_cases in PARALLEL_LANES:
        picked = [cid for cid in lane_cases if cid in selected_set]
        if picked:
            active_lanes.append({"name": lane_name, "cases": picked})
            assigned.update(picked)

    # 防御性兜底：若未来新增未入泳道的非排他用例，放入独立并发泳道
    extra = sorted(
        selected_set - assigned - set(GLOBAL_STATE_SERIAL_CASES) - set(EXCLUSIVE_SERIAL_CASES),
        key=case_sort_key,
    )
    if extra:
        active_lanes.append({"name": "lane_extra", "cases": extra})

    if active_lanes:
        stages.append(
            {
                "stage": len(stages) + 1,
                "mode": "parallel_lanes",
                "reason": "无账号全局状态变更泳道并发，同泳道内保持串行",
                "lanes": active_lanes,
            }
        )

    state_mutating = [cid for cid in GLOBAL_STATE_SERIAL_CASES if cid in selected_set]
    if state_mutating:
        stages.append(
            {
                "stage": len(stages) + 1,
                "mode": "serial_state_mutating",
                "reason": "CASE-03/05/09 修改账号级长期记忆/个人MCP/个人Skill并改写 sysPrompt，严禁与 CASE-01/02/08 时间交叉，须逐一串行并自清理",
                "lanes": [{"name": "state_mutating", "cases": state_mutating}],
            }
        )

    excl = [cid for cid in EXCLUSIVE_SERIAL_CASES if cid in selected_set]
    if excl:
        stages.append(
            {
                "stage": len(stages) + 1,
                "mode": "serial_exclusive",
                "reason": "CASE-08 依赖账户积分净增量与今日消耗精确对账，必须在并发泳道结束后独占串行执行",
                "lanes": [{"name": "exclusive_billing", "cases": excl}],
            }
        )

    return stages


def _worst_cleanup_status(cases: list[dict[str, Any]]) -> tuple[str, str]:
    worst = "not_needed"
    notes: list[str] = []
    for c in cases:
        cl = c.get("cleanup") or {}
        st = cl.get("status") or "not_needed"
        if CLEANUP_SEVERITY.get(st, 2) > CLEANUP_SEVERITY.get(worst, 0):
            worst = st
        if st != "not_needed" and cl.get("note"):
            notes.append(f"{c['id']}: {cl['note']}")
    if not notes:
        return worst, "本次所选用例均无持久化写副作用，无需清理"
    return worst, "；".join(notes[:4])


def build_report_payload(
    *,
    meta_info: dict[str, Any],
    cases: list[dict[str, Any]],
    env_config: dict[str, Any],
    model_summary: str,
    points_before: float | None,
    points_after: float | None,
) -> dict[str, Any]:
    """将各 Case 实测评估结果聚合为严格符合 kb-suite-001-report.v1 与门禁洁净度的 JSON。"""
    ordered_cases = sorted(cases, key=lambda c: case_sort_key(c["id"]))
    passed = [c for c in ordered_cases if c.get("status") == "passed"]
    failed = [c for c in ordered_cases if c.get("status") == "failed"]
    blocked = [c for c in ordered_cases if c.get("status") == "blocked"]

    total_exec = len(ordered_cases)
    total_duration = sum(int(c.get("durationMs") or 0) for c in ordered_cases)
    if points_before is not None and points_after is not None:
        points_consumed = round(points_before - points_after, 4)
    else:
        points_consumed = round(sum(float((c.get("metrics") or {}).get("points") or 0.0) for c in ordered_cases), 4)

    cleanup_status, cleanup_note = _worst_cleanup_status(ordered_cases)
    rate_pct = round(len(passed) / total_exec * 100, 1) if total_exec else 0.0

    env_label = meta_info.get("env", "preprod")
    headline = (
        f"{env_label} 环境执行 {total_exec} 项用例："
        f"通过 {len(passed)}、失败 {len(failed)}、阻塞 {len(blocked)}，本次执行通过率 {rate_pct}%。"
    )

    core_items: list[str] = []
    for c in failed:
        core_items.append(f"【失败】{c['id']}：{c.get('summary') or '未通过'}")
    for c in blocked:
        core_items.append(f"【阻塞】{c['id']}：{c.get('summary') or '前置阻塞'}")
    if passed:
        core_items.append(f"【通过】{len(passed)} 项用例达标通过（{', '.join(c['id'] for c in passed)}）。")

    if failed:
        recommendation = (
            f"存在 {len(failed)} 项失败用例（{', '.join(c['id'] for c in failed)}），"
            "建议定位修复并复测失败项后再评审放行。"
        )
    elif blocked:
        recommendation = (
            f"已执行项未见失败，另有 {len(blocked)} 项处于阻塞状态（{', '.join(c['id'] for c in blocked)}），"
            "待条件具备后补测。"
        )
    else:
        recommendation = "本次覆盖的核心能力用例全部达标通过且资源已清理，支持按目标环境规范推进下一环节。"

    all_ids = set(ALL_CASE_IDS)
    executed_ids = {c["id"] for c in ordered_cases}
    unexecuted = sorted(all_ids - executed_ids, key=case_sort_key)

    facts = [
        f"本次在 {env_label} 环境自动化执行 {total_exec} 项用例（{', '.join(c['id'] for c in ordered_cases)}），"
        f"结果：通过 {len(passed)}、失败 {len(failed)}、阻塞 {len(blocked)}。",
        f"积分消耗口径：{points_consumed} 积分（初始 {points_before if points_before is not None else '未采集'}，"
        f"结束 {points_after if points_after is not None else '未采集'}）；清理总态：{cleanup_status}。",
    ]
    gaps: list[str] = []
    if unexecuted:
        gaps.append(f"本次未选择执行以下用例：{', '.join(unexecuted)}。")
    if blocked:
        gaps.append(f"阻塞未完整验证用例：{', '.join(c['id'] for c in blocked)}。")

    meta: dict[str, Any] = {
        "suiteId": "KB-SUITE-001",
        "taskId": meta_info.get("taskId") or "无（单次请求）",
        "runId": meta_info["runId"],
        "env": env_label,
        "langfuseEnv": meta_info.get("langfuseEnv") or ENV_TO_LANGFUSE.get(env_label, "prd"),
        "startedAt": meta_info.get("startedAt") or now_local_str(),
        "finishedAt": meta_info.get("finishedAt") or now_local_str(),
        "durationMs": total_duration,
        "gitCommit": meta_info.get("gitCommit") or "",
        "worktreeDirty": bool(meta_info.get("worktreeDirty", False)),
        "modelSummary": model_summary or f"{env_label} 环境默认模型",
        "pointsConsumed": points_consumed,
        "cleanupStatus": cleanup_status,
        "cleanupNote": cleanup_note,
    }
    if points_before is not None:
        meta["pointsBefore"] = points_before
    if points_after is not None:
        meta["pointsAfter"] = points_after

    # 注意：aiSummary 与 envConfig 中避免引入门禁禁止的内部文档路径或 K-xxx 编号
    return {
        "schemaVersion": "kb-suite-001-report.v1",
        "isPlaceholderDemo": False,
        "meta": meta,
        "cases": ordered_cases,
        "envConfig": env_config,
        "aiSummary": {
            "source": "自动化实测汇总",
            "headline": headline,
            "sections": [
                {"title": "核心结论", "items": core_items or ["本次未产出已执行用例记录。"]},
                {
                    "title": "效能与资源",
                    "items": [
                        f"累计执行耗时 {round(total_duration / 1000, 1)}s，净消耗积分 {points_consumed}；清理结论：{cleanup_note}。"
                    ],
                },
                {
                    "title": "覆盖与待关注",
                    "items": [
                        f"未包含用例：{', '.join(unexecuted)}。" if unexecuted else "已覆盖全部 10 项基准用例。",
                    ],
                },
            ],
            "recommendation": recommendation,
        },
        "notes": {
            "facts": facts,
            "inferences": [],
            "gaps": gaps,
            "calibrations": [],
        },
    }


def _init_run_via_helper(args: argparse.Namespace) -> dict[str, Any]:
    default_summary = "核心能力跨环境回归" if args.task_id == "TASK-005" else f"{args.env}环境KB-SUITE-001回归"
    cmd = [
        sys.executable,
        str(SUITE_HELPER),
        "init-run",
        "--summary",
        args.summary or default_summary,
        "--env",
        args.env,
        "--init-report-json",
    ]
    if args.task_id:
        cmd.extend(["--task-id", args.task_id])
    if args.run_summary:
        cmd.extend(["--run-summary", args.run_summary])
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"suite_helper init-run 失败（rc={proc.returncode}）：{proc.stderr or proc.stdout}")
    return json.loads(proc.stdout)


def _git_meta() -> tuple[str, bool]:
    commit_proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ROOT), capture_output=True, text=True, check=False)
    dirty_proc = subprocess.run(["git", "status", "--porcelain"], cwd=str(ROOT), capture_output=True, text=True, check=False)
    commit = commit_proc.stdout.strip() if commit_proc.returncode == 0 else ""
    dirty = bool(dirty_proc.stdout.strip()) if dirty_proc.returncode == 0 else False
    return commit, dirty


def _run_lane(lane_cases: list[str], ctx: RunnerContext) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for cid in lane_cases:
        runner_fn = CASE_RUNNERS[cid]
        try:
            results.append(runner_fn(ctx))
        except Exception as exc:  # noqa: BLE001 - 单用例隔离兜底，不中断其他用例
            results.append(
                {
                    "id": cid,
                    "status": "failed",
                    "summary": f"用例执行器未捕获异常：{exc!r}",
                    "startedAt": now_local_str(),
                    "durationMs": 0,
                    "threadIds": [],
                    "runIds": [],
                    "metrics": {"points": 0.0},
                    "cleanup": {"status": "unknown", "note": "执行过程发生异常，请核对资源残留"},
                    "steps": [],
                    "evidencePaths": [],
                }
            )
    return results


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="KB-SUITE-001 多环境参数化自动化执行器")
    parser.add_argument("--env", required=True, choices=("test", "preprod", "prod"), help="目标执行环境")
    scope_group = parser.add_mutually_exclusive_group(required=True)
    scope_group.add_argument("--all", action="store_true", help="执行全部 10 项核心用例（CASE-01 ~ CASE-10）")
    scope_group.add_argument("--cases", action="append", help="指定待执行用例（支持逗号分隔或重复传入，如 CASE-01,CASE-03）")

    parser.add_argument("--run-dir", help="复用已初始化的 Run 目录；省略时自动调用 suite_helper.py init-run")
    parser.add_argument("--task-id", help="关联长期任务编号（如 TASK-005）；缺省时按单次请求建 Run")
    parser.add_argument("--summary", help="任务/请求目录中文概要（如 核心能力跨环境回归）")
    parser.add_argument("--run-summary", help="本次执行 Run 中文概要")
    parser.add_argument("--nacos-yaml", help="本地采集的 Nacos service-agent.yaml 文件路径，用于自动填充 envConfig 与压缩阈值")
    parser.add_argument("--parallel", action="store_true", help="启用非排他泳道并发；CASE-08 自动后置独立串行收尾")
    parser.add_argument("--mcp-url", default="https://api.sondahub.com/mcp", help="CASE-05 使用的远程测试 MCP 地址")
    parser.add_argument("--case01-skill", default="/快商通 IM 助手", help="CASE-01 第 1 轮加载的业务技能指令")
    parser.add_argument("--skip-login", action="store_true", help="跳过预检 login --force，直接复用既有环境令牌缓存")
    parser.add_argument("--allow-manual-schedule-trigger", action="store_true", help="在 CASE-06 阻塞时记录手工触发校准说明")
    parser.add_argument("--no-render", action="store_true", help="仅校验 report-data.json 三道门禁，不输出 HTML 报告")
    parser.add_argument("--dry-run", action="store_true", help="仅打印执行计划、阶段调度与解析结果，不产生网络调用或磁盘写入")
    parser.add_argument("--confirm-prod", action="store_true", help="针对 --env prod 的显式授权二次确认开关")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])

    # 生产环境安全门禁：任何模式（含 --dry-run）下未经 --confirm-prod 均拒绝执行
    if args.env == "prod" and not args.confirm_prod:
        print(
            "[run_suite] 安全拒绝：--env prod 必须显式传入 --confirm-prod 二次确认开关。",
            file=sys.stderr,
        )
        return 2

    try:
        selected_cases = resolve_case_list(args.cases, args.all)
    except ValueError as exc:
        print(f"[run_suite] 参数错误：{exc}", file=sys.stderr)
        return 2

    env_config: dict[str, Any] = {
        "source": f"{args.env.upper()} 环境配置（未采集）",
        "primaryModel": "未采集",
        "fallbackModel": "未采集",
        "imageGenModel": "未采集",
        "visionFollowupModel": "未采集",
        "compactionThreshold": "240,000 tokens（默认） · trigger-messages=0",
        "toolLimits": "read_file ≤ 64,000 字符 · 沙箱隔离",
    }
    runtime_meta: dict[str, Any] = {
        "compactionTriggerTokens": 240000,
        "compactionTriggerMessages": 0,
        "modelSummary": f"{args.env} 环境（未采集配置）",
    }
    if args.nacos_yaml:
        ypath = Path(args.nacos_yaml)
        if not ypath.is_file():
            print(f"[run_suite] 错误：找不到 Nacos YAML 文件 {ypath}", file=sys.stderr)
            return 2
        env_config, runtime_meta = load_env_config_from_yaml_file(ypath, env_name=args.env)

    stages = plan_execution_stages(selected_cases, parallel=args.parallel)

    if args.dry_run:
        preview = {
            "dryRun": True,
            "env": args.env,
            "envFile": f".env.{args.env}",
            "langfuseEnv": ENV_TO_LANGFUSE[args.env],
            "selectedCases": selected_cases,
            "parallel": bool(args.parallel),
            "stages": stages,
            "skipLogin": bool(args.skip_login),
            "mcpUrl": args.mcp_url,
            "case01Skill": args.case01_skill,
            "compactionTriggerTokens": runtime_meta["compactionTriggerTokens"],
            "envConfig": env_config,
        }
        print(json.dumps(preview, ensure_ascii=False, indent=2))
        return 0

    # 初始化或复用 Run 目录
    started_at = now_local_str()
    if args.run_dir:
        run_dir = Path(args.run_dir).resolve()
        run_dir.mkdir(parents=True, exist_ok=True)
        git_commit, dirty = _git_meta()
        meta_info = {
            "taskId": args.task_id or "无（单次请求）",
            "runId": run_dir.name,
            "env": args.env,
            "langfuseEnv": ENV_TO_LANGFUSE[args.env],
            "startedAt": started_at,
            "gitCommit": git_commit,
            "worktreeDirty": dirty,
        }
    else:
        init_res = _init_run_via_helper(args)
        run_dir = Path(init_res["runDir"]).resolve()
        meta_info = {
            "taskId": init_res["taskId"],
            "runId": init_res["runId"],
            "env": args.env,
            "langfuseEnv": init_res["langfuseEnv"],
            "startedAt": init_res["startedAt"],
            "gitCommit": init_res["gitCommit"],
            "worktreeDirty": init_res["worktreeDirty"],
        }

    ctx = RunnerContext(
        env=args.env,
        run_dir=run_dir,
        mcp_url=args.mcp_url,
        case01_skill=args.case01_skill,
        allow_manual_schedule_trigger=args.allow_manual_schedule_trigger,
        skip_login=args.skip_login,
        env_config=env_config,
        compaction_trigger_tokens=runtime_meta["compactionTriggerTokens"],
        compaction_trigger_messages=runtime_meta["compactionTriggerMessages"],
    )

    # 预检与初始登录（必须在 CASE-08 前统一完成，不在 CASE-08 内部重复刷新令牌）
    if not args.skip_login:
        ctx.login_force()
    else:
        ctx.load_token()

    mnt = ctx.api_json("GET", "/service/agent/api/v1/agent/maintenance")
    if (mnt.get("data") or {}).get("enabled") is True:
        print(f"[run_suite] 环境 {args.env} 当前处于运维维护窗口，安全中止执行。", file=sys.stderr)
        return 2

    acc_before = ctx.api_json("POST", "/web/agent/api/v1/points/account", {})
    points_before_raw = (acc_before.get("data") or {}).get("balance")
    points_before = float(points_before_raw) if points_before_raw is not None else None

    case_results: list[dict[str, Any]] = []
    for stage in stages:
        lanes = stage["lanes"]
        if stage["mode"] == "parallel_lanes" and len(lanes) > 1:
            with ThreadPoolExecutor(max_workers=len(lanes)) as pool:
                futures = [pool.submit(_run_lane, lane["cases"], ctx) for lane in lanes]
                for fut in as_completed(futures):
                    case_results.extend(fut.result())
        else:
            for lane in lanes:
                case_results.extend(_run_lane(lane["cases"], ctx))

    time.sleep(1.5)
    acc_after = ctx.api_json("POST", "/web/agent/api/v1/points/account", {})
    points_after_raw = (acc_after.get("data") or {}).get("balance")
    points_after = float(points_after_raw) if points_after_raw is not None else None

    meta_info["finishedAt"] = now_local_str()
    report_payload = build_report_payload(
        meta_info=meta_info,
        cases=case_results,
        env_config=env_config,
        model_summary=runtime_meta["modelSummary"],
        points_before=points_before,
        points_after=points_after,
    )

    report_json_path = run_dir / "artifacts" / "report-data.json"
    report_json_path.parent.mkdir(parents=True, exist_ok=True)
    report_json_path.write_text(json.dumps(report_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 通过三道质量门禁校验并按需渲染 HTML
    gate_cmd = [sys.executable, str(SUITE_HELPER), "check-and-render", "--data", str(report_json_path)]
    if args.no_render:
        gate_cmd.append("--check-only")
    else:
        gate_cmd.extend(["--out", str(run_dir / "artifacts" / "report.html")])

    gate_proc = subprocess.run(gate_cmd, cwd=str(ROOT), capture_output=True, text=True, check=False)
    if gate_proc.stdout:
        print(gate_proc.stdout.strip())
    if gate_proc.stderr:
        print(gate_proc.stderr.strip(), file=sys.stderr)
    return gate_proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
