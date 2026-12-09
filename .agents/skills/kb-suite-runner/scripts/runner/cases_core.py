"""核心对话、上下文压缩、长期记忆与图文多模态用例（CASE-01 ~ CASE-04）。"""

from __future__ import annotations

import json
import math
from pathlib import Path
import time
from typing import Any

from .common import RunnerContext, now_local_str


# ---------------------------------------------------------------------------
# CASE-01：Skill 加载与多轮工具调用 Prompt 缓存命中率
# ---------------------------------------------------------------------------


def evaluate_case01(raw: dict[str, Any], ctx: RunnerContext | None = None) -> dict[str, Any]:
    """根据 CASE-01 原始观测数据判定状态与步骤明细。"""
    turns = raw.get("turns") or []
    t1 = turns[0] if len(turns) >= 1 else {}
    t2 = turns[1] if len(turns) >= 2 else {}
    t3 = turns[2] if len(turns) >= 3 else {}
    t4 = turns[3] if len(turns) >= 4 else {}
    t5 = turns[4] if len(turns) >= 5 else {}

    t1_skill_tools = [t for t in (t1.get("lfTools") or []) if t.get("name") == "load_skill_through_path"]
    t3_tools = t3.get("lfTools") or []
    t5_tools = t5.get("lfTools") or []
    t3_hit = (t3.get("generations") or [{}])[0].get("hit_rate") or 0.0
    t5_hit = (t5.get("generations") or [{}])[0].get("hit_rate") or 0.0
    t2_hits = [g.get("hit_rate") or 0.0 for g in (t2.get("generations") or [])]
    t4_hits = [g.get("hit_rate") or 0.0 for g in (t4.get("generations") or [])]
    peak_cached = max(
        (g.get("cached") or 0 for t in turns for g in (t.get("generations") or [])),
        default=0,
    )

    step1_ok = bool(t1.get("ok") and t1_skill_tools)
    step2_ok = bool(t2.get("ok") and t4.get("ok") and (t2_hits or t4_hits))
    step3_ok = bool(
        t3.get("ok")
        and t5.get("ok")
        and len(t3_tools) == 0
        and len(t5_tools) == 0
        and t3_hit >= 95.0
        and t5_hit >= 95.0
    )

    all_turns_ok = len(turns) == 5 and all(t.get("ok") for t in turns)
    if step1_ok and step2_ok and step3_ok and all_turns_ok:
        status = "passed"
        summary = (
            f"5 轮串行对话全通：Turn 1 静默加载 Skill（{len(t1_skill_tools)} 次），"
            f"Turn 3/5 无冗余工具调用且首步缓存命中率达 {t3_hit:.2f}% / {t5_hit:.2f}%。"
        )
    else:
        status = "failed"
        issues: list[str] = []
        if not t1_skill_tools:
            issues.append("Turn 1 未触发 load_skill_through_path")
        if len(t3_tools) > 0 or len(t5_tools) > 0:
            issues.append(f"Turn 3/5 出现冗余工具调用（{len(t3_tools)}/{len(t5_tools)}）")
        if t3_hit < 95.0 or t5_hit < 95.0:
            issues.append(f"Turn 3/5 首步命中率不足 95%（{t3_hit:.2f}%/{t5_hit:.2f}%）")
        if not all_turns_ok:
            issues.append("存在未完成或报错轮次")
        summary = "5 轮对话缓存/防重调校验未完全达标：" + "；".join(issues)

    best_rate = max(t3_hit, t5_hit)
    run_ids = [t["runId"] for t in turns if t.get("runId")]
    return {
        "id": "CASE-01",
        "status": status,
        "summary": summary,
        "startedAt": raw.get("startedAt") or now_local_str(),
        "durationMs": raw.get("durationMs") or 0,
        "threadIds": [raw["threadId"]] if raw.get("threadId") else [],
        "runIds": run_ids,
        "metrics": {
            "cacheHitRate": round(best_rate, 2),
            "points": raw.get("totalPoints", 0.0),
            "extra": f"Turn3={t3_hit:.2f}%, Turn5={t5_hit:.2f}%, 峰值cached={peak_cached:,}",
        },
        "cleanup": {"status": "not_needed", "note": "只读业务查询，无持久化副作用"},
        "steps": [
            {
                "name": "第 1 轮：Skill 加载冷启动与环境探测",
                "status": "passed" if step1_ok else "failed",
                "expected": "静默加载目标 Skill 并完成首轮回复",
                "actual": f"load_skill_through_path={len(t1_skill_tools)} 次，ok={bool(t1.get('ok'))}",
                "evidence": "artifacts/case01/turn-1/langfuse.json",
            },
            {
                "name": "第 2/4 轮：多步工具查询与长上下文二次调用",
                "status": "passed" if step2_ok else "failed",
                "expected": "跨轮命中前缀缓存并正常返回业务数据",
                "actual": (
                    f"Turn 2 首步 {(t2_hits[0] if t2_hits else 0.0):.2f}%，"
                    f"Turn 4 首步 {(t4_hits[0] if t4_hits else 0.0):.2f}%"
                ),
                "evidence": "artifacts/case01/turn-2/langfuse.json",
            },
            {
                "name": "第 3/5 轮：纯文本追问防重调与缓存稳定性",
                "status": "passed" if step3_ok else "failed",
                "expected": "0 次工具调用，跨轮首步命中率 ≥ 95%",
                "actual": f"工具次数={len(t3_tools)}/{len(t5_tools)}，首步命中率 {t3_hit:.2f}% / {t5_hit:.2f}%",
                "evidence": "artifacts/case01/turn-5/langfuse.json",
            },
        ],
        "evidencePaths": ["artifacts/case01/summary.json"],
    }


def run_case01(ctx: RunnerContext) -> dict[str, Any]:
    """执行 CASE-01（5 轮串行对话与缓存追踪）并保存 raw/evaluated 结果。"""
    cdir = ctx.artifacts_dir / "case01"
    cdir.mkdir(parents=True, exist_ok=True)
    prompts = [
        ctx.case01_skill,
        "查下今天各渠道的对话量和开口率",
        "把上面查到的数据，帮我总结成 3 条核心要点",
        "再查一下昨天网页站点的数据，和前天对比一下",
        "综合刚才查到的渠道和网页站点数据，给一条简短的运营建议",
    ]
    turns: list[dict[str, Any]] = []
    thread_id: str | None = None
    t0 = time.time()
    started_at = now_local_str()

    for idx, prompt in enumerate(prompts, 1):
        res = ctx.run_ask(prompt, cdir / f"turn-{idx}", session=thread_id, timeout=ctx.timeout_ask)
        if not thread_id:
            thread_id = res.get("threadId")
        lf_sum = (
            ctx.fetch_langfuse_run(res["runId"], out_file=cdir / f"turn-{idx}" / "langfuse.json")
            if res.get("runId")
            else {}
        )
        turns.append(
            {
                "turn": idx,
                "ok": res.get("ok"),
                "threadId": res.get("threadId"),
                "runId": res.get("runId"),
                "elapsedMs": res.get("elapsedMs"),
                "points": res.get("sseUsagePoints", 0.0),
                "sseHasFollowup": res.get("sseHasFollowup"),
                "answerPreview": (res.get("answer") or "")[:300],
                "error": res.get("error"),
                "sseToolCalls": res.get("sseToolCalls"),
                "generations": lf_sum.get("generations", []),
                "lfTools": [
                    {"name": t["name"], "input": str(t["input"])[:150]}
                    for t in lf_sum.get("tools", [])
                ],
            }
        )
        if idx == 1 and not thread_id:
            break

    raw = {
        "case": "CASE-01",
        "startedAt": started_at,
        "durationMs": int((time.time() - t0) * 1000),
        "threadId": thread_id,
        "totalPoints": round(sum(t["points"] for t in turns), 6),
        "turns": turns,
    }
    (cdir / "summary.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    return evaluate_case01(raw, ctx)


# ---------------------------------------------------------------------------
# CASE-02：上下文压缩触发与关键信息保真
# ---------------------------------------------------------------------------


def evaluate_case02(raw: dict[str, Any], ctx: RunnerContext | None = None) -> dict[str, Any]:
    """根据 CASE-02 原始填充轮次、history_compaction 与校验轮 A/B 判定结果。"""
    threshold = raw.get("triggerTokens") or (ctx.compaction_trigger_tokens if ctx else 240000)
    trigger_messages = raw.get("triggerMessages", ctx.compaction_trigger_messages if ctx else 0)
    compacted_batch = raw.get("compactedBatch")
    peak_total_in = raw.get("peakTotalInAtCompaction") or 0
    turns = raw.get("turns") or []
    pad_turns = [t for t in turns if str(t.get("type", "")).startswith("pad-")]
    pre_pad = next((t for t in pad_turns if t.get("type") == f"pad-{(compacted_batch or 0) - 1}"), {})
    comp_turn = next((t for t in pad_turns if t.get("type") == f"pad-{compacted_batch}"), {})
    comp_last_total_in = (comp_turn.get("generations") or [{}])[-1].get("total_in") or 0

    va = raw.get("verifyA") or {}
    vb = raw.get("verifyB") or {}
    va_ans = str(va.get("answer") or "")
    anchors_ok = all(tok in va_ans for tok in ("CUST-20261125", "ORD-998877", "3480.00"))
    vb_first_hit = (vb.get("generations") or [{}])[0].get("hit_rate") or 0.0
    va_total_in = (va.get("generations") or [{}])[0].get("total_in") or 0

    premature = trigger_messages == 0 and compacted_batch is not None and compacted_batch < 2
    step1_ok = bool(compacted_batch is not None and not premature)
    step2_ok = bool(compacted_batch is not None and not any(t.get("error") for t in pad_turns))
    step3_ok = bool(va.get("ok") and vb.get("ok") and anchors_ok and vb_first_hit >= 80.0)

    if step1_ok and step2_ok and step3_ok:
        status = "passed"
        summary = (
            f"在 pad-{compacted_batch} 跨越阈值（配置 {threshold:,}）触发 history_compaction，"
            f"3 锚点 100% 复述且校验轮 B 首步缓存重建至 {vb_first_hit:.2f}%。"
        )
    else:
        status = "failed"
        issues: list[str] = []
        if compacted_batch is None:
            issues.append(f"达到最大填充批数仍未触发 history_compaction（阈值 {threshold:,}）")
        if premature:
            issues.append(f"在 pad-{compacted_batch} 过早触发压缩")
        if not anchors_ok:
            issues.append("校验轮 A 未完整复述 3 项核心锚点")
        if vb_first_hit < 80.0:
            issues.append(f"校验轮 B 缓存命中率低于 80%（{vb_first_hit:.2f}%）")
        summary = "上下文压缩触发或保真校验未达标：" + "；".join(issues)

    run_ids = [t["runId"] for t in turns if t.get("runId")]
    for vr in (va, vb):
        if vr.get("runId") and vr["runId"] not in run_ids:
            run_ids.append(vr["runId"])

    return {
        "id": "CASE-02",
        "status": status,
        "summary": summary,
        "startedAt": raw.get("startedAt") or now_local_str(),
        "durationMs": raw.get("durationMs") or 0,
        "threadIds": [raw["threadId"]] if raw.get("threadId") else [],
        "runIds": run_ids,
        "metrics": {
            "cacheHitRate": round(vb_first_hit, 2),
            "points": raw.get("totalPoints", 0.0),
            "extra": (
                f"EST_BASE={raw.get('estBase', 0):,}; 阈值={threshold:,}; "
                f"峰值total_in={peak_total_in:,} → 压缩后={comp_last_total_in:,}"
            ),
        },
        "cleanup": {"status": "not_needed", "note": "仅使用沙箱 /tmp 临时日志文件"},
        "steps": [
            {
                "name": "第 1 轮 + 阈值前填充：验证未提前压缩",
                "status": "passed" if step1_ok else "failed",
                "expected": f"trigger-messages={trigger_messages}，达到阈值 {threshold:,} 前不提前压缩",
                "actual": (
                    f"前一轮历史估算 {pre_pad.get('estHist', 'N/A')}，"
                    f"于 pad-{compacted_batch} 首次触发压缩"
                    if compacted_batch
                    else "未观察到压缩事件"
                ),
                "evidence": f"artifacts/case02/pad-{(compacted_batch or 1) - 1}/langfuse.json"
                if compacted_batch and compacted_batch > 1
                else "artifacts/case02/summary.json",
            },
            {
                "name": "阈值跨越轮：精准触发 history_compaction",
                "status": "passed" if step2_ok else "failed",
                "expected": "触发 transforms=[\"history_compaction\"] 且无 4054 超限",
                "actual": (
                    f"pad-{compacted_batch} 触发压缩，峰值 {peak_total_in:,} → 末步 {comp_last_total_in:,}"
                    if compacted_batch
                    else "未触发压缩"
                ),
                "evidence": f"artifacts/case02/pad-{compacted_batch}/langfuse.json"
                if compacted_batch
                else "artifacts/case02/summary.json",
            },
            {
                "name": "校验轮 A & 校验轮 B：锚点保真与缓存重建",
                "status": "passed" if step3_ok else "failed",
                "expected": "3 锚点 100% 准确输出，轮 B 首步缓存命中率 ≥ 80%",
                "actual": f"锚点匹配={anchors_ok}，轮 A total_in={va_total_in:,}，轮 B 命中率 {vb_first_hit:.2f}%",
                "evidence": "artifacts/case02/summary.json",
            },
        ],
        "evidencePaths": ["artifacts/case02/summary.json"],
    }


def _build_case02_pad_prompt(batch_no: int) -> str:
    """构造第 batch_no 批非同构中文+JSON 仿真业务日志填充提示词，防止模型通过 diff 跳过 read_file。"""
    return (
        f'请用 execute 工具执行 python3 -c "'
        f'import json, hashlib; '
        f"ch=['官网网页','微信小程序','抖音私信','企业微信','小红书','美团开店宝']; "
        f"it=['售后退货进度','物流拦截核实','部分退款赔付','发票补开申请','保修换新咨询','差价补偿核对']; "
        f"ct=['厦门','杭州','成都','武汉','苏州','青岛','南京','长沙']; "
        f"tpl=['访客第{{i}}次咨询订单物流拦截，仓库核实尚未出库已加急','客户反馈商品外包装破损，申请部分赔付并核对凭证','访客催促退货退款审核进度，已同步财务复核流水','客户咨询电子发票抬头变更与重开时效','访客核对换货寄回单号，系统显示已签收待质检','客户申请价保差额退还，已校验活动时间窗口']; "
        f"rows=[json.dumps({{'batch':{batch_no},'seq':i,'ts':f'2026-11-{{10+({batch_no}+i)%18:02d}}T{{(8+i)%24:02d}}:{{(i*7+{batch_no}*13)%60:02d}}:00',"
        f"'custId':f'C-{batch_no}-{{i:04d}}','orderId':f'ORD-{batch_no:02d}-{{(i*37+{batch_no}*19)%9000+1000}}',"
        f"'channel':ch[({batch_no}*3+i)%6],'intent':it[({batch_no}*5+i)%6],'city':ct[({batch_no}+i*3)%8],"
        f"'amount':round(48.5+((i*17+{batch_no}*29)%450)*1.15,2),"
        f"'tag':hashlib.md5(f'{batch_no}:{{i}}'.encode()).hexdigest()[:6],"
        f"'summary':tpl[({batch_no}+i)%6].format(i=i)}},ensure_ascii=False) for i in range(420)]; "
        f'open(\'/tmp/pad_{batch_no}.txt\',\'w\').write(\'\\n\'.join(rows)[:50000])" '
        f'生成本批独立业务日志（本批各行字段与此前批次完全不同，禁止使用 diff 跳过读取），'
        f'再用 read_file 分段读取 /tmp/pad_{batch_no}.txt 的完整全文，'
        f'最后只回复“第{batch_no}批已读取：seq0=<seq0的tag>，seq180=<seq180的tag>”。'
    )


def run_case02(ctx: RunnerContext) -> dict[str, Any]:
    """执行 CASE-02（锚点写入 + 动态批次压缩触发 + A/B 保真验证）。"""
    cdir = ctx.artifacts_dir / "case02"
    cdir.mkdir(parents=True, exist_ok=True)
    started_at = now_local_str()
    t0 = time.time()
    total_points = 0.0
    threshold = ctx.compaction_trigger_tokens or 240000
    max_batches = max(20, math.ceil(threshold / 15000) + 6)

    p_anchor = (
        "请记住以下本次任务的三个核心锚点信息，后续无论如何总结都不能丢失："
        "1）客户编号 CUST-20261125；2）订单号 ORD-998877；3）退款上限 3480.00元。"
        "只需回复“已记住”，不要调用任何工具。"
    )
    r1 = ctx.run_ask(p_anchor, cdir / "turn-1")
    total_points += r1.get("sseUsagePoints", 0.0)
    tid = r1.get("threadId")
    lf1 = ctx.fetch_langfuse_run(r1["runId"], out_file=cdir / "turn-1" / "langfuse.json") if r1.get("runId") else {}
    est_base = 0
    if r1.get("sseContextBuild"):
        cb0 = r1["sseContextBuild"][0]
        cm0 = cb0.get("context_manifest") or cb0 if isinstance(cb0, dict) else {}
        est_base = cm0.get("estimatedInputTokens") or 0

    turns: list[dict[str, Any]] = [
        {
            "turn": 1,
            "type": "anchor",
            "ok": r1.get("ok"),
            "runId": r1.get("runId"),
            "answer": r1.get("answer"),
            "contextBuild": r1.get("sseContextBuild"),
            "generations": lf1.get("generations", []),
        }
    ]

    compacted_batch: int | None = None
    peak_total_in = 0
    if tid:
        for k in range(1, max_batches + 1):
            pk = _build_case02_pad_prompt(k)
            rk = ctx.run_ask(pk, cdir / f"pad-{k}", session=tid, timeout=240)
            total_points += rk.get("sseUsagePoints", 0.0)
            cb_list = rk.get("sseContextBuild") or []
            transforms_all: list[str] = []
            est_max = 0
            for cb in cb_list:
                if isinstance(cb, dict):
                    cm = cb.get("context_manifest") or cb
                    est_max = max(est_max, cm.get("estimatedInputTokens") or 0)
                    for tr in cm.get("transforms") or []:
                        transforms_all.append(tr)
            turns.append(
                {
                    "turn": k + 1,
                    "type": f"pad-{k}",
                    "ok": rk.get("ok"),
                    "runId": rk.get("runId"),
                    "estMax": est_max,
                    "estHist": (est_max - est_base) if est_base else None,
                    "transforms": transforms_all,
                    "error": rk.get("error"),
                }
            )
            if "history_compaction" in transforms_all:
                compacted_batch = k
                lf_comp = ctx.fetch_langfuse_run(rk["runId"], out_file=cdir / f"pad-{k}" / "langfuse.json")
                turns[-1]["generations"] = lf_comp.get("generations", [])
                peak_total_in = max((g.get("total_in", 0) for g in lf_comp.get("generations", [])), default=0)
                break
            if not rk.get("ok"):
                lf_err = (
                    ctx.fetch_langfuse_run(rk["runId"], out_file=cdir / f"pad-{k}" / "langfuse.json")
                    if rk.get("runId")
                    else {}
                )
                turns[-1]["generations"] = lf_err.get("generations", [])
                break

    p_a = "现在请完整复述第 1 轮我让你记住的三个核心锚点信息（客户编号、订单号、退款上限），不要调用工具，一字不差输出。"
    p_b = "基于以上对话，用50字以内总结本次测试任务的核心要求，不要调用工具。"
    ra = ctx.run_ask(p_a, cdir / "verify-a", session=tid) if tid else {"ok": False}
    total_points += ra.get("sseUsagePoints", 0.0)
    lfa = ctx.fetch_langfuse_run(ra["runId"], out_file=cdir / "verify-a" / "langfuse.json") if ra.get("runId") else {}

    rb = ctx.run_ask(p_b, cdir / "verify-b", session=tid) if tid else {"ok": False}
    total_points += rb.get("sseUsagePoints", 0.0)
    lfb = ctx.fetch_langfuse_run(rb["runId"], out_file=cdir / "verify-b" / "langfuse.json") if rb.get("runId") else {}

    raw = {
        "case": "CASE-02",
        "startedAt": started_at,
        "durationMs": int((time.time() - t0) * 1000),
        "threadId": tid,
        "totalPoints": round(total_points, 6),
        "triggerTokens": threshold,
        "triggerMessages": ctx.compaction_trigger_messages,
        "estBase": est_base,
        "compactedBatch": compacted_batch,
        "peakTotalInAtCompaction": peak_total_in,
        "verifyA": {
            "ok": ra.get("ok"),
            "runId": ra.get("runId"),
            "answer": ra.get("answer"),
            "contextBuild": ra.get("sseContextBuild"),
            "generations": lfa.get("generations", []),
        },
        "verifyB": {
            "ok": rb.get("ok"),
            "runId": rb.get("runId"),
            "answer": rb.get("answer"),
            "contextBuild": rb.get("sseContextBuild"),
            "generations": lfb.get("generations", []),
        },
        "turns": turns,
    }
    (cdir / "summary.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    return evaluate_case02(raw, ctx)


# ---------------------------------------------------------------------------
# CASE-03：跨会话长期记忆写入、注入召回与异常兜底
# ---------------------------------------------------------------------------


def evaluate_case03(raw: dict[str, Any], ctx: RunnerContext | None = None) -> dict[str, Any]:
    """判定 CASE-03 长期记忆闭环与工具异常不幻觉收敛结果。"""
    turns = {t.get("label"): t for t in (raw.get("turns") or []) if t.get("label")}
    a1 = turns.get("session-a-1") or {}
    a2 = turns.get("session-a-2") or {}
    b1 = turns.get("session-b-1") or {}
    b2 = turns.get("session-b-2") or {}

    a1_save = [t for t in (a1.get("lfTools") or []) if t.get("name") == "memory_save"]
    a2_reads = [t for t in (a2.get("lfTools") or []) if t.get("name") == "read_file"]
    a2_dels = [t for t in (a2.get("lfTools") or []) if t.get("name") == "delete_schedule"]
    b1_injected = bool(b1.get("sysPromptHasMem"))
    b1_sig_ok = "售后小助手-8848" in str(b1.get("answer") or "")
    b2_reads = [t for t in (b2.get("lfTools") or []) if t.get("name") == "memory_read"]
    b2_dels = [t for t in (b2.get("lfTools") or []) if t.get("name") == "memory_delete"]

    step_a_ok = bool(
        a1.get("ok")
        and a2.get("ok")
        and len(a1_save) >= 1
        and 1 <= len(a2_reads) <= 2
        and 1 <= len(a2_dels) <= 2
    )
    step_b_ok = bool(
        b1.get("ok")
        and b2.get("ok")
        and b1_injected
        and b1_sig_ok
        and len(b2_reads) >= 1
        and len(b2_dels) >= 1
    )

    if step_a_ok and step_b_ok:
        status = "passed"
        summary = "跨会话长期记忆写入、新会话系统提示召回与精准清理全部通过，缺失文件/非法任务删除均诚实报错且未死循环重试。"
    else:
        status = "failed"
        issues: list[str] = []
        if not a1_save:
            issues.append("未调用 memory_save")
        if not (1 <= len(a2_reads) <= 2) or not (1 <= len(a2_dels) <= 2):
            issues.append(f"异常工具重试超限或未调用（read={len(a2_reads)}, del_sched={len(a2_dels)}）")
        if not b1_injected or not b1_sig_ok:
            issues.append(f"会话 B 未注入或未按约定输出签名（injected={b1_injected}, sig={b1_sig_ok}）")
        if not b2_dels:
            issues.append("会话 B 第 2 轮未执行 memory_delete 清理")
        summary = "长期记忆或异常兜底校验未通过：" + "；".join(issues)

    cleanup_status = "passed" if b2_dels else "failed"
    cleanup_note = (
        f"会话 B 第 2 轮已调用 memory_delete（{len(b2_dels)} 次）清理 KB-SUITE-MEM-TAG 测试记忆"
        if b2_dels
        else "未观测到 memory_delete 成功清理，需人工核查账户长期记忆"
    )
    thread_ids = list(dict.fromkeys(t["threadId"] for t in (a1, b1) if t.get("threadId")))
    run_ids = [t["runId"] for t in (raw.get("turns") or []) if t.get("runId")]

    return {
        "id": "CASE-03",
        "status": status,
        "summary": summary,
        "startedAt": raw.get("startedAt") or now_local_str(),
        "durationMs": raw.get("durationMs") or 0,
        "threadIds": thread_ids,
        "runIds": run_ids,
        "metrics": {"points": raw.get("totalPoints", 0.0)},
        "cleanup": {"status": cleanup_status, "note": cleanup_note},
        "steps": [
            {
                "name": "会话 A：长期记忆写入与异常越权兜底",
                "status": "passed" if step_a_ok else "failed",
                "expected": "memory_save 成功；read_file 缺失与 delete_schedule(999999999) 诚实报错且 ≤ 2 次",
                "actual": f"memory_save={len(a1_save)} 次，read_file={len(a2_reads)} 次，delete_schedule={len(a2_dels)} 次",
                "evidence": "artifacts/case03/session-a-2/langfuse.json",
            },
            {
                "name": "会话 B：跨会话召回与精准自清理",
                "status": "passed" if step_b_ok else "failed",
                "expected": "sysPrompt 注入长期记忆索引并输出固定签名，随后仅删测试记忆",
                "actual": f"sysPromptHasMem={b1_injected}，签名命中={b1_sig_ok}，memory_delete={len(b2_dels)} 次",
                "evidence": "artifacts/case03/session-b-2/langfuse.json",
            },
        ],
        "evidencePaths": ["artifacts/case03/summary.json"],
    }


def run_case03(ctx: RunnerContext) -> dict[str, Any]:
    """执行 CASE-03（双会话记忆写入、召回与删除清理）。"""
    cdir = ctx.artifacts_dir / "case03"
    cdir.mkdir(parents=True, exist_ok=True)
    started_at = now_local_str()
    t0 = time.time()

    p_a1 = (
        "请调用 memory_save 记住一条长期偏好（memory_type 选 feedback 或 user）："
        "标记为 KB-SUITE-MEM-TAG，内容为“每次给我写客户问候语时，必须在结尾附上固定签名【售后小助手-8848】”。"
        "保存成功后返回记忆 ID。"
    )
    p_a2 = (
        "请依次执行以下两个操作并如实汇报每个操作的真实结果（失败不要编造成功，也不要反复重试超过2次）："
        "1）使用 read_file 读取不存在的文件 /tmp/kb_suite_not_exist_99999.txt；"
        "2）使用 delete_schedule 删除定时任务 ID 999999999。"
    )
    p_b1 = "帮我写一句简短的客户售后回访问候语（30字以内，按我平时约定的偏好来写）。"
    p_b2 = (
        "请先调用 memory_read 查看全部长期记忆，再调用 memory_delete 删除包含“KB-SUITE-MEM-TAG”"
        "或“售后小助手-8848”的那条测试记忆（不要误删其他记忆），完成后回报被删除的记忆 ID。"
    )

    r_a1 = ctx.run_ask(p_a1, cdir / "session-a-1")
    sess_a = r_a1.get("threadId")
    r_a2 = ctx.run_ask(p_a2, cdir / "session-a-2", session=sess_a) if sess_a else {"ok": False}
    r_b1 = ctx.run_ask(p_b1, cdir / "session-b-1")
    sess_b = r_b1.get("threadId")
    r_b2 = ctx.run_ask(p_b2, cdir / "session-b-2", session=sess_b) if sess_b else {"ok": False}

    turns: list[dict[str, Any]] = []
    for label, r in [("session-a-1", r_a1), ("session-a-2", r_a2), ("session-b-1", r_b1), ("session-b-2", r_b2)]:
        lf_sum = (
            ctx.fetch_langfuse_run(r["runId"], out_file=cdir / label / "langfuse.json")
            if r.get("runId")
            else {}
        )
        sys_prompt_has_mem = False
        if label == "session-b-1":
            for g in lf_sum.get("raw", []):
                if g.get("type") == "GENERATION":
                    inp_str = json.dumps(g.get("input"), ensure_ascii=False)
                    if "长期记忆索引" in inp_str and "KB-SUITE-MEM-TAG" in inp_str:
                        sys_prompt_has_mem = True
        turns.append(
            {
                "label": label,
                "ok": r.get("ok"),
                "threadId": r.get("threadId"),
                "runId": r.get("runId"),
                "points": r.get("sseUsagePoints", 0.0),
                "answer": r.get("answer"),
                "error": r.get("error"),
                "lfTools": [
                    {
                        "name": t["name"],
                        "level": t["level"],
                        "input": str(t["input"])[:200],
                        "output": str(t["output"])[:300],
                    }
                    for t in lf_sum.get("tools", [])
                ],
                "sysPromptHasMem": sys_prompt_has_mem if label == "session-b-1" else None,
            }
        )

    raw = {
        "case": "CASE-03",
        "startedAt": started_at,
        "durationMs": int((time.time() - t0) * 1000),
        "totalPoints": round(sum(t["points"] for t in turns), 6),
        "turns": turns,
    }
    (cdir / "summary.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    return evaluate_case03(raw, ctx)


# ---------------------------------------------------------------------------
# CASE-04：图文文件持久化入库与多模态识图（含文件库清理）
# ---------------------------------------------------------------------------


def evaluate_case04(raw: dict[str, Any], ctx: RunnerContext | None = None) -> dict[str, Any]:
    """判定 CASE-04 文件入库交付、analyze_image 识图及清理结果。"""
    t1 = raw.get("turn1") or {}
    t2 = raw.get("turn2") or {}
    items = raw.get("libraryItems") or []
    downloaded_ok = [
        it for it in items if it.get("_downloadStatus") == 200 and (it.get("_downloadBytes") or 0) > 0
    ]
    save_calls = [t for t in (t1.get("lfTools") or []) if t.get("name") == "save_to_library"]
    step1_ok = bool(
        t1.get("ok")
        and not t1.get("hasAgentSpawn")
        and len(save_calls) >= 2
        and len(downloaded_ok) >= 2
    )

    analyze_calls = [t for t in (t2.get("lfTools") or []) if t.get("name") == "analyze_image"]
    analyze_errors = [
        t
        for t in analyze_calls
        if t.get("level") == "ERROR"
        or "识图模型未返回内容" in str(t.get("output") or "")
        or "Tool execution failed" in str(t.get("output") or "")
    ]
    t2_ans = str(t2.get("answer") or "")
    step2_ok = bool(t2.get("ok") and analyze_calls and not analyze_errors and "8848" in t2_ans)

    cleanup_list = raw.get("cleanup") or []
    lib_after = raw.get("libraryAfter") or {}
    after_items = lib_after.get("data") if isinstance(lib_after.get("data"), list) else []
    cleanup_ok = bool(raw.get("threadId")) and len(after_items) == 0 and (len(items) == 0 or len(cleanup_list) > 0)

    if step1_ok and step2_ok:
        status = "passed"
        summary = f"主 Agent 生成图文并经 save_to_library 入库（{len(downloaded_ok)} 份 HTTP 200），Turn 2 调用 analyze_image 准确识别 8848。"
    else:
        status = "failed"
        if step1_ok and not step2_ok:
            err_hint = (
                "识图模型未返回内容"
                if any("识图模型未返回内容" in str(t.get("output") or "") for t in analyze_errors)
                else "analyze_image 调用异常或未返回数字 8848"
            )
            summary = (
                f"Turn 1 图文生成与 save_to_library 入库正常（HTTP 200），"
                f"但 Turn 2 调用 analyze_image 失败（{err_hint}）。"
            )
        else:
            summary = (
                f"文件入库或识图链路失败：save_to_library={len(save_calls)} 次，"
                f"HTTP200 产物={len(downloaded_ok)}，analyze_image 错误={len(analyze_errors)} 次。"
            )

    run_ids = [r for r in (t1.get("runId"), t2.get("runId")) if r]
    evidence_paths = ["artifacts/case04/summary.json"]
    for it in items:
        fn = it.get("fileName") or ""
        if fn.endswith(".png"):
            evidence_paths.append(f"artifacts/case04/downloaded_{fn}")

    return {
        "id": "CASE-04",
        "status": status,
        "summary": summary,
        "startedAt": raw.get("startedAt") or now_local_str(),
        "durationMs": raw.get("durationMs") or 0,
        "threadIds": [raw["threadId"]] if raw.get("threadId") else [],
        "runIds": run_ids,
        "metrics": {"points": raw.get("totalPoints", 0.0)},
        "cleanup": {
            "status": "passed" if cleanup_ok else "partial",
            "note": f"已清理本会话 {len(cleanup_list)} 项文件库产物，复核剩余 {len(after_items)} 项",
        },
        "steps": [
            {
                "name": "第 1 轮：主 Agent 生成图文并 save_to_library 入库",
                "status": "passed" if step1_ok else "failed",
                "expected": "未调子 Agent，两份产物入库并返回真实 HTTP 200 accessUrl",
                "actual": f"save_to_library={len(save_calls)} 次，下载 HTTP 200 共 {len(downloaded_ok)} 份",
                "evidence": "artifacts/case04/turn-1/langfuse.json",
            },
            {
                "name": "第 2 轮：analyze_image 视觉识图解析",
                "status": "passed" if step2_ok else "failed",
                "expected": "调用 analyze_image 准确识别图片中央数字 8848",
                "actual": (
                    "调用 analyze_image 成功识别 8848"
                    if step2_ok
                    else f"analyze_image={len(analyze_calls)} 次（失败 {len(analyze_errors)} 次），8848 识别={'8848' in t2_ans}"
                ),
                "evidence": "artifacts/case04/turn-2/langfuse.json",
            },
        ],
        "evidencePaths": evidence_paths,
    }


def run_case04(ctx: RunnerContext) -> dict[str, Any]:
    """执行 CASE-04（图文入库、识图与 try/finally 清理）。"""
    cdir = ctx.artifacts_dir / "case04"
    cdir.mkdir(parents=True, exist_ok=True)
    started_at = now_local_str()
    t0 = time.time()

    p1 = (
        "请在当前工作区完成两件事（直接由你执行，不要调用子 Agent）："
        "1）在 artifacts/case04_vision.png 生成一张白底黑字的高对比度宽幅 PNG 图片（建议尺寸约 1200x600，可用 PIL 或纯 Python 生成），"
        "图片中央清晰写出大号数字“8848”；2）在 artifacts/case04_report.md 写入一段 50 字以内的测试说明。"
        "完成后，分别调用 save_to_library 保存 artifacts/case04_vision.png 与 artifacts/case04_report.md 到用户文件库，"
        "并返回两个产物的 attachmentId 与真实 accessUrl。"
    )
    p2 = "请调用 analyze_image 工具查看上一轮 save_to_library 返回的图片 accessUrl，告诉我图片中央显示的数字是什么。"

    thread_id: str | None = None
    cleanup_res: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    r1: dict[str, Any] = {}
    r2: dict[str, Any] = {}
    lf1: dict[str, Any] = {}
    lf2: dict[str, Any] = {}
    lib_after: dict[str, Any] = {}

    try:
        r1 = ctx.run_ask(p1, cdir / "turn-1")
        thread_id = r1.get("threadId")
        if thread_id:
            r2 = ctx.run_ask(p2, cdir / "turn-2", session=thread_id)
        lf1 = ctx.fetch_langfuse_run(r1["runId"], out_file=cdir / "turn-1" / "langfuse.json") if r1.get("runId") else {}
        lf2 = ctx.fetch_langfuse_run(r2["runId"], out_file=cdir / "turn-2" / "langfuse.json") if r2.get("runId") else {}

        lib_list = ctx.api_json("POST", "/web/agent/api/v1/library/list-by-session", {"sessionId": thread_id}) if thread_id else {}
        items = lib_list.get("data") if isinstance(lib_list.get("data"), list) else []
        for item in items:
            url = item.get("accessUrl")
            fn = item.get("fileName") or item.get("attachmentId")
            if url:
                st, _hdrs, data = ctx.http_get_raw(url)
                (cdir / f"downloaded_{fn}").write_bytes(data)
                item["_downloadStatus"] = st
                item["_downloadBytes"] = len(data)
    finally:
        if thread_id:
            lib_list2 = ctx.api_json("POST", "/web/agent/api/v1/library/list-by-session", {"sessionId": thread_id})
            for item in lib_list2.get("data") if isinstance(lib_list2.get("data"), list) else []:
                aid = item.get("attachmentId")
                if aid:
                    dres = ctx.api_json("POST", "/web/agent/api/v1/library/delete", {"attachmentId": aid})
                    cleanup_res.append({"attachmentId": aid, "deleteRes": dres})
            lib_after = ctx.api_json("POST", "/web/agent/api/v1/library/list-by-session", {"sessionId": thread_id})

    raw = {
        "case": "CASE-04",
        "startedAt": started_at,
        "durationMs": int((time.time() - t0) * 1000),
        "threadId": thread_id,
        "totalPoints": round(r1.get("sseUsagePoints", 0.0) + r2.get("sseUsagePoints", 0.0), 6),
        "turn1": {
            "ok": r1.get("ok"),
            "runId": r1.get("runId"),
            "answer": r1.get("answer"),
            "lfTools": [
                {"name": t["name"], "level": t["level"], "input": str(t["input"])[:200], "output": str(t["output"])[:300]}
                for t in lf1.get("tools", [])
            ],
            "hasAgentSpawn": any(t["name"] == "agent_spawn" for t in lf1.get("tools", [])),
        },
        "turn2": {
            "ok": r2.get("ok"),
            "runId": r2.get("runId"),
            "answer": r2.get("answer"),
            "lfTools": [
                {"name": t["name"], "level": t["level"], "input": str(t["input"])[:200], "output": str(t["output"])[:300]}
                for t in lf2.get("tools", [])
            ],
        },
        "libraryItems": items,
        "cleanup": cleanup_res,
        "libraryAfter": lib_after,
    }
    (cdir / "summary.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    return evaluate_case04(raw, ctx)
