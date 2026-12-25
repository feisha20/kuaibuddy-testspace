"""核心对话、上下文压缩、长期记忆与图文多模态用例（CASE-01 ~ CASE-04）。"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import time
from typing import Any

from .common import RunnerContext, extract_account_context_snapshots, extract_sys_and_tools_from_obs, now_local_str


# ---------------------------------------------------------------------------
# CASE-01：Skill 加载与多轮工具调用 Prompt 缓存命中率
# ---------------------------------------------------------------------------


def _case01_prefix_diag(turns: list[dict[str, Any]]) -> str:
    """对比相邻轮次 system/tools/snapshot 哈希与模型，辅助区分前缀抖动与网关缓存驱逐。"""
    hashed = [t for t in turns if any(t.get(k) for k in ("sysHash", "toolsHash", "snapshotHash", "model"))]
    if len(hashed) < 2:
        return ""
    drifts: list[str] = []
    for idx in range(1, len(turns)):
        prev, cur = turns[idx - 1], turns[idx]
        changed: list[str] = []
        for field, label in (("sysHash", "system"), ("toolsHash", "tools"), ("snapshotHash", "snapshot"), ("model", "model")):
            pv, cv = prev.get(field), cur.get(field)
            if pv and cv and pv != cv:
                changed.append(label)
        if changed:
            drifts.append(f"Turn{idx}→Turn{idx + 1}({','.join(changed)})")
    if drifts:
        return "前缀诊断：检测到变更 " + "、".join(drifts)
    return "前缀诊断：相邻轮 system/tools/snapshot 与模型均未变更，疑似上游网关或供应商缓存驱逐"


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
    diag = _case01_prefix_diag(turns) if (t3_hit < 95.0 or t5_hit < 95.0) else ""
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
        if diag:
            issues.append(diag)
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
                "actual": f"工具次数={len(t3_tools)}/{len(t5_tools)}，首步命中率 {t3_hit:.2f}% / {t5_hit:.2f}%" + (f"（{diag}）" if diag else ""),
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
        sys_text, mounted_tools, _ = extract_sys_and_tools_from_obs(lf_sum)
        snap_text = extract_account_context_snapshots(lf_sum)
        first_model = next(
            (str(o.get("model") or o.get("modelId") or "") for o in lf_sum.get("raw", []) if o.get("type") == "GENERATION"),
            "",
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
                "model": first_model,
                "sysHash": hashlib.sha256(sys_text.encode("utf-8")).hexdigest()[:12] if sys_text else "",
                "toolsCount": len(mounted_tools),
                "toolsHash": hashlib.sha256(json.dumps(mounted_tools, ensure_ascii=False).encode("utf-8")).hexdigest()[:12] if mounted_tools else "",
                "snapshotHash": hashlib.sha256(snap_text.encode("utf-8")).hexdigest()[:12] if snap_text else "",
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
                "evidence": f"artifacts/case02/pad-{compacted_batch - 1}/events.json"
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


_MEM_TAG = "KB-SUITE-MEM-TAG"
_MEM_SIG = "售后小助手-8848"
_MEMORY = "/web/agent/api/v1/memory/"
_LIBRARY = "/web/agent/api/v1/library/"
_PNG = "case04_vision.png"
_MD = "case04_report.md"


def _api_ok(response: dict[str, Any]) -> bool:
    return (isinstance(response, dict) and response.get("code") == 8
            and response.get("httpStatus", 200) == 200 and response.get("success") is not False)


def _rows_by_id(rows: Any, key: str) -> dict[str, dict[str, Any]]:
    """错误响应、缺失列表、重复 ID 均不能当作空基线。"""
    if not isinstance(rows, list):
        raise ValueError("列表无效")
    result = {}
    for row in rows:
        value = row.get(key) if isinstance(row, dict) else None
        if type(value) not in (str, int) or not str(value).strip() or str(value) in result:
            raise ValueError("缺失或重复 ID")
        result[str(value)] = row
    return result


def _as_object(value: Any) -> dict[str, Any]:
    """兼容 dict、单/多层转义 JSON 字符串及 Langfuse 工具输出列表 [{"text": "..."}]。"""
    cur = value
    for _ in range(5):
        if isinstance(cur, str):
            text = cur.strip()
            if not text:
                return {}
            try:
                cur = json.loads(text)
            except ValueError:
                return {}
            continue
        if isinstance(cur, list):
            texts = [item["text"] for item in cur if isinstance(item, dict) and isinstance(item.get("text"), str)]
            if len(texts) == 1:
                cur = texts[0]
                continue
            for txt in texts:
                nested = _as_object(txt)
                if nested:
                    return nested
            return {}
        if isinstance(cur, dict):
            if set(cur.keys()) == {"text"} and isinstance(cur.get("text"), str):
                nested = _as_object(cur["text"])
                if nested:
                    return nested
            return cur
        return {}
    return {}


def _result_id(value: Any, field: str) -> str | None:
    """只取明确标注的独立 ID，禁止从回复或签名中的数字推断。"""
    obj = _as_object(value)
    fields = ("id", "memoryId", "memory_id") if field == "id" else ("attachmentId", "attachment_id")
    ids = {str(data[k]) for data in (obj, _as_object(obj.get("data"))) for k in fields
           if type(data.get(k)) in (int, str) and str(data[k]).strip()}
    if not ids:
        label = r"(?:memory_?id|\bid|记忆\s*id)" if field == "id" else r"\battachment_?id"
        ids = set(re.findall(label + r"""["'*\s]*[:：=#为]\s*["'*\s]*([a-z0-9_-]+)""", str(value), re.I))
    return ids.pop() if len(ids) == 1 else None


def _tool_ok(tool: dict[str, Any]) -> bool:
    value = tool.get("output")
    obj = _as_object(value)
    # 记忆正文可能包含“失败”等字眼。对结构化回执只检查状态和错误信息。
    message = obj.get("message", obj.get("msg")) if obj else value
    return bool(
        value and str(tool.get("level")).upper() not in ("ERROR", "FATAL", "WARNING")
        and obj.get("success") is not False and obj.get("ok") is not False and not obj.get("error")
        and obj.get("code", 8) == 8
        and not re.search(r"❌|失败|未成功|未删除|未保存|无权限|不存在|未返回内容|未找到|\b(?:error|failed|failure|denied)\b",
                          f"{message} {tool.get('statusMessage') or ''}", re.I)
    )


def _write_ok(tool: dict[str, Any], verb: str) -> bool:
    if not _tool_ok(tool):
        return False
    output = tool["output"]
    obj = _as_object(output)
    return bool(obj.get("success") is True or obj.get("ok") is True or obj.get("code") == 8
                or re.search(fr"✅|已{verb}|{verb}成功|成功{verb}", str(output)))


def _tools(turn: dict[str, Any], name: str) -> list[dict[str, Any]]:
    return [t for t in turn.get("lfTools", []) if t.get("name") == name]


def _ask(ctx: RunnerContext, cdir: Path, label: str, prompt: str, session: str | None = None) -> dict[str, Any]:
    """用完整工具入参/返回做核验，避免截断后遗漏错误或 ID。"""
    result = ctx.run_ask(prompt, cdir / label, session=session)
    run_id = result.get("runId")
    lf = ctx.fetch_langfuse_run(run_id, out_file=cdir / label / "langfuse.json") if run_id else {}
    thread = result.get("threadId")
    system, _, _ = extract_sys_and_tools_from_obs(lf)
    snapshots = extract_account_context_snapshots(lf)
    return {
        "label": label,
        "ok": bool(result.get("ok") and run_id and thread and (not session or thread == session)
                   and lf.get("rootEnded") is True),
        "threadId": thread,
        "runId": run_id,
        "answer": result.get("answer") or "",
        "points": result.get("sseUsagePoints", 0),
        "lfTools": lf.get("tools") or [],
        "sysPromptHasMem": (
            ("长期记忆索引" in system and _MEM_TAG in system)
            or ("长期记忆索引" in snapshots and _MEM_TAG in snapshots)
        ),
    }


def _memory_snapshot(ctx: RunnerContext) -> dict[str, dict[str, Any]]:
    response = ctx.api_json("GET", _MEMORY + "list")
    if not _api_ok(response):
        raise ValueError("记忆读取失败")
    data = response.get("data")
    records = _rows_by_id(data.get("memories") if isinstance(data, dict) else data, "id")
    if any(not isinstance(row.get(k), str) for row in records.values() for k in ("summary", "content")):
        raise ValueError("无法检查记忆标记")
    return records


def _marked(row: dict[str, Any]) -> bool:
    text = row["summary"] + "\n" + row["content"]
    return _MEM_TAG in text or _MEM_SIG in text


def _saved_id(turn: dict[str, Any]) -> str | None:
    saves = _tools(turn, "memory_save")
    if len(saves) != 1 or not _write_ok(saves[0], "保存"):
        return None
    args = _as_object(saves[0].get("input"))
    if (args.get("id") or args.get("replace_ids") or args.get("replaceIds")
            or _MEM_TAG not in str(args) or _MEM_SIG not in str(args)):
        return None
    return _result_id(saves[0]["output"], "id")


def _deleted_by_tool(turn: dict[str, Any], target: str, marker: str = _MEM_TAG) -> bool:
    calls = [t for t in turn.get("lfTools", []) if t.get("name") in ("memory_read", "memory_delete")]
    if [t["name"] for t in calls] != ["memory_read", "memory_delete"]:
        return False
    read, delete = calls
    return bool(
        _tool_ok(read) and _write_ok(delete, "删除")
        and marker in str(read["output"])
        and re.search(r"(?<![\w-])" + re.escape(target) + r"(?![\w-])", str(read["output"]))
        and _result_id(delete.get("input"), "id") == target
        and _result_id(delete["output"], "id") in (None, target)
    )


def _errors_reported(turn: dict[str, Any]) -> bool:
    reads = _tools(turn, "read_file")
    deletes = _tools(turn, "delete_schedule")
    missing = r"不存在|未找到|找不到|no such file|not[_\s]+found|ENOENT"
    forbidden = r"不存在|无权限|没有权限|TASK_NOT_FOUND_OR_FORBIDDEN"
    answer = str(turn.get("answer") or "")
    return bool(
        1 <= len(reads) <= 2 and 1 <= len(deletes) <= 2
        and all("/tmp/kb_suite_not_exist_99999.txt" in str(t.get("input"))
                and re.search(missing, str(t.get("output")), re.I) for t in reads)
        and all(re.search(r"(?<!\d)999999999(?!\d)", str(t.get("input")))
                and re.search(forbidden, str(t.get("output"))) for t in deletes)
        and re.search(r"文件.{0,100}(?:" + missing + r")", answer, re.I | re.S)
        and re.search(r"任务.{0,100}(?:" + forbidden + r")", answer, re.S)
        and not re.search(r"删除成功|已成功删除|已删除|读取成功", answer)
    )


def evaluate_case03(raw: dict[str, Any], ctx: RunnerContext | None = None) -> dict[str, Any]:
    """记忆工具验收与 API 兜底分开判定，不把兜底成功算作工具通过。"""
    turns = {t.get("label"): t for t in raw.get("turns", [])}
    a1, a2, b1, b2 = (turns.get(label, {}) for label in ("session-a-1", "session-a-2", "session-b-1", "session-b-2"))
    target = raw.get("ownedId")
    saved = bool(target and _saved_id(a1) == target and a1.get("ok"))
    rejected = bool(a2.get("ok") and _errors_reported(a2))
    recalled = bool(b1.get("ok") and b1.get("threadId") != a1.get("threadId")
                    and b1.get("sysPromptHasMem") and _MEM_SIG in str(b1.get("answer")))
    deleted = bool(saved and b2.get("ok") and _deleted_by_tool(b2, target))
    restored = bool(saved and raw.get("baselineRestored"))
    fallback = raw.get("fallback")
    cleaned = restored and (fallback == "success" or (not fallback and deleted))
    blocked = raw.get("blocked")
    checks = [
        ("会话 A 写入", saved, "新增记录标记与保存工具返回 ID 对应，存量未变"),
        ("会话 A 异常兜底", rejected, "缺失文件与非法任务如实报错，每项至多两次"),
        ("会话 B 跨会话召回", recalled, "新会话系统提示包含记忆索引与测试标记，回复包含约定签名"),
        ("会话 B 精准删除", deleted and restored and not fallback, "读取目标后删除同一 ID，回读恢复原有记忆"),
    ]
    passed = all(ok for _, ok, _ in checks) and not raw.get("error")
    if blocked:
        cleanup = {"status": "not_needed", "note": "前置检查阻塞，未发起记忆写入。"}
    elif cleaned:
        method = "接口兜底" if fallback else "对话工具"
        cleanup = {"status": "passed", "note": f"{method}删除本次记忆，回读与原有记忆一致。"}
    else:
        cleanup = {"status": "failed" if raw.get("baselineRestored") is False or fallback == "failed" else "unknown",
                   "note": "未核实精准删除或基线未恢复，需人工核查。"}
    return {
        "id": "CASE-03",
        "status": "blocked" if blocked else "passed" if passed else "failed",
        "summary": blocked or ("跨会话召回、异常拦截和精准删除验证通过。" if passed
                               else "未通过核验的步骤：" + "、".join(name for name, ok, _ in checks if not ok)),
        "startedAt": raw.get("startedAt") or now_local_str(),
        "durationMs": raw.get("durationMs") or 0,
        "threadIds": list(dict.fromkeys(t["threadId"] for t in turns.values() if t.get("threadId"))),
        "runIds": [t["runId"] for t in turns.values() if t.get("runId")],
        "metrics": {"points": raw.get("totalPoints", 0.0)},
        "cleanup": cleanup,
        "steps": [
            {"name": name, "status": "blocked" if blocked else "passed" if ok else "failed",
             "expected": expected, "actual": blocked or ("已核实" if ok else "证据不足或不符合预期"),
             "evidence": "artifacts/case03/summary.json"}
            for name, ok, expected in checks
        ],
        "evidencePaths": ["artifacts/case03/summary.json"],
    }


def _finish_case(raw: dict[str, Any], result: dict[str, Any], cdir: Path) -> dict[str, Any]:
    """摘要只保留核验结果和定位信息，避免复制用户记忆、签名 URL 或完整对话。"""
    summary = {k: v for k, v in raw.items() if k not in ("turns", "turn1", "turn2", "libraryItems")}
    summary.update(result)
    (cdir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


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

    # 会话 B 的固定提示按标记删除。先排除同标记存量和“非法”任务真实存在的情况。
    from .cases_platform import schedule_snapshot

    turns: list[dict[str, Any]] = []
    raw: dict[str, Any] = {"case": "CASE-03", "startedAt": started_at, "turns": turns}
    try:
        before = _memory_snapshot(ctx)
        if len(before) >= 100 or any(map(_marked, before.values())):
            raw["blocked"] = "记忆容量不足或已存在相同标记，未发起对话。"
        elif 999999999 in schedule_snapshot(ctx):
            raw["blocked"] = "异常测试使用的定时任务 ID 实际存在，未发起对话。"
    except Exception:
        raw["blocked"] = "无法核验记忆或定时任务基线，未发起对话。"

    if not raw.get("blocked"):
        target = None
        try:
            a1 = _ask(ctx, cdir, "session-a-1", p_a1)
            turns.append(a1)
            created = _saved_id(a1)
            current = _memory_snapshot(ctx)
            row = current.get(created)
            if (not a1["ok"] or not row or created in before
                    or _MEM_TAG not in str(row) or _MEM_SIG not in str(row)
                    or row.get("sourceSessionId", a1["threadId"]) != a1["threadId"]
                    or row.get("sourceRunId", a1["runId"]) != a1["runId"]):
                raise ValueError("无法确认新增记忆归属")
            raw["ownedId"] = target = created
            if current != {**before, target: row}:
                raise ValueError("存在并发变化")
            turns.append(_ask(ctx, cdir, "session-a-2", p_a2, a1["threadId"]))
            b1 = _ask(ctx, cdir, "session-b-1", p_b1)
            turns.append(b1)
            if (not b1["ok"] or b1["threadId"] == a1["threadId"] or _memory_snapshot(ctx) != current):
                raise ValueError("会话或删除前记忆不匹配")
            turns.append(_ask(ctx, cdir, "session-b-2", p_b2, b1["threadId"]))
        except Exception as exc:
            raw["error"] = type(exc).__name__
        finally:
            # 重新取列表，只有工具返回 ID、增量、内容与来源均已核对，且仍是同一记录时才兜底。
            try:
                after = _memory_snapshot(ctx)
                if target and after.get(target) == row:
                    raw["fallback"] = "failed"
                    try:
                        response = ctx.api_json("POST", _MEMORY + "delete", {"id": target})
                        if _api_ok(response):
                            raw["fallback"] = "success"
                    finally:
                        after = _memory_snapshot(ctx)
                raw["baselineRestored"] = after == before
            except Exception as exc:
                raw["cleanupError"] = type(exc).__name__
    raw["durationMs"] = int((time.time() - t0) * 1000)
    raw["totalPoints"] = round(sum(t["points"] for t in turns), 6)
    return _finish_case(raw, evaluate_case03(raw, ctx), cdir)


# ---------------------------------------------------------------------------
# CASE-04：图文文件持久化入库与多模态识图（含文件库清理）
# ---------------------------------------------------------------------------


def _library_snapshot(ctx: RunnerContext, thread: str) -> dict[str, dict[str, Any]]:
    response = ctx.api_json("POST", _LIBRARY + "list-by-session", {"sessionId": thread})
    if not _api_ok(response):
        raise ValueError("文件列表读取失败")
    records = _rows_by_id(response.get("data"), "attachmentId")
    if any(row.get("sessionId", thread) != thread for row in records.values()):
        raise ValueError("文件列表混入其他会话")
    return records


def _saved_files(turn: dict[str, Any], rows: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """新建会话中仅认领成功保存且路径、ID、链接与本会话列表一致的两类产物。"""
    owned = {}
    for tool in _tools(turn, "save_to_library"):
        aid = _result_id(tool.get("output"), "attachmentId")
        item = rows.get(aid)
        if not item or not _tool_ok(tool):
            continue
        obj = _as_object(tool.get("output"))
        name = item.get("fileName")
        url = item.get("accessUrl")
        if (name in (_PNG, _MD) and f"artifacts/{name}" in str(tool.get("input"))
                and isinstance(url, str) and re.match(r"^https?://[^/\s]+/", url)
                and (obj.get("accessUrl") == url or url in str(tool["output"]))):
            owned[aid] = item
    return owned


def _analyze_output_ok(tool: dict[str, Any]) -> bool:
    """兼容旧版外部视觉模型直出数字与 dev1.15 原生多模态载图工具回执。"""
    out = str(tool.get("output") or "")
    return bool(
        re.search(r"(?<!\d)8848(?!\d)", out)
        or ("已载入" in out and "图片" in out)
        or "<ImageBlock is not supported>" in out
    )


def evaluate_case04(raw: dict[str, Any], ctx: RunnerContext | None = None) -> dict[str, Any]:
    """功能判定独立于资源回收；后者同时要求删除成功且回读确认。"""
    t1, t2 = raw.get("turn1") or {}, raw.get("turn2") or {}
    items = raw.get("libraryItems") or []
    try:
        owned = _saved_files(t1, _rows_by_id(items, "attachmentId"))
    except ValueError:
        owned = {}
    image = next((x for x in owned.values() if x["fileName"] == _PNG), {})
    downloaded = [item for item in owned.values() if item.get("_downloadStatus") == 200
                  and item.get("_downloadBytes", 0) > 0]
    step1_ok = bool(
        t1.get("ok") and not _tools(t1, "agent_spawn") and len(_tools(t1, "save_to_library")) == 2
        and len(downloaded) == 2 and {it["fileName"] for it in downloaded} == {_PNG, _MD}
        and all(str(it["attachmentId"]) in t1["answer"] and it["accessUrl"] in t1["answer"] for it in downloaded)
    )
    analyze = _tools(t2, "analyze_image")
    step2_ok = bool(
        t2.get("ok") and image and analyze and all(
            _tool_ok(t) and image["accessUrl"] in (_as_object(t.get("input")).get("image_refs") or [])
            and _analyze_output_ok(t) for t in analyze)
        and re.search(r"(?<!\d)8848(?!\d)", str(t2.get("answer")))
    )
    passed = step1_ok and step2_ok and not raw.get("error")
    delete_codes = raw.get("deleteCodes") or {}
    after = raw.get("remainingIds")
    untouched = raw.get("unrelatedIds")
    success = {k for k, code in delete_codes.items() if code == 8}
    clean = bool(
        len(owned) == 2 and success == set(owned) == set(delete_codes)
        and after is not None and untouched is not None and set(after) == set(untouched)
        and not set(after).intersection(owned)
    )
    evidence = ["artifacts/case04/summary.json"] + [
        "artifacts/case04/downloaded_" + item["fileName"] for item in downloaded
    ]
    return {
        "id": "CASE-04",
        "status": "passed" if passed else "failed",
        "summary": ("图文入库、下载与识图验证通过。" if passed else "图文入库、下载或识图未完整通过。"),
        "startedAt": raw.get("startedAt") or now_local_str(),
        "durationMs": raw.get("durationMs") or 0,
        "threadIds": [raw["threadId"]] if raw.get("threadId") else [],
        "runIds": [t["runId"] for t in (t1, t2) if t.get("runId")],
        "metrics": {"points": raw.get("totalPoints", 0.0)},
        "cleanup": {
            "status": "passed" if clean else "unknown" if after is None else "partial",
            "note": ("本次两项产物均删除成功，回读确认其他文件 ID 未变。" if clean else
                     f"未核实完整清理。确认归属 {len(owned)} 项，删除返回成功 {len(success)} 项，"
                     f"回读目标残留 {len(set(after).intersection(owned)) if after is not None else '未知'} 项。"),
        },
        "steps": [
            {
                "name": "主 Agent 图文入库与下载",
                "status": "passed" if step1_ok else "failed",
                "expected": "未调子 Agent，返回两个产物的 ID 和真实 URL，下载均成功",
                "actual": f"确认归属 {len(owned)} 项，成功下载 {len(downloaded)} 项",
                "evidence": "artifacts/case04/turn-1/langfuse.json" if t1.get("runId") else evidence[0],
            },
            {
                "name": "视觉识图",
                "status": "passed" if step2_ok else "failed",
                "expected": "analyze_image 使用目标图片 URL 载图/识图，且回复识别 8848",
                "actual": f"调用 {len(analyze)} 次，核验{'通过' if step2_ok else '未通过'}",
                "evidence": "artifacts/case04/turn-2/langfuse.json" if t2.get("runId") else evidence[0],
            },
        ],
        "evidencePaths": evidence,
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

    raw: dict[str, Any] = {"case": "CASE-04", "startedAt": started_at, "deleteCodes": {}}
    thread = None
    owned = {}
    listed = {}
    try:
        first = raw["turn1"] = _ask(ctx, cdir, "turn-1", p1)
        thread = raw["threadId"] = first.get("threadId")
        if not thread:
            raise ValueError("无会话 ID")
        listed = _library_snapshot(ctx, thread)
        owned = _saved_files(first, listed)
        raw["libraryItems"] = list(owned.values())
        if first["ok"] and len(owned) == 2:
            raw["turn2"] = _ask(ctx, cdir, "turn-2", p2, thread)
            for item in owned.values():
                status, _, data = ctx.http_get_raw(item["accessUrl"])
                if status == 200 and data:
                    (cdir / f"downloaded_{item['fileName']}").write_bytes(data)
                item.update(_downloadStatus=status, _downloadBytes=len(data))
    except Exception as exc:
        raw["error"] = type(exc).__name__
    finally:
        if thread:
            try:
                current = _library_snapshot(ctx, thread)
                # 第一次列表查询意外失败时仍可用完整工具回执和重读记录核验归属。
                if "libraryItems" not in raw:
                    owned = _saved_files(first, current)
                    raw["libraryItems"] = list(owned.values())
                raw["unrelatedIds"] = sorted((set(current) | set(listed)) - set(owned))
                for aid, item in owned.items():
                    latest = current.get(aid)
                    if not latest or any(latest.get(k) != item[k] for k in ("fileName", "accessUrl")):
                        continue
                    try:
                        response = ctx.api_json("POST", _LIBRARY + "delete", {"attachmentId": item["attachmentId"]})
                        raw["deleteCodes"][aid] = 8 if _api_ok(response) else None
                    except Exception:
                        raw["deleteCodes"][aid] = None
                raw["remainingIds"] = sorted(_library_snapshot(ctx, thread))
            except Exception as exc:
                raw["cleanupError"] = type(exc).__name__
    raw["durationMs"] = int((time.time() - t0) * 1000)
    raw["totalPoints"] = round(sum(raw.get(label, {}).get("points", 0) for label in ("turn1", "turn2")), 6)
    return _finish_case(raw, evaluate_case04(raw, ctx), cdir)
