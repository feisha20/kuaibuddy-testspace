#!/usr/bin/env python3
"""KuaiBuddy 通用单文件 HTML 报告渲染器（Schema: kb-generic-report.v1）。

将结构化 JSON 渲染为完全符合 docs/测试报告规范.md 的离线单文件 HTML：
- 共享 templates/report-base/tokens.css（与 KB-SUITE-001 基准面板 1:1 视觉一致）
- 纯 Python 3.9+ 标准库实现，严格服务端 HTML 转义（零 XSS、禁用 JS 也可读）
- 内置凭据红线阻断（不可绕过）与外发内部引用拦截（可用 --allow-internal 显式放行本机排查）

用法示例：
  python3 templates/report-base/render_report.py --sample --out .runtime/scratch/demo.html
  python3 templates/report-base/render_report.py --data report.json --out report.html
  python3 templates/report-base/render_report.py --data report.json --check-only
"""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path
import re
import sys
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_TEMPLATE = BASE_DIR / "report.html"
DEFAULT_TOKENS = BASE_DIR / "tokens.css"
DEFAULT_SAMPLE = BASE_DIR / "sample.json"

SCHEMA_VERSION = "kb-generic-report.v1"

VALID_ENVS = {
    "test": ("测试环境 · test", "brand"),
    "preprod": ("预生产 · preprod", "brand"),
    "prod": ("生产环境 · prod", "block"),
    "bloc": ("私有化部署 · bloc", "brand"),
    "multi": ("多环境对比", "brand"),
    "demo": ("示例数据", "neutral"),
}

VALID_STATUSES = {
    "passed": ("通过", "ok"),
    "failed": ("失败", "fail"),
    "blocked": ("阻塞", "block"),
    "risk": ("存在风险", "block"),
    "info": ("说明", "brand"),
}

TONE_MAP = {
    "brand": "brand",
    "info": "brand",
    "ok": "ok",
    "passed": "ok",
    "pass": "ok",
    "fail": "fail",
    "failed": "fail",
    "error": "fail",
    "block": "block",
    "blocked": "block",
    "warn": "block",
    "warning": "block",
    "risk": "block",
    "neutral": "neutral",
    "notrun": "notrun",
    "not_run": "notrun",
}

VALID_SECTION_TYPES = frozenset(
    {"kv_grid", "table", "comparison", "bars", "timeline", "callout", "cards", "list"}
)

# 与 .agents/skills/kb-suite-runner/scripts/suite_helper.py 保持一致的外发与凭据门禁
BANNED_EXTERNAL_TOKENS = (
    "KB-SUITE-001.md",
    "docs/已确认经验.md",
    "docs/knowledge.md",
    "render_suite_report",
    ".runtime/",
    "AGENTS.md",
    "Agent 实测归纳",
    ".agents/skills/",
)

BANNED_EXTERNAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("工作区知识条目编号", re.compile(r"(?<![A-Za-z0-9_])K-\d{3,}(?!\d)")),
)

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Bearer Token", re.compile(r"Bearer\s+[A-Za-z0-9._\-]{16,}")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")),
    ("Langfuse Key", re.compile(r"\b(?:sk|pk)-lf-[A-Za-z0-9_\-]{8,}\b")),
    (
        "明文敏感凭据字段",
        re.compile(
            r'"(?:accessToken|refreshToken|password|secretKey|apiKey|authorization)"\s*:\s*"(?![\s*<])[^"]{6,}"',
            re.IGNORECASE,
        ),
    ),
)


class ReportValidationError(ValueError):
    """报告 JSON 不满足 kb-generic-report.v1 结构或安全脱敏门禁。"""


def _esc(value: Any) -> str:
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def _norm_tone(raw: Any, default: str = "neutral") -> str:
    if not isinstance(raw, str):
        return default
    return TONE_MAP.get(raw.strip().lower(), default)


def _safe_json_for_script(payload: dict[str, Any]) -> str:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    return (
        text.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def validate_payload(payload: Any, *, allow_internal: bool = False) -> list[str]:
    """校验结构与脱敏红线，返回错误消息列表（空列表表示通过）。"""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["[Schema] 顶层 JSON 必须是对象"]

    if payload.get("schemaVersion") != SCHEMA_VERSION:
        errors.append(f"[Schema] schemaVersion 必须为 {SCHEMA_VERSION!r}，实际为 {payload.get('schemaVersion')!r}")

    meta = payload.get("meta")
    if not isinstance(meta, dict):
        errors.append("[Schema] 缺少 meta 对象")
    else:
        for req in ("title", "reportType", "env", "status"):
            val = meta.get(req)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"[Schema] meta.{req} 必须为非空字符串")
        env = meta.get("env")
        if isinstance(env, str) and env not in VALID_ENVS:
            errors.append(f"[Schema] meta.env 仅允许 {sorted(VALID_ENVS)}，实际为 {env!r}")
        st = meta.get("status")
        if isinstance(st, str) and st not in VALID_STATUSES:
            errors.append(f"[Schema] meta.status 仅允许 {sorted(VALID_STATUSES)}，实际为 {st!r}")

    summary = payload.get("summary")
    if summary is not None and not isinstance(summary, dict):
        errors.append("[Schema] summary 必须是对象")

    kpis = payload.get("kpis")
    if kpis is not None:
        if not isinstance(kpis, list):
            errors.append("[Schema] kpis 必须是数组")
        else:
            for idx, kpi in enumerate(kpis, 1):
                if not isinstance(kpi, dict) or not str(kpi.get("label", "")).strip() or "value" not in kpi:
                    errors.append(f"[Schema] kpis[{idx}] 必须包含非空 label 与 value")

    sections = payload.get("sections")
    if not isinstance(sections, list) or not sections:
        errors.append("[Schema] sections 必须为非空数组")
    else:
        for idx, sec in enumerate(sections, 1):
            if not isinstance(sec, dict):
                errors.append(f"[Schema] sections[{idx}] 必须是对象")
                continue
            title = sec.get("title")
            stype = sec.get("type")
            if not isinstance(title, str) or not title.strip():
                errors.append(f"[Schema] sections[{idx}].title 必须为非空字符串")
            if stype not in VALID_SECTION_TYPES:
                errors.append(
                    f"[Schema] sections[{idx}].type 无效：{stype!r}（仅允许 {sorted(VALID_SECTION_TYPES)}）"
                )
                continue
            if stype == "table":
                cols = sec.get("columns")
                rows = sec.get("rows")
                if not isinstance(cols, list) or not cols:
                    errors.append(f"[Schema] sections[{idx}] (table) 必须包含非空 columns 数组")
                if not isinstance(rows, list):
                    errors.append(f"[Schema] sections[{idx}] (table) 必须包含 rows 数组")
            elif stype == "callout":
                if not sec.get("body") and not sec.get("items") and not sec.get("heading"):
                    errors.append(f"[Schema] sections[{idx}] (callout) 至少包含 heading、body 或 items 之一")
            else:
                items = sec.get("items")
                if not isinstance(items, list) or not items:
                    errors.append(f"[Schema] sections[{idx}] ({stype}) 必须包含非空 items 数组")

    # 凭据红线：全量强制阻断（即使 --allow-internal 也不可绕过）
    serialized = json.dumps(payload, ensure_ascii=False)
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(serialized):
            errors.append(f"[凭据红线] 检测到疑似 {label}，禁止写入 HTML 报告")

    # 外发内部引用拦截（默认开启；仅本机排查传 --allow-internal 放行）
    if not allow_internal:
        for token in BANNED_EXTERNAL_TOKENS:
            if token in serialized:
                errors.append(f"[外发脱敏] 禁止包含工作区内部引用 {token!r}（若确为本机内部排查请显式加 --allow-internal）")
        for label, pattern in BANNED_EXTERNAL_PATTERNS:
            matched = pattern.search(serialized)
            if matched:
                errors.append(
                    f"[外发脱敏] 禁止包含{label} {matched.group(0)!r}（若确为本机内部排查请显式加 --allow-internal）"
                )

    return errors


def _render_pill(text: Any, tone: str = "neutral") -> str:
    norm = _norm_tone(tone, "neutral")
    return f'<span class="pill pill-{norm}">{_esc(text)}</span>'


def _render_kv_grid(section: dict[str, Any]) -> str:
    parts = ['<div class="kv-grid">']
    for item in section.get("items", []):
        if not isinstance(item, dict):
            continue
        label = _esc(item.get("label", ""))
        val = item.get("value", "—")
        cls = ["kv-value"]
        if item.get("mono"):
            cls.append("mono")
        if item.get("tabular"):
            cls.append("tabular")
        if item.get("tone"):
            val_html = _render_pill(val, item["tone"])
        else:
            val_html = _esc(val)
        parts.append(
            f'<div class="kv-item">'
            f'<div class="kv-label">{label}</div>'
            f'<div class="{" ".join(cls)}">{val_html}</div>'
            f"</div>"
        )
    parts.append("</div>")
    return "\n".join(parts)


def _render_table(section: dict[str, Any], sec_idx: int) -> str:
    raw_cols = section.get("columns", [])
    cols: list[dict[str, Any]] = []
    for col in raw_cols:
        if isinstance(col, str):
            cols.append({"label": col})
        elif isinstance(col, dict):
            cols.append(col)
    cap_id = f"kb-tbl-{sec_idx}-caption"
    caption = _esc(section.get("caption") or section.get("title") or f"数据表 {sec_idx}")

    head_cells: list[str] = []
    for col in cols:
        cls = []
        if col.get("align") in ("right", "center"):
            cls.append(f"align-{col['align']}")
        attr = f' class="{" ".join(cls)}"' if cls else ""
        head_cells.append(f'<th scope="col"{attr}>{_esc(col.get("label", ""))}</th>')

    body_rows: list[str] = []
    for row in section.get("rows", []):
        if isinstance(row, list):
            row_tone = ""
            cells = row
        elif isinstance(row, dict):
            row_tone = _norm_tone(row.get("tone"), "") if row.get("tone") else ""
            cells = row.get("cells", [])
        else:
            continue
        tr_cls = f' class="row-{row_tone}"' if row_tone in ("ok", "fail", "block") else ""
        row_html: list[str] = []
        for col_idx, col in enumerate(cols):
            raw_cell = cells[col_idx] if col_idx < len(cells) else ""
            c_cls: list[str] = []
            align = col.get("align")
            mono = bool(col.get("mono"))
            tabular = bool(col.get("tabular"))
            if isinstance(raw_cell, dict):
                text = raw_cell.get("text", "")
                if raw_cell.get("align") in ("right", "center"):
                    align = raw_cell["align"]
                if raw_cell.get("mono") is not None:
                    mono = bool(raw_cell["mono"])
                if raw_cell.get("tabular") is not None:
                    tabular = bool(raw_cell["tabular"])
                if raw_cell.get("pill") or raw_cell.get("tone"):
                    inner = _render_pill(text, raw_cell.get("tone") or raw_cell.get("pill") or "neutral")
                else:
                    inner = _esc(text)
            else:
                inner = _esc(raw_cell)
            if align in ("right", "center"):
                c_cls.append(f"align-{align}")
            if mono:
                c_cls.append("mono")
            if tabular:
                c_cls.append("tabular")
            cls_attr = f' class="{" ".join(c_cls)}"' if c_cls else ""
            if col_idx == 0:
                row_html.append(f'<th scope="row"{cls_attr}>{inner}</th>')
            else:
                label_attr = _esc(col.get("label", ""))
                row_html.append(f'<td data-label="{label_attr}"{cls_attr}>{inner}</td>')
        body_rows.append(f"<tr{tr_cls}>{''.join(row_html)}</tr>")

    return (
        f'<div tabindex="0" role="region" aria-labelledby="{cap_id}" class="table-wrapper">'
        f'<table class="kb-table">'
        f'<caption id="{cap_id}">{caption}</caption>'
        f"<thead><tr>{''.join(head_cells)}</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>"
        f"</table></div>"
    )


def _render_comparison(section: dict[str, Any]) -> str:
    parts = ['<div class="compare-grid">']
    for item in section.get("items", []):
        if not isinstance(item, dict):
            continue
        card_cls = "compare-card is-highlight" if item.get("highlight") else "compare-card"
        badge_html = ""
        if item.get("badge"):
            badge_html = _render_pill(item["badge"], item.get("badgeTone") or item.get("tone") or "brand")
        metrics_html = ""
        metrics = item.get("metrics") or []
        if metrics:
            rows = []
            for m in metrics:
                if not isinstance(m, dict):
                    continue
                val_cls = "compare-metric-val tabular mono" if m.get("mono") else "compare-metric-val tabular"
                rows.append(
                    f'<div class="compare-metric-row">'
                    f'<span class="compare-metric-label">{_esc(m.get("label", ""))}</span>'
                    f'<span class="{val_cls}">{_esc(m.get("value", ""))}</span>'
                    f"</div>"
                )
            metrics_html = f'<div class="compare-metrics">{"".join(rows)}</div>'
        bullets_html = ""
        bullets = item.get("bullets") or []
        if bullets:
            lis = "".join(f"<li>{_esc(b)}</li>" for b in bullets)
            bullets_html = f'<ul class="fact-list">{lis}</ul>'
        parts.append(
            f'<div class="{card_cls}">'
            f'<div class="compare-head"><h3 class="compare-title">{_esc(item.get("title", ""))}</h3>{badge_html}</div>'
            f"{metrics_html}{bullets_html}"
            f"</div>"
        )
    parts.append("</div>")
    return "\n".join(parts)


def _render_bars(section: dict[str, Any]) -> str:
    parts = ['<div class="bar-list">']
    for item in section.get("items", []):
        if not isinstance(item, dict):
            continue
        raw_pct = item.get("percent", 0)
        try:
            pct = max(0.0, min(100.0, float(raw_pct)))
        except (TypeError, ValueError):
            pct = 0.0
        tone = _norm_tone(item.get("tone"), "brand")
        note_html = f'<div class="bar-note">{_esc(item["note"])}</div>' if item.get("note") else ""
        parts.append(
            f'<div class="bar-row">'
            f'<div class="bar-meta"><span class="bar-label">{_esc(item.get("label", ""))}</span>'
            f'<span class="bar-val tabular">{_esc(item.get("value", f"{pct:.1f}%"))}</span></div>'
            f'<div class="bar-track" role="progressbar" aria-valuenow="{pct:.1f}" aria-valuemin="0" aria-valuemax="100">'
            f'<div class="bar-fill tone-{tone}" style="width:{pct:.1f}%"></div>'
            f"</div>"
            f"{note_html}"
            f"</div>"
        )
    parts.append("</div>")
    return "\n".join(parts)


def _render_timeline(section: dict[str, Any]) -> str:
    parts = ['<ol class="timeline">']
    for item in section.get("items", []):
        if not isinstance(item, dict):
            continue
        tone = _norm_tone(item.get("tone"), "brand")
        badge_html = _render_pill(item["badge"], tone) if item.get("badge") else ""
        detail_html = f'<div class="timeline-detail">{_esc(item["detail"])}</div>' if item.get("detail") else ""
        code_html = ""
        if item.get("code"):
            code_title = _esc(item.get("codeTitle") or "查看原始命令 / 输出")
            code_html = (
                f'<details class="kb-details"><summary>{code_title}</summary>'
                f'<pre class="kb-code">{_esc(item["code"])}</pre></details>'
            )
        parts.append(
            f'<li class="timeline-item tone-{tone}">'
            f'<div class="timeline-head">'
            f'<span class="timeline-time mono tabular">{_esc(item.get("time", ""))}</span>'
            f'<span class="timeline-title">{_esc(item.get("title", ""))}</span>'
            f"{badge_html}"
            f"</div>"
            f"{detail_html}{code_html}"
            f"</li>"
        )
    parts.append("</ol>")
    return "\n".join(parts)


def _render_callout(section: dict[str, Any]) -> str:
    tone = _norm_tone(section.get("tone"), "brand")
    heading_html = f'<div class="callout-title">{_esc(section["heading"])}</div>' if section.get("heading") else ""
    body_html = f"<div>{_esc(section['body'])}</div>" if section.get("body") else ""
    items_html = ""
    if section.get("items"):
        lis = "".join(f"<li>{_esc(it)}</li>" for it in section["items"])
        items_html = f'<ul class="fact-list" style="margin-top:6px">{lis}</ul>'
    return f'<div class="callout callout-{tone}">{heading_html}{body_html}{items_html}</div>'


def _render_cards(section: dict[str, Any]) -> str:
    parts = ['<div class="cards-grid">']
    for item in section.get("items", []):
        if not isinstance(item, dict):
            continue
        badge_html = _render_pill(item["badge"], item.get("tone") or "neutral") if item.get("badge") else ""
        summary_html = f'<p class="muted" style="margin:0 0 8px">{_esc(item["summary"])}</p>' if item.get("summary") else ""
        bullets_html = ""
        if item.get("bullets"):
            lis = "".join(f"<li>{_esc(b)}</li>" for b in item["bullets"])
            bullets_html = f'<ul class="fact-list">{lis}</ul>'
        parts.append(
            f'<div class="info-card">'
            f'<div class="info-card-head"><h3 class="info-card-title">{_esc(item.get("title", ""))}</h3>{badge_html}</div>'
            f"{summary_html}{bullets_html}"
            f"</div>"
        )
    parts.append("</div>")
    return "\n".join(parts)


def _render_list(section: dict[str, Any]) -> str:
    tag = "ol" if section.get("ordered") else "ul"
    lis: list[str] = []
    for item in section.get("items", []):
        if isinstance(item, dict):
            lead = item.get("lead", "")
            text = item.get("text", "")
            if lead:
                lis.append(f'<li><span class="fact-lead">{_esc(lead)}：</span>{_esc(text)}</li>')
            else:
                lis.append(f"<li>{_esc(text)}</li>")
        else:
            lis.append(f"<li>{_esc(item)}</li>")
    return f'<{tag} class="fact-list">{"".join(lis)}</{tag}>'


def _render_section_content(section: dict[str, Any], sec_idx: int) -> str:
    stype = section["type"]
    if stype == "kv_grid":
        return _render_kv_grid(section)
    if stype == "table":
        return _render_table(section, sec_idx)
    if stype == "comparison":
        return _render_comparison(section)
    if stype == "bars":
        return _render_bars(section)
    if stype == "timeline":
        return _render_timeline(section)
    if stype == "callout":
        return _render_callout(section)
    if stype == "cards":
        return _render_cards(section)
    if stype == "list":
        return _render_list(section)
    raise ReportValidationError(f"不支持的章节类型：{stype}")


def render_html(
    payload: dict[str, Any],
    *,
    template_path: Path = DEFAULT_TEMPLATE,
    tokens_path: Path = DEFAULT_TOKENS,
    allow_internal: bool = False,
) -> str:
    """校验数据并渲染单文件离线 HTML 字符串。"""
    errors = validate_payload(payload, allow_internal=allow_internal)
    if errors:
        raise ReportValidationError("\n".join(errors))

    meta = payload["meta"]
    summary = payload.get("summary") or {}
    kpis = payload.get("kpis") or []
    sections = payload.get("sections") or []

    env_label, env_tone = VALID_ENVS[meta["env"]]
    st_default_label, st_tone = VALID_STATUSES[meta["status"]]
    st_label = meta.get("statusLabel") or st_default_label

    # 顶栏徽章
    topbar_badges = [_render_pill(env_label, env_tone), _render_pill(st_label, st_tone)]
    for b in meta.get("badges") or []:
        if isinstance(b, dict) and b.get("text"):
            topbar_badges.append(_render_pill(b["text"], b.get("tone") or "neutral"))
        elif isinstance(b, str) and b.strip():
            topbar_badges.append(_render_pill(b, "neutral"))

    # Hero 卡片
    meta_bits: list[str] = []
    if meta.get("generatedAt"):
        meta_bits.append(f'<span>生成时间：<strong class="mono tabular">{_esc(meta["generatedAt"])}</strong></span>')
    if meta.get("taskId"):
        meta_bits.append(f'<span>任务：<strong class="mono">{_esc(meta["taskId"])}</strong></span>')
    if meta.get("runId"):
        meta_bits.append(f'<span>Run ID：<strong class="mono">{_esc(meta["runId"])}</strong></span>')

    hero_parts = [
        '<section class="panel-card" aria-label="执行结论总览">',
        '<div class="hero-header">',
        f'<div><h1 class="hero-title">{_esc(meta["title"])}</h1>',
        f'<p class="hero-subtitle">{_esc(meta["subtitle"])}</p>' if meta.get("subtitle") else "",
        "</div>",
        _render_pill(st_label, st_tone),
        "</div>",
        f'<div class="hero-meta-row">{"".join(meta_bits)}</div>' if meta_bits else "",
        f'<div class="hero-headline">{_esc(summary["headline"])}</div>' if summary.get("headline") else "",
    ]
    if summary.get("highlights"):
        lis = "".join(f"<li>{_esc(item)}</li>" for item in summary["highlights"])
        hero_parts.append(f'<ul class="hero-highlights">{lis}</ul>')
    if summary.get("recommendation"):
        hero_parts.append(
            f'<div class="hero-recommendation"><strong>结论与建议：</strong>{_esc(summary["recommendation"])}</div>'
        )
    hero_parts.append("</section>")

    body_blocks = ["\n".join(p for p in hero_parts if p)]

    # KPI 条
    if kpis:
        kpi_cards: list[str] = []
        for kpi in kpis:
            tone = _norm_tone(kpi.get("tone"), "brand")
            sub_html = f'<div class="kpi-sub">{_esc(kpi["sub"])}</div>' if kpi.get("sub") else ""
            kpi_cards.append(
                f'<div class="kpi-card tone-{tone}">'
                f'<div class="kpi-label">{_esc(kpi["label"])}</div>'
                f'<div class="kpi-value tabular">{_esc(kpi["value"])}</div>'
                f"{sub_html}"
                f"</div>"
            )
        body_blocks.append(f'<section class="kpi-grid" aria-label="关键指标">{"".join(kpi_cards)}</section>')

    # 正文模块化章节
    for idx, sec in enumerate(sections, 1):
        badge_html = ""
        badge = sec.get("badge")
        if isinstance(badge, dict) and badge.get("text"):
            badge_html = _render_pill(badge["text"], badge.get("tone") or "neutral")
        elif isinstance(badge, str) and badge.strip():
            badge_html = _render_pill(badge, "neutral")
        desc_html = f'<p class="section-desc">{_esc(sec["desc"])}</p>' if sec.get("desc") else ""
        content_html = _render_section_content(sec, idx)
        body_blocks.append(
            f'<section class="panel-card" aria-label="{_esc(sec["title"])}">'
            f'<div class="section-head"><h2 class="section-title">{_esc(sec["title"])}</h2>{badge_html}</div>'
            f"{desc_html}{content_html}"
            f"</section>"
        )

    # 页脚
    footer_note = meta.get("footerNote") or "KuaiBuddy 统一 HTML 报告规范 · 离线单文件 · 时间口径为北京时间 (+08:00)"
    body_blocks.append(
        f'<footer class="report-footer">'
        f"<span>{_esc(footer_note)}</span>"
        f'<span class="mono">Schema: {SCHEMA_VERSION}</span>'
        f"</footer>"
    )

    template_text = template_path.read_text(encoding="utf-8")
    tokens_css = tokens_path.read_text(encoding="utf-8")
    page_title = f"{meta['title']} · KuaiBuddy {meta['reportType']}"

    rendered = (
        template_text.replace("__KB_PAGE_TITLE__", _esc(page_title))
        .replace("/* __KB_TOKENS_CSS__ */", tokens_css)
        .replace("__KB_REPORT_TYPE__", _esc(meta["reportType"]))
        .replace("__KB_TOPBAR_BADGES__", "".join(topbar_badges))
        .replace("<!-- __KB_BODY_HTML__ -->", "\n\n".join(body_blocks))
        .replace("__KB_REPORT_JSON__", _safe_json_for_script(payload))
    )
    return rendered


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="KuaiBuddy 通用单文件 HTML 报告渲染与脱敏校验工具")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--data", help="输入 JSON 数据文件路径（kb-generic-report.v1）")
    src.add_argument("--sample", action="store_true", help="使用内置虚构示例 sample.json 渲染")
    parser.add_argument("--out", help="输出交互式 HTML 文件路径（传 '-' 输出到标准输出）")
    parser.add_argument("--a4-html", help="输出 A4 纸正式测试报告 HTML 文件路径")
    parser.add_argument("--a4-pdf", help="输出 A4 纸正式测试报告 PDF 文件路径（调用本机无头 Chrome/Chromium）")
    parser.add_argument("--dingtalk-html", help="输出钉钉执行结果简报卡片 HTML 预览文件路径")
    parser.add_argument("--dingtalk-png", help="输出钉钉执行结果简报 @2x 自动裁边 PNG 截图路径")
    parser.add_argument("--check-only", action="store_true", help="仅执行结构校验与脱敏/凭据门禁，不生成文件")
    parser.add_argument(
        "--allow-internal",
        action="store_true",
        help="允许本机内部排查报告包含工作区路径引用（凭据红线仍强制阻断）",
    )
    parser.add_argument("--template", default=str(DEFAULT_TEMPLATE), help="自定义 HTML 骨架路径")
    parser.add_argument("--tokens", default=str(DEFAULT_TOKENS), help="自定义共享 CSS Token 路径")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    src_path = DEFAULT_SAMPLE if args.sample else Path(args.data)
    try:
        payload = json.loads(src_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[ERROR] 无法读取或解析 JSON 文件 {src_path}: {exc}", file=sys.stderr)
        return 1

    errors = validate_payload(payload, allow_internal=args.allow_internal)
    if errors:
        print("[FAIL] 报告校验未通过：", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    if args.check_only:
        print(f"[OK] 校验通过：{src_path}（schema={SCHEMA_VERSION}，allow_internal={args.allow_internal}）")
        return 0

    has_output = any((args.out, args.a4_html, args.a4_pdf, args.dingtalk_html, args.dingtalk_png))
    if not has_output:
        print(
            "[ERROR] 未指定任何输出参数（请指定 --out / --a4-html / --a4-pdf / --dingtalk-html / --dingtalk-png，或使用 --check-only）",
            file=sys.stderr,
        )
        return 1

    if args.out:
        html_out = render_html(
            payload,
            template_path=Path(args.template),
            tokens_path=Path(args.tokens),
            allow_internal=args.allow_internal,
        )
        if args.out == "-":
            sys.stdout.write(html_out)
        else:
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(html_out, encoding="utf-8")
            print(f"[OK] 已生成标准 HTML 报告：{out_path}（{len(html_out.encode('utf-8'))} 字节）")

    if any((args.a4_html, args.a4_pdf, args.dingtalk_html, args.dingtalk_png)):
        if str(BASE_DIR) not in sys.path:
            sys.path.insert(0, str(BASE_DIR))
        import export_formats as ef  # noqa: PLC0415

        try:
            if args.a4_html or args.a4_pdf:
                a4_html = ef.render_generic_a4_html(payload, allow_internal=args.allow_internal)
                if args.a4_html:
                    p = Path(args.a4_html)
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(a4_html, encoding="utf-8")
                    print(f"[OK] 已生成 A4 正式测试报告 HTML：{p}（{len(a4_html.encode('utf-8'))} 字节）")
                if args.a4_pdf:
                    p = ef.export_a4_pdf(a4_html, Path(args.a4_pdf))
                    print(f"[OK] 已生成 A4 正式测试报告 PDF：{p}（{p.stat().st_size} 字节）")

            if args.dingtalk_html:
                dt_preview = ef.render_generic_dingtalk_html(
                    payload, allow_internal=args.allow_internal, standalone_preview=True
                )
                p = Path(args.dingtalk_html)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(dt_preview, encoding="utf-8")
                print(f"[OK] 已生成钉钉简报 HTML：{p}（{len(dt_preview.encode('utf-8'))} 字节）")

            if args.dingtalk_png:
                dt_capture = ef.render_generic_dingtalk_html(
                    payload, allow_internal=args.allow_internal, standalone_preview=False
                )
                p, dims = ef.export_dingtalk_png(dt_capture, Path(args.dingtalk_png))
                print(f"[OK] 已生成钉钉简报 PNG：{p}（{dims[0]}×{dims[1]} px，{p.stat().st_size} 字节）")
        except ef.ExportError as exc:
            print(f"[ERROR] 导出失败：{exc}", file=sys.stderr)
            return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
