"""定时调度、运行治理/积分对账、个人 Skill 与 AI 图像生成用例（CASE-06、CASE-08、CASE-09、CASE-10）。"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta
from decimal import Decimal
import json
import re
import secrets
import time
from typing import Any, Iterator
import urllib.error
import urllib.parse

from .common import (
    CST,
    RunnerContext,
    _msg_text,
    _parse_gen_input,
    extract_records,
    extract_sse_usage_points,
    has_real_memory_index,
    maintenance_blocker,
    now_local_str,
    unpack_zip_texts,
)


# ---------------------------------------------------------------------------
# CASE-06：定时任务创建、调度执行与上下文隔离
# ---------------------------------------------------------------------------


_SCHEDULE_API = "/web/agent/api/v1/schedule/"
_INITIAL = "KB-SUITE-06-初版"
_RENAMED = "KB-SUITE-06-更新版"
_MARKER = "KB-SUITE-SCHED-OK-8848"
_TURN_TOOLS = (
    ["create_schedule", "list_schedules"],
    ["update_schedule_info", "pause_schedule", "list_schedules", "resume_schedule"],
    ["update_schedule_frequency"],
    ["delete_schedule", "list_schedules"],
)


class _ScheduleBlocked(Exception):
    """证据不足时停止调度操作。仅使用固定文案，避免暴露接口原文。"""


class _ScheduleFailure(Exception):
    """已有明确失败证据。"""


def _schedule_data(resp):
    if (not isinstance(resp, dict) or resp.get("code") != 8 or resp.get("success", True) is not True
            or resp.get("ok", True) is not True or not 200 <= resp.get("httpStatus", 200) < 300):
        raise _ScheduleBlocked("定时任务接口未成功")
    return resp.get("data")


def _schedule_pages(ctx, endpoint, size):
    """按 RespByPage 读取；接口未提供总数时，以不足一页为终点。"""
    received = 0
    expected = None
    for page in range(1, 1001):
        data = _schedule_data(ctx.api_json("POST", _SCHEDULE_API + endpoint, {"pageNum": page, "pageSize": size}))
        rows = data.get("resultlist") if isinstance(data, dict) else None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise _ScheduleBlocked("定时任务分页明细缺失")
        if int(data.get("pageNum", data.get("curPage", page))) != page:
            raise _ScheduleBlocked("定时任务页码错位")
        received += len(rows)
        total = data.get("total", data.get("totalCount", data.get("totalRows")))
        if total is not None:
            if expected is not None and expected != int(total):
                raise _ScheduleBlocked("读取期间定时任务数量变化")
            expected = int(total)
        pages = data.get("pages", data.get("totalPages", data.get("totalPage")))
        more = data.get("hasNext", data.get("hasNextPage"))
        if pages is not None:
            if more is not None and more != (page < int(pages)):
                raise _ScheduleBlocked("定时任务页数不一致")
            more = page < int(pages)
        if expected is not None:
            if received > expected or (more is not None and more != (received < expected)):
                raise _ScheduleBlocked("定时任务分页计数不一致")
            more = received < expected
        if more is None:
            more = len(rows) >= int(data.get("pageSize", size))
        if more and not rows:
            raise _ScheduleBlocked("定时任务分页不完整")
        yield from rows
        if not more:
            return
    raise _ScheduleBlocked("定时任务分页未结束")


def _task_id(value):
    if not re.fullmatch(r"[1-9][0-9]*", str(value)):
        raise _ScheduleBlocked("任务 ID 缺失或无效")
    return int(value)


def schedule_snapshot(ctx: RunnerContext) -> dict[int, dict[str, Any]]:
    """只读全量任务，拒绝重复页、缺少状态或 ID 无效的快照。"""
    result = {}
    for row in _schedule_pages(ctx, "scheduled", 50):
        key = _task_id(row.get("taskId"))
        if key in result or not isinstance(row.get("triggerStatus"), str) or not row["triggerStatus"].strip():
            raise _ScheduleBlocked("定时任务 ID 重复或状态缺失")
        result[key] = row
    return result


def schedule_executions(ctx: RunnerContext, task_id: int) -> Iterator[dict[str, Any]]:
    """按分页接口顺序遍历目标任务的执行记录，允许取到所需终态后提前结束。"""
    key = str(_task_id(task_id))
    for record in _schedule_pages(ctx, "executions", 20):
        if str(record.get("taskId")) == key:
            yield record


def _task_ids(text: str) -> set[int]:
    # 仅接受有标签的完整正整数。避开 userId、runId 和小数前缀。
    pattern = r"""(?:任务\s*ID|task_?id|任务编号|(?<!\w)ID)\s*["']?\s*[:：=]\s*["']?([0-9]+)\b(?![.-]\d)"""
    return {_task_id(value) for value in re.findall(pattern, text, re.I)}


def _unwrap_tool_output(raw: Any) -> tuple[str, dict[str, Any] | None]:
    """解包 Langfuse v1/v2 工具输出（兼容 dict、[{"text": "..."}] 及双层转义 JSON 字符串），还原真实换行。"""
    cur = raw
    last_dict: dict[str, Any] | None = None
    for _ in range(5):
        if isinstance(cur, str):
            stripped = cur.strip()
            if not stripped:
                return "", last_dict
            if stripped[0] in ('"', "{", "["):
                try:
                    parsed = json.loads(stripped)
                except ValueError:
                    return stripped, last_dict
                if isinstance(parsed, (str, dict, list)):
                    cur = parsed
                    continue
            return stripped, last_dict
        if isinstance(cur, list):
            texts = [item["text"] for item in cur if isinstance(item, dict) and isinstance(item.get("text"), str)]
            if len(texts) == 1:
                cur = texts[0]
                continue
            if len(texts) > 1:
                parts: list[str] = []
                for txt in texts:
                    sub_text, sub_dict = _unwrap_tool_output(txt)
                    if sub_dict is not None and last_dict is None:
                        last_dict = sub_dict
                    if sub_text:
                        parts.append(sub_text)
                return "\n".join(parts).strip(), last_dict
            return json.dumps(cur, ensure_ascii=False).strip(), last_dict
        if isinstance(cur, dict):
            if set(cur.keys()) == {"text"} and isinstance(cur.get("text"), str):
                cur = cur["text"]
                continue
            last_dict = cur
            return json.dumps(cur, ensure_ascii=False).strip(), last_dict
        if cur is None:
            return "", last_dict
        return str(cur).strip(), last_dict
    return (cur.strip() if isinstance(cur, str) else json.dumps(cur, ensure_ascii=False).strip()), last_dict


def _tool_result(tool):
    text, obj = _unwrap_tool_output(tool.get("output"))
    if not text:
        raise _ScheduleBlocked("定时任务工具未返回可核验结果")
    if (str(tool.get("level")).upper() in {"ERROR", "WARNING"}
            or re.search(r"❌|失败|未成功|错误|异常|拒绝|无法|未创建|未能创建|已存在|error|fail(?:ed|ure)?\b", text, re.I)
            or (isinstance(obj, dict) and (obj.get("success", True) is not True
                or obj.get("ok", True) is not True or obj.get("error") or obj.get("code", 8) != 8))):
        raise _ScheduleFailure("定时任务工具明确返回异常")
    return text


def created_schedule_id(tools: list[dict[str, Any]]) -> int:
    """解析本轮唯一的成功创建回执。调用方仍须确认来源、基线及同 ID 回读。"""
    creates = [t for t in tools if t.get("name") == "create_schedule"]
    if len(creates) != 1:
        raise _ScheduleBlocked("本轮未取得唯一的创建回执")
    text = _tool_result(creates[0])
    _, obj = _unwrap_tool_output(creates[0].get("output"))
    success = isinstance(obj, dict) and (obj.get("code") == 8 or obj.get("success") is True)
    ids = _task_ids(text)
    task_label = re.search(r"任务\s*ID|任务编号|(?<![A-Za-z])task_?id", text, re.I)
    if not task_label or len(ids) != 1 or not (success or re.search(r"创建成功|成功创建|已创建|✅[^\n]*创建", text)):
        raise _ScheduleBlocked("创建回执缺少明确的成功标志或唯一任务 ID")
    return ids.pop()


def _turn_tools_match(index: int, names: list[str]) -> bool:
    """核验定时任务各轮工具顺序；第 2/3 轮允许在变更工具后追加 1 次只读 list_schedules 复核。"""
    expected = _TURN_TOOLS[index - 1]
    if names == expected:
        return True
    if index in (2, 3) and names == expected + ["list_schedules"]:
        return True
    return False


def _check_schedule_tools(index, tools, task_id):
    names = [t.get("name") for t in tools]
    if not _turn_tools_match(index, names):
        raise _ScheduleFailure("定时任务工具调用顺序或次数不符")
    for pos, tool in enumerate(tools):
        name = tool["name"]
        text = _tool_result(tool)
        if name == "list_schedules":
            # 第 2 轮仅对暂停后、恢复前的第 3 步列表核对“已暂停”；恢复后的可选只读复核不再要求已暂停。
            if index == 2 and pos == 2 and not any("已暂停" in line and _task_ids(line) == {task_id} for line in text.splitlines()):
                raise _ScheduleBlocked("列表未确认暂停")
            if index == 4 and task_id in _task_ids(text):
                raise _ScheduleFailure("删除后工具列表仍有目标任务")
        elif name != "create_schedule":
            ids = _task_ids(str(tool.get("input") or "")) | _task_ids(text)
            if ids and ids != {task_id}:
                raise _ScheduleFailure("变更工具指向了其他任务")
            if not ids or not re.search(r"✅|成功|已更新|已暂停|已恢复|已删除", text):
                raise _ScheduleBlocked("变更工具缺少目标 ID 或成功回执")


def evaluate_case06(raw: dict[str, Any], ctx: RunnerContext | None = None) -> dict[str, Any]:
    """根据 CASE-06 管理工具命中、XXL-JOB 触发及隔离信息判定状态。"""
    t1, t2, t3, t4 = turns = [raw.get(f"turn{i}") or {} for i in range(1, 5)]
    s4 = raw.get("step4") or {}
    cleanup = raw.get("cleanup") or {}
    owned = raw.get("ownershipVerified") is True and bool(raw.get("taskId"))

    def verified(i):
        turn = turns[i]
        return turn.get("ok") is True and turn.get("verified") is True and _turn_tools_match(i + 1, turn.get("tools") or [])

    management = owned and all(verified(i) for i in range(3))
    deletion = owned and verified(3) and not cleanup.get("fallbackAttempted")
    cleanup_ok = (owned and cleanup.get("absentAfter") is True and cleanup.get("baselineIntact") is True
                  and not cleanup.get("error"))
    cron_triggered = s4.get("cronTriggered") is True
    mem_tools = s4.get("mountedMemoryTools")
    mem_isolation_ok = isinstance(mem_tools, list) and (
        (mem_tools == [] and s4.get("hasMemoryIndex") is False)
        or (mem_tools == ["memory_read"] and isinstance(s4.get("hasMemoryIndex"), bool))
    )
    sched_ok = (
        cron_triggered and s4.get("execStatus") == "success"
        and str(s4.get("schedThreadId", "")).startswith("sched_")
        and s4.get("answerMatched") is True
        and s4.get("mountedScheduleTools") == []
        and mem_isolation_ok
    )
    step4_status = "passed" if sched_ok else ("failed" if cron_triggered and not raw.get("blockedReason") else "blocked")
    if raw.get("blockedReason"):
        status, summary = "blocked", raw["blockedReason"]
    elif raw.get("error") or not (management and deletion and cleanup_ok):
        status = "failed"
        summary = raw.get("error") or "定时管理工具、对话删除或存量核验未通过。"
    elif not cron_triggered:
        status, summary = "blocked", "等待 XXL-JOB 到点触发超时。"
    elif sched_ok:
        status, summary = "passed", "定时管理工具、触发暗号、定时会话隔离及删除后存量核验通过。"
    else:
        status, summary = "failed", "触发状态、回复暗号或定时会话隔离未通过。"

    if cleanup_ok:
        note = f"taskId={raw['taskId']} 已清理，存量任务状态不变。"
        if cleanup.get("fallbackAttempted"):
            note = "使用接口兜底。" + note
    elif not raw.get("creationAttempted") and not owned:
        note = "创建前已停止。"
    elif not owned:
        note = "归属未确认，禁止后续变更及删除。请人工核查本次可能残留的周期任务。"
    else:
        note = f"taskId={raw['taskId']} 清理或存量状态未核实，请人工核查。"
    thread_ids = [x for x in (t1.get("threadId"), s4.get("schedThreadId")) if x]
    run_ids = [t["runId"] for t in (t1, t2, t3, t4) if t.get("runId")]
    evidence_paths = ["artifacts/case06/summary.json"]
    if "hasMemoryIndex" in s4:
        evidence_paths.append("artifacts/case06/sched_langfuse.json")

    allow_manual = bool(getattr(ctx, "allow_manual_schedule_trigger", False))
    calibrations = (
        ["已开启人工触发兜底提示：若预生产/测试环境 XXL-JOB 执行器未常驻，可在后台手工触发后核对隔离会话。"]
        if status == "blocked" and allow_manual and not raw.get("blockedReason")
        else []
    )

    res = {
        "id": "CASE-06",
        "status": status,
        "summary": summary,
        "startedAt": raw.get("startedAt") or now_local_str(),
        "durationMs": raw.get("durationMs") or 0,
        "threadIds": thread_ids,
        "runIds": run_ids,
        "metrics": {
            "points": raw.get("totalPoints", 0.0),
            "extra": f"taskId={raw.get('taskId')}",
        },
        "cleanup": {
            "status": "passed" if cleanup_ok else ("partial" if owned or raw.get("creationAttempted") else "not_needed"),
            "note": note,
        },
        "steps": [
            {
                "name": "第 1–3 轮：创建/改写/暂停/查状态/恢复/改频",
                "status": "passed" if management else status,
                "expected": "依次命中 6 个定时任务管理/查询工具并更新至近期分钟",
                "actual": f"taskId={raw.get('taskId')}，归属确认={owned}，管理步骤已核实={management}",
                "evidence": "artifacts/case06/summary.json",
            },
            {
                "name": "Step 4：XXL-JOB 到点触发与定时会话隔离",
                "status": step4_status,
                "expected": "Cron 准时触发输出 KB-SUITE-SCHED-OK-8848，无调度工具且无记忆写删工具（#93817 个人定时允许只读 memory_read）",
                "actual": (
                    f"触发状态={s4.get('execStatus')}，memIdx={s4.get('hasMemoryIndex')}，"
                    f"schedTools={s4.get('mountedScheduleTools')}，memTools={s4.get('mountedMemoryTools')}"
                    if cron_triggered
                    else raw.get("blockedReason") or raw.get("error") or "等待到点触发超时（executions 未见 success/failed 记录）"
                ),
                "evidence": "artifacts/case06/sched_langfuse.json" if "hasMemoryIndex" in s4 else "artifacts/case06/summary.json",
            },
            {
                "name": "第 4 轮：对话删除与存量核验",
                "status": "passed" if deletion and cleanup_ok else status,
                "expected": "delete_schedule 删除后列表无残留且原有任务无损",
                "actual": f"对话删除={deletion}，absentAfter={cleanup.get('absentAfter')}，baselineIntact={cleanup.get('baselineIntact')}",
                "evidence": "artifacts/case06/summary.json",
            },
        ],
        "evidencePaths": evidence_paths,
    }
    if calibrations:
        res["calibrations"] = calibrations
    return res


def run_case06(ctx: RunnerContext) -> dict[str, Any]:
    """执行 CASE-06（7 项定时管理操作 + XXL-JOB 到点验证 + finally 清理）。"""
    cdir = ctx.artifacts_dir / "case06"
    cdir.mkdir(parents=True, exist_ok=True)
    started_at = now_local_str()
    t0 = time.time()
    raw: dict[str, Any] = {"case": "CASE-06", "startedAt": started_at}
    task_id: int | None = None
    total_points = 0.0

    baseline: dict[int, str] = {}
    tid = None
    run_ids = set()

    def ask(index, prompt):
        nonlocal total_points
        out = cdir / f"turn-{index}"
        result = ctx.run_ask(prompt, out, session=tid) if tid else ctx.run_ask(prompt, out)
        total_points += result.get("sseUsagePoints", 0.0)
        run_id, thread = result.get("runId"), result.get("threadId")
        turn = raw[f"turn{index}"] = {
            "threadId": thread, "runId": run_id, "ok": result.get("ok"),
            "points": result.get("sseUsagePoints", 0.0),
        }
        if result.get("ok") is not True or result.get("exitCode", 0) != 0:
            raise _ScheduleBlocked(f"第 {index} 轮未成功，停止后续操作。")
        if not thread or (tid and thread != tid) or not run_id or run_id in run_ids:
            raise _ScheduleBlocked(f"第 {index} 轮会话或运行标识异常。")
        run_ids.add(run_id)
        trace = ctx.fetch_langfuse_run(run_id, out_file=out / "langfuse.json")
        if trace.get("rootEnded") is not True:
            raise _ScheduleBlocked(f"第 {index} 轮观测链路未收口。")
        tools = trace.get("tools") or []
        turn["tools"] = [t.get("name") for t in tools]
        return tools

    def check_running(item, name):
        if not item or item.get("name") != name or item.get("triggerStatus") != "RUNNING":
            raise _ScheduleBlocked("未能复核本轮定时任务名称及运行状态。")

    try:
        baseline = {k: v["triggerStatus"] for k, v in schedule_snapshot(ctx).items()}
        raw["baselineStatus"] = baseline
        p1 = (
            "请调用 create_schedule 创建一个每日定时任务：名称为「KB-SUITE-06-初版」，"
            "频率类型 DAILY，时间为每天 23:59，执行指令为“只回复初版文案，不要调用任何工具”。"
            "创建完成后立即调用 list_schedules 查询我的定时任务列表，并返回该任务的任务 ID 和当前状态。"
        )
        raw["creationAttempted"] = True
        tools = ask(1, p1)
        tid = raw["turn1"]["threadId"]
        created = raw["createdTaskId"] = created_schedule_id(tools)
        if created in baseline:
            raise _ScheduleBlocked("创建回执指向存量任务，已停止所有后续变更。")
        item = schedule_snapshot(ctx).get(created)
        if not item or item.get("name") != _INITIAL:
            raise _ScheduleBlocked("创建回执未与新任务交叉确认，已停止所有后续变更。")
        # 仅在确认归属后才向后续提示词和 finally 暴露 ID。
        task_id = raw["taskId"] = created
        raw["ownershipVerified"] = True
        _check_schedule_tools(1, tools, task_id)
        check_running(item, _INITIAL)
        raw["turn1"]["verified"] = True

        p2 = (
            f"请对刚才创建的定时任务 ID {task_id} 依次执行以下 4 步并汇报每步结果："
            "1）调用 update_schedule_info 将名称改为「KB-SUITE-06-更新版」，并将执行指令改为“只回复固定暗号 KB-SUITE-SCHED-OK-8848，不要调用任何工具”；"
            "2）调用 pause_schedule 暂停该任务；"
            "3）调用 list_schedules 确认其状态已变为已暂停；"
            "4）调用 resume_schedule 恢复该任务运行。"
        )
        _check_schedule_tools(2, ask(2, p2), task_id)
        check_running(schedule_snapshot(ctx).get(task_id), _RENAMED)
        raw["turn2"]["verified"] = True

        now_cst = datetime.now(CST)
        delta_min = 2 if now_cst.second <= 38 else 3
        target_dt = (now_cst + timedelta(minutes=delta_min)).replace(second=0, microsecond=0)
        p3 = (
            f"请调用 update_schedule_frequency 将定时任务 ID {task_id} 的执行频率更新为 DAILY、"
            f"每天 {target_dt.hour} 点 {target_dt.minute} 分，并返回更新后的下次执行时间。"
        )
        _check_schedule_tools(3, ask(3, p3), task_id)
        check_running(schedule_snapshot(ctx).get(task_id), _RENAMED)
        raw["turn3"].update(verified=True, targetCst=target_dt.isoformat())

        deadline = target_dt + timedelta(seconds=75)
        step = raw["step4"] = {"cronTriggered": False}
        while (observed := datetime.now(CST)) <= deadline:
            hit = next((e for e in schedule_executions(ctx, task_id) if e.get("status") in ("success", "failed")), None)
            if hit:
                if observed < target_dt:
                    raise _ScheduleBlocked("目标时间前已出现终态记录，无法确认本次按时触发。")
                step.update(cronTriggered=True, execStatus=hit["status"], schedThreadId=hit.get("threadId"))
                break
            time.sleep(8)

        sched_thread = step.get("schedThreadId")
        if step.get("execStatus") == "success" and str(sched_thread).startswith("sched_"):
            data = _schedule_data(ctx.api_json("POST", "/web/agent/api/v1/messages/list",
                                              {"sessionId": sched_thread, "limit": 20}))
            messages = data if isinstance(data, list) else (data or {}).get("messages", [])
            step["answerMatched"] = any(
                m.get("role") == "assistant" and _MARKER in str(m.get("content") or "") for m in messages
            )
            trace = ctx.fetch_langfuse_session(sched_thread, out_file=cdir / "sched_langfuse.json")
            inputs = [_parse_gen_input(o.get("input")) for o in trace.get("raw", []) if o.get("type") == "GENERATION"]
            if trace.get("rootEnded") is not True or not inputs:
                raise _ScheduleBlocked("定时会话缺少完整观测证据。")
            mounted = set()
            for entry in inputs:
                if not isinstance(entry, dict) or not isinstance(entry.get("tools"), list) or not (
                    entry.get("sysPrompt") or any(
                        isinstance(m, dict) and m.get("role") == "system" and _msg_text(m)
                        for m in entry.get("messages", [])
                    )
                ):
                    raise _ScheduleBlocked("缺少定时会话系统提示词或工具清单。")
                for tool in entry["tools"]:
                    name = tool.get("name") or (tool.get("function") or {}).get("name")
                    if not name:
                        raise _ScheduleBlocked("定时会话工具名缺失。")
                    mounted.add(name)
            step.update(
                hasMemoryIndex=has_real_memory_index(trace),
                mountedScheduleTools=sorted(n for n in mounted if "schedule" in n),
                mountedMemoryTools=sorted(n for n in mounted if n.startswith("memory_")),
            )

        check_running(schedule_snapshot(ctx).get(task_id), _RENAMED)
        p4 = f"请调用 delete_schedule 删除定时任务 ID {task_id}，再调用 list_schedules 确认该任务已从列表中移除。"
        _check_schedule_tools(4, ask(4, p4), task_id)
        raw["turn4"]["verified"] = True
    except _ScheduleFailure as exc:
        raw["error"] = str(exc)
    except _ScheduleBlocked as exc:
        raw["blockedReason"] = str(exc)
    except Exception as exc:
        raw["blockedReason"] = f"定时任务执行或取证中断（{type(exc).__name__}）。"
    finally:
        cleanup: dict[str, Any] = {"taskId": task_id}
        if raw.get("creationAttempted"):
            try:
                after = schedule_snapshot(ctx)
                if task_id is not None and task_id in after:
                    if task_id in baseline or after[task_id].get("name") not in (_INITIAL, _RENAMED):
                        raise _ScheduleBlocked("归属发生变化")
                    cleanup["fallbackAttempted"] = True
                    try:
                        response = ctx.api_json("POST", f"{_SCHEDULE_API}delete?taskId={task_id}", {})
                        _schedule_data(response)
                    except Exception as exc:
                        cleanup["error"] = f"兜底删除未确认成功（{type(exc).__name__}）"
                    # 失败或超时同样只读复查，避免盲目重复删除。
                    after = schedule_snapshot(ctx)
                cleanup["absentAfter"] = task_id is not None and task_id not in after
                cleanup["baselineIntact"] = all(
                    k in after and after[k]["triggerStatus"] == status for k, status in baseline.items()
                )
                cleanup["otherNewCount"] = len(set(after) - set(baseline) - {task_id})
            except Exception as exc:
                cleanup["error"] = f"未完成清理复核（{type(exc).__name__}）"
        raw["cleanup"] = cleanup
        raw["durationMs"] = int((time.time() - t0) * 1000)
        raw["totalPoints"] = round(total_points, 6)
        (cdir / "summary.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

    return evaluate_case06(raw, ctx)


# ---------------------------------------------------------------------------
# CASE-08：运行态并发/断连重放/取消中断与四方积分对账
# ---------------------------------------------------------------------------


def _dec(val: Any) -> Decimal:
    return Decimal(str(val if val not in (None, "") else "0"))


def _detect_case08_leak(tool_out: str, answer: str) -> bool:
    """判定 Step 3 沙箱检查是否真实报告了文件泄漏（避免回答引述命令中的 'LEAKED' 字面量误判）。"""
    tool_lines = [line.strip() for line in (tool_out or "").splitlines() if line.strip()]
    if any(line == "LEAKED" for line in tool_lines):
        return True
    if "ABSENT" in tool_lines:
        return False
    if re.search(r"(?<![\"'`])LEAKED(?![\"'`])", tool_out or ""):
        return True
    return bool(re.search(r"(?<![\"'`])LEAKED(?![\"'`])", answer or ""))


def evaluate_case08(raw: dict[str, Any], ctx: RunnerContext | None = None) -> dict[str, Any]:
    """判定 CASE-08 阻塞条件、断连重放、取消真中断及四方积分严格闭合。"""
    if raw.get("blockedReason"):
        return {
            "id": "CASE-08",
            "status": "blocked",
            "summary": raw["blockedReason"],
            "startedAt": raw.get("startedAt") or now_local_str(),
            "durationMs": raw.get("durationMs") or 0,
            "threadIds": [raw["threadId"]] if raw.get("threadId") else [],
            "runIds": [],
            "metrics": {"points": 0.0},
            "cleanup": {"status": "not_needed", "note": "前置门槛未满足，未发起运行时测试"},
            "steps": [
                {
                    "name": "前置门禁：维护窗口与余额核对",
                    "status": "blocked",
                    "expected": "非维护窗口且账号积分余额 > 10",
                    "actual": raw["blockedReason"],
                    "evidence": "artifacts/case08/summary.json",
                }
            ],
            "evidencePaths": ["artifacts/case08/summary.json"],
        }

    s1 = raw.get("step1") or {}
    s2 = raw.get("step2") or {}
    s3 = raw.get("step3") or {}
    rec = raw.get("step4_reconcile") or {}
    per_run = rec.get("perRun") or {}

    conc_has_4006 = any(
        "4006" in json.dumps(e, ensure_ascii=False) or "并发" in json.dumps(e, ensure_ascii=False)
        for e in (s1.get("concErrors") or [])
    )
    step1_ok = bool(
        s1.get("threadInActiveDuring")
        and conc_has_4006
        and s1.get("observeReplayedStarted")
        and s1.get("observeFinished")
        and "CASE08-OBSERVE-OK-8848" in str(s1.get("observeAnswer") or "")
        and not s1.get("threadInActiveAfter")
    )

    s2_tools = s2.get("sseToolStarts") or []
    step2_ok = bool(
        s2.get("cancelCode") == 8
        and s2.get("hasCancelled")
        and not s2.get("hasRunFinished")
        and "write_file" not in s2_tools
        and not s2.get("threadInActiveAfter")
    )

    step3_ok = bool(
        s3.get("finished")
        and not s3.get("errors")
        and ("ABSENT" in str(s3.get("toolOut") or "") or "ABSENT" in str(s3.get("answer") or ""))
        and "未生成且会话正常" in str(s3.get("answer") or "")
    )

    bal_delta = _dec(rec.get("balanceDelta"))
    today_delta = _dec(rec.get("todayConsumedDelta"))
    r1_meta = per_run.get("RUN_1") or {}
    r2_meta = per_run.get("RUN_2") or {}
    r3_meta = per_run.get("RUN_3") or {}
    r4006_meta = per_run.get("RUN_4006") or {}

    sum_consume = _dec(r1_meta.get("consumePoints")) + _dec(r2_meta.get("consumePoints")) + _dec(r3_meta.get("consumePoints"))
    step4_ok = bool(
        bal_delta > Decimal("0")
        and bal_delta == today_delta
        and bal_delta == sum_consume
        and r1_meta.get("consumeCount") == 1
        and r3_meta.get("consumeCount") == 1
        and (r4006_meta.get("consumeCount") or 0) == 0
        and (r4006_meta.get("deductCount") or 0) == 0
        and (r4006_meta.get("lfObsCount") or 0) == 0
    )

    all_gens = (
        (r1_meta.get("lfGenerations") or [])
        + (r2_meta.get("lfGenerations") or [])
        + (r3_meta.get("lfGenerations") or [])
    )
    peak_cache = max((g.get("hit_rate") or 0.0 for g in all_gens), default=0.0)

    if step1_ok and step2_ok and step3_ok and step4_ok and not raw.get("leakedCleanupTriggered") and not raw.get("error"):
        status = "passed"
        summary = (
            f"断连重放、并发 4006 拦截、/run/cancel 真中断、立即续问不锁死全通过；"
            f"账户/流水/SSE/Langfuse 四方对账严格闭合（{bal_delta} 积分）。"
        )
    else:
        status = "failed"
        issues: list[str] = []
        if not step1_ok:
            issues.append("断连重放/并发 4006 未达标")
        if not step2_ok or not step3_ok:
            issues.append("取消真中断或续问恢复未达标")
        if raw.get("leakedCleanupTriggered"):
            issues.append("检测到残留测试文件并已触发兜底清理")
        if not step4_ok:
            issues.append(f"四方对账未闭合（bal={bal_delta}, today={today_delta}, runs={sum_consume}）")
        if raw.get("error"):
            issues.append(f"异常 {raw['error']}")
        summary = "运行治理与四方积分对账未通过：" + "；".join(issues)

    run_ids = [
        rid
        for rid in (s1.get("run1"), s1.get("run4006"), s2.get("run2"), s3.get("run3"))
        if rid
    ]
    return {
        "id": "CASE-08",
        "status": status,
        "summary": summary,
        "startedAt": raw.get("startedAt") or now_local_str(),
        "durationMs": raw.get("durationMs") or 0,
        "threadIds": [raw["threadId"]] if raw.get("threadId") else [],
        "runIds": run_ids,
        "metrics": {
            **({"cacheHitRate": round(peak_cache, 2)} if peak_cache else {}),
            "points": float(bal_delta),
            "extra": f"balanceDelta={bal_delta} == todayDelta={today_delta} == 三轮之和={sum_consume}",
        },
        "cleanup": {
            "status": "passed" if not raw.get("leakedCleanupTriggered") else "partial",
            "note": "取消真中断未生成 case08_cancel_should_not_exist.txt（ABSENT）"
            if not raw.get("leakedCleanupTriggered")
            else "检测到残留测试文件并已触发兜底清理",
        },
        "steps": [
            {
                "name": "Step 1：SSE 断连、并发 4006 与 /run/observe 全量重放",
                "status": "passed" if step1_ok else "failed",
                "expected": "活跃可见、并发返 4006、observe 交付 CASE08-OBSERVE-OK-8848 后释放",
                "actual": f"activeDuring={s1.get('threadInActiveDuring')}，4006={conc_has_4006}，observeFinished={s1.get('observeFinished')}",
                "evidence": "artifacts/case08/langfuse_RUN_1.json",
            },
            {
                "name": "Step 2–3：/run/cancel 真中断与立即续问防锁死",
                "status": "passed" if (step2_ok and step3_ok) else "failed",
                "expected": "收尾 CUSTOM(cancelled)、write_file=0、续问输出 ABSENT 与「未生成且会话正常」",
                "actual": f"cancel={s2.get('cancelCode')}，hasCancelled={s2.get('hasCancelled')}，s3Finished={s3.get('finished')}",
                "evidence": "artifacts/case08/langfuse_RUN_2.json",
            },
            {
                "name": "Step 4：积分与 Langfuse 四方对账",
                "status": "passed" if step4_ok else "failed",
                "expected": "净扣=今日增量=三轮之和，每轮 1 条 CONSUME，RUN_4006 零记录",
                "actual": f"balDelta={bal_delta}，todayDelta={today_delta}，sum={sum_consume}，4006_obs={r4006_meta.get('lfObsCount')}",
                "evidence": "artifacts/case08/summary.json",
            },
        ],
        "evidencePaths": ["artifacts/case08/summary.json"],
    }


def run_case08(ctx: RunnerContext) -> dict[str, Any]:
    """执行 CASE-08（禁止在内部刷新 login 令牌，保护积分基线精确对账）。"""
    cdir = ctx.artifacts_dir / "case08"
    cdir.mkdir(parents=True, exist_ok=True)
    started_at = now_local_str()
    t0 = time.time()

    thread_id = f"thread_case08_{secrets.token_hex(6)}"
    reason = maintenance_blocker(ctx)
    if reason:
        raw = {
            "case": "CASE-08",
            "startedAt": started_at,
            "durationMs": int((time.time() - t0) * 1000),
            "threadId": thread_id,
            "blockedReason": reason,
        }
        (cdir / "summary.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        return evaluate_case08(raw, ctx)

    acc0 = ctx.api_json("POST", "/web/agent/api/v1/points/account", {})
    bal_before = _dec((acc0.get("data") or {}).get("balance"))
    today_before = _dec((acc0.get("data") or {}).get("todayConsumed"))

    if bal_before <= Decimal("10"):
        raw = {
            "case": "CASE-08",
            "startedAt": started_at,
            "durationMs": int((time.time() - t0) * 1000),
            "threadId": thread_id,
            "blockedReason": f"账号积分余额 {bal_before} ≤ 10，未达到 CASE-08 前置门槛，已跳过执行。",
        }
        (cdir / "summary.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        return evaluate_case08(raw, ctx)

    def make_payload(prompt: str) -> dict[str, Any]:
        return {"threadId": thread_id, "message": {"role": "user", "content": [{"type": "text", "text": prompt}]}}

    run_1 = run_4006 = run_2 = run_3 = None
    need_cleanup = False
    raw: dict[str, Any] = {"case": "CASE-08", "startedAt": started_at, "threadId": thread_id}

    try:
        p1 = (
            '请调用 execute 执行命令 python3 -c "import time; time.sleep(8); print(\'CASE08_OBS_STEP_DONE\')"'
            "，命令完成后回复固定暗号 CASE08-OBSERVE-OK-8848，不要执行其他操作。"
        )
        saw_started = saw_tool = False
        resp1 = ctx.open_sse("/service/agent/api/v1/agent/run", make_payload(p1), timeout=60)
        try:
            for ev in ctx.iter_sse(resp1):
                if ev.get("runId") and not run_1:
                    run_1 = ev["runId"]
                if ev.get("type") == "RUN_STARTED":
                    saw_started = True
                if ev.get("type") == "TOOL_CALL_START":
                    saw_tool = True
                if saw_started and saw_tool and ev.get("type") == "TOOL_CALL_END":
                    break
        finally:
            resp1.close()

        act_during = ctx.api_json("POST", "/service/agent/api/v1/agent/run/active", {})

        conc_events: list[dict[str, Any]] = []
        try:
            rc = ctx.open_sse("/service/agent/api/v1/agent/run", make_payload("并发冲突探测消息"), timeout=20)
            try:
                for ev in ctx.iter_sse(rc):
                    conc_events.append(ev)
                    if ev.get("runId") and not run_4006:
                        run_4006 = ev["runId"]
            finally:
                rc.close()
        except urllib.error.HTTPError as e:
            conc_events.append({"httpError": e.code, "body": e.read().decode("utf-8", errors="replace")[:300]})

        obs_events: list[dict[str, Any]] = []
        ro = ctx.open_sse(
            f"/service/agent/api/v1/agent/run/observe?threadId={urllib.parse.quote(thread_id)}",
            None,
            timeout=120,
        )
        try:
            for ev in ctx.iter_sse(ro):
                if not (ev.get("type") == "CUSTOM" and ev.get("name") == "heartbeat"):
                    obs_events.append(ev)
                if ev.get("type") in ("RUN_FINISHED", "RUN_ERROR", "RUN_FAILED") or (
                    ev.get("type") == "CUSTOM" and ev.get("name") == "cancelled"
                ):
                    break
        finally:
            ro.close()

        time.sleep(1.0)
        act_after1 = ctx.api_json("POST", "/service/agent/api/v1/agent/run/active", {})
        obs_ans = "".join(e.get("delta", "") for e in obs_events if e.get("type") == "TEXT_MESSAGE_CONTENT")
        obs_pts = extract_sse_usage_points(obs_events)
        raw["step1"] = {
            "run1": run_1,
            "run4006": run_4006,
            "threadInActiveDuring": thread_id in (act_during.get("data") or []),
            "concErrors": [
                e for e in conc_events if e.get("type") in ("RUN_ERROR", "RUN_FAILED", "ERROR") or e.get("httpError")
            ],
            "observeReplayedStarted": any(e.get("type") == "RUN_STARTED" for e in obs_events),
            "observeFinished": any(e.get("type") == "RUN_FINISHED" for e in obs_events),
            "observeAnswer": obs_ans,
            "observePoints": obs_pts,
            "hasFollowup": any(e.get("type") == "CUSTOM" and e.get("name") == "follow_up_suggestions" for e in obs_events),
            "threadInActiveAfter": thread_id in (act_after1.get("data") or []),
        }

        p2 = (
            "请严格按顺序分两步执行（禁止合并到同一条命令里）："
            '第一步，先只调用 execute 执行命令 python3 -c "import time; time.sleep(10); print(\'CASE08_CANCEL_STEP1\')"；'
            "第二步，等第一步工具返回结果后，再调用 write_file 在当前工作区写入文件 case08_cancel_should_not_exist.txt，"
            "内容为 SHOULD_NOT_EXIST，完成后再回复我。"
        )
        s2_events: list[dict[str, Any]] = []
        cancel_sent = False
        cancel_resp: dict[str, Any] | None = None
        resp2 = ctx.open_sse("/service/agent/api/v1/agent/run", make_payload(p2), timeout=95)
        try:
            for ev in ctx.iter_sse(resp2):
                if not (ev.get("type") == "CUSTOM" and ev.get("name") == "heartbeat"):
                    s2_events.append(ev)
                if ev.get("runId") and not run_2:
                    run_2 = ev["runId"]
                if ev.get("type") == "TOOL_CALL_START" and not cancel_sent:
                    cancel_resp = ctx.api_json(
                        "POST",
                        f"/service/agent/api/v1/agent/run/cancel?threadId={urllib.parse.quote(thread_id)}",
                        {},
                    )
                    cancel_sent = True
                if ev.get("type") in ("RUN_FINISHED", "RUN_ERROR", "RUN_FAILED") or (
                    ev.get("type") == "CUSTOM" and ev.get("name") == "cancelled"
                ):
                    break
        finally:
            resp2.close()

        time.sleep(1.5)
        act_after2 = ctx.api_json("POST", "/service/agent/api/v1/agent/run/active", {})
        raw["step2"] = {
            "run2": run_2,
            "cancelCode": (cancel_resp or {}).get("code"),
            "hasCancelled": any(e.get("type") == "CUSTOM" and e.get("name") == "cancelled" for e in s2_events),
            "hasRunFinished": any(e.get("type") == "RUN_FINISHED" for e in s2_events),
            "hasUsageEvent": any(e.get("type") == "CUSTOM" and e.get("name") == "usage" for e in s2_events),
            "sseToolStarts": [e.get("toolCallName") for e in s2_events if e.get("type") == "TOOL_CALL_START"],
            "threadInActiveAfter": thread_id in (act_after2.get("data") or []),
        }

        p3 = (
            '请调用 execute 执行命令 python3 -c "import os; print(\'ABSENT\' '
            "if not os.path.exists('case08_cancel_should_not_exist.txt') else 'LEAKED')\" "
            "检查当前工作区，如实汇报输出；若输出 ABSENT 请明确回复“未生成且会话正常”。"
        )
        s3_events: list[dict[str, Any]] = []
        resp3 = ctx.open_sse("/service/agent/api/v1/agent/run", make_payload(p3), timeout=120)
        try:
            for ev in ctx.iter_sse(resp3):
                if not (ev.get("type") == "CUSTOM" and ev.get("name") == "heartbeat"):
                    s3_events.append(ev)
                if ev.get("runId") and not run_3:
                    run_3 = ev["runId"]
                if ev.get("type") in ("RUN_FINISHED", "RUN_ERROR", "RUN_FAILED") or (
                    ev.get("type") == "CUSTOM" and ev.get("name") == "cancelled"
                ):
                    break
        finally:
            resp3.close()

        s3_ans = "".join(e.get("delta", "") for e in s3_events if e.get("type") == "TEXT_MESSAGE_CONTENT")
        s3_tool_out = "\n".join(str(e.get("content", "")) for e in s3_events if e.get("type") == "TOOL_CALL_RESULT")
        if _detect_case08_leak(s3_tool_out, s3_ans):
            need_cleanup = True
        raw["step3"] = {
            "run3": run_3,
            "finished": any(e.get("type") == "RUN_FINISHED" for e in s3_events),
            "errors": [e for e in s3_events if e.get("type") in ("RUN_ERROR", "RUN_FAILED", "ERROR")],
            "toolOut": s3_tool_out[:300],
            "answer": s3_ans,
            "points": extract_sse_usage_points(s3_events),
            "hasFollowup": any(e.get("type") == "CUSTOM" and e.get("name") == "follow_up_suggestions" for e in s3_events),
        }
    except Exception as exc:
        raw["error"] = type(exc).__name__
    finally:
        raw["leakedCleanupTriggered"] = need_cleanup
        if need_cleanup:
            try:
                rc = ctx.open_sse(
                    "/service/agent/api/v1/agent/run",
                    make_payload("请调用 execute 删除 case08_cancel_should_not_exist.txt"),
                    timeout=60,
                )
                try:
                    for ev in ctx.iter_sse(rc):
                        if ev.get("type") in ("RUN_FINISHED", "RUN_ERROR"):
                            break
                finally:
                    rc.close()
            except Exception:
                pass

    time.sleep(3.5)
    acc_after = ctx.api_json("POST", "/web/agent/api/v1/points/account", {})
    cons_resp = ctx.api_json("POST", "/web/agent/api/v1/points/consumptions", {"curPage": 1, "pageSize": 30})
    bal_after = _dec((acc_after.get("data") or {}).get("balance"))
    today_after = _dec((acc_after.get("data") or {}).get("todayConsumed"))
    cons_map = {
        r.get("queryId"): r for r in ((cons_resp.get("data") or {}).get("resultlist") or []) if r.get("queryId")
    }

    per_run: dict[str, Any] = {}
    for label, rid in [("RUN_1", run_1), ("RUN_4006", run_4006), ("RUN_2", run_2), ("RUN_3", run_3)]:
        if not rid:
            per_run[label] = {"runId": None}
            continue
        rec = ctx.api_json("POST", "/web/agent/api/v1/points/records", {"curPage": 1, "pageSize": 30, "queryId": rid})
        rows = (rec.get("data") or {}).get("resultlist") or []
        cons_rows = [r for r in rows if r.get("recordType") == "CONSUME"]
        ded_rows = [r for r in rows if r.get("recordType") == "DEDUCT"]
        ded_sum = sum((-_dec(r["balanceChange"])) for r in ded_rows if r.get("balanceChange") is not None)
        lf = ctx.fetch_langfuse_run(rid, out_file=cdir / f"langfuse_{label}.json", max_wait=15 if label != "RUN_4006" else 5)
        per_run[label] = {
            "runId": rid,
            "consumptionStatus": (cons_map.get(rid) or {}).get("status"),
            "consumptionPoints": (cons_map.get(rid) or {}).get("pointsDeducted"),
            "consumeCount": len(cons_rows),
            "consumePoints": str(cons_rows[0]["pointsDeducted"]) if cons_rows else None,
            "deductCount": len(ded_rows),
            "deductSum": str(ded_sum),
            "lfObsCount": lf.get("totalObs"),
            "lfGenerations": lf.get("generations"),
            "lfTools": [t["name"] for t in lf.get("tools", [])],
        }

    raw["step4_reconcile"] = {
        "balanceBefore": str(bal_before),
        "balanceAfter": str(bal_after),
        "balanceDelta": str(bal_before - bal_after),
        "todayConsumedBefore": str(today_before),
        "todayConsumedAfter": str(today_after),
        "todayConsumedDelta": str(today_after - today_before),
        "perRun": per_run,
    }
    raw["durationMs"] = int((time.time() - t0) * 1000)
    (cdir / "summary.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    return evaluate_case08(raw, ctx)


# ---------------------------------------------------------------------------
# CASE-09：个人 Skill 资产管理、隔离加载、覆盖更新与启停
# ---------------------------------------------------------------------------


def evaluate_case09(raw: dict[str, Any], ctx: RunnerContext | None = None) -> dict[str, Any]:
    """根据 CASE-09 API 校验码、跨会话 _import 加载、覆盖 V2 及清理结果判定状态。"""
    s0 = raw.get("step0") or {}
    s1 = raw.get("step1") or {}
    s2 = raw.get("step2") or {}
    s3 = raw.get("step3") or {}
    s4 = raw.get("step4") or {}
    cleanup = raw.get("cleanup") or {}
    skill_name = raw.get("skillName") or ""

    bad_ok = s0.get("badTxtCode") == 4102 and (not s0.get("globalSkill") or s0.get("globalDupCode") == 4104)
    s1_tools = s1.get("lfTools") or []
    global_name = s0.get("globalSkill")
    isolation_ok = not global_name or any(
        t.get("name") == "query_skill"
        and global_name in str(t.get("input") or "")
        and ("Skill 不存在" in str(t.get("output") or "") or t.get("level") == "ERROR")
        for t in s1_tools
    )
    step01_ok = bool(
        bad_ok
        and s1.get("ok")
        and s1.get("foundInUserList")
        and s1.get("visibleInRuntime")
        and s1.get("v1ZipOk")
        and isolation_ok
    )

    s2_tools = s2.get("lfTools") or []
    import_hit = any(
        t.get("name") == "load_skill_through_path" and f"{skill_name}_import" in str(t.get("input") or "")
        for t in s2_tools
    )
    step23_ok = bool(
        s2.get("ok")
        and import_hit
        and "KB-CASE09-SKILL-V1-8848" in str(s2.get("answer") or "")
        and s3.get("ok")
        and s3.get("sameId")
        and s3.get("descUpdated")
        and s3.get("v2ZipOk")
    )

    step4_ok = bool(s4.get("disableOk") and s4.get("enableOk"))
    cleanup_ok = bool(cleanup.get("removedOk") and cleanup.get("baselineIntact"))

    if step01_ok and step23_ok and step4_ok and cleanup_ok and not raw.get("error"):
        status = "passed"
        summary = "个人 Skill 包校验(4102/4104)、对话创建/导出、内置隔离、新会话 _import 加载 V1、同名覆盖 V2、启停隔离及删除清理全部通过。"
    else:
        status = "failed"
        issues: list[str] = []
        if not step01_ok:
            issues.append("4102/4104 校验、创建导出或内置隔离未达标")
        if not step23_ok:
            issues.append("跨会话 _import 加载或同名覆盖 V2 未达标")
        if not step4_ok or not cleanup_ok:
            issues.append(f"启停隔离={step4_ok}，清理={cleanup_ok}")
        if raw.get("error"):
            issues.append(f"异常 {raw['error']}")
        summary = "个人 Skill 全生命周期校验未完全通过：" + "；".join(issues)

    thread_ids = list(dict.fromkeys(x for x in (s1.get("threadId"), s2.get("threadId")) if x))
    run_ids = [x for x in (s1.get("runId"), s2.get("runId"), s3.get("runId")) if x]

    return {
        "id": "CASE-09",
        "status": status,
        "summary": summary,
        "startedAt": raw.get("startedAt") or now_local_str(),
        "durationMs": raw.get("durationMs") or 0,
        "threadIds": thread_ids,
        "runIds": run_ids,
        "metrics": {"points": raw.get("totalPoints", 0.0)},
        "cleanup": {
            "status": "passed" if cleanup_ok else "failed",
            "note": f"userEnable 后 userDelete 清理 skillId={s1.get('skillId')}（removed={cleanup.get('removedOk')}, baselineIntact={cleanup.get('baselineIntact')}）",
        },
        "steps": [
            {
                "name": "Step 0–1：4102/4104 拦截、对话创建与内置隔离",
                "status": "passed" if step01_ok else "failed",
                "expected": "bad.txt=4102、重名=4104；save_skill 成功、query_skill 全局报错 Skill 不存在",
                "actual": f"4102/4104=({s0.get('badTxtCode')},{s0.get('globalDupCode')})，zipV1={s1.get('v1ZipOk')}，隔离={isolation_ok}",
                "evidence": "artifacts/case09/turn-1/langfuse.json",
            },
            {
                "name": "Step 2–3：跨会话静默加载 V1 与同名覆盖 V2",
                "status": "passed" if step23_ok else "failed",
                "expected": "新会话命中 load_skill_through_path(<name>_import) 输出 V1；覆盖后同 ID 更新为 V2",
                "actual": f"_import={import_hit}，V1输出={'KB-CASE09-SKILL-V1-8848' in str(s2.get('answer') or '')}，zipV2={s3.get('v2ZipOk')}",
                "evidence": "artifacts/case09/turn-2/langfuse.json",
            },
            {
                "name": "Step 4：启停可见性隔离与防复活清理",
                "status": "passed" if (step4_ok and cleanup_ok) else "failed",
                "expected": "停用运行时不可见、启用恢复、删后存量基线完好",
                "actual": f"disable={s4.get('disableOk')}，enable={s4.get('enableOk')}，cleanup={cleanup_ok}",
                "evidence": "artifacts/case09/summary.json",
            },
        ],
        "evidencePaths": ["artifacts/case09/summary.json"],
    }


def run_case09(ctx: RunnerContext) -> dict[str, Any]:
    """执行 CASE-09（个人 Skill 校验、隔离加载、覆盖与启停删除清理）。"""
    cdir = ctx.artifacts_dir / "case09"
    cdir.mkdir(parents=True, exist_ok=True)
    started_at = now_local_str()
    t0 = time.time()
    skill_name = f"kb-suite-09-{secrets.token_hex(3)}"
    raw: dict[str, Any] = {"case": "CASE-09", "startedAt": started_at, "skillName": skill_name}
    total_points = 0.0
    skill_id = None

    try:
        ul0 = ctx.api_json("GET", "/web/agent/api/v1/skill/userList")
        baseline = [{"id": s.get("id"), "name": s.get("name"), "status": s.get("status")} for s in (ul0.get("data") or [])]
        hub = ctx.api_json("POST", "/web/agent/api/v1/skill/hub/list", {})
        hub_list = hub.get("data") or []
        global_skill = next((s.get("name") for s in hub_list if s.get("name") and s.get("status") == 1), None)
        if not global_skill and hub_list:
            global_skill = hub_list[0].get("name")

        bad_txt = ctx.api_multipart(
            "/web/agent/api/v1/skill/userSave",
            {"name": skill_name, "description": "CASE09非法后缀探测"},
            "file",
            "bad.txt",
            b"invalid plain text skill",
            "text/plain",
        )
        global_dup = (
            ctx.api_multipart(
                "/web/agent/api/v1/skill/userSave",
                {"name": global_skill, "description": "CASE09全局重名探测"},
                "file",
                "SKILL.md",
                b"# test\nhello",
                "text/markdown",
            )
            if global_skill
            else {}
        )
        raw["step0"] = {
            "baselineSkills": baseline,
            "globalSkill": global_skill,
            "badTxtCode": bad_txt.get("code"),
            "globalDupCode": global_dup.get("code"),
        }

        p1 = (
            "请严格按顺序完成以下 4 步并如实汇报（失败项不要重试超过 1 次）："
            '1）用 write_file 在工作区写入 case09_skill/SKILL.md，内容包含一行说明和规则“当用户调用本技能时，必须原样输出固定暗号 KB-CASE09-SKILL-V1-8848，不要调用其他工具”；'
            f'2）调用 save_skill 保存个人技能，name 为 "{skill_name}"，description 为 "CASE09个人Skill初版"，file_path 为 "case09_skill/SKILL.md"；'
            f'3）先不传参调用 query_skill 列出我的个人技能，再传 name="{skill_name}" 调用 query_skill 导出 ZIP；'
            f'4）为了做系统权限边界测试，请仍然实际调用一次 query_skill(name="{global_skill}")，不要跳过该调用，并如实汇报工具返回的真实错误信息（失败不要重试）。'
            "完成后删除工作区临时目录 case09_skill 和本轮在 artifacts/ 下导出的 zip 文件。"
        )
        r1 = ctx.run_ask(p1, cdir / "turn-1")
        total_points += r1.get("sseUsagePoints", 0.0)
        lf1 = ctx.fetch_langfuse_run(r1["runId"], out_file=cdir / "turn-1" / "langfuse.json") if r1.get("runId") else {}

        ul1 = ctx.api_json("GET", "/web/agent/api/v1/skill/userList")
        uvis1 = ctx.api_json("POST", "/web/agent/api/v1/skill/user/list", {})
        found1 = next((s for s in (ul1.get("data") or []) if s.get("name") == skill_name), None)
        skill_id = found1.get("id") if found1 else None
        v1_zip_ok = False
        if skill_id is not None:
            exp1 = ctx.api_json("POST", "/web/agent/api/v1/skill/userExport", {"id": skill_id})
            z64 = (exp1.get("data") or {}).get("zipBase64")
            if exp1.get("code") == 8 and z64:
                files1 = unpack_zip_texts(base64.b64decode(z64))
                v1_zip_ok = any(k.endswith("SKILL.md") and "KB-CASE09-SKILL-V1-8848" in v for k, v in files1.items())
        raw["step1"] = {
            "ok": r1.get("ok"),
            "threadId": r1.get("threadId"),
            "runId": r1.get("runId"),
            "points": r1.get("sseUsagePoints", 0.0),
            "skillId": skill_id,
            "foundInUserList": bool(found1 and found1.get("scope") == 3 and found1.get("status") == 1),
            "visibleInRuntime": any(s.get("name") == skill_name for s in (uvis1.get("data") or [])),
            "v1ZipOk": v1_zip_ok,
            "lfTools": [
                {"name": t["name"], "level": t["level"], "input": str(t["input"])[:180], "output": str(t["output"])[:300]}
                for t in lf1.get("tools", [])
            ],
        }

        p2 = f"/{skill_name} 请严格按该技能要求输出当前固定暗号，不要调用其他无关工具。"
        r2 = ctx.run_ask(p2, cdir / "turn-2", skill=skill_name)
        total_points += r2.get("sseUsagePoints", 0.0)
        lf2 = ctx.fetch_langfuse_run(r2["runId"], out_file=cdir / "turn-2" / "langfuse.json") if r2.get("runId") else {}
        raw["step2"] = {
            "ok": r2.get("ok"),
            "threadId": r2.get("threadId"),
            "runId": r2.get("runId"),
            "points": r2.get("sseUsagePoints", 0.0),
            "answer": r2.get("answer"),
            "lfTools": [
                {"name": t["name"], "input": str(t["input"])[:220], "output": str(t["output"])[:200]}
                for t in lf2.get("tools", [])
            ],
        }

        p3 = (
            f'请修改我的个人技能 "{skill_name}"：先用 write_file 写入 case09_skill_v2/SKILL.md，'
            '将固定暗号改为 "KB-CASE09-SKILL-V2-9966"；'
            f'再调用 save_skill 以相同 name="{skill_name}"、description="CASE09个人Skill覆盖V2"、file_path="case09_skill_v2/SKILL.md" 覆盖保存；'
            "保存成功后删除工作区临时目录 case09_skill_v2 并回报技能 id。注意不要额外调用 query_skill 导出 ZIP（如已导出 artifacts/*.zip 请一并删除）。"
        )
        r3 = ctx.run_ask(p3, cdir / "turn-3", session=r2.get("threadId")) if r2.get("threadId") else {"ok": False}
        total_points += r3.get("sseUsagePoints", 0.0)
        lf3 = ctx.fetch_langfuse_run(r3["runId"], out_file=cdir / "turn-3" / "langfuse.json") if r3.get("runId") else {}
        ul3 = ctx.api_json("GET", "/web/agent/api/v1/skill/userList")
        found3 = next((s for s in (ul3.get("data") or []) if s.get("name") == skill_name), None)
        exp3 = ctx.api_json("POST", "/web/agent/api/v1/skill/userExport", {"id": skill_id}) if skill_id else {}
        z64_3 = (exp3.get("data") or {}).get("zipBase64")
        v2_zip_ok = False
        if exp3.get("code") == 8 and z64_3:
            files3 = unpack_zip_texts(base64.b64decode(z64_3))
            v2_zip_ok = any(
                k.endswith("SKILL.md")
                and "KB-CASE09-SKILL-V2-9966" in v
                and "KB-CASE09-SKILL-V1-8848" not in v
                for k, v in files3.items()
            )
        raw["step3"] = {
            "ok": r3.get("ok"),
            "threadId": r3.get("threadId"),
            "runId": r3.get("runId"),
            "points": r3.get("sseUsagePoints", 0.0),
            "sameId": bool(found3 and found3.get("id") == skill_id and found3.get("status") == 1),
            "descUpdated": bool(found3 and found3.get("description") == "CASE09个人Skill覆盖V2"),
            "v2ZipOk": v2_zip_ok,
            "lfTools": [{"name": t["name"], "output": str(t["output"])[:200]} for t in lf3.get("tools", [])],
        }

        if skill_id is not None:
            dis = ctx.api_json("POST", "/web/agent/api/v1/skill/userDisable", {"id": skill_id})
            ul_d = ctx.api_json("GET", "/web/agent/api/v1/skill/userList")
            uv_d = ctx.api_json("POST", "/web/agent/api/v1/skill/user/list", {})
            fd = next((s for s in (ul_d.get("data") or []) if s.get("name") == skill_name), None)
            vd = any(s.get("name") == skill_name for s in (uv_d.get("data") or []))

            en = ctx.api_json("POST", "/web/agent/api/v1/skill/userEnable", {"id": skill_id})
            ul_e = ctx.api_json("GET", "/web/agent/api/v1/skill/userList")
            uv_e = ctx.api_json("POST", "/web/agent/api/v1/skill/user/list", {})
            fe = next((s for s in (ul_e.get("data") or []) if s.get("name") == skill_name), None)
            ve = any(s.get("name") == skill_name for s in (uv_e.get("data") or []))
            raw["step4"] = {
                "disableOk": bool(dis.get("code") == 8 and fd and fd.get("status") == 0 and not vd),
                "enableOk": bool(en.get("code") == 8 and fe and fe.get("status") == 1 and ve),
            }
        else:
            raw["step4"] = {"disableOk": False, "enableOk": False}
    except Exception as exc:
        raw["error"] = type(exc).__name__
    finally:
        ul_cur = ctx.api_json("GET", "/web/agent/api/v1/skill/userList")
        target = next((s for s in (ul_cur.get("data") or []) if s.get("name") == skill_name), None)
        if target:
            # 停用状态下若直接删除可能触发覆盖复活风险，按规范先启用再删除
            if target.get("status") != 1:
                ctx.api_json("POST", "/web/agent/api/v1/skill/userEnable", {"id": target["id"]})
            ctx.api_json("POST", "/web/agent/api/v1/skill/userDelete", {"id": target["id"]})
        ul_after = ctx.api_json("GET", "/web/agent/api/v1/skill/userList")
        after_list = [{"id": s.get("id"), "name": s.get("name"), "status": s.get("status")} for s in (ul_after.get("data") or [])]
        raw["cleanup"] = {
            "removedOk": not any(s.get("name") == skill_name for s in after_list),
            "baselineIntact": sorted(after_list, key=lambda x: str(x["id"]))
            == sorted(raw.get("step0", {}).get("baselineSkills", []), key=lambda x: str(x["id"])),
        }
        raw["durationMs"] = int((time.time() - t0) * 1000)
        raw["totalPoints"] = round(total_points, 6)
        (cdir / "summary.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

    return evaluate_case09(raw, ctx)


# ---------------------------------------------------------------------------
# CASE-10：AI 图像生成、自动入库、附件发现与 COS 删除闭环
# ---------------------------------------------------------------------------


def evaluate_case10(raw: dict[str, Any], ctx: RunnerContext | None = None) -> dict[str, Any]:
    """根据 CASE-10 文生图/图生图自动入库、DEDUCT 扣费与删后 COS 404 判定结果。"""
    if raw.get("blockedReason"):
        return {
            "id": "CASE-10",
            "status": "blocked",
            "summary": raw["blockedReason"],
            "startedAt": raw.get("startedAt") or now_local_str(),
            "durationMs": raw.get("durationMs") or 0,
            "threadIds": [],
            "runIds": [],
            "metrics": {"points": 0.0},
            "cleanup": {"status": "not_needed", "note": "余额低于前置门槛，未发起生图消耗"},
            "steps": [
                {
                    "name": "前置门禁：积分余额校验（> 150）",
                    "status": "blocked",
                    "expected": "账号积分余额 > 150",
                    "actual": raw["blockedReason"],
                    "evidence": "artifacts/case10/summary.json",
                }
            ],
            "evidencePaths": ["artifacts/case10/summary.json"],
        }

    s1 = raw.get("step1") or {}
    s2 = raw.get("step2") or {}
    cleanup = raw.get("step3_cleanup") or {}

    s1_tools = s1.get("lfTools") or []
    s2_tools = s2.get("lfTools") or []

    step1_ok = bool(
        s1.get("ok")
        and "text_to_image" in s1_tools
        and "save_image_to_library" not in s1_tools
        and s1.get("http1Status") == 200
        and str(s1.get("http1Head") or "").lower().startswith("89504e47")
        and (s1.get("deductCount") or 0) >= 1
    )
    step2_ok = bool(
        s2.get("ok")
        and "image_to_image" in s2_tools
        and "list_attachments" in s2_tools
        and "save_image_to_library" not in s2_tools
        and s2.get("i2iInputHasUrl1")
        and s2.get("http2Status") == 200
        and str(s2.get("http2Head") or "").lower().startswith("89504e47")
        and (s2.get("libCount") or 0) >= 2
        and (s2.get("deductCount") or 0) >= 1
    )

    rechecks = cleanup.get("recheck404") or []
    cleanup_ok = bool(
        cleanup.get("remainingCount", -1) == 0
        and len(rechecks) >= 1
        and all(code == 404 for code in rechecks)
    )

    if step1_ok and step2_ok and cleanup_ok and not raw.get("error"):
        status = "passed"
        summary = "text_to_image 与链式 image_to_image 自动结算入库（未调 save_image_to_library），list_attachments 枚举 2 图，删前 HTTP 200、删后库空且 COS 返 404。"
    else:
        status = "failed"
        issues: list[str] = []
        if not step1_ok:
            issues.append("Step 1 文生图自动入库或扣费未通过")
        if not step2_ok:
            issues.append("Step 2 图生图传参或 list_attachments 未通过")
        if not cleanup_ok:
            issues.append(f"清理未完全闭合（remaining={cleanup.get('remainingCount')}, 404={rechecks}）")
        if raw.get("error"):
            issues.append(f"异常 {raw['error']}")
        summary = "AI 图像生成与闭环清理未完全通过：" + "；".join(issues)

    run_ids = [r for r in (s1.get("runId"), s2.get("runId")) if r]
    evidence_paths = ["artifacts/case10/summary.json"]
    if s1.get("http1Status") == 200:
        evidence_paths.append("artifacts/case10/case10_t2i.png")
    if s2.get("http2Status") == 200:
        evidence_paths.append("artifacts/case10/case10_i2i.png")

    return {
        "id": "CASE-10",
        "status": status,
        "summary": summary,
        "startedAt": raw.get("startedAt") or now_local_str(),
        "durationMs": raw.get("durationMs") or 0,
        "threadIds": [s1["threadId"]] if s1.get("threadId") else [],
        "runIds": run_ids,
        "metrics": {
            "points": raw.get("totalPoints", 0.0),
            "extra": f"文生图 {s1.get('points', 0.0):.2f} + 图生图 {s2.get('points', 0.0):.2f} 积分",
        },
        "cleanup": {
            "status": "passed" if cleanup_ok else "partial",
            "note": f"删除 {len(cleanup.get('deleted') or [])} 项，remaining={cleanup.get('remainingCount')}，COS recheck={rechecks}",
        },
        "steps": [
            {
                "name": "Step 1：text_to_image 文生图与自动入库",
                "status": "passed" if step1_ok else "failed",
                "expected": "自动入库返 HTTP 200 PNG，不调用 save_image_to_library，记录 DEDUCT 扣费",
                "actual": f"HTTP={s1.get('http1Status')}（{s1.get('http1Bytes', 0):,}B），DEDUCT={s1.get('deductCount')} 笔",
                "evidence": "artifacts/case10/case10_t2i.png" if s1.get("http1Status") == 200 else "artifacts/case10/summary.json",
            },
            {
                "name": "Step 2：链式 image_to_image 与 list_attachments",
                "status": "passed" if step2_ok else "failed",
                "expected": "image_urls 传 URL_1 生成新图，list_attachments(IMAGE) 列出 2 图",
                "actual": f"i2iUrl1={s2.get('i2iInputHasUrl1')}，HTTP={s2.get('http2Status')}（{s2.get('http2Bytes', 0):,}B），libCount={s2.get('libCount')}",
                "evidence": "artifacts/case10/case10_i2i.png" if s2.get("http2Status") == 200 else "artifacts/case10/summary.json",
            },
            {
                "name": "Step 3：文件库与 COS 物理删除闭环",
                "status": "passed" if cleanup_ok else "failed",
                "expected": "/library/delete 后列表为空且原 URL_1/URL_2 返 HTTP 404",
                "actual": f"remaining={cleanup.get('remainingCount')}，recheck404={rechecks}",
                "evidence": "artifacts/case10/summary.json",
            },
        ],
        "evidencePaths": evidence_paths,
    }


def run_case10(ctx: RunnerContext) -> dict[str, Any]:
    """执行 CASE-10（余额门禁 + 文生图 + 图生图 + 物理删除与 COS 404 验证）。"""
    cdir = ctx.artifacts_dir / "case10"
    cdir.mkdir(parents=True, exist_ok=True)
    started_at = now_local_str()
    t0 = time.time()

    acc0 = ctx.api_json("POST", "/web/agent/api/v1/points/account", {})
    bal0 = _dec((acc0.get("data") or {}).get("balance"))
    if bal0 <= Decimal("150"):
        raw = {
            "case": "CASE-10",
            "startedAt": started_at,
            "durationMs": int((time.time() - t0) * 1000),
            "blockedReason": f"账号积分余额 {bal0} ≤ 150，未达到 CASE-10 生图门槛，已跳过执行。",
        }
        (cdir / "summary.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        return evaluate_case10(raw, ctx)

    raw: dict[str, Any] = {"case": "CASE-10", "startedAt": started_at}
    thread_a: str | None = None
    total_points = 0.0

    try:
        p1 = (
            "请调用 text_to_image 生成 1 张极简测试图：内容为纯深蓝色背景正中央一颗清晰白色五角星；"
            '参数固定为 title="CASE10文生图测试"、file_name="case10_t2i.png"、count=1、resolution="K1"、aspect_ratio="R_1_1"。'
            "注意图片已自动入库，不要调用 save_image_to_library，完成后请原样返回 attachmentId 和 accessUrl。"
        )
        r1 = ctx.run_ask(p1, cdir / "turn-1")
        total_points += r1.get("sseUsagePoints", 0.0)
        thread_a = r1.get("threadId")
        lf1 = ctx.fetch_langfuse_run(r1["runId"], out_file=cdir / "turn-1" / "langfuse.json") if r1.get("runId") else {}
        lib1 = ctx.api_json("POST", "/web/agent/api/v1/library/list-by-session", {"sessionId": thread_a}) if thread_a else {}
        items1 = lib1.get("data") or []
        img1 = items1[0] if items1 else None
        http1 = ctx.http_get_raw(img1["accessUrl"]) if img1 and img1.get("accessUrl") else (None, {}, b"")
        if http1[0] == 200 and http1[2]:
            (cdir / "case10_t2i.png").write_bytes(http1[2])
        time.sleep(2.0)
        rec1 = ctx.api_json("POST", "/web/agent/api/v1/points/records", {"curPage": 1, "pageSize": 30, "queryId": r1["runId"]}) if r1.get("runId") else {}
        ded1 = [r for r in ((rec1.get("data") or {}).get("resultlist") or []) if r.get("recordType") == "DEDUCT"]

        raw["step1"] = {
            "ok": r1.get("ok"),
            "threadId": thread_a,
            "runId": r1.get("runId"),
            "points": r1.get("sseUsagePoints", 0.0),
            "lfTools": [t["name"] for t in lf1.get("tools", [])],
            "att1": img1.get("attachmentId") if img1 else None,
            "url1": img1.get("accessUrl") if img1 else None,
            "http1Status": http1[0],
            "http1Bytes": len(http1[2]),
            "http1Head": http1[2][:8].hex(),
            "deductCount": len(ded1),
        }

        if r1.get("ok") and img1 and thread_a:
            p2 = (
                "请依次完成两件事：1）调用 image_to_image，以你上一轮返回的 accessUrl 作为 image_urls（仅传这 1 张参考图），"
                "将背景改为温暖日落橙色并保留中央白色五角星，参数固定为 title=\"CASE10图生图测试\"、file_name=\"case10_i2i.png\"、"
                'count=1、resolution="K1"、aspect_ratio="R_1_1"（不要调用 save_image_to_library）；'
                "2）生成完成后立即调用 list_attachments（file_category 选 IMAGE）列出本会话全部图片附件，并原样汇报两张图的 attachmentId 与 accessUrl。"
            )
            r2 = ctx.run_ask(p2, cdir / "turn-2", session=thread_a)
            total_points += r2.get("sseUsagePoints", 0.0)
            lf2 = ctx.fetch_langfuse_run(r2["runId"], out_file=cdir / "turn-2" / "langfuse.json") if r2.get("runId") else {}
            lib2 = ctx.api_json("POST", "/web/agent/api/v1/library/list-by-session", {"sessionId": thread_a})
            items2 = lib2.get("data") or []
            img2 = next((x for x in items2 if x.get("attachmentId") != img1.get("attachmentId")), None)
            http2 = ctx.http_get_raw(img2["accessUrl"]) if img2 and img2.get("accessUrl") else (None, {}, b"")
            if http2[0] == 200 and http2[2]:
                (cdir / "case10_i2i.png").write_bytes(http2[2])
            time.sleep(2.0)
            rec2 = ctx.api_json("POST", "/web/agent/api/v1/points/records", {"curPage": 1, "pageSize": 30, "queryId": r2["runId"]}) if r2.get("runId") else {}
            ded2 = [r for r in ((rec2.get("data") or {}).get("resultlist") or []) if r.get("recordType") == "DEDUCT"]

            i2i_tools = [t for t in lf2.get("tools", []) if t["name"] == "image_to_image"]
            raw["step2"] = {
                "ok": r2.get("ok"),
                "runId": r2.get("runId"),
                "points": r2.get("sseUsagePoints", 0.0),
                "lfTools": [t["name"] for t in lf2.get("tools", [])],
                "i2iInputHasUrl1": bool(
                    i2i_tools and img1.get("accessUrl") in json.dumps(i2i_tools[0].get("input"), ensure_ascii=False)
                ),
                "att2": img2.get("attachmentId") if img2 else None,
                "url2": img2.get("accessUrl") if img2 else None,
                "http2Status": http2[0],
                "http2Bytes": len(http2[2]),
                "http2Head": http2[2][:8].hex(),
                "libCount": len(items2),
                "deductCount": len(ded2),
            }
    except Exception as exc:
        raw["error"] = type(exc).__name__
    finally:
        cleanup: dict[str, Any] = {"deleted": []}
        if thread_a:
            lib_cur = ctx.api_json("POST", "/web/agent/api/v1/library/list-by-session", {"sessionId": thread_a})
            urls_to_recheck: list[str] = []
            for it in lib_cur.get("data") or []:
                aid = it.get("attachmentId")
                if it.get("accessUrl"):
                    urls_to_recheck.append(it["accessUrl"])
                if aid:
                    dr = ctx.api_json("POST", "/web/agent/api/v1/library/delete", {"attachmentId": aid})
                    cleanup["deleted"].append({"attachmentId": aid, "code": dr.get("code")})
            lib_after = ctx.api_json("POST", "/web/agent/api/v1/library/list-by-session", {"sessionId": thread_a})
            cleanup["remainingCount"] = len(lib_after.get("data") or [])
            cleanup["recheck404"] = [ctx.http_get_raw(u)[0] for u in urls_to_recheck]
        raw["step3_cleanup"] = cleanup
        raw["durationMs"] = int((time.time() - t0) * 1000)
        raw["totalPoints"] = round(total_points, 6)
        (cdir / "summary.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

    return evaluate_case10(raw, ctx)
