#!/usr/bin/env python3
"""KB-SUITE-001 统一跨环境参数化执行入口。

支持：
- 多环境目标（test / preprod / prod / bloc），其中 --env prod 强制要求 --confirm-prod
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
import hashlib
import json
import math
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

import render_suite_report as render  # noqa: E402
import suite_helper  # noqa: E402
from runner.common import maintenance_blocker  # noqa: E402
from runner import (  # noqa: E402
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
CLEANUP_SEVERITY = render.CLEANUP_SEVERITY

PARALLEL_LANES: list[tuple[str, list[str]]] = [
    ("lane_core", ["CASE-01", "CASE-07"]),
    ("lane_compaction", ["CASE-02"]),
    ("lane_async_media", ["CASE-04", "CASE-10"]),
]
GLOBAL_STATE_SERIAL_CASES = ["CASE-03", "CASE-05", "CASE-06", "CASE-09"]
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
        raise ValueError(f"无效用例编号 {token!r}（应如 CASE-01）")
    num = int(m.group(1))
    cid = f"CASE-{num:02d}"
    return cid


def resolve_case_list(
    cases_args: list[str] | None, select_all: bool, catalog: dict | None = None,
) -> list[str]:
    """目录决定用例范围；实际可执行性单独由 CASE_RUNNERS 决定。"""
    ids = [case["id"] for case in (catalog or render.parse_suite_catalog())["cases"]]
    if select_all:
        return ids
    if not cases_args:
        raise ValueError("必须指定 --all 或 --cases CASE-xx")
    selected: list[str] = []
    seen: set[str] = set()
    for arg in cases_args:
        for part in re.split(r"[\s,]+", arg.strip()):
            if not part:
                continue
            cid = normalize_case_id(part)
            if cid not in ids:
                raise ValueError(f"测试集目录中没有用例 {cid}")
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

    # 新登记但未声明并发安全性的用例默认串行，避免改写全局状态。
    extra = sorted(
        selected_set - assigned - set(GLOBAL_STATE_SERIAL_CASES) - set(EXCLUSIVE_SERIAL_CASES),
        key=case_sort_key,
    )

    if active_lanes:
        stages.append(
            {
                "stage": len(stages) + 1,
                "mode": "parallel_lanes",
                "reason": "无账号全局状态变更泳道并发，同泳道内保持串行",
                "lanes": active_lanes,
            }
        )

    state_mutating = [cid for cid in GLOBAL_STATE_SERIAL_CASES if cid in selected_set] + extra
    if state_mutating:
        stages.append(
            {
                "stage": len(stages) + 1,
                "mode": "serial_state_mutating",
                "reason": "CASE-03/05/06/09 修改账号级长期记忆/个人MCP/定时任务/个人Skill，严禁与 CASE-01/02/08 时间交叉，须逐一串行并自清理",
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
        st = cl.get("status") or "unknown"
        if CLEANUP_SEVERITY.get(st, 2) > CLEANUP_SEVERITY[worst]:
            worst = st if st in CLEANUP_SEVERITY else "unknown"
        if st != "not_needed":
            notes.append(f"{c['id']}: {cl.get('note') or st}")
    return worst, "；".join(notes) or "本次无需清理"


def build_report_payload(
    *,
    meta_info: dict[str, Any],
    cases: list[dict[str, Any]],
    env_config: dict[str, Any],
    model_summary: str,
    points_before: float | None,
    points_after: float | None,
    catalog: dict | None = None,
) -> dict[str, Any]:
    """将各 Case 实测评估结果聚合为严格符合 kb-suite-001-report.v1 与门禁洁净度的 JSON。"""
    catalog = catalog or render.parse_suite_catalog()
    ordered_cases = sorted(cases, key=lambda c: case_sort_key(c["id"]))
    passed = [c for c in ordered_cases if c.get("status") == "passed"]
    failed = [c for c in ordered_cases if c.get("status") == "failed"]
    blocked = [c for c in ordered_cases if c.get("status") == "blocked"]

    all_ids = {c["id"] for c in catalog["cases"]}
    executed_ids = {c["id"] for c in ordered_cases if c.get("status") != "not_run"}
    unexecuted = sorted(all_ids - executed_ids, key=case_sort_key)
    total_exec = len(passed) + len(failed)
    total_duration = sum(int(c.get("durationMs") or 0) for c in ordered_cases)
    if points_before is not None and points_after is not None:
        points_consumed = round(points_before - points_after, 4)
        points_label = "余额净变化"
    else:
        observed = [(c.get("metrics") or {}).get("points") for c in ordered_cases]
        values = [float(x) for x in observed if x is not None]
        points_consumed = round(sum(values), 4) if values else None
        points_label = "已采集用例合计"
    points_text = f"{points_label} {points_consumed} 积分" if points_consumed is not None else "积分未采集"

    cleanup_status, cleanup_note = _worst_cleanup_status(ordered_cases)

    env_label = meta_info.get("env", "preprod")
    headline = (
        f"{env_label} 环境执行 {total_exec} 项用例："
        f"通过 {len(passed)}、失败 {len(failed)}，另有阻塞 {len(blocked)}、未执行 {len(unexecuted)}。"
        f"清理状态 {cleanup_status}。"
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
    elif unexecuted:
        recommendation = "仅覆盖部分用例，请补齐发版范围内未执行项。"
    else:
        recommendation = "全部用例功能通过，请按正式验收依据复核发版条件。"
    if cleanup_status not in {"passed", "not_needed"}:
        recommendation = f"清理状态为 {cleanup_status}，须核对残留与存量数据，暂不放行。" + recommendation

    facts = [
        f"本次在 {env_label} 环境选取 {len(ordered_cases)} 项用例（{', '.join(c['id'] for c in ordered_cases)}），"
        f"结果：通过 {len(passed)}、失败 {len(failed)}、阻塞 {len(blocked)}。",
        f"积分消耗口径：{points_text}（初始 {points_before if points_before is not None else '未采集'}，"
        f"结束 {points_after if points_after is not None else '未采集'}）；清理总态：{cleanup_status}。",
    ]
    gaps: list[str] = []
    if cleanup_status not in {"passed", "not_needed"}:
        gaps.append(f"清理未核实或存在残留：{cleanup_status}。")
    if points_before is None or points_after is None:
        gaps.append("缺少完整余额快照，积分仅为已采集用例数据的合计。")
    if unexecuted:
        gaps.append(f"本次未选择执行以下用例：{', '.join(unexecuted)}。")
    if blocked:
        gaps.append(f"阻塞未完整验证用例：{', '.join(c['id'] for c in blocked)}。")

    meta: dict[str, Any] = {
        "suiteId": catalog["suiteId"],
        "suiteVersion": catalog["suiteVersion"],
        "taskId": meta_info.get("taskId") or "无（单次请求）",
        "runId": meta_info["runId"],
        "env": env_label,
        "langfuseEnv": meta_info.get("langfuseEnv") or ENV_TO_LANGFUSE.get(env_label, "prd"),
        "startedAt": meta_info.get("startedAt") or now_local_str(),
        "finishedAt": meta_info.get("finishedAt") or now_local_str(),
        "durationMs": total_duration,
        "gitCommit": meta_info.get("gitCommit") or "",
        "worktreeDirty": meta_info.get("worktreeDirty"),
        "modelSummary": model_summary or f"{env_label} 环境默认模型",
        "cleanupStatus": cleanup_status,
        "cleanupNote": cleanup_note,
    }
    if points_consumed is not None:
        meta["pointsConsumed"] = points_consumed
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
                        f"累计执行耗时 {round(total_duration / 1000, 1)}s，{points_text}。清理结论为 {cleanup_note}。"
                    ],
                },
                {
                    "title": "覆盖与待关注",
                    "items": [
                        f"未包含用例：{', '.join(unexecuted)}。" if unexecuted else f"已选中全部 {len(all_ids)} 项基准用例。",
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
    default_summary = "核心能力跨环境回归" if args.task_id in ("KB-SUITE-001", "TASK-005") else f"{args.env}环境KB-SUITE-001回归"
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
        raise RuntimeError(f"suite_helper init-run 失败（rc={proc.returncode}），请核对任务和概要")
    return json.loads(proc.stdout)


def _preflight(ctx: RunnerContext) -> str | None:
    """只在登录态有效且维护接口明确表示已关闭时放行。错误信息不含响应原文。"""
    try:
        if ctx.skip_login:
            ctx.load_token()
        else:
            ctx.login_force()
    except Exception as exc:
        return f"目标环境登录或身份校验失败（{type(exc).__name__}）"
    return maintenance_blocker(ctx)


def _balance(ctx: RunnerContext) -> float | None:
    """套件级快照缺失时记录缺口，不覆盖或丢失已执行的用例结果。"""
    try:
        response = ctx.api_json("POST", "/web/agent/api/v1/points/account", {})
        if response.get("code") != 8:
            return None
        value = float(response["data"]["balance"])
        return value if math.isfinite(value) else None
    except Exception:
        return None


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
                    "summary": f"用例执行器异常（{type(exc).__name__}）",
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


def _apply_model_config_override(
    env_config: dict[str, Any], runtime_meta: dict[str, Any], cfg_path: Path,
) -> None:
    """从脱敏受管模型配置 JSON 快照回补 envConfig 与 modelSummary。"""
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("受管模型配置文件必须为 JSON 对象")
    for field in ("primaryModel", "fallbackModel", "imageGenModel", "visionFollowupModel", "compactionThreshold", "toolLimits"):
        val = data.get(field)
        if isinstance(val, str) and val.strip():
            env_config[field] = val.strip()
    if isinstance(data.get("source"), str) and data["source"].strip():
        env_config["source"] = data["source"].strip()
    elif "受管模型快照" not in str(env_config.get("source", "")):
        env_config["source"] = f"{env_config.get('source', '')} + 受管模型快照"
    if isinstance(data.get("modelSummary"), str) and data["modelSummary"].strip():
        runtime_meta["modelSummary"] = data["modelSummary"].strip()
    elif env_config.get("primaryModel") and env_config["primaryModel"] != "未采集":
        runtime_meta["modelSummary"] = f"主 {env_config['primaryModel']}（受管目录）"


def _backfill_observed_models(run_dir: Path, env_config: dict[str, Any], runtime_meta: dict[str, Any]) -> None:
    """当 Nacos 未显式配置主模型时，从本次 Run 已采集的 Langfuse GENERATION 观测回补实际主模型。"""
    if env_config.get("primaryModel") not in (None, "", "未采集"):
        return
    artifacts_dir = run_dir / "artifacts"
    if not artifacts_dir.is_dir():
        return
    observed: list[str] = []
    seen: set[str] = set()
    for lf_file in sorted(artifacts_dir.rglob("langfuse*.json")):
        if lf_file.is_symlink():
            continue
        try:
            doc = json.loads(lf_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for o in (doc.get("raw") or []) if isinstance(doc, dict) else []:
            if isinstance(o, dict) and o.get("type") == "GENERATION":
                model = str(o.get("model") or o.get("modelId") or "").strip()
                if model and model not in seen:
                    seen.add(model)
                    observed.append(model)
                break
        if len(observed) >= 3:
            break
    if not observed:
        return
    primary_label = " / ".join(observed) + "（观测回补）"
    env_config["primaryModel"] = primary_label
    cur_summary = str(runtime_meta.get("modelSummary") or "")
    if not cur_summary or "未采集" in cur_summary:
        runtime_meta["modelSummary"] = f"主 {' / '.join(observed)}（观测回补）"
    elif "主 " not in cur_summary:
        runtime_meta["modelSummary"] = f"主 {' / '.join(observed)}；{cur_summary}"


def _md_cell(value: Any) -> str:
    return str(value or "—").replace("|", "\\|").replace("\n", " ").strip()


def _record_outcome(run_dir: Path, report: dict, selected: list[str], gate_code: int) -> None:
    """只更新本次初始化且未被人工编辑的模板。记录所选范围、逐项表格与文件门禁两种结论。"""
    meta = report["meta"]
    env_cfg = report.get("envConfig") or {}
    notes = report.get("notes") or {}
    ai_sum = report.get("aiSummary") or {}
    statuses = {case["id"]: case["status"] for case in report["cases"]}
    counts = {st: sum(statuses.get(cid, "not_run") == st for cid in selected)
              for st in ("passed", "failed", "blocked", "not_run")}
    if gate_code:
        conclusion = "报告门禁或渲染失败，以下仅为执行器原始记录，不作为验收结论"
    elif counts["passed"] != len(selected):
        conclusion = "报告校验通过，但所选用例未全部通过，请核对失败、阻塞或未执行项"
    elif meta["cleanupStatus"] not in {"passed", "not_needed"}:
        conclusion = "所选用例功能通过，清理待复核，暂不放行"
    else:
        conclusion = "所选用例功能和清理检查通过，发版仍需按正式依据评审"
    with (run_dir / "execution.md").open("a", encoding="utf-8") as log:
        log.write(f"- {now_local_str()} 报告校验退出码 {gate_code}，清理 {meta['cleanupStatus']}。\n")
    result = run_dir / "result.md"
    initial = json.loads((run_dir / ".run-init.json").read_text(encoding="utf-8"))
    if (result.is_symlink() or result.stat().st_nlink != 1
            or hashlib.sha256(result.read_bytes()).hexdigest() != initial["initialFiles"]["result.md"]):
        print("[run_suite] result.md 已变化，保留人工内容，请核对报告。", file=sys.stderr)
        return
    text = result.read_text(encoding="utf-8")
    case_rows = []
    for c in report.get("cases", []):
        ev_list = c.get("evidencePaths") or []
        ev_text = ", ".join(ev_list[:2]) if ev_list else "artifacts/report-data.json"
        if c.get("status") in ("blocked", "not_run"):
            ev_text = f"{c.get('summary') or c.get('status')}（{ev_text}）"
        case_rows.append(
            f"| `{_md_cell(c.get('id'))}` | {_md_cell(c.get('status'))} | {_md_cell(c.get('summary'))} | "
            f"`KB-SUITE-001.md` {_md_cell(c.get('id'))} | {_md_cell(ev_text)} |"
        )
    table_header = "| 用例／检查项 | 状态 | 实际观察 | 正式预期及依据 | 证据或阻塞／未执行原因 |\n|---|---|---|---|---|"
    table_filled = table_header + ("\n" + "\n".join(case_rows) if case_rows else "")
    facts_text = "；".join(notes.get("facts") or []) or "见 artifacts/report-data.json"
    gaps_text = "；".join(notes.get("gaps") or []) or "无"
    rec_text = ai_sum.get("recommendation") or "请按正式验收依据人工复核报告。"
    sys_cfg_text = f"{env_cfg.get('source', '未采集')}；{meta.get('modelSummary', '未采集')}"
    replacements = {
        "执行人／Agent 工具及版本：待填写": "执行人／Agent 工具及版本：kb-suite-runner (run_suite.py)",
        "被测系统版本／Agent 配置：待填写": f"被测系统版本／Agent 配置：{sys_cfg_text}",
        "计划项总数：待统计": f"计划项总数：{len(selected)}（本次选择范围）",
        "总体结论：尚未执行，不构成通过结论": "总体结论：" + conclusion,
        "数据清理实际情况：待填写": f"数据清理实际情况：{meta['cleanupStatus']}（{meta.get('cleanupNote') or '见报告数据'}）",
        "已证实事实：待填写": "已证实事实：" + facts_text,
        "缺失证据及对结论的影响：待填写": "缺失证据及对结论的影响：" + gaps_text,
        "后续验证或人工确认事项：待填写": "后续验证或人工确认事项：" + rec_text,
        "测试环境与角色：待填写": f"测试环境与角色：{meta['env']}，角色待核实",
        "关联用例及版本：待填写": f"关联用例及版本：{', '.join(selected)}，测试集 SHA-256 {meta['suiteVersion']}",
        "## 逐项结果与证据": "## 逐项结果与证据\n\n详见 [本次报告数据](artifacts/report-data.json)。\n",
        table_header: table_filled,
    }
    for key, label in (("passed", "通过"), ("failed", "失败"), ("blocked", "阻塞"), ("not_run", "未执行")):
        replacements[f"{label}：待统计"] = f"{label}：{counts[key]}"
    for before, after in replacements.items():
        text = text.replace(before, after, 1)
    text = re.sub(r"(?m)^- 开始／结束时间与时区：.*$",
                  f"- 开始／结束时间与时区：{meta['startedAt']} ／ {meta['finishedAt']}", text)
    result.write_text(text, encoding="utf-8")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="KB-SUITE-001 多环境参数化自动化执行器")
    parser.add_argument("--env", required=True, choices=("test", "preprod", "prod", "bloc"), help="目标执行环境")
    scope_group = parser.add_mutually_exclusive_group(required=True)
    scope_group.add_argument("--all", action="store_true", help="执行目录全部用例，存在未登记项时先中止")
    scope_group.add_argument("--cases", action="append", help="指定待执行用例（支持逗号分隔或重复传入，如 CASE-01,CASE-03）")

    parser.add_argument("--suite", type=Path, help="离线预览其他版本目录，仅限 --dry-run")
    parser.add_argument("--run-dir", help="使用一次尚未启动的 init-run 目录；省略时自动创建独立 Run")
    parser.add_argument("--task-id", help="周期回归归档标识（如 KB-SUITE-001，兼容历史 TASK-005）；缺省时按单次请求建 Run")
    parser.add_argument("--summary", help="任务/请求目录中文概要（如 核心能力跨环境回归）")
    parser.add_argument("--run-summary", help="本次执行 Run 中文概要")
    parser.add_argument("--nacos-yaml", help="本地采集的 Nacos service-agent.yaml 文件路径，用于自动填充 envConfig 与压缩阈值")
    parser.add_argument("--model-config-json", help="可选脱敏受管模型配置 JSON 快照路径，用于启用受管目录后回补 envConfig 主/备模型")
    parser.add_argument("--parallel", action="store_true", help="启用非排他泳道并发；CASE-08 自动后置独立串行收尾")
    parser.add_argument("--mcp-url", default="https://api.sondahub.com/mcp", help="CASE-05 使用的远程测试 MCP 地址")
    parser.add_argument("--case01-skill", default="/快商通 IM 助手", help="CASE-01 第 1 轮加载的业务技能指令")
    parser.add_argument("--skip-login", action="store_true", help="跳过预检 login --force，直接复用既有环境令牌缓存")
    parser.add_argument("--allow-manual-schedule-trigger", action="store_true", help="在 CASE-06 阻塞时记录手工触发校准说明")
    parser.add_argument("--no-render", action="store_true", help="仅校验 report-data.json 三道门禁，不输出 HTML 报告")
    parser.add_argument("--export-a4", action="store_true", help="额外导出 artifacts/report-a4.pdf 正式 A4 纸测试报告")
    parser.add_argument("--export-dingtalk", action="store_true", help="额外导出 artifacts/report-dingtalk.png 钉钉执行简报截图")
    parser.add_argument("--export-deliverables", action="store_true", help="快捷开关：同时导出 report-a4.pdf 与 report-dingtalk.png")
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

    if args.suite and not args.dry_run:
        print("[run_suite] --suite 仅用于预览目录差异", file=sys.stderr)
        return 2
    try:
        catalog = render.parse_suite_catalog(args.suite or render.DEFAULT_SUITE)
        selected_cases = resolve_case_list(args.cases, args.all, catalog)
    except (ValueError, OSError, render.ValidationError) as exc:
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
    if args.model_config_json:
        mpath = Path(args.model_config_json)
        if not mpath.is_file():
            print(f"[run_suite] 错误：找不到受管模型配置 JSON 文件 {mpath}", file=sys.stderr)
            return 2
        try:
            _apply_model_config_override(env_config, runtime_meta, mpath)
        except (OSError, ValueError) as exc:
            print(f"[run_suite] 受管模型配置解析失败：{exc}", file=sys.stderr)
            return 2

    catalog_ids = [c["id"] for c in catalog["cases"]]
    runnable = [cid for cid in selected_cases if cid in CASE_RUNNERS]
    unavailable = [cid for cid in selected_cases if cid not in CASE_RUNNERS]
    stages = plan_execution_stages(runnable, parallel=args.parallel)

    if args.dry_run:
        preview = {
            "dryRun": True,
            "env": args.env,
            "envFile": f".env.{args.env}",
            "langfuseEnv": ENV_TO_LANGFUSE[args.env],
            "suiteVersion": catalog["suiteVersion"],
            "catalogCases": catalog_ids,
            "selectedCases": selected_cases,
            "runnableCases": runnable,
            "unimplementedCases": [cid for cid in catalog_ids if cid not in CASE_RUNNERS],
            "unlistedRunners": sorted(set(CASE_RUNNERS) - set(catalog_ids)),
            "blockedSelection": unavailable,
            "parallel": bool(args.parallel),
            "stages": stages,
            "skipLogin": bool(args.skip_login),
            "mcpUrlConfigured": bool(args.mcp_url),
            "case01Skill": args.case01_skill,
            "compactionTriggerTokens": runtime_meta["compactionTriggerTokens"],
            "envConfig": env_config,
        }
        print(json.dumps(preview, ensure_ascii=False, indent=2))
        return 0

    if unavailable:
        print(f"[run_suite] 所选用例尚无自动执行器：{', '.join(unavailable)}。请明确选择可执行子集。", file=sys.stderr)
        return 2

    # 两种入口执行相同的目录核验。已启动的目录（含预检阻塞）不可用于重试。
    try:
        run_dir = Path(args.run_dir or _init_run_via_helper(args)["runDir"]).absolute()
        suite_helper.claim_run(ROOT, run_dir, args.env, args.task_id, catalog["suiteVersion"])
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"[run_suite] 无法启用 Run：{exc}", file=sys.stderr)
        return 2
    git_commit, dirty = suite_helper.collect_git_info(ROOT)
    meta_info = {
        "taskId": args.task_id or "无（单次请求）",
        "runId": run_dir.name,
        "env": args.env,
        "startedAt": now_local_str(),
        "gitCommit": git_commit,
        "worktreeDirty": dirty,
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

    case_results: list[dict[str, Any]] = []
    points_before = points_after = None
    reason = _preflight(ctx)
    execution = run_dir / "execution.md"
    command = f"run_suite.py --env {args.env} --cases {','.join(selected_cases)}"
    command += " --parallel" if args.parallel else ""
    command += " --skip-login" if args.skip_login else ""
    command += " --no-render" if args.no_render else ""
    command += f" --task-id {args.task_id}" if args.task_id else ""
    entry = f"- {now_local_str()} {command} 预检{'阻塞，' + reason if reason else '通过'}。"
    content = execution.read_text(encoding="utf-8")
    execution.write_text(content.replace("尚未记录实际执行动作，不得将计划预填为已执行。", entry), encoding="utf-8")
    if reason:
        print(f"[run_suite] 预检阻塞：{reason}。未调度业务用例。", file=sys.stderr)
        case_results = [
            {"id": cid, "status": "blocked", "summary": reason, "steps": [],
             "cleanup": {"status": "not_needed", "note": "预检未通过，未执行业务用例"}}
            for cid in selected_cases
        ]
    else:
        points_before = _balance(ctx)

    for stage in ([] if reason else stages):
        lanes = stage["lanes"]
        if stage["mode"] == "parallel_lanes" and len(lanes) > 1:
            with ThreadPoolExecutor(max_workers=len(lanes)) as pool:
                futures = [pool.submit(_run_lane, lane["cases"], ctx) for lane in lanes]
                for fut in as_completed(futures):
                    case_results.extend(fut.result())
        else:
            for lane in lanes:
                case_results.extend(_run_lane(lane["cases"], ctx))

    if not reason:
        time.sleep(1.5)
        points_after = _balance(ctx)
        _backfill_observed_models(run_dir, env_config, runtime_meta)

    meta_info["finishedAt"] = now_local_str()
    report_payload = build_report_payload(
        meta_info=meta_info,
        cases=case_results,
        env_config=env_config,
        model_summary=runtime_meta["modelSummary"],
        points_before=points_before,
        points_after=points_after,
        catalog=catalog,
    )

    report_json_path = run_dir / "artifacts" / "report-data.json"
    # 敏感内容不能先写入报告再由外发门禁拒绝。
    serialized = json.dumps(report_payload, ensure_ascii=False, indent=2) + "\n"
    if any(pattern.search(serialized) for _, pattern in suite_helper.SECRET_PATTERNS):
        print("[run_suite] 报告含疑似凭据，已阻止写入和渲染", file=sys.stderr)
        return 1
    report_json_path.write_text(serialized, encoding="utf-8")

    # 通过三道质量门禁校验并按需渲染 HTML / A4 PDF / 钉钉截图
    gate_cmd = [sys.executable, str(SUITE_HELPER), "check-and-render", "--data", str(report_json_path)]
    if args.no_render:
        gate_cmd.append("--check-only")
    else:
        gate_cmd.extend(["--out", str(run_dir / "artifacts" / "report.html")])
        if args.export_a4 or args.export_deliverables:
            gate_cmd.extend(["--a4-pdf", str(run_dir / "artifacts" / "report-a4.pdf")])
        if args.export_dingtalk or args.export_deliverables:
            gate_cmd.extend(["--dingtalk-png", str(run_dir / "artifacts" / "report-dingtalk.png")])

    gate_proc = subprocess.run(gate_cmd, cwd=str(ROOT), capture_output=True, text=True, check=False)
    if gate_proc.stdout:
        print(gate_proc.stdout.strip())
    if gate_proc.stderr:
        print(gate_proc.stderr.strip(), file=sys.stderr)
    _record_outcome(run_dir, report_payload, selected_cases, gate_proc.returncode)
    if gate_proc.returncode:
        return gate_proc.returncode
    if reason:
        return 2
    # 文件能通过门禁并不表示该批用例成功，部分覆盖也不能自动视为发版通过。
    if ({c["id"] for c in case_results if c["status"] == "passed"} != set(selected_cases)
            or report_payload["meta"]["cleanupStatus"] not in {"passed", "not_needed"}):
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
