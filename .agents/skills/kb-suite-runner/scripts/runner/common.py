"""公共运行时上下文、HTTP/SSE/CLI 封装、Langfuse 观测复用与纯标准库 Nacos YAML 解析。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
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

ALL_CASE_IDS = [f"CASE-{i:02d}" for i in range(1, 11)]
ENV_TO_LANGFUSE = {
    "test": "test",
    "preprod": "prd",
    "prod": "prd",
}
DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
)
DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
CST = timezone(timedelta(hours=8))


def now_local_str() -> str:
    """返回带本地时区偏移的可读时间字符串。"""
    now = datetime.now().astimezone()
    tz_raw = now.strftime("%z") or "+0000"
    tz_fmt = f"{tz_raw[:3]}:{tz_raw[3:]}" if len(tz_raw) == 5 else tz_raw
    return f"{now.strftime('%Y-%m-%d %H:%M:%S')} {tz_fmt}"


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


def extract_sys_and_tools_from_obs(lf_sum: dict[str, Any]) -> tuple[str, list[str], str]:
    """从首个 GENERATION span 的 input 中提取 system prompt、挂载工具名及序列化原文。"""
    raw_str = ""
    sys_text = ""
    mounted_tools: list[str] = []
    for o in lf_sum.get("raw", []):
        if o.get("type") == "GENERATION":
            raw_in = o.get("input")
            raw_str = raw_in if isinstance(raw_in, str) else json.dumps(raw_in, ensure_ascii=False)
            if isinstance(raw_in, dict) and isinstance(raw_in.get("tools"), list):
                mounted_tools = [
                    str(t.get("name") or (t.get("function") or {}).get("name") or "")
                    for t in raw_in["tools"]
                    if isinstance(t, dict)
                ]
                msgs = raw_in.get("messages") or []
                sys_text = "\n".join(
                    str(m.get("content") or "")
                    for m in msgs
                    if isinstance(m, dict) and m.get("role") == "system"
                )
            elif isinstance(raw_in, list):
                sys_text = "\n".join(
                    str(m.get("content") or "")
                    for m in raw_in
                    if isinstance(m, dict) and m.get("role") == "system"
                )
            break
    return sys_text, mounted_tools, raw_str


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
    _token_path: Path | None = None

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

    def _run_kb_e2e(self, args: list[str]) -> dict[str, Any]:
        cmd = ["node", str(self.kb_e2e_path), *args]
        env = os.environ.copy()
        env["KB_ENV_FILE"] = self.env_file
        proc = subprocess.run(
            cmd,
            cwd=str(self.root),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        stdout = (proc.stdout or "").strip()
        try:
            payload = json.loads(stdout) if stdout else {}
        except json.JSONDecodeError:
            payload = {"ok": False, "rawStdout": stdout[:500]}
        payload.setdefault("exitCode", proc.returncode)
        if proc.returncode != 0 and not payload.get("error"):
            payload["error"] = (proc.stderr or "").strip()[:500] or f"returncode={proc.returncode}"
        return payload

    def resolve_token_path(self) -> Path:
        """通过 kb_e2e.js token-path --json 动态获取环境隔离缓存路径。"""
        if self._token_path is not None:
            return self._token_path
        res = self._run_kb_e2e(["token-path", "--json"])
        raw_path = res.get("tokenPath")
        if not raw_path:
            raise RuntimeError(f"无法获取 tokenPath（env={self.env}）：{res}")
        self._token_path = Path(raw_path)
        return self._token_path

    def login_force(self) -> dict[str, Any]:
        """刷新隔离登录态并缓存 tokenPath（禁止在 CASE-08 内部调用）。"""
        res = self._run_kb_e2e(["login", "--force", "--json"])
        if not res.get("ok"):
            raise RuntimeError(f"登录失败（env={self.env}）：{res}")
        if res.get("tokenPath"):
            self._token_path = Path(res["tokenPath"])
        return res

    def load_token(self) -> dict[str, Any]:
        """读取当前环境隔离令牌 JSON。"""
        tpath = self.resolve_token_path()
        if not tpath.is_file():
            raise FileNotFoundError(f"未找到环境令牌缓存文件：{tpath}（请先登录或取消 --skip-login）")
        return json.loads(tpath.read_text(encoding="utf-8"))

    def api_json(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | list[Any] | None = None,
        timeout: int = 30,
    ) -> dict[str, Any]:
        """携带当前环境 Bearer Token 调用平台 JSON 接口。"""
        tok = self.load_token()
        base = tok["baseUrl"].rstrip("/")
        headers = {
            "Authorization": f"Bearer {tok['accessToken']}",
            "Accept": "application/json, text/plain, */*",
            "User-Agent": DEFAULT_UA,
        }
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return {"httpStatus": exc.code, "raw": raw[:500]}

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
        tok = self.load_token()
        base = tok["baseUrl"].rstrip("/")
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
            "Authorization": f"Bearer {tok['accessToken']}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Accept": "application/json, text/plain, */*",
            "User-Agent": "Mozilla/5.0",
        }
        req = urllib.request.Request(f"{base}{path}", data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return {"httpStatus": exc.code, "raw": raw[:500]}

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
        tok = self.load_token()
        base_url = tok["baseUrl"].rstrip("/")
        headers = {
            "Authorization": f"Bearer {tok['accessToken']}",
            "Accept": "text/event-stream",
            "User-Agent": DEFAULT_UA,
        }
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method="POST")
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
        out_dir.mkdir(parents=True, exist_ok=True)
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
        res_path = out_dir / "result.json"
        if res_path.is_file():
            res = json.loads(res_path.read_text(encoding="utf-8"))
        else:
            res = {
                "ok": False,
                "error": proc_meta.get("error") or f"returncode={proc_meta.get('exitCode')}",
                "stdout": proc_meta.get("rawStdout", ""),
            }
        events_path = out_dir / "events.json"
        events: list[dict[str, Any]] = []
        if events_path.is_file():
            events = json.loads(events_path.read_text(encoding="utf-8")).get("events") or []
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
