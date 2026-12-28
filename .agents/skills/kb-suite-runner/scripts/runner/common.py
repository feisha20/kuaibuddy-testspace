"""公共运行时上下文、HTTP/SSE/CLI 封装、Langfuse 观测复用与纯标准库 Nacos YAML 解析。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

SKILL_DIR = Path(__file__).resolve().parents[2]
ROOT = Path(__file__).resolve().parents[5]
KB_E2E = ROOT / ".agents" / "skills" / "kb-test-execution" / "scripts" / "kb_e2e.js"
SUITE_HELPER = SKILL_DIR / "scripts" / "suite_helper.py"
KB_BUG_ANALYSE_SCRIPTS = ROOT / ".agents" / "skills" / "kb-bug-analyse" / "scripts"

ENV_TO_LANGFUSE = {
    "test": "test",
    "preprod": "prd",
    "prod": "prd",
    "bloc": "bloc",
}
DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """外部地址不能继承站内认证头。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
CST = timezone(timedelta(hours=8))


def now_local_str() -> str:
    """运行记录固定使用北京时间，不随主机时区改变。"""
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S +08:00")


def maintenance_blocker(ctx: RunnerContext) -> str | None:
    """套件预检和独占用例复检共用同一维护状态判定。"""
    try:
        response = ctx.api_json("GET", "/service/agent/api/v1/agent/maintenance")
    except Exception as exc:
        return f"维护状态查询失败（{type(exc).__name__}）"
    if not isinstance(response, dict):
        return "维护接口响应无效"
    http_status = response.get("httpStatus", 200)
    if type(http_status) is not int or not 200 <= http_status < 300:
        return "维护接口 HTTP 请求未成功"
    if (response.get("code") != 8 or response.get("success", True) is not True
            or response.get("ok", True) is not True or not isinstance(response.get("data"), dict)):
        return "维护接口业务响应无效"
    enabled = response["data"].get("enabled")
    if enabled is True:
        return "环境处于运维维护窗口"
    if enabled is not False:
        return "维护开关缺失或非布尔值"
    return None


def _strip_yaml_comment(line: str) -> str:
    """移除引号外的行内 # 注释并保留前导缩进。"""
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx].rstrip()
    return line.rstrip()


def _split_top_level_key_value(text: str) -> tuple[str, str | None] | None:
    """在引号和方括号外拆分 key: value。"""
    in_single = False
    in_double = False
    bracket_depth = 0
    for idx, ch in enumerate(text):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch in ("[", "{"):
                bracket_depth += 1
            elif ch in ("]", "}") and bracket_depth > 0:
                bracket_depth -= 1
            elif ch == ":" and bracket_depth == 0:
                if idx + 1 == len(text) or text[idx + 1].isspace():
                    key = text[:idx].strip().strip('"').strip("'")
                    rest = text[idx + 1 :].strip()
                    return key, (rest if rest != "" else None)
    return None


def _parse_yaml_scalar(token: str) -> Any:
    """解析 YAML 常见标量与单行列表。"""
    val = token.strip()
    if not val or val in ("null", "~", "Null", "NULL"):
        return None
    if val in ("true", "True", "TRUE"):
        return True
    if val in ("false", "False", "FALSE"):
        return False
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        items: list[Any] = []
        buf: list[str] = []
        in_single = False
        in_double = False
        for ch in inner:
            if ch == "'" and not in_double:
                in_single = not in_single
            elif ch == '"' and not in_single:
                in_double = not in_double
            if ch == "," and not in_single and not in_double:
                items.append(_parse_yaml_scalar("".join(buf)))
                buf = []
            else:
                buf.append(ch)
        if buf:
            items.append(_parse_yaml_scalar("".join(buf)))
        return items
    if val.startswith("{") and val.endswith("}"):
        inner = val[1:-1].strip()
        if not inner:
            return {}
    if re.fullmatch(r"-?\d+", val):
        try:
            return int(val)
        except ValueError:
            return val
    if re.fullmatch(r"-?\d+\.\d+", val):
        try:
            return float(val)
        except ValueError:
            return val
    return val


def parse_yaml_lite(text: str) -> dict[str, Any]:
    """纯标准库缩进 YAML 子集解析器（适配 Nacos service-agent.yaml）。"""
    tokens: list[tuple[int, str]] = []
    for raw in text.splitlines():
        cleaned = _strip_yaml_comment(raw)
        if not cleaned.strip():
            continue
        stripped = cleaned.lstrip(" ")
        if stripped in ("---", "..."):
            continue
        indent = len(cleaned) - len(stripped)
        tokens.append((indent, stripped))

    if not tokens:
        return {}

    def parse_block(idx: int, min_indent: int) -> tuple[Any, int]:
        if idx >= len(tokens):
            return {}, idx
        first_indent, first_text = tokens[idx]
        if first_text.startswith("- ") or first_text == "-":
            seq: list[Any] = []
            seq_indent = first_indent
            while idx < len(tokens):
                ind, txt = tokens[idx]
                if ind < seq_indent or not (txt.startswith("- ") or txt == "-"):
                    break
                if ind > seq_indent:
                    break
                item_body = txt[1:].strip() if len(txt) > 1 else ""
                idx += 1
                if not item_body:
                    if idx < len(tokens) and tokens[idx][0] > seq_indent:
                        sub_val, idx = parse_block(idx, tokens[idx][0])
                        seq.append(sub_val)
                    else:
                        seq.append(None)
                    continue
                kv = _split_top_level_key_value(item_body)
                if kv is not None:
                    k, v_str = kv
                    item_dict: dict[str, Any] = {}
                    child_indent = seq_indent + 2
                    if v_str is not None:
                        item_dict[k] = _parse_yaml_scalar(v_str)
                    elif idx < len(tokens) and tokens[idx][0] > seq_indent:
                        sub_val, idx = parse_block(idx, tokens[idx][0])
                        item_dict[k] = sub_val
                    else:
                        item_dict[k] = None
                    if idx < len(tokens) and tokens[idx][0] >= child_indent and not tokens[idx][1].startswith("-"):
                        more_val, idx = parse_block(idx, tokens[idx][0])
                        if isinstance(more_val, dict):
                            item_dict.update(more_val)
                    seq.append(item_dict)
                else:
                    seq.append(_parse_yaml_scalar(item_body))
            return seq, idx

        mapping: dict[str, Any] = {}
        map_indent = first_indent
        while idx < len(tokens):
            ind, txt = tokens[idx]
            if ind < map_indent:
                break
            if ind > map_indent:
                # 意外深缩进跳过防止死循环
                idx += 1
                continue
            if txt.startswith("- ") or txt == "-":
                break
            kv = _split_top_level_key_value(txt)
            if kv is None:
                idx += 1
                continue
            key, val_str = kv
            idx += 1
            if val_str is not None:
                mapping[key] = _parse_yaml_scalar(val_str)
            elif idx < len(tokens) and tokens[idx][0] > map_indent:
                sub_val, idx = parse_block(idx, tokens[idx][0])
                mapping[key] = sub_val
            elif idx < len(tokens) and tokens[idx][0] == map_indent and (
                tokens[idx][1].startswith("- ") or tokens[idx][1] == "-"
            ):
                # 同缩进紧跟序列的场景（如 Spring YAML list 无额外缩进）
                sub_val, idx = parse_block(idx, tokens[idx][0])
                mapping[key] = sub_val
            else:
                mapping[key] = None
        return mapping, idx

    parsed, _ = parse_block(0, tokens[0][0])
    return parsed if isinstance(parsed, dict) else {}


def _get_nested(obj: Any, path: tuple[str, ...]) -> Any:
    cur = obj
    for part in path:
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _find_first_path(tree: dict[str, Any], candidates: list[tuple[str, ...]]) -> Any:
    for path in candidates:
        val = _get_nested(tree, path)
        if val is not None:
            return val
    return None


def _extract_model_names(node: Any) -> list[str]:
    if isinstance(node, str) and node.strip():
        return [node.strip()]
    if isinstance(node, list):
        out: list[str] = []
        for item in node:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
            elif isinstance(item, dict):
                name = item.get("name") or item.get("model") or item.get("alias")
                if isinstance(name, str) and name.strip():
                    out.append(name.strip())
        return out
    if isinstance(node, dict):
        if "candidates" in node:
            return _extract_model_names(node["candidates"])
        for key in ("model", "name", "alias", "default"):
            if isinstance(node.get(key), str) and node[key].strip():
                return [node[key].strip()]
    return []


def _format_model_with_window(model_names: list[str], model_defs: dict[str, Any]) -> str:
    if not model_names:
        return "未采集"
    formatted: list[str] = []
    for name in model_names[:3]:
        win = None
        if isinstance(model_defs, dict):
            m_cfg = model_defs.get(name)
            if isinstance(m_cfg, dict):
                raw_win = (
                    m_cfg.get("context-window-size")
                    or m_cfg.get("contextWindowSize")
                    or m_cfg.get("context-window")
                )
                if isinstance(raw_win, int):
                    win = f"{raw_win:,}"
        formatted.append(f"{name} ({win})" if win else name)
    return " / ".join(formatted)


def parse_env_config_yaml(yaml_text: str, env_name: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
    """从 Nacos service-agent.yaml 提取报告 envConfig 六项字段与运行时参数。"""
    tree = parse_yaml_lite(yaml_text)
    model_defs = _find_first_path(
        tree,
        [
            ("kuaibuddy", "model", "definitions"),
            ("kuaibuddy", "model", "models"),
            ("model", "definitions"),
            ("model", "models"),
            ("kuaibuddy", "model"),
            ("model",),
        ],
    )
    if not isinstance(model_defs, dict):
        model_defs = {}

    primary_raw = _find_first_path(
        tree,
        [
            ("kuaibuddy", "model", "defaults", "main", "candidates"),
            ("kuaibuddy", "model", "defaults", "main"),
            ("kuaibuddy", "model", "defaults", "primary", "candidates"),
            ("kuaibuddy", "model", "defaults", "primary"),
            ("model", "defaults", "main", "candidates"),
            ("model", "defaults", "main"),
            ("model", "defaults", "primary", "candidates"),
            ("model", "defaults", "primary"),
        ],
    )
    fallback_raw = _find_first_path(
        tree,
        [
            ("kuaibuddy", "model", "defaults", "fallback", "candidates"),
            ("kuaibuddy", "model", "defaults", "fallback"),
            ("model", "defaults", "fallback", "candidates"),
            ("model", "defaults", "fallback"),
        ],
    )
    image_raw = _find_first_path(
        tree,
        [
            ("kuaibuddy", "model", "defaults", "text-to-image", "candidates"),
            ("kuaibuddy", "model", "defaults", "text-to-image"),
            ("kuaibuddy", "model", "defaults", "image-gen", "candidates"),
            ("kuaibuddy", "model", "defaults", "image-gen"),
            ("model", "defaults", "text-to-image", "candidates"),
            ("model", "defaults", "text-to-image"),
            ("model", "defaults", "image-gen", "candidates"),
            ("model", "defaults", "image-gen"),
        ],
    )
    vision_raw = _find_first_path(
        tree,
        [
            ("kuaibuddy", "model", "defaults", "vision", "candidates"),
            ("kuaibuddy", "model", "defaults", "vision"),
            ("model", "defaults", "vision", "candidates"),
            ("model", "defaults", "vision"),
        ],
    )
    followup_raw = _find_first_path(
        tree,
        [
            ("kuaibuddy", "model", "defaults", "followup", "model"),
            ("kuaibuddy", "model", "defaults", "followup", "candidates"),
            ("kuaibuddy", "model", "defaults", "followup"),
            ("model", "defaults", "followup", "model"),
            ("model", "defaults", "followup", "candidates"),
            ("model", "defaults", "followup"),
        ],
    )

    primary_names = _extract_model_names(primary_raw)
    fallback_names = _extract_model_names(fallback_raw)
    image_names = _extract_model_names(image_raw)
    vision_names = _extract_model_names(vision_raw)
    followup_names = _extract_model_names(followup_raw)

    vision_parts: list[str] = []
    if vision_names:
        vision_parts.append(f"{'/'.join(vision_names[:2])} (vision)")
    if followup_names:
        vision_parts.append(f"{'/'.join(followup_names[:2])} (followup)")
    vision_followup_str = " / ".join(vision_parts) if vision_parts else "未采集"

    trigger_tokens_raw = _find_first_path(
        tree,
        [
            ("kuaibuddy", "agent", "compaction", "trigger-tokens"),
            ("agent", "compaction", "trigger-tokens"),
            ("kuaibuddy", "compaction", "trigger-tokens"),
            ("compaction", "trigger-tokens"),
        ],
    )
    trigger_messages_raw = _find_first_path(
        tree,
        [
            ("kuaibuddy", "agent", "compaction", "trigger-messages"),
            ("agent", "compaction", "trigger-messages"),
            ("kuaibuddy", "compaction", "trigger-messages"),
            ("compaction", "trigger-messages"),
        ],
    )
    trigger_tokens = int(trigger_tokens_raw) if isinstance(trigger_tokens_raw, int) and trigger_tokens_raw > 0 else 240000
    trigger_messages = int(trigger_messages_raw) if isinstance(trigger_messages_raw, int) else 0
    if trigger_tokens_raw is not None or trigger_messages_raw is not None:
        compaction_str = f"{trigger_tokens:,} tokens · trigger-messages={trigger_messages}"
    else:
        compaction_str = f"{trigger_tokens:,} tokens（默认） · trigger-messages={trigger_messages}"

    read_max_raw = _find_first_path(
        tree,
        [
            ("kuaibuddy", "agent", "tools", "read-file", "max-chars"),
            ("agent", "tools", "read-file", "max-chars"),
            ("kuaibuddy", "tools", "read-file", "max-chars"),
            ("tools", "read-file", "max-chars"),
            ("tools", "read_file", "max_chars"),
        ],
    )
    read_max = int(read_max_raw) if isinstance(read_max_raw, int) and read_max_raw > 0 else 64000
    tool_limits_str = f"read_file ≤ {read_max:,} 字符 · 沙箱隔离"

    source_str = f"Nacos service-agent.yaml ({env_name})" if env_name else "Nacos service-agent.yaml"
    env_cfg = {
        "source": source_str,
        "primaryModel": _format_model_with_window(primary_names, model_defs),
        "fallbackModel": _format_model_with_window(fallback_names, model_defs),
        "imageGenModel": " / ".join(image_names[:3]) if image_names else "未采集",
        "visionFollowupModel": vision_followup_str,
        "compactionThreshold": compaction_str,
        "toolLimits": tool_limits_str,
    }

    summary_parts: list[str] = []
    if primary_names:
        summary_parts.append(f"主模型 {primary_names[0]}")
    if image_names:
        summary_parts.append(f"生图 {'/'.join(image_names[:2])}")
    vf_unique = list(dict.fromkeys(vision_names + followup_names))
    if vf_unique or fallback_names:
        other = list(dict.fromkeys(fallback_names + vf_unique))
        summary_parts.append(f"备/视觉/追问 {'/'.join(other[:2])}")

    runtime_meta = {
        "compactionTriggerTokens": trigger_tokens,
        "compactionTriggerMessages": trigger_messages,
        "readFileMaxChars": read_max,
        "modelSummary": "；".join(summary_parts) if summary_parts else f"{env_name or 'target'} 模型配置已采集",
    }
    return env_cfg, runtime_meta


def load_env_config_from_yaml_file(yaml_path: Path, env_name: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
    """读取本地 service-agent.yaml 文件并解析为 envConfig 与运行时参数。"""
    text = yaml_path.read_text(encoding="utf-8")
    return parse_env_config_yaml(text, env_name=env_name)


def extract_sse_usage_points(events: list[dict[str, Any]]) -> float:
    """累计 SSE CUSTOM/usage 事件中的 points 消耗。"""
    total = 0.0
    for e in events:
        if e.get("type") == "CUSTOM" and e.get("name") == "usage":
            val = e.get("value") or {}
            pts = val.get("points")
            if isinstance(pts, (int, float)):
                total += float(pts)
    return round(total, 6)


def summarize_observations(obs: list[dict[str, Any]]) -> dict[str, Any]:
    """统计 Langfuse observations 中的根 Span、模型步长与工具列表。"""
    gens = [o for o in obs if o.get("type") == "GENERATION"]
    tools = [o for o in obs if o.get("type") == "TOOL"]
    roots = [o for o in obs if o.get("type") == "AGENT" and (o.get("name") or "").startswith("invoke_agent")]
    gen_steps: list[dict[str, Any]] = []
    for idx, g in enumerate(gens, 1):
        u = g.get("usageDetails") or {}
        inp = u.get("input", 0) or 0
        cached = u.get("input_cached_tokens", 0) or 0
        out_tok = u.get("output", 0) or 0
        tot_in = inp + cached
        rate = round(cached / tot_in * 100, 2) if tot_in else 0.0
        gen_steps.append(
            {
                "step": idx,
                "model": g.get("model") or g.get("modelId"),
                "input": inp,
                "cached": cached,
                "total_in": tot_in,
                "output": out_tok,
                "hit_rate": rate,
                "level": g.get("level"),
            }
        )
    tool_list: list[dict[str, Any]] = []
    for t in tools:
        tool_list.append(
            {
                "name": t.get("name"),
                "level": t.get("level"),
                "statusMessage": t.get("statusMessage"),
                "input": t.get("input"),
                "output": t.get("output"),
            }
        )
    return {
        "totalObs": len(obs),
        "rootEnded": bool(roots and all(r.get("endTime") for r in roots)),
        "models": sorted({g.get("model") or g.get("modelId") for g in gens if g.get("model") or g.get("modelId")}),
        "generations": gen_steps,
        "tools": tool_list,
        "raw": obs,
    }


def _msg_text(msg: dict[str, Any]) -> str:
    """兼容 OpenAI content 与 AgentScope/Langfuse v2 parts 两种消息文本结构。"""
    content = msg.get("content")
    if isinstance(content, str) and content:
        return content
    chunks: list[str] = []
    if isinstance(content, list):
        for item in content:
            if isinstance(item, str):
                chunks.append(item)
            elif isinstance(item, dict):
                chunks.append(str(item.get("content") or item.get("text") or ""))
    parts = msg.get("parts")
    if isinstance(parts, list):
        for part in parts:
            if isinstance(part, dict):
                chunks.append(str(part.get("content") or part.get("text") or ""))
            elif isinstance(part, str):
                chunks.append(part)
    return "\n".join(c for c in chunks if c)


def _parse_gen_input(raw_in: Any) -> Any:
    """Langfuse v2 中 GENERATION.input 可能为 JSON 字符串，统一解包。"""
    if isinstance(raw_in, str):
        try:
            return json.loads(raw_in)
        except ValueError:
            return raw_in
    return raw_in


def extract_sys_and_tools_from_obs(lf_sum: dict[str, Any]) -> tuple[str, list[str], str]:
    """从首个 GENERATION span 的 input 中提取 system prompt、挂载工具名及序列化原文。"""
    raw_str = ""
    sys_text = ""
    mounted_tools: list[str] = []
    for o in lf_sum.get("raw", []):
        if o.get("type") == "GENERATION":
            raw_in = o.get("input")
            raw_str = raw_in if isinstance(raw_in, str) else json.dumps(raw_in, ensure_ascii=False)
            parsed = _parse_gen_input(raw_in)
            if isinstance(parsed, dict):
                if isinstance(parsed.get("tools"), list):
                    mounted_tools = [
                        str(t.get("name") or (t.get("function") or {}).get("name") or "")
                        for t in parsed["tools"]
                        if isinstance(t, dict)
                    ]
                msgs = parsed.get("messages") or []
                sys_text = "\n".join(
                    _msg_text(m)
                    for m in msgs
                    if isinstance(m, dict) and m.get("role") == "system"
                )
            elif isinstance(parsed, list):
                sys_text = "\n".join(
                    _msg_text(m)
                    for m in parsed
                    if isinstance(m, dict) and m.get("role") == "system"
                )
            break
    return sys_text, mounted_tools, raw_str


def extract_account_context_snapshots(lf_sum: dict[str, Any]) -> str:
    """提取首个 GENERATION 用户消息中的 <account_context_snapshot> 注入块（#93803 增量快照）。"""
    blocks: list[str] = []
    for o in lf_sum.get("raw", []):
        if o.get("type") == "GENERATION":
            parsed = _parse_gen_input(o.get("input"))
            msgs = parsed.get("messages") or [] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
            for m in msgs:
                if isinstance(m, dict) and m.get("role") == "user":
                    text = _msg_text(m)
                    if "<account_context_snapshot>" in text:
                        blocks.extend(
                            re.findall(r"<account_context_snapshot>.*?</account_context_snapshot>", text, re.S)
                        )
            break
    return "\n".join(blocks)


_EMPTY_MEM_PLACEHOLDERS = {"", "当前无可见的长期记忆索引。", "当前无可见的长期记忆索引"}


def _section_has_real_memory(text: str) -> bool:
    """判定文本中的 ## 长期记忆索引 段落是否包含非空占位真实记忆条目。"""
    if "## 长期记忆索引" not in text:
        return False
    pattern = r"##\s*长期记忆索引[^\n]*\n?(.*?)(?=\n##\s|\n\s*个人连接器使用状态[：:]|</account_context_snapshot>|\Z)"
    for match in re.finditer(pattern, text, re.S):
        body = match.group(1).strip()
        if body not in _EMPTY_MEM_PLACEHOLDERS:
            return True
    return False


def has_real_memory_index(lf_sum: dict[str, Any]) -> bool:
    """检查全部 GENERATION 观测中是否注入了真实长期记忆索引（排除 #93803 定时会话空占位块）。"""
    for o in lf_sum.get("raw", []):
        if o.get("type") != "GENERATION":
            continue
        parsed = _parse_gen_input(o.get("input"))
        if isinstance(parsed, dict):
            sys_parts: list[str] = []
            if isinstance(parsed.get("sysPrompt"), str) and parsed["sysPrompt"]:
                sys_parts.append(parsed["sysPrompt"])
            msgs = parsed.get("messages") or []
            for m in msgs:
                if not isinstance(m, dict):
                    continue
                role = m.get("role")
                txt = _msg_text(m)
                if role == "system" and txt:
                    sys_parts.append(txt)
                elif role == "user" and "<account_context_snapshot>" in txt:
                    for blk in re.findall(r"<account_context_snapshot>.*?</account_context_snapshot>", txt, re.S):
                        if _section_has_real_memory(blk):
                            return True
            if _section_has_real_memory("\n".join(sys_parts)):
                return True
        elif isinstance(parsed, list):
            for m in parsed:
                if not isinstance(m, dict):
                    continue
                txt = _msg_text(m)
                if m.get("role") == "system" and _section_has_real_memory(txt):
                    return True
                if m.get("role") == "user" and "<account_context_snapshot>" in txt:
                    for blk in re.findall(r"<account_context_snapshot>.*?</account_context_snapshot>", txt, re.S):
                        if _section_has_real_memory(blk):
                            return True
        elif isinstance(parsed, str) and _section_has_real_memory(parsed):
            return True
    return False


def extract_records(resp_body: dict[str, Any] | None) -> list[dict[str, Any]]:
    """兼容后端分页与列表结构提取记录数组。"""
    data = (resp_body or {}).get("data")
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("resultlist", "records", "list", "items", "rows"):
            if isinstance(data.get(key), list):
                return data[key]
    return []


def unpack_zip_texts(zip_bytes: bytes) -> dict[str, str]:
    """将内存 ZIP 字节解包为 `{文件名: UTF-8 文本}` 映射。"""
    out: dict[str, str] = {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        for name in zf.namelist():
            if not name.endswith("/"):
                out[name] = zf.read(name).decode("utf-8", errors="replace")
    return out


def _get_langfuse_module():
    """延迟加载项目内 kb-bug-analyse/scripts/langfuse_fetch.py。"""
    scripts_str = str(KB_BUG_ANALYSE_SCRIPTS)
    if scripts_str not in sys.path:
        sys.path.insert(0, scripts_str)
    from local_config import load_local_config  # noqa: WPS433

    load_local_config()
    import langfuse_fetch as lf  # noqa: WPS433

    return lf


@dataclass
class RunnerContext:
    """跨环境回归执行上下文，封装认证、API、SSE 与 Langfuse 客户端。"""

    env: str
    run_dir: Path
    env_file: str = ""
    mcp_url: str = "https://api.sondahub.com/mcp"
    case01_skill: str = "/快商通 IM 助手"
    allow_manual_schedule_trigger: bool = False
    skip_login: bool = False
    timeout_ask: int = 300
    root: Path = ROOT
    kb_e2e_path: Path = KB_E2E
    env_config: dict[str, Any] = field(default_factory=dict)
    compaction_trigger_tokens: int = 240000
    compaction_trigger_messages: int = 0

    def __post_init__(self) -> None:
        if not self.env_file:
            self.env_file = f".env.{self.env}"
        self.artifacts_dir = self.run_dir / "artifacts"
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        if self.case01_skill and not self.case01_skill.startswith("/"):
            self.case01_skill = f"/{self.case01_skill}"
        if not self.env_config:
            self.env_config = {
                "source": f"{self.env.upper()} 环境配置（未采集）",
                "primaryModel": "未采集",
                "fallbackModel": "未采集",
                "imageGenModel": "未采集",
                "visionFollowupModel": "未采集",
                "compactionThreshold": f"{self.compaction_trigger_tokens:,} tokens（默认） · trigger-messages={self.compaction_trigger_messages}",
                "toolLimits": "read_file ≤ 64,000 字符 · 沙箱隔离",
            }

    @property
    def langfuse_env(self) -> str:
        return ENV_TO_LANGFUSE.get(self.env, "prd")

    def _run_kb_e2e(self, args: list[str], *, input_data: str | None = None) -> dict[str, Any]:
        """回归只在预检时显式登录。后续操作不允许自动登录或改用其他缓存。"""
        expected = self.root.resolve() / f".env.{self.env}"
        if self.env not in ENV_TO_LANGFUSE or (self.root / self.env_file).resolve() != expected:
            raise RuntimeError("目标环境与配置路径不匹配")
        if os.environ.get("KB_TOKEN_FILE") or os.environ.get("KB_TOKEN_DIR"):
            raise RuntimeError("回归执行禁止覆盖默认令牌缓存路径")
        cmd = ["node", str(self.kb_e2e_path), *args]
        if args[0] != "login":
            cmd.append("--cache-only")
        if self.env == "prod" and "--confirm-prod" not in cmd:
            cmd.append("--confirm-prod")
        proc = subprocess.run(
            cmd,
            cwd=str(self.root),
            env={**os.environ, "KB_ENV_FILE": str(expected)},
            input=input_data,
            capture_output=True,
            text=True,
            check=False,
        )
        try:
            payload = json.loads(proc.stdout)
        except (json.JSONDecodeError, TypeError):
            payload = None
        if not isinstance(payload, dict):
            payload = {"ok": False, "error": "CLI 未返回有效 JSON，请检查环境配置、隔离缓存身份与有效期"}
        payload["exitCode"] = proc.returncode
        if proc.returncode:
            payload["ok"] = False
            payload.setdefault("error", f"CLI 执行失败，退出码 {proc.returncode}")
        return payload

    def login_force(self) -> dict[str, Any]:
        """刷新隔离登录态（禁止在 CASE-08 内部调用）。"""
        res = self._run_kb_e2e(["login", "--force", "--json"])
        if res.get("ok") is not True or res.get("exitCode") != 0:
            raise RuntimeError(f"登录失败（env={self.env}），请核实目标环境和账号")
        return res

    def load_token(self) -> dict[str, Any]:
        """由 CLI 核验站点、公司、账号与有效期；只使用经核验的同一份字节。"""
        res = self._run_kb_e2e(["token-path", "--json"])
        if (res.get("ok") is not True or res.get("exitCode") != 0 or res.get("envLabel") != self.env
                or not res.get("baseUrl") or not res.get("tokenPath") or not res.get("cacheSha256")):
            raise RuntimeError(f"隔离缓存不可用，请核实环境、身份与有效期（env={self.env}）")
        try:
            snapshot = Path(res["tokenPath"]).read_bytes()
        except OSError:
            raise RuntimeError("隔离缓存不可读") from None
        if hashlib.sha256(snapshot).hexdigest() != res["cacheSha256"]:
            raise RuntimeError("校验后令牌缓存发生变化，已中止请求")
        return {"baseUrl": res["baseUrl"], "accessToken": json.loads(snapshot)["accessToken"]}

    def _site_auth(self, path: str) -> tuple[str, str]:
        if not path.startswith("/") or path.startswith("//") or re.search(r"[\\\\\x00-\x1f]", path):
            raise ValueError("仅支持以单斜杠开头的站内相对路径")
        tok = self.load_token()
        return tok["baseUrl"] + path, f"Bearer {tok['accessToken']}"

    def api_json(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | list[Any] | None = None,
        timeout: int = 30,
    ) -> dict[str, Any]:
        """复用 CLI 认证与站内请求。请求体只走标准输入，不进入命令行。"""
        args = ["api", method, path, "--timeout", str(timeout), "--json"]
        data = None
        if body is not None:
            args.extend(["--data-file", "-"])
            data = json.dumps(body, ensure_ascii=False)
        res = self._run_kb_e2e(args, input_data=data)
        status = res.get("status")
        if type(status) is int and not 200 <= status < 300:
            return {"httpStatus": status, "code": -1}
        payload = res.get("data")
        if (type(status) is not int or res.get("exitCode") != 0 or res.get("ok") is not True
                or not isinstance(payload, dict) or "raw" in payload):
            raise RuntimeError(f"站内请求未成功返回 JSON，请核实缓存、网络与响应（env={self.env}）")
        return payload

    def api_multipart(
        self,
        path: str,
        fields: dict[str, str],
        file_field: str,
        filename: str,
        content: bytes,
        content_type: str = "application/octet-stream",
        timeout: int = 30,
    ) -> dict[str, Any]:
        """上传 multipart/form-data 请求。"""
        url, authorization = self._site_auth(path)
        boundary = f"----KBBoundary{uuid.uuid4().hex}"
        parts: list[bytes] = []
        for k, v in fields.items():
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8")
            )
        parts.append(
            (
                f'--{boundary}\r\n'
                f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
                f"Content-Type: {content_type}\r\n\r\n"
            ).encode("utf-8")
            + content
            + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(parts)
        headers = {
            "Authorization": authorization,
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Accept": "application/json, text/plain, */*",
            "User-Agent": "Mozilla/5.0",
        }
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with DIRECT_OPENER.open(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return {"httpStatus": exc.code, "code": -1}

    def http_get_raw(self, url: str, timeout: int = 20) -> tuple[int, dict[str, str], bytes]:
        """直连下载产物链接并返回状态码、小写响应头和字节流。"""
        req = urllib.request.Request(url, method="GET", headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()

    def open_sse(
        self,
        path: str,
        body: dict[str, Any] | None = None,
        timeout: int = 120,
    ):
        """使用直连 Opener 打开 SSE 响应流（绕过本地 HTTP 代理）。"""
        url, authorization = self._site_auth(path)
        headers = {
            "Authorization": authorization,
            "Accept": "text/event-stream",
            "User-Agent": DEFAULT_UA,
        }
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        return DIRECT_OPENER.open(req, timeout=timeout)

    @staticmethod
    def iter_sse(resp):
        """逐条解析 AG-UI SSE data: JSON 事件帧。"""
        while True:
            line_b = resp.readline()
            if not line_b:
                break
            line = line_b.decode("utf-8", errors="replace").rstrip("\r\n")
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                yield json.loads(payload)
            except Exception:
                continue

    def run_ask(
        self,
        prompt: str,
        out_dir: Path,
        session: str | None = None,
        skill: str | None = None,
        timeout: int | None = None,
    ) -> dict[str, Any]:
        """调用 kb_e2e.js ask 执行单轮对话并解析 SSE usage/context_build/tool 事件。"""
        try:
            out_dir.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            return {"ok": False, "exitCode": 1, "error": "本轮目录已存在，重试请使用独立目录"}
        prompt_file = out_dir / "prompt.txt"
        prompt_file.write_text(prompt, encoding="utf-8")
        effective_timeout = timeout or self.timeout_ask
        args = [
            "ask",
            "--file",
            str(prompt_file),
            "--out",
            str(out_dir),
            "--timeout",
            str(effective_timeout),
            "--json",
        ]
        if session:
            args.extend(["--session", session])
        if skill:
            args.extend(["--skill", skill])
        proc_meta = self._run_kb_e2e(args)
        # 退出码、CLI 回执和本次两份产物必须一致。失败时不暴露可被后续用例误用的 ID。
        if proc_meta.get("exitCode") != 0 or proc_meta.get("ok") is not True:
            return {"ok": False, "exitCode": proc_meta.get("exitCode", 1), "error": "对话命令执行失败"}
        try:
            res = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
            event_doc = json.loads((out_dir / "events.json").read_text(encoding="utf-8"))
            if not isinstance(res, dict) or not isinstance(event_doc, dict) or res.get("ok") is not True:
                raise ValueError
            for key in ("runId", "threadId"):
                if not res.get(key) or res[key] != proc_meta.get(key) or res[key] != event_doc.get(key):
                    raise ValueError
            events = event_doc.get("events")
            if session and res["threadId"] != session:
                raise ValueError
            if not isinstance(events, list) or not events or not all(isinstance(e, dict) for e in events):
                raise ValueError
        except (OSError, ValueError):
            return {"ok": False, "exitCode": 1, "error": "本轮对话回执或证据缺失、不一致"}
        res["sseUsagePoints"] = extract_sse_usage_points(events)
        res["sseHasFollowup"] = any(
            e.get("type") == "CUSTOM" and e.get("name") == "follow_up_suggestions" for e in events
        )
        res["sseContextBuild"] = [
            e.get("value") for e in events if e.get("type") == "CUSTOM" and e.get("name") == "context_build"
        ]
        res["sseToolCalls"] = [
            e.get("toolCallName") for e in events if e.get("type") == "TOOL_CALL_START"
        ]
        res["exitCode"] = proc_meta.get("exitCode", 0)
        return res

    def fetch_langfuse_run(
        self,
        run_id: str,
        out_file: Path | None = None,
        wait_end: bool = True,
        max_wait: int = 35,
        include_io: bool = True,
    ) -> dict[str, Any]:
        """按 runId 拉取完整 Trace observations 并轮询等待主 Agent 根 Span 收口。"""
        lf = _get_langfuse_module()
        cfg = lf.LANGFUSE_CONFIG[self.langfuse_env]
        fields = "core,basic,usage,model,time,io" if include_io else "core,basic,usage,model,time"
        flt = lf.run_id_filter(run_id)
        deadline = time.time() + max_wait
        obs: list[dict[str, Any]] = []
        while True:
            obs = lf.fetch_v4_observations(cfg, {"filter": flt, "fields": fields})
            trace_ids = sorted({o.get("traceId") for o in obs if o.get("traceId")})
            full_obs: list[dict[str, Any]] = []
            for tid in trace_ids:
                full_obs.extend(lf.fetch_v4_observations(cfg, {"traceId": tid, "fields": fields}))
            if full_obs:
                by_id = {o["id"]: o for o in full_obs if o.get("id")}
                obs = list(by_id.values())
            roots = [
                o for o in obs if o.get("type") == "AGENT" and (o.get("name") or "").startswith("invoke_agent")
            ]
            if not wait_end or (roots and all(r.get("endTime") for r in roots)) or time.time() >= deadline:
                break
            time.sleep(2.5)

        obs.sort(key=lambda o: o.get("startTime") or "")
        if out_file:
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_text(json.dumps(obs, ensure_ascii=False, indent=2), encoding="utf-8")
        return summarize_observations(obs)

    def fetch_langfuse_session(
        self,
        session_id: str,
        out_file: Path | None = None,
        include_io: bool = True,
        max_wait: int = 20,
    ) -> dict[str, Any]:
        """按 sessionId（如定时调度 sched_* 会话）拉取完整 observations。"""
        lf = _get_langfuse_module()
        cfg = lf.LANGFUSE_CONFIG[self.langfuse_env]
        fields = "core,basic,usage,model,time,io" if include_io else "core,basic,usage,model,time"
        d_from, d_to = lf.default_v4_window()
        params = {
            "sessionId": session_id,
            "fromStartTime": d_from.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "toStartTime": d_to.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "fields": fields,
        }
        deadline = time.time() + max_wait
        obs: list[dict[str, Any]] = []
        while True:
            obs = lf.fetch_v4_observations(cfg, params)
            roots = [
                o for o in obs if o.get("type") == "AGENT" and (o.get("name") or "").startswith("invoke_agent")
            ]
            if (roots and all(r.get("endTime") for r in roots)) or time.time() >= deadline:
                break
            time.sleep(2.0)

        obs.sort(key=lambda o: o.get("startTime") or "")
        if out_file:
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_text(json.dumps(obs, ensure_ascii=False, indent=2), encoding="utf-8")
        return summarize_observations(obs)
