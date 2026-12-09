#!/usr/bin/env python3
import argparse
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.request

from local_config import load_local_config

load_local_config()

ES_CONFIG = {
    env: {
        "url": os.environ.get(f"KB_ELK_{env.upper()}_URL", ""),
        "user": os.environ.get(f"KB_ELK_{env.upper()}_USER", ""),
        "password": os.environ.get(f"KB_ELK_{env.upper()}_PASSWORD", ""),
        "index": os.environ.get(f"KB_ELK_{env.upper()}_INDEX", ""),
    }
    for env in ("prd", "test", "dev")
}


def make_auth_header(cfg):
    token = base64.b64encode(f"{cfg['user']}:{cfg['password']}".encode()).decode()
    return "Basic " + token


# 强制直连：urllib 默认读系统代理，本机代理软件不转发内网地址
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def es_search(cfg, body, index_override=None):
    target_index = index_override or cfg["index"]
    url = f"{cfg['url']}/{target_index}/_search"
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Authorization": make_auth_header(cfg), "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with OPENER.open(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body_text = e.read().decode()[:500]
        print(f"ERROR: HTTP {e.code} from ES: {body_text}")
        raise SystemExit(1)
    except urllib.error.URLError as e:
        print(f"ERROR: Cannot reach ES at {cfg['url']}: {e.reason}")
        raise SystemExit(1)


def _split_items(val):
    """将逗号分隔字符串或字符串列表拆分为去重保序的非空列表。"""
    if not val:
        return []
    raw_list = val if isinstance(val, (list, tuple)) else [val]
    ordered = []
    seen = set()
    for item in raw_list:
        for part in str(item).split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                ordered.append(cleaned)
    return ordered


def expand_logger_patterns(logger_arg):
    """展开 logger 前缀并兼容 Logback %logger{36} 缩写（如 io.agentscope -> i.a.*）。"""
    prefixes = _split_items(logger_arg)
    patterns = []
    seen = set()

    def add_pat(pat):
        if pat and pat not in seen:
            seen.add(pat)
            patterns.append(pat)

    for prefix in prefixes:
        add_pat(prefix if "*" in prefix else f"{prefix}*")
        if "*" not in prefix and "." in prefix:
            segs = [s for s in prefix.split(".") if s]
            if len(segs) >= 2 and any(len(s) > 1 for s in segs):
                if segs[-1][0].isupper():
                    abbr = ".".join(s[0] for s in segs[:-1]) + ".*" + segs[-1] + "*"
                else:
                    abbr = ".".join(s[0] for s in segs) + ".*"
                add_pat(abbr)
    return patterns


def build_query(keywords, mode, time_from, time_to, logger=None, level=None, exclude=None, host=None):
    must_clauses = []
    if time_from or time_to:
        time_range = {}
        if time_from:
            time_range["gte"] = time_from
        if time_to:
            time_range["lte"] = time_to
        must_clauses.append({"range": {"@timestamp": time_range}})

    # 框架层日志（io.agentscope.* / i.a.*）不带 runId/threadId，按 logger 前缀 + level + host 过滤
    patterns = expand_logger_patterns(logger)
    if len(patterns) == 1:
        must_clauses.append({"wildcard": {"logger.keyword": patterns[0]}})
    elif len(patterns) > 1:
        must_clauses.append({
            "bool": {
                "should": [{"wildcard": {"logger.keyword": pat}} for pat in patterns],
                "minimum_should_match": 1,
            }
        })

    levels = _split_items(level)
    if len(levels) == 1:
        must_clauses.append({"match_phrase": {"loglevel": levels[0]}})
    elif len(levels) > 1:
        must_clauses.append({
            "bool": {
                "should": [{"match_phrase": {"loglevel": lv}} for lv in levels],
                "minimum_should_match": 1,
            }
        })

    hosts = _split_items(host)
    if len(hosts) == 1:
        must_clauses.append({"match_phrase": {"host.name": hosts[0]}})
    elif len(hosts) > 1:
        must_clauses.append({
            "bool": {
                "should": [{"match_phrase": {"host.name": h}} for h in hosts],
                "minimum_should_match": 1,
            }
        })

    if keywords:
        if mode == "and":
            for kw in keywords:
                must_clauses.append({"match_phrase": {"message": kw}})
        else:
            should = [{"match_phrase": {"message": kw}} for kw in keywords]
            must_clauses.append({"bool": {"should": should, "minimum_should_match": 1}})

    must_not_clauses = [{"match_phrase": {"message": kw}} for kw in (exclude or []) if kw]
    if not must_clauses and not must_not_clauses:
        return {"match_all": {}}

    bool_body = {}
    if must_clauses:
        bool_body["must"] = must_clauses
    if must_not_clauses:
        bool_body["must_not"] = must_not_clauses
    return {"bool": bool_body}


def extract_host(src):
    if not isinstance(src, dict):
        return ""
    host = src.get("host")
    if isinstance(host, dict):
        return str(host.get("name") or host.get("hostname") or "").strip()
    if isinstance(host, str):
        return host.strip()
    return ""


def format_hit_line(src):
    if not isinstance(src, dict):
        return "[]"
    ts = src.get("@timestamp", "")
    msg = src.get("message", "")
    parts = [f"[{ts}]"]
    host = extract_host(src)
    level = str(src.get("loglevel") or "").strip()
    logger = str(src.get("logger") or "").strip()
    if host:
        parts.append(f"[{host}]")
    if level:
        parts.append(f"[{level}]")
    if logger:
        parts.append(f"[{logger}]")
    parts.append(str(msg))
    return " ".join(parts)


def _compress_diagnostic_message(msg):
    """压缩多行 Java 堆栈为单行关键信息（首行 + Caused by + 首个业务/框架有效栈帧）。"""
    lines = [ln.strip() for ln in str(msg or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    first = lines[0]
    if len(first) > 220:
        first = first[:220] + "..."
    parts = [first]
    caused = next((ln[:180] for ln in lines[1:] if ln.startswith("Caused by:")), None)
    if caused:
        parts.append(caused)
    frame = next(
        (
            ln
            for ln in lines[1:]
            if (ln.startswith("at cn.kst.") or ln.startswith("at io.agentscope."))
            and "TracerRegistry" not in ln
            and "TelemetryTracer" not in ln
        ),
        None,
    )
    if frame:
        parts.append(frame)
    return " | ".join(parts)


def summarize_diagnostic_hits(hits, limit=15):
    """提炼终端可直接消费的紧凑关键诊断行，跳过追踪包装噪音堆栈。"""
    if not hits or limit <= 0:
        return []
    diag_markers = ("observe 阶段失败", "run 失败", "outcome: ERROR", "outcome: CANCEL", "Exception", "BizException")

    def is_diag(hit):
        src = hit.get("_source", {}) if isinstance(hit, dict) else {}
        lvl = str(src.get("loglevel") or "").upper()
        if lvl in {"ERROR", "WARN"}:
            return True
        msg = str(src.get("message") or "")
        return any(m in msg for m in diag_markers)

    selected = [h for h in hits if is_diag(h)]
    if not selected:
        stage_hits = [h for h in hits if "stage:" in str(((h.get("_source") or {}) if isinstance(h, dict) else {}).get("message") or "")]
        selected = stage_hits if stage_hits else hits

    summary_lines = []
    for hit in selected[:limit]:
        src = hit.get("_source", {}) if isinstance(hit, dict) else {}
        compressed = {**src, "message": _compress_diagnostic_message(src.get("message", ""))}
        summary_lines.append(format_hit_line(compressed))
    return summary_lines


def fetch_logs(cfg, keywords, mode, time_from, time_to, max_lines, logger=None, level=None, exclude=None, index_override=None, host=None):
    query = build_query(keywords, mode, time_from, time_to, logger, level, exclude=exclude, host=host)
    body = {
        "query": query,
        "size": min(max_lines, 500),
        "sort": [{"@timestamp": "asc"}],
        "_source": ["@timestamp", "message", "host", "logger", "loglevel"],
    }

    all_hits = []
    total_count = 0
    while len(all_hits) < max_lines:
        remaining = max_lines - len(all_hits)
        body["size"] = min(remaining, 500)
        result = es_search(cfg, body, index_override=index_override)
        if not total_count:
            total_raw = result.get("hits", {}).get("total", 0)
            total_count = total_raw.get("value", 0) if isinstance(total_raw, dict) else int(total_raw)
            print(f"Total matching: {total_count}, fetching up to {max_lines}")
        hits = result.get("hits", {}).get("hits", [])
        if not hits:
            break
        all_hits.extend(hits)
        if len(hits) < body["size"]:
            break
        last_sort = hits[-1].get("sort")
        if last_sort:
            body["search_after"] = last_sort
        else:
            break

    return all_hits, total_count


def build_parser():
    parser = argparse.ArgumentParser(description="Search ELK logs for KuaiBuddy services")
    parser.add_argument("--env", choices=["prd", "test", "dev"], required=True, help="Environment: prd, test or dev")
    parser.add_argument("--keywords", nargs="*", default=None, help="Search keywords (optional when using --logger/--level)")
    parser.add_argument("--exclude", nargs="*", default=None, help="Exclude keywords via bool.must_not match_phrase")
    parser.add_argument("--mode", choices=["and", "or"], default="and")
    parser.add_argument("--time-from", default=None, help="ISO timestamp start")
    parser.add_argument("--time-to", default=None, help="ISO timestamp end")
    parser.add_argument(
        "--logger",
        default=None,
        help="Filter by logger name prefix (comma-separated, auto-expands Logback %%logger{36} abbreviations such as io.agentscope -> i.a.*)",
    )
    parser.add_argument("--level", default=None, help="Filter by log level (single or comma-separated, e.g. WARN,ERROR)")
    parser.add_argument("--host", default=None, help="Filter by host.name (single or comma-separated)")
    parser.add_argument("--index", default=None, help="覆盖配置默认索引名（如查 service-job、web-agent 等索引）")
    parser.add_argument("--tag", default=None, help="自定义输出文件后缀（输出 elk_<tag>.md / elk_<tag>.json，避免多次查询互相覆盖）")
    parser.add_argument("--summary-lines", type=int, default=15, help="终端输出关键诊断摘要最大行数（默认 15，0 关闭）")
    parser.add_argument("--format", choices=["md", "json"], default="md", help="输出格式（默认 md；json 额外写出 elk.json）")
    parser.add_argument("--output-dir", required=True, help="Output directory")
    parser.add_argument("--max-lines", type=int, default=500)
    return parser


def main():
    parser = build_parser()
    opts = parser.parse_args()

    if opts.tag is not None and not re.fullmatch(r"[A-Za-z0-9._-]+", opts.tag):
        parser.error("--tag 仅允许字母、数字、点、下划线和连字符")

    cfg = ES_CONFIG[opts.env]
    target_index = opts.index or cfg.get("index", "")
    if not all(cfg.get(k) for k in ("url", "user", "password")) or not target_index:
        parser.error("缺少当前环境的 ELK 配置；请检查本机环境变量。")
    output_dir = Path(opts.output_dir).expanduser()
    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"Using ELK env: {opts.env} ({cfg['url']}, index: {target_index})")
    print(f"Searching ELK: keywords={opts.keywords} mode={opts.mode}")
    if opts.exclude:
        print(f"  exclude: {opts.exclude}")
    if opts.logger:
        print(f"  logger~: {expand_logger_patterns(opts.logger)}")
    if opts.level:
        print(f"  level: {opts.level}")
    if opts.host:
        print(f"  host: {opts.host}")
    if opts.time_from:
        print(f"  time-from: {opts.time_from}")
    if opts.time_to:
        print(f"  time-to: {opts.time_to}")

    hits, total_count = fetch_logs(
        cfg,
        opts.keywords,
        opts.mode,
        opts.time_from,
        opts.time_to,
        opts.max_lines,
        opts.logger,
        opts.level,
        exclude=opts.exclude,
        index_override=target_index,
        host=opts.host,
    )
    print(f"Fetched {len(hits)} log entries (total matching: {total_count})")

    hosts = sorted({extract_host(h.get("_source", {})) for h in hits if extract_host(h.get("_source", {}))})
    if hosts:
        print(f"Hosts: {hosts}")
    summary_lines = summarize_diagnostic_hits(hits, limit=opts.summary_lines)
    if summary_lines:
        print(f"Key lines ({len(summary_lines)} shown):")
        for line in summary_lines:
            print(f"  {line}")

    file_stem = f"elk_{opts.tag}" if opts.tag else "elk"
    elk_file = output_dir / f"{file_stem}.md"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    header = f"\n---\n\n## 查询 ({now})\n\n"
    header += f"- env: {opts.env}\n"
    header += f"- index: {target_index}\n"
    if opts.tag:
        header += f"- tag: {opts.tag}\n"
    header += f"- keywords: {opts.keywords}\n"
    if opts.exclude:
        header += f"- exclude: {opts.exclude}\n"
    header += f"- mode: {opts.mode}\n"
    if opts.logger:
        header += f"- logger~: {expand_logger_patterns(opts.logger)}\n"
    if opts.level:
        header += f"- level: {opts.level}\n"
    if opts.host:
        header += f"- host: {opts.host}\n"
    if opts.time_from:
        header += f"- time-from: {opts.time_from}\n"
    if opts.time_to:
        header += f"- time-to: {opts.time_to}\n"
    if hosts:
        header += f"- hosts: {hosts}\n"
    header += f"- 结果: {len(hits)}/{total_count} 条\n\n```\n"

    log_lines = [format_hit_line(hit.get("_source", {})) for hit in hits]
    content = header + "\n".join(log_lines) + "\n```\n"

    with open(elk_file, "a", encoding="utf-8") as f:
        f.write(content)
    print(f"Appended to: {elk_file}")

    if opts.format == "json":
        json_file = output_dir / f"{file_stem}.json"
        payload = {
            "queriedAt": now,
            "env": opts.env,
            "index": target_index,
            "keywords": opts.keywords,
            "exclude": opts.exclude,
            "mode": opts.mode,
            "logger": opts.logger,
            "level": opts.level,
            "timeFrom": opts.time_from,
            "timeTo": opts.time_to,
            "total": total_count,
            "hosts": hosts,
            "hits": [hit.get("_source", {}) for hit in hits],
        }
        if opts.host:
            payload["host"] = opts.host
        if opts.tag:
            payload["tag"] = opts.tag
        json_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Written: {json_file}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
