#!/usr/bin/env python3
"""在明确指定的 Langfuse 观测组探测 runId / sessionId。

实测（2026-11-05）：prd / test / dev 三环境均为 Langfuse v4 events_only，
唯一读端点 /api/public/v2/observations，run_id 通过 metadata.run_id 过滤检索。
"""
import argparse
import sys
from datetime import datetime, timedelta, timezone

from langfuse_fetch import (LANGFUSE_CONFIG, LangfuseQueryError, fetch_v4_observations,
                            group_time_range, normalize_ts, run_id_filter)
import local_config
from observation_time import display_time

# 探测工具仅支持显式指定单个环境；保留说明注释供排查参考
PRD_SHARED_NOTE = "⚠ [K-010] prd 为生产与预生产共用 Langfuse 观测组，不能仅凭命中 prd 判定归属；请按沙箱 URL、buddy_agent.agents.env、ELK 实例宿主与主模型四维核验。"


def default_probe_window():
    # 默认近 7 天
    now = datetime.now(timezone.utc)
    return (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ"), (now + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _probe(env, params):
    """只查一个观测组。只有成功返回有效空列表时，才可判断未命中。"""
    try:
        observations = fetch_v4_observations(LANGFUSE_CONFIG[env], params)
    except LangfuseQueryError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return {"reachable": False}
    except (SystemExit, OSError, ValueError):
        return {"reachable": False}

    groups = {}
    for obs in observations:
        if not obs.get("traceId"):
            return {"reachable": False}
        groups.setdefault(obs["traceId"], []).append(obs)

    traces = []
    for tid, g in groups.items():
        root = next((o for o in g if o.get("isRootObservation")), {})
        start, end = group_time_range(g)
        traces.append({
            "id": tid,
            "name": root.get("name", ""),
            "sessionId": params.get("sessionId") or next((o["sessionId"] for o in g if o.get("sessionId")), ""),
            "timestamp": start,
            "endTime": end,
            "observations": len(g),
            "main": root.get("type") == "AGENT" and (root.get("name") or "").startswith("invoke_agent"),
        })
    traces.sort(key=lambda t: t["timestamp"])
    return {"reachable": True, "hit": bool(traces), "count": len(traces), "traces": traces}


def probe_env_by_run_id(env, run_id, time_from=None, time_to=None):
    params = {"filter": run_id_filter(run_id)}
    if time_from:
        params["fromStartTime"] = normalize_ts(time_from)
    if time_to:
        params["toStartTime"] = normalize_ts(time_to)
    return _probe(env, params)


def probe_env_by_session(env, session_id, time_from, time_to):
    return _probe(env, {"sessionId": session_id, "fromStartTime": time_from, "toStartTime": time_to})


def print_result(env, r):
    if not r.get("reachable"):
        print(f"- {env}: [ERROR] 查询失败")
    elif not r.get("hit"):
        print(f"- {env}: [MISS] 未命中")
    else:
        mains = [t for t in r["traces"] if t["main"]]
        sides = [t for t in r["traces"] if not t["main"]]
        print(f"- {env}: [HIT] 共 {r['count']} 条 trace（主run {len(mains)}，旁路 {len(sides)}）")
        for t in r["traces"]:
            tag = "主run" if t["main"] else "旁路"
            print(f"         {t['id']} ({t['name']}) [{tag}] obs={t['observations']} ts={display_time(t['timestamp'])}~{display_time(t['endTime'])}")


def main(*, config_loader=None):
    parser = argparse.ArgumentParser(description="在指定的 Langfuse 观测组查询 runId 或 sessionId")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--run-id", help="runId（走 metadata.run_id 过滤）")
    target.add_argument("--session-id", help="threadId/sessionId（配合时间窗）")
    parser.add_argument("--time-from", help="时间窗起点（ISO 带 Z，sessionId 默认为 7 天前）")
    parser.add_argument("--time-to", help="时间窗终点（ISO 带 Z）")
    parser.add_argument("--env", choices=["prd", "test", "dev", "bloc"], required=True,
                        help="只查询明确指定的观测组")
    opts = parser.parse_args()
    if not (opts.run_id or opts.session_id):
        parser.error("runId 或 sessionId 不能为空")
    env = opts.env
    if config_loader:
        config_loader()
    cfg = LANGFUSE_CONFIG[env]
    if not all(cfg.get(k) for k in ("url", "public_key", "secret_key")):
        if env == "bloc":
            parser.error("私有化部署模式服务端默认强制关闭 Langfuse（no-op tracer），未配置 KB_LANGFUSE_BLOC_*；请优先使用 DBX（kuaibuddy-168168）与 ELK（elk_search.py --env bloc）排查。")
        parser.error(f"缺少观测组 {env} 的 Langfuse 配置，请检查本机环境变量。")

    time_from = normalize_ts(opts.time_from) if opts.time_from else None
    time_to = normalize_ts(opts.time_to) if opts.time_to else None
    if opts.session_id:
        d_from, d_to = default_probe_window()
        time_from, time_to = time_from or d_from, time_to or d_to
    print(f"观测组 {env}，时间窗 {display_time(time_from) or '不限'} ~ {display_time(time_to) or '不限'}")
    if opts.run_id:
        result = probe_env_by_run_id(env, opts.run_id, time_from, time_to)
    else:
        result = probe_env_by_session(env, opts.session_id, time_from, time_to)
    print_result(env, result)
    if not result.get("reachable"):
        print(f"结论：观测组 {env} 查询失败，无法判断是否命中")
        return 2
    if not result["hit"]:
        print(f"结论：观测组 {env} 在本次查询范围内未命中")
        return 1
    mains = [t for t in result["traces"] if t["main"]]
    print(f"结论：观测组 {env} 命中，业务环境需另行核验")
    if env == "prd":
        print(PRD_SHARED_NOTE)
    if len(mains) > 1:
        print("      ⚠ 多个主 run trace，请按时间对齐锁定目标（langfuse_fetch 会全部落盘并列清单）")
    elif not mains:
        print("      ⚠ 当前过滤结果未见主 run 根记录，需核对时间窗或补全链路")
    print(f"后续 langfuse_fetch / elk_search 请使用 --env {env}")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main(config_loader=local_config.load_local_config))
