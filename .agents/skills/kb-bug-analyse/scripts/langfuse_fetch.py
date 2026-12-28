#!/usr/bin/env python3
"""Langfuse 轨迹抓取（Langfuse v4 events_only 模式）。

实测结论（2026-11-05，prd / test / dev 三环境一致）：
- 唯一可用读端点：GET /api/public/v2/observations
- 已 404 的端点：/api/public/traces、/api/public/observations、/api/public/v2/traces、
  /api/public/v2/observations/{id}、/api/public/otel/v1/*(GET)
- 分页用 meta.cursor，不是 page（page 参数被忽略，page=1 与 page=2 返回相同数据）
- run_id 可检索：filter=[{column:"metadata",key:"run_id",operator:"=",value:<run_id>,type:"stringObject"}]
- observations 默认列表不含 input/output/metadata/usage，按需通过 --fields / --include-usage / --include-io 请求
"""
import argparse
import base64
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import local_config
from observation_time import display_time

LANGFUSE_CONFIG = local_config.ServiceConfig("KB_LANGFUSE", ("url", "public_key", "secret_key"))

V2_OBSERVATIONS_PATH = "/api/public/v2/observations"
V4_PAGE_LIMIT = 100
MAX_CURSOR_PAGES = 300
MAX_SESSION_TRACES = 20
USAGE_FIELDS = ("core", "basic", "usage", "model", "time")
IO_FIELDS = ("core", "basic", "usage", "model", "time", "io")
V4_NOTE = "> 注：本脚本默认只整理 observations 的结构、时间和状态；未请求或未输出 input/output，不能据此断言服务不提供这些字段。"
V4_IO_NOTE = "> 注：本次请求已包含 `io`（input/output）字段，输出或共享前须脱敏；结构、时间和状态以观测记录为准。"


def make_auth_header(cfg):
    token = base64.b64encode(f"{cfg['public_key']}:{cfg['secret_key']}".encode()).decode()
    return "Basic " + token


# 强制直连：urllib 默认读系统代理，本机代理软件不转发内网地址
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def merge_fields(fields_arg=None, include_usage=False, include_io=False):
    """按逗号去重保序合并 observations fields 参数。"""
    if not fields_arg and not include_usage and not include_io:
        return None
    ordered = []
    seen = set()

    def add_token(tok):
        cleaned = tok.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)

    if fields_arg:
        for part in str(fields_arg).split(","):
            add_token(part)
    if include_io:
        for part in IO_FIELDS:
            add_token(part)
    elif include_usage:
        for part in USAGE_FIELDS:
            add_token(part)
    return ",".join(ordered)


def compute_cache_hit_rate(input_tokens, cached_tokens):
    """按 cached / (input + cached) * 100 计算缓存命中率（分母<=0返回None）。"""
    inp = max(0.0, float(input_tokens or 0))
    cached = max(0.0, float(cached_tokens or 0))
    total = inp + cached
    if total <= 0:
        return None
    return round(cached / total * 100.0, 2)


def is_main_root_obs(obs):
    obs_type = obs.get("type")
    name = obs.get("name") or ""
    return (bool(obs.get("isRootObservation")) or obs_type == "AGENT") and name.startswith("invoke_agent")


def has_completed_main_root(observations):
    """判断是否已出现带非空 endTime 的主 run 根 AGENT Span。"""
    return any(is_main_root_obs(obs) and bool(obs.get("endTime")) for obs in observations)


class LangfuseQueryError(RuntimeError):
    """供调用方捕获单次查询失败，避免终止整套回归。"""


def api_get(cfg, path, params=None):
    if not all(cfg.get(k) for k in ("url", "public_key", "secret_key")):
        raise LangfuseQueryError("缺少当前环境的 Langfuse 配置，请检查本机环境变量。")
    url = cfg["url"] + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        req = urllib.request.Request(url, headers={"Authorization": make_auth_header(cfg)})
        with OPENER.open(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raise LangfuseQueryError(f"Langfuse HTTP {e.code}") from None
    except (OSError, ValueError):
        raise LangfuseQueryError("Langfuse 连接失败或响应无效") from None


def fetch_v4_observations(cfg, params):
    """按 cursor 翻页拉全量 observations。

    page 参数在 v2 端点被忽略（page=1 与 page=2 返回相同数据），必须用 meta.cursor。
    """
    all_data = []
    cursor = None
    seen_cursor = set()
    for _ in range(MAX_CURSOR_PAGES):
        p = {**params, "limit": V4_PAGE_LIMIT}
        if cursor:
            p["cursor"] = cursor
        result = api_get(cfg, V2_OBSERVATIONS_PATH, p)
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, list) or result.get("error") or not all(isinstance(row, dict) for row in data):
            raise LangfuseQueryError("Langfuse 响应缺失有效 observations 列表")
        all_data.extend(data)
        meta = result.get("meta", {})
        if not isinstance(meta, dict):
            raise LangfuseQueryError("Langfuse 分页信息无效")
        cursor = meta.get("cursor")
        if cursor is None or cursor == "":
            break
        if not isinstance(cursor, str) or cursor in seen_cursor:
            raise LangfuseQueryError("Langfuse 游标无效或重复，无法确认完整结果")
        seen_cursor.add(cursor)
    else:
        raise LangfuseQueryError("Langfuse 达到分页上限，无法确认完整结果")
    return all_data


def normalize_ts(ts):
    # API 要求 ISO 带 Z（已带 Z 或时区偏移则原样）
    ts = ts.strip()
    return ts if ts.endswith("Z") or "+" in ts or "-" in ts[10:] else ts + "Z"


def default_v4_window():
    # 默认当天前后各放宽一天，避免边界漏数据
    now = datetime.now(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return day_start - timedelta(days=1), now + timedelta(days=1)


def run_id_filter(run_id):
    """构造 metadata.run_id 过滤条件（v2 端点实测生效）。"""
    return json.dumps([{
        "type": "stringObject",
        "key": "run_id",
        "operator": "=",
        "value": run_id,
        "column": "metadata",
    }])


def is_main_run_group(group):
    # 主 run：组内含 AGENT 根且 name 以 invoke_agent 开头
    return any(o.get("type") == "AGENT" and (o.get("name") or "").startswith("invoke_agent") for o in group)


def group_time_range(group):
    starts = [o.get("startTime", "") for o in group if o.get("startTime")]
    ends = [o.get("endTime", "") for o in group if o.get("endTime")]
    if not starts:
        return ("", "")
    return (min(starts), max(ends) if ends else "")


def _is_error_obs(obs):
    level = str(obs.get("level") or "").upper()
    status = str(obs.get("statusMessage") or "").strip()
    if level == "ERROR":
        return True
    if status and status.upper() not in {"OK", "SUCCESS"}:
        return True
    return False


def extract_finish_reasons(obs):
    """兼容 Langfuse v4 metadata.attributes 嵌套键与扁平键，提取 finish_reasons 列表。"""
    meta = obs.get("metadata")
    if not isinstance(meta, dict):
        return []
    candidates = []
    attrs = meta.get("attributes")
    if isinstance(attrs, dict):
        candidates.extend([
            attrs.get("gen_ai.response.finish_reasons"),
            attrs.get("finish_reasons"),
            attrs.get("finish_reason"),
        ])
    candidates.extend([
        meta.get("gen_ai.response.finish_reasons"),
        meta.get("finish_reasons"),
        meta.get("finish_reason"),
    ])
    for raw in candidates:
        if raw is None or raw == "":
            continue
        val = raw
        if isinstance(val, str):
            stripped = val.strip()
            if not stripped:
                continue
            if stripped.startswith("["):
                try:
                    val = json.loads(stripped)
                except ValueError:
                    val = [stripped]
            else:
                val = [stripped]
        if isinstance(val, list):
            items = [str(x).strip() for x in val if x is not None and str(x).strip()]
            if items:
                return items
    return []


def summarize_trace(trace_id, session_id, observations, run_id=None):
    """提炼单条 trace 的结构化用量、缓存命中率、工具序列与错误摘要。"""
    sorted_obs = sorted(observations, key=lambda o: o.get("startTime", ""))
    resolved_session = session_id or next((o.get("sessionId") or "" for o in sorted_obs if o.get("sessionId")), "")
    resolved_run_id = run_id
    if not resolved_run_id:
        for obs in sorted_obs:
            meta = obs.get("metadata")
            if isinstance(meta, dict) and meta.get("run_id"):
                resolved_run_id = meta.get("run_id")
                break

    start_time, end_time = group_time_range(sorted_obs)
    obs_counts = {}
    models = []
    seen_models = set()
    generations = []
    tool_counts = {}
    tool_sequence = []
    errors = []

    for obs in sorted_obs:
        obs_type = obs.get("type", "UNKNOWN")
        obs_counts[obs_type] = obs_counts.get(obs_type, 0) + 1
        model = obs.get("model") or obs.get("modelId") or ""
        if model and model not in seen_models:
            seen_models.add(model)
            models.append(model)

        if obs_type == "GENERATION":
            usage = obs.get("usageDetails") if isinstance(obs.get("usageDetails"), dict) else {}
            inp = int(usage.get("input") or 0)
            cached = int(usage.get("input_cached_tokens") or 0)
            output = int(usage.get("output") or 0)
            total_in = inp + cached
            generations.append({
                "step": len(generations) + 1,
                "id": obs.get("id") or "",
                "model": model,
                "startTime": obs.get("startTime") or "",
                "endTime": obs.get("endTime") or "",
                "latency": obs.get("latency"),
                "ttft": obs.get("timeToFirstToken"),
                "input": inp,
                "cached": cached,
                "totalInput": total_in,
                "output": output,
                "cacheHitRate": compute_cache_hit_rate(inp, cached),
                "finishReasons": extract_finish_reasons(obs),
                "level": obs.get("level") or "",
                "statusMessage": obs.get("statusMessage") or "",
            })
        elif obs_type == "TOOL":
            tname = obs.get("name") or "unnamed"
            entry = tool_counts.setdefault(tname, {"total": 0, "errors": 0})
            entry["total"] += 1
            if _is_error_obs(obs):
                entry["errors"] += 1
            tool_sequence.append({
                "name": tname,
                "id": obs.get("id") or "",
                "startTime": obs.get("startTime") or "",
                "endTime": obs.get("endTime") or "",
                "latency": obs.get("latency"),
                "level": obs.get("level") or "",
                "statusMessage": obs.get("statusMessage") or "",
            })

        if _is_error_obs(obs):
            errors.append({
                "id": obs.get("id") or "",
                "type": obs_type,
                "name": obs.get("name") or "",
                "level": obs.get("level") or "",
                "statusMessage": obs.get("statusMessage") or "",
                "startTime": obs.get("startTime") or "",
            })

    total_input = sum(g["input"] for g in generations)
    total_cached = sum(g["cached"] for g in generations)
    total_output = sum(g["output"] for g in generations)
    valid_gens = sum(1 for g in generations if g["output"] > 0)

    return {
        "traceId": trace_id,
        "sessionId": resolved_session,
        "runId": resolved_run_id,
        "isMain": is_main_run_group(sorted_obs),
        "rootEnded": has_completed_main_root(sorted_obs),
        "startTime": start_time,
        "endTime": end_time,
        "observationCounts": obs_counts,
        "models": models,
        "generations": generations,
        "totals": {
            "generationCount": len(generations),
            "validGenerationCount": valid_gens,
            "totalInput": total_input,
            "totalCached": total_cached,
            "totalOutput": total_output,
            "overallCacheHitRate": compute_cache_hit_rate(total_input, total_cached),
        },
        "tools": {
            "counts": tool_counts,
            "sequence": tool_sequence,
        },
        "errors": errors,
    }


def format_observation(obs):
    lines = []
    name = obs.get("name", "unnamed")
    obs_type = obs.get("type", "UNKNOWN")
    start = display_time(obs.get("startTime"))
    end = display_time(obs.get("endTime"))
    status = obs.get("statusMessage") or ""
    level = obs.get("level", "")
    model = obs.get("model") or obs.get("modelId") or ""

    header = f"### [{obs_type}] {name}"
    if model:
        header += f" (model: {model})"
    if obs.get("isRootObservation"):
        header += " [root]"
    lines.append(header)
    lines.append(f"- 时间: {start} -> {end}")
    if obs.get("parentObservationId"):
        lines.append(f"- 父: {obs.get('parentObservationId')}")
    if level:
        lines.append(f"- 级别: {level}")
    if status:
        lines.append(f"- 状态: {status}")
    if obs.get("latency") is not None:
        lines.append(f"- 耗时: {obs.get('latency')}")
    if obs.get("timeToFirstToken") is not None:
        lines.append(f"- TTFT: {obs.get('timeToFirstToken')}")
    usage = obs.get("usageDetails")
    if isinstance(usage, dict) and any(k in usage for k in ("input", "input_cached_tokens", "output")):
        inp = int(usage.get("input") or 0)
        cached = int(usage.get("input_cached_tokens") or 0)
        out = int(usage.get("output") or 0)
        hit = compute_cache_hit_rate(inp, cached)
        hit_str = f"{hit:.2f}%" if hit is not None else "N/A"
        lines.append(f"- 用量: input={inp}, cached={cached}, total_in={inp + cached}, output={out}, cache_hit={hit_str}")
    if obs.get("totalPrice") is not None:
        lines.append(f"- 价格: total={obs.get('totalPrice')} input={obs.get('inputPrice')} output={obs.get('outputPrice')}")
    finish_reasons = extract_finish_reasons(obs)
    if finish_reasons:
        lines.append(f"- 结束原因: {', '.join(finish_reasons)}")
    return "\n".join(lines)


def scope_description(scope):
    start = display_time(scope["fromStartTime"]) or "不限"
    end = display_time(scope["toStartTime"]) or "不限"
    return (f"runId 与时间窗（{start} ~ {end}）命中 {scope['matchedObservationCount']} 条，"
            f"按 traceId 补全后 {scope['traceObservationCount']} 条。"
            "下列统计按补全链路计算，可能包含窗外或未标记 runId 的记录。")


def format_v4_trace(trace_id, session_id, observations, include_io=False, scope=None):
    # v4 无 trace 详情端点，用 observations 重建 trace 结构
    note = V4_IO_NOTE if include_io else V4_NOTE
    lines = [f"# Trace: {trace_id}", note, f"- sessionId: {session_id}"]
    if scope:
        lines.append("- " + scope_description(scope))
    rng = group_time_range(observations)
    if rng[0]:
        lines.append(f"- 时间范围: {display_time(rng[0])} -> {display_time(rng[1])}")
    types = {}
    for obs in observations:
        types[obs.get("type", "UNKNOWN")] = types.get(obs.get("type", "UNKNOWN"), 0) + 1
    if types:
        lines.append("- observation 类型统计: " + ", ".join(f"{k}={v}" for k, v in sorted(types.items())))
    lines.append(f"\n## Observations ({len(observations)})\n")
    for obs in sorted(observations, key=lambda o: o.get("startTime", "")):
        lines.append(format_observation(obs))
        lines.append("")
    return "\n".join(lines)


def write_trace_groups(
    groups,
    session_id,
    output_dir,
    prefix="langfuse_trace",
    fmt="md",
    run_id=None,
    include_io=False,
    env_name=None,
    quiet=False,
    query_scope=None,
):
    """按 traceId 分组落盘/汇总，支持 md / json / summary / all。"""
    main_groups = {tid: g for tid, g in groups.items() if is_main_run_group(g)}
    side_groups = {tid: g for tid, g in groups.items() if not is_main_run_group(g)}
    log_stream = sys.stderr if fmt == "summary" else sys.stdout

    want_md = fmt in ("md", "all")
    want_json = fmt in ("json", "all")
    want_summary = fmt in ("summary", "all")

    sorted_main = sorted(main_groups.items(), key=lambda kv: group_time_range(kv[1])[0])
    sorted_side = sorted(side_groups.items(), key=lambda kv: group_time_range(kv[1])[0])

    main_summaries = [summarize_trace(tid, session_id, g, run_id=run_id) for tid, g in sorted_main]
    side_summaries = [summarize_trace(tid, session_id, g, run_id=run_id) for tid, g in sorted_side]
    if query_scope:
        for summary in main_summaries + side_summaries:
            summary["queryScope"] = query_scope["byTrace"][summary["traceId"]]

    written_main = []
    if output_dir is not None and (want_md or want_json):
        for (tid, g), summary in zip(sorted_main, main_summaries):
            if want_md:
                f = output_dir / f"{prefix}_{tid}.md"
                f.write_text(format_v4_trace(tid, session_id, g, include_io=include_io,
                                             scope=summary.get("queryScope")), encoding="utf-8")
                written_main.append((tid, g, f))
                if not quiet:
                    print(f"Written: {f}", file=log_stream)
            if want_json:
                jf = output_dir / f"{prefix}_{tid}.json"
                payload = {"summary": summary, "observations": sorted(g, key=lambda o: o.get("startTime", ""))}
                jf.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                if not want_md:
                    written_main.append((tid, g, jf))
                if not quiet:
                    print(f"Written: {jf}", file=log_stream)
    else:
        for tid, g in sorted_main:
            written_main.append((tid, g, None))

    if not quiet:
        if not sorted_main:
            print("⚠ 未发现主 run（无 AGENT/invoke_agent 根），可能为旁路触发或时间窗/过滤条件未覆盖主 run", file=log_stream)
        elif len(sorted_main) > 1:
            print(f"⚠ 共 {len(sorted_main)} 个主 run trace，已全部处理，请按时间对齐锁定目标：", file=log_stream)
            for tid, g in sorted_main:
                rng = group_time_range(g)
                print(f"   - {tid}  {display_time(rng[0])} ~ {display_time(rng[1])}  ({len(g)} observations)", file=log_stream)

    if sorted_side and output_dir is not None:
        if want_md:
            note = V4_IO_NOTE if include_io else V4_NOTE
            side_lines = [
                f"# Side traces (session: {session_id})\n",
                f"{note}\n",
                f"共 {len(sorted_side)} 条旁路 trace（记忆提取/上下文压缩等子调用，非主分析对象）\n",
            ]
            for (tid, g), summary in zip(sorted_side, side_summaries):
                side_lines.append(format_v4_trace(tid, session_id, g, include_io=include_io,
                                                  scope=summary.get("queryScope")))
                side_lines.append("\n---\n")
            side_file = output_dir / f"{prefix}_side.md"
            side_file.write_text("\n".join(side_lines), encoding="utf-8")
            if not quiet:
                print(f"Written: {side_file}", file=log_stream)
        if want_json:
            side_json_file = output_dir / f"{prefix}_side.json"
            side_payload = {
                "sessionId": session_id,
                "sideTraces": [
                    {"summary": s, "observations": sorted(g, key=lambda o: o.get("startTime", ""))}
                    for (_, g), s in zip(sorted_side, side_summaries)
                ],
            }
            side_json_file.write_text(json.dumps(side_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if not quiet:
                print(f"Written: {side_json_file}", file=log_stream)

    if want_summary:
        summary_doc = {
            "env": env_name,
            "runId": run_id,
            "sessionId": session_id,
            "mainCount": len(main_summaries),
            "sideCount": len(side_summaries),
            "traces": main_summaries,
            "sideTraces": side_summaries,
        }
        if query_scope:
            summary_doc["queryScope"] = query_scope["total"]
        if output_dir is not None:
            sf = output_dir / f"{prefix}_summary.json"
            sf.write_text(json.dumps(summary_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if not quiet:
                print(f"Written: {sf}", file=log_stream)
        if fmt == "summary":
            print(json.dumps(summary_doc, ensure_ascii=False, indent=2))

    return written_main


def _build_run_id_groups(cfg, opts, fields_str):
    params = {"filter": run_id_filter(opts.run_id)}
    if opts.time_from:
        params["fromStartTime"] = normalize_ts(opts.time_from)
    if opts.time_to:
        params["toStartTime"] = normalize_ts(opts.time_to)
    if fields_str:
        params["fields"] = fields_str

    observations = fetch_v4_observations(cfg, params)
    groups = {}
    for obs in observations:
        if not obs.get("traceId"):
            raise LangfuseQueryError("runId 检索结果缺少 traceId，无法补全链路")
        groups.setdefault(obs["traceId"], []).append(obs)
    sessions = sorted({o.get("sessionId", "") for o in observations if o.get("sessionId")})
    session_id = sessions[0] if sessions else ""

    # 初筛同时限制 runId 和时间，补全只按 traceId，两个范围不能混报。
    def scope(matched, expanded):
        return {
            "fromStartTime": params.get("fromStartTime"),
            "toStartTime": params.get("toStartTime"),
            "matchedObservationCount": matched,
            "traceObservationCount": expanded,
            "summaryBasis": "expandedTrace",
        }

    by_trace = {}
    for tid in list(groups):
        trace_params = {"traceId": tid}
        if fields_str:
            trace_params["fields"] = fields_str
        full = fetch_v4_observations(cfg, trace_params)
        matched_ids = {o["id"] for o in groups[tid] if o.get("id")}
        if (len(full) < len(groups[tid]) or any(o.get("traceId") != tid for o in full)
                or not matched_ids.issubset({o.get("id") for o in full})):
            raise LangfuseQueryError("traceId 补全结果与初筛记录不符，无法确认完整链路")
        by_trace[tid] = scope(len(groups[tid]), len(full))
        groups[tid] = full
        if not session_id:
            sids = sorted({o.get("sessionId", "") for o in full if o.get("sessionId")})
            if sids:
                session_id = sids[0]
    total = scope(len(observations), sum(map(len, groups.values())))
    return groups, session_id, {"total": total, "byTrace": by_trace}


def run_by_run_id(cfg, opts, output_dir):
    """按 run_id 检索：v2 observations 的 metadata.run_id 过滤（实测生效）。"""
    fmt = getattr(opts, "format", "md")
    log_stream = sys.stderr if fmt == "summary" else sys.stdout
    fields_str = merge_fields(
        getattr(opts, "fields", None),
        include_usage=getattr(opts, "include_usage", False),
        include_io=getattr(opts, "include_io", False),
    )
    wait_sec = float(getattr(opts, "wait_root_end", 0) or 0)
    poll_sec = max(0.05, float(getattr(opts, "poll_interval", 1.5) or 1.5))

    t_from = normalize_ts(opts.time_from) if opts.time_from else "(不限)"
    t_to = normalize_ts(opts.time_to) if opts.time_to else "(不限)"
    print(f"v4 模式：run_id={opts.run_id}，时间窗 {display_time(t_from)} ~ {display_time(t_to)}", file=log_stream)

    deadline = time.monotonic() + wait_sec if wait_sec > 0 else 0.0
    groups, session_id, query_scope = _build_run_id_groups(cfg, opts, fields_str)

    if wait_sec > 0:
        while True:
            main_ended = any(
                is_main_run_group(g) and has_completed_main_root(g)
                for g in groups.values()
            )
            if main_ended:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                print(
                    f"WARN: 等待主 run 根 Span endTime 收口超时（{wait_sec:.1f}s），继续按当前结果输出",
                    file=sys.stderr,
                )
                break
            time.sleep(min(poll_sec, remaining))
            groups, session_id, query_scope = _build_run_id_groups(cfg, opts, fields_str)

    if not groups:
        print("ERROR: 未命中任何 observations；请核对 runId，或放宽时间窗后重试", file=sys.stderr)
        return 1

    print(scope_description(query_scope["total"]), file=log_stream)
    all_sessions = sorted({o.get("sessionId", "") for g in groups.values() for o in g if o.get("sessionId")})
    if len(all_sessions) > 1:
        print(f"⚠ 命中多个 sessionId: {all_sessions}", file=log_stream)

    written_main = write_trace_groups(
        groups,
        session_id,
        output_dir,
        prefix=f"langfuse_runId_{opts.run_id}",
        fmt=fmt,
        run_id=opts.run_id,
        query_scope=query_scope,
        include_io=getattr(opts, "include_io", False),
        env_name=opts.env,
    )
    return 0 if written_main else 1


def run_by_session_id(cfg, opts, output_dir):
    """按 sessionId + 时间窗检索。"""
    fmt = getattr(opts, "format", "md")
    log_stream = sys.stderr if fmt == "summary" else sys.stdout
    fields_str = merge_fields(
        getattr(opts, "fields", None),
        include_usage=getattr(opts, "include_usage", False),
        include_io=getattr(opts, "include_io", False),
    )

    d_from, d_to = default_v4_window()
    time_from = normalize_ts(opts.time_from) if opts.time_from else d_from.strftime("%Y-%m-%dT%H:%M:%SZ")
    time_to = normalize_ts(opts.time_to) if opts.time_to else d_to.strftime("%Y-%m-%dT%H:%M:%SZ")
    if not opts.time_from or not opts.time_to:
        print("时间窗未全指定，未指定侧使用默认范围", file=log_stream)

    print(f"v4 模式：sessionId={opts.session_id}，时间窗 {display_time(time_from)} ~ {display_time(time_to)}", file=log_stream)
    params = {
        "sessionId": opts.session_id,
        "fromStartTime": time_from,
        "toStartTime": time_to,
    }
    if fields_str:
        params["fields"] = fields_str

    observations = fetch_v4_observations(cfg, params)
    if not observations:
        print("ERROR: 时间窗内该 session 无 observations；请放宽 --time-from/--time-to 或核对 sessionId", file=sys.stderr)
        return 1
    print(f"Fetched {len(observations)} observations", file=log_stream)

    groups = {}
    for obs in observations:
        groups.setdefault(obs.get("traceId", "unknown"), []).append(obs)
    if len(groups) > MAX_SESSION_TRACES:
        print(f"共 {len(groups)} 条 trace，仅保留最近 {MAX_SESSION_TRACES} 条", file=log_stream)
        keep = sorted(groups.items(), key=lambda kv: group_time_range(kv[1])[0])[-MAX_SESSION_TRACES:]
        groups = dict(keep)

    written_main = write_trace_groups(
        groups,
        opts.session_id,
        output_dir,
        prefix="langfuse_trace",
        fmt=fmt,
        include_io=getattr(opts, "include_io", False),
        env_name=opts.env,
    )
    return 0 if written_main else 1


def build_parser():
    parser = argparse.ArgumentParser(
        description="Fetch Langfuse trace data (v4 events_only：唯一读端点 /api/public/v2/observations)"
    )
    parser.add_argument("--env", choices=["prd", "test", "dev", "bloc"], required=True, help="Environment: prd, test, dev or bloc")
    parser.add_argument("--run-id", help="run_id（走 metadata.run_id 过滤，实测 v2 端点生效）")
    parser.add_argument("--session-id", help="threadId/sessionId（配合 --time-from/--time-to）")
    parser.add_argument("--time-from", help="时间窗起点（ISO 带 Z）")
    parser.add_argument("--time-to", help="时间窗终点（ISO 带 Z）")
    parser.add_argument("--output-dir", required=False, help="Output directory（--format 为 md/json/all 时必填）")
    parser.add_argument("--fields", default=None, help="透传 observations fields 参数（如 core,basic,usage,model,time）")
    parser.add_argument("--include-usage", action="store_true", help="自动补齐 core,basic,usage,model,time 字段组")
    parser.add_argument("--include-io", action="store_true", help="自动补齐含 io 的字段组（输出前须脱敏）")
    parser.add_argument("--format", choices=["md", "json", "summary", "all"], default="md", help="输出格式（默认 md）")
    parser.add_argument("--wait-root-end", type=float, default=0.0, help="轮询等待主 run 根 Span endTime 收口的最大秒数（默认 0 不等待）")
    parser.add_argument("--poll-interval", type=float, default=1.5, help="--wait-root-end 轮询间隔秒数（默认 1.5）")
    return parser


def main(*, config_loader=None):
    parser = build_parser()
    opts = parser.parse_args()

    if opts.format in ("md", "json", "all") and not opts.output_dir:
        parser.error(f"--format {opts.format} 需要提供 --output-dir")

    if bool(opts.run_id) == bool(opts.session_id):
        parser.error("需提供 --run-id 或 --session-id，且只能二选一")
    if config_loader:
        config_loader()
    cfg = LANGFUSE_CONFIG[opts.env]
    output_dir = None
    if opts.output_dir:
        output_dir = Path(opts.output_dir).expanduser()
        output_dir.mkdir(parents=True, exist_ok=True)

    log_stream = sys.stderr if opts.format == "summary" else sys.stdout
    print(f"Using Langfuse env: {opts.env}", file=log_stream)

    try:
        if opts.run_id:
            return run_by_run_id(cfg, opts, output_dir)
        return run_by_session_id(cfg, opts, output_dir)
    except LangfuseQueryError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main(config_loader=local_config.load_local_config))
