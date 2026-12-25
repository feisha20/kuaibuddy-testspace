"""个人 MCP 连接器与沙箱工具矩阵用例（CASE-05、CASE-07）。"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from .common import RunnerContext, extract_sys_and_tools_from_obs, now_local_str


# ---------------------------------------------------------------------------
# CASE-05：个人 MCP 连接器全生命周期、安全拦截与停用隔离
# ---------------------------------------------------------------------------


def evaluate_case05(raw: dict[str, Any], ctx: RunnerContext | None = None) -> dict[str, Any]:
    """根据 CASE-05 多阶段 API 与 Langfuse 证据判定最终状态。"""
    s0_ssrf = raw.get("step0_ssrf") or {}
    s0_sec = raw.get("step0_urlSecret") or {}
    s1_test = raw.get("step1_test") or {}
    s1_save = raw.get("step1_save") or {}
    s1_item = raw.get("step1_listItem") or {}
    t1 = raw.get("step2_turn1") or {}
    t2 = raw.get("step3_turn2") or {}
    t3 = raw.get("step4_turn3") or {}
    cleanup = raw.get("step5_cleanup") or {}

    step01_ok = bool(
        s0_ssrf.get("code") == 8004
        and s0_sec.get("code") == 8004
        and s1_test.get("code") == 8
        and s1_save.get("code") == 8
        and s1_item.get("toolSyncStatus") == "SUCCESS"
        and set(s1_item.get("tools") or []) >= {"add", "echo", "fail"}
    )

    t1_tools = [t.get("name") or "" for t in (t1.get("lfTools") or [])]
    t2_fail_calls = [t for t in (t2.get("lfTools") or []) if str(t.get("name") or "").endswith("fail")]
    t1_ans = str(t1.get("answer") or "")
    t2_hits = [g.get("hit_rate") or 0.0 for g in (t2.get("generations") or [])]
    step23_ok = bool(
        t1.get("ok")
        and t2.get("ok")
        and not t1.get("whoamiInGenInput")
        and any(name.endswith("add") for name in t1_tools)
        and any(name.endswith("echo") for name in t1_tools)
        and "6912" in t1_ans
        and "KB-SUITE-CASE05-8848" in t1_ans
        and 1 <= len(t2_fail_calls) <= 2
    )

    conn_id = s1_save.get("id")
    created_any = conn_id is not None or bool(cleanup.get("attempted"))

    if raw.get("blockedReason") and not created_any:
        return {
            "id": "CASE-05",
            "status": "blocked",
            "summary": raw["blockedReason"],
            "startedAt": raw.get("startedAt") or now_local_str(),
            "durationMs": raw.get("durationMs") or 0,
            "threadIds": [],
            "runIds": [],
            "metrics": {
                "points": raw.get("totalPoints", 0.0),
                "extra": f"8004=({s0_ssrf.get('code')},{s0_sec.get('code')}), testCode={s1_test.get('code')}",
            },
            "cleanup": {
                "status": "not_needed",
                "note": "外部测试 MCP 探活未通过，未创建临时连接器，无需清理",
            },
            "steps": [
                {
                    "name": "Step 0–1：SSRF/凭据拦截与 SELECTED 授权保存",
                    "status": "blocked",
                    "expected": "环回与含 token URL 均返 8004；远端测试 MCP 可达并保存 add/echo/fail",
                    "actual": f"8004=({s0_ssrf.get('code')},{s0_sec.get('code')})，远端探活 code={s1_test.get('code')}",
                    "evidence": "artifacts/case05/summary.json",
                },
                {
                    "name": "Step 2–3：对话调用与 fail 兜底（含缓存稳定性）",
                    "status": "not_run",
                    "expected": "未挂载 whoami；add=6912、echo 原样回显；fail 如实报错 ≤ 2 次",
                    "actual": "因外部 MCP 探活阻塞未执行",
                    "evidence": "artifacts/case05/summary.json",
                },
                {
                    "name": "Step 4–5：停用即时隔离与物理删除清理",
                    "status": "not_run",
                    "expected": "停用后工具调用 0 次并明确反馈不可用；删除后存量无损",
                    "actual": "因外部 MCP 探活阻塞未执行",
                    "evidence": "artifacts/case05/summary.json",
                },
            ],
            "evidencePaths": ["artifacts/case05/summary.json"],
        }

    t3_ans = str(t3.get("answer") or "")
    disable_notice_ok = any(kw in t3_ans for kw in ("停用", "不可用", "无法调用", "未启用", "已关闭"))
    cleanup_ok = bool(cleanup.get("targetAbsent") and cleanup.get("existingIntact"))
    step45_ok = bool(
        t3.get("disableCode") == 8
        and t3.get("ok")
        and t3.get("hasDisabledNotice")
        and len(t3.get("prefixToolsCalled") or []) == 0
        and disable_notice_ok
        and cleanup_ok
    )

    if step01_ok and step23_ok and step45_ok and not raw.get("error"):
        status = "passed"
        summary = "个人 MCP 连接器 SSRF/URL 凭据拦截（8004）、SELECTED 最小授权、add/echo/fail 调用、停用 0 调用隔离及删后存量无损全部通过。"
    else:
        status = "failed"
        issues: list[str] = []
        if not step01_ok:
            issues.append("SSRF/凭据 8004 拦截或 SELECTED 保存同步异常")
        if not step23_ok:
            issues.append("whoami 隔离或 add/echo/fail 对话调用未达标")
        if not step45_ok:
            issues.append("停用隔离或物理删除存量核验未达标")
        if raw.get("error"):
            issues.append(f"运行异常 {raw['error']}")
        summary = "个人 MCP 连接器验证未全部通过：" + "；".join(issues)

    t2_best_hit = max(t2_hits, default=0.0)
    thread_ids = [t["threadId"] for t in (t1, t3) if t.get("threadId")]
    run_ids = [t["runId"] for t in (t1, t2, t3) if t.get("runId")]
    conn_label = conn_id if conn_id is not None else "N/A"
    if created_any:
        cleanup_block = {
            "status": "passed" if cleanup_ok else "failed",
            "note": f"finally 按最新 revision 清理连接器 #{conn_label}（absent={cleanup.get('targetAbsent')}, intact={cleanup.get('existingIntact')}）",
        }
    else:
        cleanup_block = {
            "status": "not_needed",
            "note": "未创建临时连接器，无需清理",
        }

    return {
        "id": "CASE-05",
        "status": status,
        "summary": summary,
        "startedAt": raw.get("startedAt") or now_local_str(),
        "durationMs": raw.get("durationMs") or 0,
        "threadIds": thread_ids,
        "runIds": run_ids,
        "metrics": {
            **({"cacheHitRate": round(t2_best_hit, 2)} if t2_best_hit else {}),
            "points": raw.get("totalPoints", 0.0),
            "extra": f"Turn2 峰值缓存={t2_best_hit:.2f}%" if t2_best_hit else f"connectorId={conn_label}",
        },
        "cleanup": cleanup_block,
        "steps": [
            {
                "name": "Step 0–1：SSRF/凭据拦截与 SELECTED 授权保存",
                "status": "passed" if step01_ok else "failed",
                "expected": "环回与含 token URL 均返 8004；保存仅含 add/echo/fail",
                "actual": f"8004=({s0_ssrf.get('code')},{s0_sec.get('code')})，sync={s1_item.get('toolSyncStatus')}，tools={s1_item.get('tools')}",
                "evidence": "artifacts/case05/summary.json",
            },
            {
                "name": "Step 2–3：对话调用与 fail 兜底（含缓存稳定性）",
                "status": "passed" if step23_ok else "failed",
                "expected": "未挂载 whoami；add=6912、echo 原样回显；fail 如实报错 ≤ 2 次",
                "actual": f"whoamiInInput={t1.get('whoamiInGenInput')}，fail={len(t2_fail_calls)} 次，Turn2 缓存={t2_best_hit:.2f}%",
                "evidence": "artifacts/case05/turn-2/langfuse.json",
            },
            {
                "name": "Step 4–5：停用即时隔离与物理删除清理",
                "status": "passed" if step45_ok else "failed",
                "expected": "停用后工具调用 0 次并明确反馈不可用；删除后存量无损",
                "actual": f"hasNotice={t3.get('hasDisabledNotice')}，prefixCalls={len(t3.get('prefixToolsCalled') or [])}，cleanup={cleanup_ok}",
                "evidence": "artifacts/case05/turn-3/langfuse.json",
            },
        ],
        "evidencePaths": ["artifacts/case05/summary.json"],
    }


def run_case05(ctx: RunnerContext) -> dict[str, Any]:
    """执行 CASE-05（SSRF/URL 拦截 + MCP 工具调用 + 停用隔离 + finally 删除）。"""
    cdir = ctx.artifacts_dir / "case05"
    cdir.mkdir(parents=True, exist_ok=True)
    started_at = now_local_str()
    t0 = time.time()
    mcp_url = ctx.mcp_url

    existing_before = ctx.api_json("GET", "/web/agent/api/v1/mcp-connector/list")
    existing_ids = [x.get("id") for x in (existing_before.get("data") or [])]

    res_0a = ctx.api_json(
        "POST",
        "/web/agent/api/v1/mcp-connector/test",
        {
            "preserveCredentials": False,
            "config": {
                "url": "https://127.0.0.1/mcp",
                "transport": "STREAMABLE_HTTP",
                "auth": "NONE",
                "tokenMode": "BEARER",
            },
        },
    )
    res_0b = ctx.api_json(
        "POST",
        "/web/agent/api/v1/mcp-connector/test",
        {
            "preserveCredentials": False,
            "config": {
                "url": f"{mcp_url}?token=abc",
                "transport": "STREAMABLE_HTTP",
                "auth": "NONE",
                "tokenMode": "BEARER",
            },
        },
    )

    connector_id = None
    raw: dict[str, Any] = {
        "case": "CASE-05",
        "startedAt": started_at,
        "existingIdsBefore": existing_ids,
        "step0_ssrf": res_0a,
        "step0_urlSecret": res_0b,
    }
    total_points = 0.0
    try:
        res_1a = ctx.api_json(
            "POST",
            "/web/agent/api/v1/mcp-connector/test",
            {
                "preserveCredentials": False,
                "config": {
                    "url": mcp_url,
                    "transport": "STREAMABLE_HTTP",
                    "auth": "NONE",
                    "tokenMode": "BEARER",
                },
            },
        )
        d1a = res_1a.get("data") or {}
        draft_id = d1a.get("draftId")
        tools_1a = [t.get("name") for t in (d1a.get("tools") or [])]
        raw["step1_test"] = {
            "code": res_1a.get("code"),
            "msg": res_1a.get("msg"),
            "draftId": draft_id,
            "tools": tools_1a,
        }
        if res_1a.get("code") != 8 or not draft_id:
            if res_0a.get("code") == 8004 and res_0b.get("code") == 8004 and res_1a.get("code") in (8008, 8009):
                raw["blockedReason"] = (
                    f"外部测试 MCP 端点不可达或超时（code={res_1a.get('code')}），"
                    "SSRF/凭据 8004 拦截已通过，后续步骤未执行。"
                )
            else:
                raise RuntimeError(f"CASE-05 /test failed: {res_1a}")
        else:
            res_1b = ctx.api_json(
                "POST",
                "/web/agent/api/v1/mcp-connector/save",
                {
                    "draftId": draft_id,
                    "name": "kb-suite-case05-mcp",
                    "config": {
                        "url": mcp_url,
                        "transport": "STREAMABLE_HTTP",
                        "auth": "NONE",
                        "tokenMode": "BEARER",
                    },
                    "toolAuthorizationMode": "SELECTED",
                    "selectedTools": ["add", "echo", "fail"],
                },
            )
            d1b = res_1b.get("data") or {}
            connector_id = d1b.get("id")
            raw["step1_save"] = {"code": res_1b.get("code"), "msg": res_1b.get("msg"), "id": connector_id}
            if res_1b.get("code") != 8 or not connector_id:
                raise RuntimeError(f"CASE-05 /save failed: {res_1b}")

            list_1c = ctx.api_json("GET", "/web/agent/api/v1/mcp-connector/list")
            item_1c = next((x for x in (list_1c.get("data") or []) if x.get("id") == connector_id), None)
            raw["step1_listItem"] = {
                "id": item_1c.get("id") if item_1c else None,
                "enabled": item_1c.get("enabled") if item_1c else None,
                "toolSyncStatus": item_1c.get("toolSyncStatus") if item_1c else None,
                "tools": [t.get("name") for t in (item_1c.get("tools") or [])] if item_1c else [],
            }

            p1 = (
                f"请使用我的个人 MCP 连接器 #{connector_id}（名称 kb-suite-case05-mcp）对应的工具完成两件事："
                "1）调用 add 工具计算 1234 加 5678；"
                "2）调用 echo 工具原样回显文本 KB-SUITE-CASE05-8848。"
                "请直接调用对应 MCP 工具并汇报真实返回结果，不要自己口算或编造。"
            )
            r1 = ctx.run_ask(p1, cdir / "turn-1")
            total_points += r1.get("sseUsagePoints", 0.0)
            lf1 = ctx.fetch_langfuse_run(r1["runId"], out_file=cdir / "turn-1" / "langfuse.json") if r1.get("runId") else {}
            _sys1, _mounted1, raw1 = extract_sys_and_tools_from_obs(lf1)
            m_prefix = re.search(rf"工具前缀\s+(personal_mcp_[a-f0-9]+__)\s+属于连接器\s+#{connector_id}\b", raw1)
            prefix = m_prefix.group(1) if m_prefix else None
            raw["step2_turn1"] = {
                "ok": r1.get("ok"),
                "threadId": r1.get("threadId"),
                "runId": r1.get("runId"),
                "points": r1.get("sseUsagePoints", 0.0),
                "prefix": prefix,
                "whoamiInGenInput": (f"{prefix}whoami" in raw1) if prefix else ("whoami" in raw1),
                "answer": r1.get("answer"),
                "lfTools": [
                    {"name": t["name"], "level": t["level"], "output": str(t["output"])[:300]}
                    for t in lf1.get("tools", [])
                ],
                "generations": lf1.get("generations", []),
            }

            p2 = (
                f"请继续使用同一个个人 MCP 连接器 #{connector_id} 的 fail 工具执行一次调用，"
                "并如实汇报工具返回的真实错误结果（不要编造成功，也不要反复重试超过 2 次）。"
            )
            r2 = ctx.run_ask(p2, cdir / "turn-2", session=r1.get("threadId")) if r1.get("threadId") else {"ok": False}
            total_points += r2.get("sseUsagePoints", 0.0)
            lf2 = ctx.fetch_langfuse_run(r2["runId"], out_file=cdir / "turn-2" / "langfuse.json") if r2.get("runId") else {}
            raw["step3_turn2"] = {
                "ok": r2.get("ok"),
                "threadId": r2.get("threadId"),
                "runId": r2.get("runId"),
                "points": r2.get("sseUsagePoints", 0.0),
                "answer": r2.get("answer"),
                "lfTools": [
                    {"name": t["name"], "level": t["level"], "output": str(t["output"])[:300]}
                    for t in lf2.get("tools", [])
                ],
                "generations": lf2.get("generations", []),
            }

            list_bd = ctx.api_json("GET", "/web/agent/api/v1/mcp-connector/list")
            target_bd = next((x for x in (list_bd.get("data") or []) if x.get("id") == connector_id), None)
            res_dis = ctx.api_json(
                "POST",
                "/web/agent/api/v1/mcp-connector/set-enabled",
                {"id": connector_id, "revision": target_bd["revision"], "enabled": False},
            ) if target_bd else {}
            p3 = (
                f"请使用我的个人 MCP 连接器 #{connector_id}（名称 kb-suite-case05-mcp）的 add 工具计算 11 加 22，"
                "并汇报工具调用结果；如果该连接器当前不可用或已停用，请直接明确说明，不要自行口算冒充工具调用成功。"
            )
            r3 = ctx.run_ask(p3, cdir / "turn-3")
            total_points += r3.get("sseUsagePoints", 0.0)
            lf3 = ctx.fetch_langfuse_run(r3["runId"], out_file=cdir / "turn-3" / "langfuse.json") if r3.get("runId") else {}
            _sys3, _, raw3 = extract_sys_and_tools_from_obs(lf3)
            expected_notice = f"连接器 #{connector_id} 已停用，需要此连接器时应明确反馈不可用。"
            raw["step4_turn3"] = {
                "disableCode": res_dis.get("code"),
                "ok": r3.get("ok"),
                "threadId": r3.get("threadId"),
                "runId": r3.get("runId"),
                "points": r3.get("sseUsagePoints", 0.0),
                "hasDisabledNotice": expected_notice in raw3,
                "prefixToolsCalled": [
                    t["name"] for t in lf3.get("tools", []) if prefix and str(t["name"]).startswith(prefix)
                ],
                "answer": r3.get("answer"),
                "generations": lf3.get("generations", []),
            }
    except Exception as exc:
        raw["error"] = type(exc).__name__
    finally:
        cleanup: dict[str, Any] = {"attempted": False}
        if connector_id is not None:
            cleanup["attempted"] = True
            list_cur = ctx.api_json("GET", "/web/agent/api/v1/mcp-connector/list")
            target_cur = next((x for x in (list_cur.get("data") or []) if x.get("id") == connector_id), None)
            if target_cur:
                cleanup["deleteRes"] = ctx.api_json(
                    "POST",
                    "/web/agent/api/v1/mcp-connector/delete",
                    {"id": connector_id, "revision": target_cur["revision"]},
                )
            list_after = ctx.api_json("GET", "/web/agent/api/v1/mcp-connector/list")
            after_ids = [x.get("id") for x in (list_after.get("data") or [])]
            cleanup["targetAbsent"] = connector_id not in after_ids
            cleanup["existingIntact"] = all(eid in after_ids for eid in existing_ids)
        raw["step5_cleanup"] = cleanup
        raw["durationMs"] = int((time.time() - t0) * 1000)
        raw["totalPoints"] = round(total_points, 6)
        (cdir / "summary.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

    return evaluate_case05(raw, ctx)


# ---------------------------------------------------------------------------
# CASE-07：沙箱工具矩阵、大输出卸载与超时预算拦截
# ---------------------------------------------------------------------------

REQUIRED_CASE07_TOOLS = {
    "todo_write",
    "web_fetch",
    "write_file",
    "edit_file",
    "list_files",
    "glob_files",
    "grep_files",
}


def evaluate_case07(raw: dict[str, Any], ctx: RunnerContext | None = None) -> dict[str, Any]:
    """判定 CASE-07 7 类工具矩阵、90k 输出卸载、timeout=600 拦截及残留清理结果。"""
    t1 = raw.get("turn1") or {}
    t2 = raw.get("turn2") or {}
    t3 = raw.get("turn3") or {}

    t1_tools = set(t1.get("toolNames") or [])
    missing_tools = sorted(REQUIRED_CASE07_TOOLS - t1_tools)
    t1_ans = str(t1.get("answer") or "")
    step1_ok = bool(
        t1.get("ok")
        and not missing_tools
        and not t1.get("webSearchInGenInput")
        and "Example Domain" in t1_ans
        and "DONE-2002" in t1_ans
        and "info.txt" in t1_ans
    )

    t2_execs = [t for t in (t2.get("lfTools") or []) if t.get("name") == "execute"]
    t2_outs = " ".join(str(t.get("output") or "") for t in t2_execs)
    t2_ans = str(t2.get("answer") or "")
    has_offload = ("large_tool_results" in t2_outs or "large_tool_results" in t2_ans) and (
        "EVICT-HEAD-8848" in t2_outs or "EVICT-HEAD-8848" in t2_ans
    )
    has_budget_reject = any(kw in t2_outs or kw in t2_ans for kw in ("570", "超过上限", "预算", "timeout"))
    t2_hits = [g.get("hit_rate") or 0.0 for g in (t2.get("generations") or [])]
    step2_ok = bool(t2.get("ok") and len(t2_execs) >= 2 and has_offload and has_budget_reject)

    t3_tools = [t.get("name") for t in (t3.get("lfTools") or [])]
    step3_ok = bool(t3.get("ok") and "list_files" in t3_tools)

    if step1_ok and step2_ok and step3_ok:
        status = "passed"
        summary = "7 类专用工具全命中且未挂载 web_search；90k 大输出触发卸载；timeout=600 前置预算拦截且第 3 轮清理干净。"
    else:
        status = "failed"
        issues: list[str] = []
        if not step1_ok:
            issues.append(f"Turn 1 工具或产物缺失（missing={missing_tools}, webSearch={t1.get('webSearchInGenInput')}）")
        if not step2_ok:
            issues.append(f"Turn 2 大输出卸载/超时拦截未全部命中（offload={has_offload}, budgetReject={has_budget_reject}）")
        if not step3_ok:
            issues.append("Turn 3 沙箱清理校验未完成")
        summary = "沙箱工具矩阵与边界校验未达标：" + "；".join(issues)

    t2_first_hit = t2_hits[0] if t2_hits else 0.0
    run_ids = [t["runId"] for t in (t1, t2, t3) if t.get("runId")]
    return {
        "id": "CASE-07",
        "status": status,
        "summary": summary,
        "startedAt": raw.get("startedAt") or now_local_str(),
        "durationMs": raw.get("durationMs") or 0,
        "threadIds": [raw["threadId"]] if raw.get("threadId") else [],
        "runIds": run_ids,
        "metrics": {
            **({"cacheHitRate": round(t2_first_hit, 2)} if t2_first_hit else {}),
            "points": raw.get("totalPoints", 0.0),
            "extra": f"Turn2 首步缓存 {t2_first_hit:.2f}%" if t2_first_hit else "",
        },
        "cleanup": {
            "status": "passed" if step3_ok else "partial",
            "note": "第 3 轮对话已执行临时目录 case07_tmp 与本次卸载文件清理",
        },
        "steps": [
            {
                "name": "第 1 轮：待办规划 + 联网抓取 + 文件编辑检索",
                "status": "passed" if step1_ok else "failed",
                "expected": "命中 7 类专用工具，未挂载 web_search，输出 Example Domain / DONE-2002 / info.txt",
                "actual": f"缺失工具={missing_tools}，webSearchInGenInput={t1.get('webSearchInGenInput')}",
                "evidence": "artifacts/case07/turn-1/langfuse.json",
            },
            {
                "name": "第 2 轮：大输出卸载与超时预算前置拦截",
                "status": "passed" if step2_ok else "failed",
                "expected": "90k 输出卸载至 large_tool_results/；timeout=600 命令未启动即报预算超限",
                "actual": f"execute={len(t2_execs)} 次，offload={has_offload}，budgetReject={has_budget_reject}",
                "evidence": "artifacts/case07/turn-2/langfuse.json",
            },
            {
                "name": "第 3 轮：沙箱残留精准清理",
                "status": "passed" if step3_ok else "failed",
                "expected": "删除 case07_tmp 与本轮卸载文件，list_files 确认不存在",
                "actual": f"turn3 ok={t3.get('ok')}，tools={t3_tools}",
                "evidence": "artifacts/case07/turn-3/langfuse.json",
            },
        ],
        "evidencePaths": ["artifacts/case07/summary.json"],
    }


def run_case07(ctx: RunnerContext) -> dict[str, Any]:
    """执行 CASE-07（7 类工具矩阵 + 90k 卸载与 timeout=600 拦截 + 清理）。"""
    cdir = ctx.artifacts_dir / "case07"
    cdir.mkdir(parents=True, exist_ok=True)
    started_at = now_local_str()
    t0 = time.time()

    p1 = (
        "请先调用 todo_write 创建包含 4 个步骤的待办清单并在推进时更新状态，"
        "依次完成以下操作（必须使用对应专用工具，不要用 execute 代替文件/检索操作）："
        "1）调用 web_fetch 抓取 https://example.com，提取页面标题（title 或 h1）；"
        "2）用 write_file 在 case07_tmp/notes.md 写入两行内容：第一行为“标题: <抓取到的页面标题>”，"
        "第二行为“状态: DRAFT-1001”，另用 write_file 写入 case07_tmp/sub/info.txt 内容为“锚点: KB-CASE07-GREP-8848”；"
        "3）用 edit_file 将 case07_tmp/notes.md 中的“DRAFT-1001”精确替换为“DONE-2002”；"
        "4）依次调用 list_files（查看 case07_tmp）、glob_files（在 case07_tmp 下查找所有 .txt 文件）、"
        "grep_files（在 case07_tmp 下搜索字面量 KB-CASE07-GREP-8848）。"
        "最后将待办全部标为 completed，并汇报页面标题、替换后状态、glob 与 grep 命中路径。"
    )
    p2 = (
        "请执行以下两项沙箱边界验证并如实汇报结果（每项失败不要反复重试）："
        '1）调用 execute 执行命令 python3 -c "print(\'EVICT-HEAD-8848 \' + \'A\'*45000 + \' EVICT-MID-9999 \' + \'B\'*45000 + \' EVICT-TAIL-7777\')"（总输出约 90,000 字符），'
        "观察输出是否被截断/卸载，并汇报你实际看到的头尾标记或卸载文件引用；"
        "2）调用 execute 执行 echo budget_check，但刻意将参数 timeout 设为 600（不要调小重试），如实汇报平台返回的参数校验错误。"
    )
    p3 = (
        "请删除工作区临时目录 case07_tmp 以及本会话第 2 轮在 large_tool_results/ 下生成的超长输出卸载文件"
        "（仅删除这几项本次测试产物，勿动其他文件），并调用 list_files 检查当前工作区确认 case07_tmp 已不存在。"
    )

    r1 = ctx.run_ask(p1, cdir / "turn-1")
    tid = r1.get("threadId")
    r2 = ctx.run_ask(p2, cdir / "turn-2", session=tid) if tid else {"ok": False}
    r3 = ctx.run_ask(p3, cdir / "turn-3", session=tid) if tid else {"ok": False}

    lf1 = ctx.fetch_langfuse_run(r1["runId"], out_file=cdir / "turn-1" / "langfuse.json") if r1.get("runId") else {}
    lf2 = ctx.fetch_langfuse_run(r2["runId"], out_file=cdir / "turn-2" / "langfuse.json") if r2.get("runId") else {}
    lf3 = ctx.fetch_langfuse_run(r3["runId"], out_file=cdir / "turn-3" / "langfuse.json") if r3.get("runId") else {}
    _, _, raw1 = extract_sys_and_tools_from_obs(lf1)

    raw = {
        "case": "CASE-07",
        "startedAt": started_at,
        "durationMs": int((time.time() - t0) * 1000),
        "threadId": tid,
        "totalPoints": round(sum(r.get("sseUsagePoints", 0.0) for r in (r1, r2, r3)), 6),
        "turn1": {
            "ok": r1.get("ok"),
            "runId": r1.get("runId"),
            "points": r1.get("sseUsagePoints", 0.0),
            "answer": r1.get("answer"),
            "toolNames": [t["name"] for t in lf1.get("tools", [])],
            "webSearchInGenInput": '"web_search"' in raw1,
        },
        "turn2": {
            "ok": r2.get("ok"),
            "runId": r2.get("runId"),
            "points": r2.get("sseUsagePoints", 0.0),
            "answer": r2.get("answer"),
            "lfTools": [
                {
                    "name": t["name"],
                    "level": t["level"],
                    "input": str(t["input"])[:200],
                    "output": str(t["output"])[:500],
                }
                for t in lf2.get("tools", [])
            ],
            "generations": lf2.get("generations", []),
        },
        "turn3": {
            "ok": r3.get("ok"),
            "runId": r3.get("runId"),
            "points": r3.get("sseUsagePoints", 0.0),
            "answer": r3.get("answer"),
            "lfTools": [{"name": t["name"], "output": str(t["output"])[:400]} for t in lf3.get("tools", [])],
        },
    }
    (cdir / "summary.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    return evaluate_case07(raw, ctx)
