#!/usr/bin/env python3
"""KuaiBuddy 工作区只读环境体检与发版预检脚本（纯 Python 3.9+ 标准库）。

严禁输出任何密码、Token、密钥或未脱敏客户信息。
默认仅做本机离线体检；传入 --env <test|preprod|prod|bloc> 且不带 --offline 时执行在线只读探活
（生产环境 --env prod 在线探活须额外显式传入 --confirm-prod）。
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_ROOT = Path(__file__).resolve().parents[2]
KB_E2E_REL = Path(".agents/skills/kb-test-execution/scripts/kb_e2e.js")
PROD_HOSTNAMES = {"kuaibuddy.kuaishang.cn"}
DEFAULT_MCP_URL = "https://api.sondahub.com/mcp"
VALID_ENVS = ("test", "preprod", "prod", "bloc")
CST = timezone(timedelta(hours=8))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _item(name: str, status: str, detail: str, category: str = "env") -> dict[str, str]:
    """统一体检项结构：status 仅取 ok / warn / fail / blocked / info。"""
    return {"category": category, "name": name, "status": status, "detail": detail}


def _now_cst() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S +08:00")


def _parse_kv_file(path: Path) -> dict[str, str]:
    """解析 .env* 文件为键值对（支持行内注释与引号，不打印任何值）。"""
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, rest = line.split("=", 1)
        key = key.strip()
        try:
            parts = shlex.split(rest, comments=True)
            val = parts[0] if len(parts) == 1 else rest.strip().strip('"').strip("'")
        except ValueError:
            val = rest.strip().strip('"').strip("'")
        if key:
            values[key] = val
    return values


def _check_toolchain() -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    py_ver = sys.version_info
    py_str = f"{py_ver.major}.{py_ver.minor}.{py_ver.micro}"
    items.append(
        _item(
            "python3",
            "ok" if (py_ver.major, py_ver.minor) >= (3, 9) else "fail",
            f"Python {py_str}" + ("" if (py_ver.major, py_ver.minor) >= (3, 9) else "（需 >= 3.9）"),
            category="toolchain",
        )
    )
    try:
        proc = subprocess.run(["node", "-v"], capture_output=True, text=True, timeout=5, check=False)
        raw_v = proc.stdout.strip()
        m = re.match(r"v?(\d+)\.(\d+)", raw_v)
        major = int(m.group(1)) if m else 0
        items.append(
            _item(
                "node",
                "ok" if proc.returncode == 0 and major >= 18 else "fail",
                f"Node {raw_v}" if raw_v else "无法获取版本（需 >= 18）",
                category="toolchain",
            )
        )
    except (OSError, subprocess.TimeoutExpired):
        items.append(_item("node", "fail", "未检测到可用 node（需 >= 18）", category="toolchain"))
    return items


def _check_report_export_deps(root: Path) -> list[dict[str, str]]:
    """只读检测 A4 PDF / 钉钉 PNG 报告导出所需的浏览器与 Pillow（非阻断）。"""
    items: list[dict[str, str]] = []
    export_mod_path = root / "templates" / "report-base" / "export_formats.py"
    if not export_mod_path.is_file():
        export_mod_path = DEFAULT_ROOT / "templates" / "report-base" / "export_formats.py"

    if export_mod_path.is_file():
        try:
            spec = importlib.util.spec_from_file_location("kb_doctor_export_formats", str(export_mod_path))
            if spec is not None and spec.loader is not None:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                browser = mod.find_chromium_binary()
                if browser:
                    items.append(
                        _item(
                            "report_browser",
                            "ok",
                            f"可用（{Path(browser).name}，支持导出 A4 PDF 与钉钉 PNG）",
                            category="toolchain",
                        )
                    )
                else:
                    items.append(
                        _item(
                            "report_browser",
                            "warn",
                            "未检测到 Chrome/Chromium/Edge（交互 HTML 正常；导出 PDF/PNG 需安装浏览器或设置 KB_REPORT_BROWSER）",
                            category="toolchain",
                        )
                    )
        except Exception as exc:  # noqa: BLE001
            items.append(
                _item(
                    "report_browser",
                    "warn",
                    f"浏览器探测异常（{exc}；仅影响 PDF/PNG 导出）",
                    category="toolchain",
                )
            )
    else:
        items.append(_item("report_browser", "info", "未找到 export_formats.py，跳过浏览器检测", category="toolchain"))

    if importlib.util.find_spec("PIL") is not None:
        items.append(_item("report_pillow", "ok", "Pillow 已就绪（钉钉 PNG 高速自动裁边）", category="toolchain"))
    else:
        items.append(
            _item("report_pillow", "info", "未安装 Pillow（钉钉 PNG 将自动回退标准库 / sips 裁边）", category="toolchain")
        )
    return items


def _origin_of(raw_url: str) -> tuple[str | None, str | None]:
    if not raw_url:
        return None, None
    parsed = urllib.parse.urlparse(raw_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None, None
    if parsed.username or parsed.password:
        return None, None
    origin = f"{parsed.scheme}://{parsed.netloc}"
    return origin, parsed.hostname.lower()


def _check_kb_env_file(root: Path, env_name: str, *, required: bool) -> dict[str, str]:
    path = root / f".env.{env_name}"
    if not path.is_file():
        return _item(
            f".env.{env_name}",
            "fail" if required else "info",
            "文件不存在" + ("（当前目标环境必需）" if required else "（按需配置）"),
            category="config",
        )
    kv = _parse_kv_file(path)
    field_groups = [
        ("url", ("url", "kb_url")),
        ("companyid", ("companyid", "kb_company_id")),
        ("usrname", ("usrname", "kb_username", "username")),
        ("password", ("password", "kb_password")),
    ]
    missing = [label for label, keys in field_groups if not any(kv.get(k, "").strip() for k in keys)]
    if missing:
        return _item(
            f".env.{env_name}",
            "fail" if required else "warn",
            f"缺少非空字段：{', '.join(missing)}",
            category="config",
        )
    raw_url = kv.get("url") or kv.get("kb_url") or ""
    origin, host = _origin_of(raw_url)
    if not origin or not host:
        return _item(f".env.{env_name}", "fail", "url 格式非法（须为不含账号密码的 HTTP/HTTPS 地址）", category="config")
    # 防误配护栏：test/preprod/bloc 文件绝不能指向 SaaS 生产域名
    if env_name in ("test", "preprod", "bloc") and host in PROD_HOSTNAMES:
        return _item(
            f".env.{env_name}",
            "fail",
            f"防误配拦截：非生产环境文件指向了生产域名 {origin}",
            category="config",
        )
    return _item(f".env.{env_name}", "ok", f"4 项字段齐全（origin={origin}）", category="config")


def _check_observability_config(root: Path, target_env: str | None) -> list[dict[str, str]]:
    obs_path = root / ".env.observability"
    if target_env == "test":
        groups = ["TEST"]
    elif target_env in ("preprod", "prod"):
        groups = ["PRD"]
    elif target_env == "bloc":
        groups = ["BLOC"]
    else:
        groups = ["TEST", "PRD", "BLOC"]
    if not obs_path.is_file():
        return [
            _item(
                ".env.observability",
                "warn",
                "文件不存在（无法在线探测 Langfuse/ELK；可参考根目录 .env.example）",
                category="config",
            )
        ]
    kv = _parse_kv_file(obs_path)
    results: list[dict[str, str]] = []
    for grp in groups:
        lf_keys = [f"KB_LANGFUSE_{grp}_{k}" for k in ("URL", "PUBLIC_KEY", "SECRET_KEY")]
        elk_keys = [f"KB_ELK_{grp}_{k}" for k in ("URL", "USER", "PASSWORD", "INDEX")]
        lf_missing = [k for k in lf_keys if not kv.get(k, "").strip()]
        elk_missing = [k for k in elk_keys if not kv.get(k, "").strip()]
        if grp == "BLOC":
            has_any_bloc = (len(lf_missing) < len(lf_keys)) or (len(elk_missing) < len(elk_keys))
            if target_env is None and not (root / ".env.bloc").is_file() and not has_any_bloc:
                results.append(_item("observability[BLOC]", "info", "按需配置（私有化部署）", category="config"))
                continue
            if not elk_missing and len(lf_missing) == len(lf_keys):
                elk_origin, _ = _origin_of(kv[elk_keys[0]])
                results.append(
                    _item(
                        "observability[BLOC]",
                        "ok",
                        f"ELK({elk_origin or 'invalid'}) 字段齐全（私有化部署默认关闭 Langfuse，已跳过）",
                        category="config",
                    )
                )
                continue
        if not lf_missing and not elk_missing:
            lf_origin, _ = _origin_of(kv[lf_keys[0]])
            elk_origin, _ = _origin_of(kv[elk_keys[0]])
            results.append(
                _item(
                    f"observability[{grp}]",
                    "ok",
                    f"Langfuse({lf_origin or 'invalid'}) 与 ELK({elk_origin or 'invalid'}) 字段齐全",
                    category="config",
                )
            )
        else:
            gaps: list[str] = []
            if lf_missing:
                gaps.append(f"Langfuse 缺 {len(lf_missing)} 项")
            if elk_missing:
                gaps.append(f"ELK 缺 {len(elk_missing)} 项")
            results.append(_item(f"observability[{grp}]", "warn", "；".join(gaps), category="config"))
    return results


def _check_zentao_config(root: Path) -> dict[str, str]:
    dotenv = root / ".env"
    has_env = False
    if dotenv.is_file():
        kv = _parse_kv_file(dotenv)
        has_env = all(kv.get(k, "").strip() for k in ("ZENTAO_URL", "ZENTAO_ACCOUNT", "ZENTAO_PASSWORD"))
    has_cache = (root / ".runtime/cache/zentao/config.json").is_file() or (
        root / ".agents/skills/zentao-qa/.local/config.json"
    ).is_file()
    if has_env or has_cache:
        src = []
        if has_env:
            src.append(".env")
        if has_cache:
            src.append("本地配置缓存")
        return _item("zentao", "ok", f"已就绪（{' + '.join(src)}）", category="config")
    return _item("zentao", "info", "未检测到禅道配置（仅读写禅道时需要）", category="config")


def _kb_e2e_path(root: Path) -> Path:
    candidate = root / KB_E2E_REL
    return candidate if candidate.is_file() else (DEFAULT_ROOT / KB_E2E_REL)


def _run_kb_e2e(root: Path, env_name: str, args: list[str], *, input_data: str | None = None) -> tuple[int, dict[str, Any]]:
    env_file = (root / f".env.{env_name}").resolve()
    cmd = ["node", str(_kb_e2e_path(root)), *args]
    proc = subprocess.run(
        cmd,
        cwd=str(root),
        env={**os.environ, "KB_ENV_FILE": str(env_file)},
        input=input_data,
        capture_output=True,
        text=True,
        timeout=35,
        check=False,
    )
    try:
        payload = json.loads(proc.stdout)
        if not isinstance(payload, dict):
            payload = {}
    except (json.JSONDecodeError, ValueError):
        payload = {}
    return proc.returncode, payload


def _check_token_cache(root: Path, env_name: str) -> dict[str, str]:
    if not (root / f".env.{env_name}").is_file():
        return _item(f"token_cache[{env_name}]", "info", "跳过（缺少环境配置）", category="cache")
    try:
        rc, payload = _run_kb_e2e(root, env_name, ["token-path", "--json"])
    except (OSError, subprocess.TimeoutExpired):
        return _item(f"token_cache[{env_name}]", "warn", "无法调用 kb_e2e.js 解析令牌路径", category="cache")
    token_path_str = payload.get("tokenPath")
    if rc != 0 or not token_path_str:
        return _item(f"token_cache[{env_name}]", "warn", "未获取到隔离缓存路径", category="cache")
    tp = Path(token_path_str)
    if not tp.is_file():
        return _item(f"token_cache[{env_name}]", "info", "缓存未建立（首次联网登录时自动创建）", category="cache")
    try:
        mode = tp.stat().st_mode & 0o777
        data = json.loads(tp.read_text(encoding="utf-8"))
        expires_at = data.get("expiresAt")
        if not isinstance(expires_at, (int, float)):
            return _item(f"token_cache[{env_name}]", "warn", "缓存缺少 expiresAt 字段", category="cache")
        remain_min = int((expires_at / 1000.0 - time.time()) // 60)
        perm_note = f"perm={oct(mode)}"
        if mode & 0o077:
            return _item(f"token_cache[{env_name}]", "warn", f"缓存权限过宽（{perm_note}，建议 0600）", category="cache")
        if remain_min <= 1:
            return _item(f"token_cache[{env_name}]", "warn", f"缓存已过期或即将过期（剩余 {remain_min} 分钟）", category="cache")
        return _item(f"token_cache[{env_name}]", "ok", f"有效（{perm_note}，剩余约 {remain_min} 分钟）", category="cache")
    except (OSError, ValueError):
        return _item(f"token_cache[{env_name}]", "warn", "缓存文件不可读或 JSON 损坏", category="cache")


def _probe_basic_get(url: str, user: str, password: str, timeout: int = 8) -> int:
    auth = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(url, headers={"Authorization": f"Basic {auth}", "Accept": "application/json"})
    try:
        with DIRECT_OPENER.open(req, timeout=timeout) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def _check_online(
    root: Path,
    env_name: str,
    *,
    cache_only: bool,
    check_mcp: bool,
    mcp_url: str,
) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    extra = ["--cache-only"] if cache_only else []

    # 1) 维护窗口（GET）
    try:
        rc, res = _run_kb_e2e(root, env_name, ["api", "GET", "/service/agent/api/v1/agent/maintenance", "--json", *extra])
        data = res.get("data") if isinstance(res.get("data"), dict) else {}
        inner = data.get("data") if isinstance(data.get("data"), dict) else {}
        if rc == 0 and data.get("code") == 8 and inner.get("enabled") is False:
            items.append(_item("maintenance", "ok", "维护窗口已关闭（enabled=false）", category="online"))
        elif rc == 0 and data.get("code") == 8 and inner.get("enabled") is True:
            items.append(_item("maintenance", "blocked", "环境处于运维维护窗口（enabled=true）", category="online"))
        else:
            items.append(_item("maintenance", "fail", f"维护接口探测失败（exit={rc}, status={res.get('status')}）", category="online"))
    except (OSError, subprocess.TimeoutExpired) as exc:
        items.append(_item("maintenance", "fail", f"维护接口探测异常（{type(exc).__name__}）", category="online"))

    # 2) 积分余额（只读 POST）
    try:
        rc, res = _run_kb_e2e(
            root,
            env_name,
            ["api", "POST", "/web/agent/api/v1/points/account", "--data", "{}", "--json", *extra],
        )
        data = res.get("data") if isinstance(res.get("data"), dict) else {}
        inner = data.get("data") if isinstance(data.get("data"), dict) else {}
        bal = inner.get("balance")
        if rc == 0 and data.get("code") == 8 and isinstance(bal, (int, float)):
            if bal < 10:
                items.append(_item("points", "fail", f"余额不足（{bal} < 10，无法满足 CASE-08 门槛）", category="online"))
            elif bal <= 150:
                items.append(_item("points", "warn", f"余额 {bal}（可跑核心对话，但 <= 150 不足生图推荐门槛）", category="online"))
            else:
                items.append(_item("points", "ok", f"余额 {bal}（满足全量回归门槛 > 150）", category="online"))
        else:
            items.append(_item("points", "fail", f"积分余额查询失败（exit={rc}, status={res.get('status')}）", category="online"))
    except (OSError, subprocess.TimeoutExpired) as exc:
        items.append(_item("points", "fail", f"积分余额查询异常（{type(exc).__name__}）", category="online"))

    # 3) 长期记忆基线（非阻断）
    try:
        rc, res = _run_kb_e2e(root, env_name, ["api", "GET", "/web/agent/api/v1/memory/list", "--json", *extra])
        data = res.get("data") if isinstance(res.get("data"), dict) else {}
        raw_list = data.get("data")
        count: int | None = None
        if isinstance(raw_list, list):
            count = len(raw_list)
        elif isinstance(raw_list, dict):
            for key in ("resultlist", "records", "list", "items"):
                if isinstance(raw_list.get(key), list):
                    count = len(raw_list[key])
                    break
        if rc == 0 and data.get("code") == 8 and count is not None:
            st = "warn" if count >= 95 else "ok"
            items.append(_item("memory_baseline", st, f"存量长期记忆 {count} 条" + ("（接近 100 上限）" if st == "warn" else ""), category="online"))
        else:
            items.append(_item("memory_baseline", "info", f"未获取记忆基线（status={res.get('status')}）", category="online"))
    except (OSError, subprocess.TimeoutExpired):
        items.append(_item("memory_baseline", "info", "记忆基线探测超时", category="online"))

    # 4) 观测服务连通性（Langfuse / ELK）
    obs_path = root / ".env.observability"
    if obs_path.is_file():
        grp = {"test": "TEST", "bloc": "BLOC"}.get(env_name, "PRD")
        kv = _parse_kv_file(obs_path)
        lf_url = kv.get(f"KB_LANGFUSE_{grp}_URL", "").rstrip("/")
        lf_pub = kv.get(f"KB_LANGFUSE_{grp}_PUBLIC_KEY", "")
        lf_sec = kv.get(f"KB_LANGFUSE_{grp}_SECRET_KEY", "")
        if lf_url and lf_pub and lf_sec:
            try:
                status = _probe_basic_get(f"{lf_url}/api/public/v2/observations?limit=1&fields=core", lf_pub, lf_sec)
                items.append(_item(f"langfuse[{grp}]", "ok" if status == 200 else "warn", f"HTTP {status}", category="online"))
            except Exception as exc:  # noqa: BLE001
                items.append(_item(f"langfuse[{grp}]", "warn", f"连通失败（{type(exc).__name__}）", category="online"))
        elif grp == "BLOC":
            items.append(
                _item(
                    "langfuse[BLOC]",
                    "info",
                    "私有化部署服务端默认关闭 Langfuse（no-op tracer），跳过探活",
                    category="online",
                )
            )

        elk_url = kv.get(f"KB_ELK_{grp}_URL", "").rstrip("/")
        elk_user = kv.get(f"KB_ELK_{grp}_USER", "")
        elk_pwd = kv.get(f"KB_ELK_{grp}_PASSWORD", "")
        elk_idx = kv.get(f"KB_ELK_{grp}_INDEX", "")
        if elk_url and elk_user and elk_pwd and elk_idx:
            try:
                status = _probe_basic_get(f"{elk_url}/{urllib.parse.quote(elk_idx, safe='*-_,')}/_count", elk_user, elk_pwd)
                items.append(_item(f"elk[{grp}]", "ok" if status == 200 else "warn", f"HTTP {status}", category="online"))
            except Exception as exc:  # noqa: BLE001
                items.append(_item(f"elk[{grp}]", "warn", f"连通失败（{type(exc).__name__}）", category="online"))

    # 5) 可选外部测试 MCP 端点探活（不携带站内认证头）
    if check_mcp:
        try:
            req = urllib.request.Request(mcp_url, headers={"Accept": "application/json, text/event-stream"})
            with DIRECT_OPENER.open(req, timeout=6) as resp:
                status = int(resp.status)
            items.append(_item("external_mcp", "ok", f"可达（HTTP {status}）", category="online"))
        except urllib.error.HTTPError as exc:
            # 400/405/406 等说明服务端网络可达并响应了协议校验
            st = "ok" if exc.code in (200, 400, 401, 404, 405, 406, 415) else "warn"
            items.append(_item("external_mcp", st, f"服务端响应 HTTP {exc.code}", category="online"))
        except Exception as exc:  # noqa: BLE001
            items.append(_item("external_mcp", "warn", f"不可达（{type(exc).__name__}，将影响 CASE-05）", category="online"))

    return items


def run_doctor(
    *,
    root: Path,
    env_name: str | None = None,
    offline: bool = False,
    cache_only: bool = False,
    check_mcp: bool = False,
    mcp_url: str = DEFAULT_MCP_URL,
) -> dict[str, Any]:
    items: list[dict[str, str]] = []
    items.extend(_check_toolchain())
    items.extend(_check_report_export_deps(root))
    if env_name:
        items.append(_check_kb_env_file(root, env_name, required=True))
    else:
        for e in VALID_ENVS:
            items.append(_check_kb_env_file(root, e, required=False))
    items.extend(_check_observability_config(root, env_name))
    items.append(_check_zentao_config(root))

    if env_name:
        items.append(_check_token_cache(root, env_name))

    has_config_fail = any(i["category"] in ("toolchain", "config") and i["status"] == "fail" for i in items)
    if env_name and not offline and not has_config_fail:
        items.extend(
            _check_online(
                root,
                env_name,
                cache_only=cache_only,
                check_mcp=check_mcp,
                mcp_url=mcp_url,
            )
        )

    ok = not any(i["status"] in ("fail", "blocked") for i in items)
    return {
        "ok": ok,
        "checkedAt": _now_cst(),
        "mode": "offline" if (offline or not env_name) else "online-readonly",
        "env": env_name,
        "checks": items,
    }


def _print_text(report: dict[str, Any]) -> None:
    label = f"{report['mode']}" + (f" / env={report['env']}" if report.get("env") else "")
    print(f"[kb_doctor] {label} @ {report['checkedAt']}")
    for c in report["checks"]:
        tag = c["status"].upper().ljust(7)
        print(f"  [{tag}] {c['name']}: {c['detail']}")
    print(f"[kb_doctor] 总结：{'通过（无阻断项）' if report['ok'] else '存在失败或阻塞项'}")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="KuaiBuddy 工作区只读环境体检与发版预检工具")
    parser.add_argument("--env", choices=VALID_ENVS, help="目标环境；不传则仅做本机离线体检")
    parser.add_argument("--offline", action="store_true", help="仅做本机离线检查，不发起网络请求")
    parser.add_argument("--cache-only", action="store_true", help="在线探活时仅复用既有隔离令牌缓存")
    parser.add_argument("--check-mcp", action="store_true", help="在线探测外部测试 MCP 端点可达性")
    parser.add_argument("--mcp-url", default=DEFAULT_MCP_URL, help="待探测的外部测试 MCP 地址")
    parser.add_argument("--confirm-prod", action="store_true", help="对 --env prod 执行在线只读探活时必填")
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="工作区根目录覆盖（供隔离测试）")
    parser.add_argument("--json", action="store_true", help="输出结构化脱敏 JSON")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    if args.env == "prod" and not args.offline and not args.confirm_prod:
        print(
            "[kb_doctor] 安全拒绝：对 --env prod 执行在线只读探活须显式传入 --confirm-prod（仅查本机文件可加 --offline）。",
            file=sys.stderr,
        )
        return 2
    report = run_doctor(
        root=Path(args.root).resolve(),
        env_name=args.env,
        offline=args.offline,
        cache_only=args.cache_only,
        check_mcp=args.check_mcp,
        mcp_url=args.mcp_url,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_text(report)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
