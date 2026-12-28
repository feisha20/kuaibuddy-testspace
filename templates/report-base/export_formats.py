#!/usr/bin/env python3
"""KuaiBuddy 多格式报告导出引擎（商务权威风：A4 纸正式测试报告 + 钉钉执行战报截图）。

纯 Python 3.9+ 标准库顶层导入，浏览器与 Pillow 均为按需探测/惰性导入：
1. A4 纸正式测试报告（`--a4-html` / `--a4-pdf`）：
   - 210mm × 297mm A4 纵向版心（182mm 净宽），顶部深蓝双色饰带 + 原生 `@page` 页眉/页脚/页码；
   - 印刷三线表（Booktabs）、一体化横通 KPI 统计带、紧凑参数表、用例防跨页劈裂与文末正式签核；
   - 屏幕预览呈实体白纸效果，打印/无头导出 PDF 自动隐藏工具栏与阴影。
2. 钉钉执行结果摘要长图（`--dingtalk-html` / `--dingtalk-png`）：
   - 720px 逻辑宽 × `@2x` Retina 渲染 = 1440px 物理像素宽，深色商务品牌头图 + SVG 环形通过率仪表；
   - 哨兵底色 `rgb(1, 254, 2)` 自动精确裁切底部视口空白，超长内容自动扩容视口重截。
"""

from __future__ import annotations

import html
import importlib.util
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
from typing import Any
import zlib

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_GENERIC_TEMPLATE = BASE_DIR / "report.html"

SENTINEL_RGB = (1, 254, 2)
SENTINEL_TOLERANCE = 12

CN_NUMERALS = ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二")

STATUS_LABEL_MAP = {
    "passed": ("通过", "ok"),
    "failed": ("失败", "fail"),
    "blocked": ("阻塞", "block"),
    "not_run": ("未执行", "notrun"),
    "risk": ("存在风险", "block"),
    "info": ("说明", "brand"),
}

CLEANUP_LABEL_MAP = {
    "passed": "已清理",
    "not_needed": "无需清理",
    "partial": "部分清理",
    "failed": "清理失败",
    "unknown": "待核实",
}

ENV_DISPLAY_MAP = {
    "test": ("测试环境 · test", "brand"),
    "preprod": ("预生产 · preprod", "brand"),
    "prod": ("生产环境 · prod", "block"),
    "bloc": ("私有化部署 · bloc", "brand"),
    "multi": ("多环境对比", "brand"),
    "demo": ("示例数据", "neutral"),
}


class ExportError(RuntimeError):
    """PDF / PNG 渲染或浏览器调用异常。"""


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _cn_index(idx: int) -> str:
    if 1 <= idx <= len(CN_NUMERALS):
        return CN_NUMERALS[idx - 1]
    return str(idx)


def _fmt_duration(ms: Any) -> str:
    try:
        n = int(round(float(ms)))
    except (TypeError, ValueError):
        return "—"
    if n < 0:
        return "—"
    if n < 1000:
        return f"{n} ms"
    sec = n / 1000.0
    if sec < 60:
        return f"{sec:.1f} s"
    minutes = int(sec // 60)
    rem = int(round(sec % 60))
    if rem == 60:
        minutes += 1
        rem = 0
    return f"{minutes}m {rem}s"


def _load_render_report():
    """加载同目录 render_report.py，复用校验与积木块渲染逻辑。"""
    candidate = BASE_DIR / "render_report.py"
    spec = importlib.util.spec_from_file_location("kb_generic_render_report", str(candidate))
    if spec is None or spec.loader is None:
        raise ExportError(f"无法加载通用报告渲染器：{candidate}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _extract_brand_svg(template_path: Path = DEFAULT_GENERIC_TEMPLATE) -> str:
    """从标准模板单真源提取 KuaiBuddy 官方矢量字标 SVG。"""
    if template_path.is_file():
        text = template_path.read_text(encoding="utf-8", errors="replace")
        m = re.search(
            r'<span class="brand-logo"[^>]*>\s*(<svg\b.*?</svg>)\s*</span>',
            text,
            flags=re.DOTALL,
        )
        if m:
            return m.group(1)
    return '<span style="font-weight:800;letter-spacing:-0.02em;font-size:15px;">KuaiBuddy</span>'


def _pill(text: str, tone: str = "neutral") -> str:
    safe_tone = tone if tone in ("brand", "ok", "fail", "block", "neutral", "notrun") else "neutral"
    return f'<span class="pill pill-{safe_tone}">{_esc(text)}</span>'


def _render_sec_heading(num: int, title: str, right_html: str = "") -> str:
    num_str = f"{num:02d}"
    right = f'<span class="a4-h2-meta">{right_html}</span>' if right_html else ""
    return (
        f'<h2 class="a4-h2">'
        f'<span class="a4-h2-main"><span class="a4-sec-num">{num_str}</span><span>{_esc(title)}</span></span>'
        f"{right}</h2>"
    )


def _render_ring_svg(percent: float | None, tone: str, label: str = "执行通过率") -> str:
    """生成内联 SVG 环形通过率仪表（88×88，零外部依赖）。"""
    radius = 35.0
    circumference = 2.0 * math.pi * radius
    color_map = {
        "ok": "#16a34a",
        "fail": "#dc2626",
        "block": "#d97706",
        "brand": "#007cef",
        "neutral": "#334155",
        "notrun": "#94a3b8",
    }
    stroke = color_map.get(tone, "#007cef")
    if percent is None:
        pct_clamped = 0.0
        val_txt = "—"
    else:
        pct_clamped = max(0.0, min(100.0, float(percent)))
        val_txt = "100%" if pct_clamped >= 99.95 else f"{pct_clamped:.1f}%"
    dash_offset = circumference * (1.0 - pct_clamped / 100.0)
    return (
        '<div class="dt-ring-box">'
        '<svg class="dt-ring-svg" width="88" height="88" viewBox="0 0 88 88" aria-hidden="true">'
        '<circle cx="44" cy="44" r="35" fill="none" stroke="#e2e8f0" stroke-width="8" />'
        f'<circle cx="44" cy="44" r="35" fill="none" stroke="{stroke}" stroke-width="8" '
        f'stroke-linecap="round" stroke-dasharray="{circumference:.2f}" stroke-dashoffset="{dash_offset:.2f}" '
        'transform="rotate(-90 44 44)" />'
        f'<text x="44" y="42" text-anchor="middle" dominant-baseline="central" '
        f'font-size="16.5" font-weight="800" fill="#0f172a" '
        f'font-family="PingFang SC, -apple-system, sans-serif">{_esc(val_txt)}</text>'
        f'<text x="44" y="57" text-anchor="middle" font-size="8.8" font-weight="600" fill="#64748b" '
        f'font-family="PingFang SC, -apple-system, sans-serif">{_esc(label)}</text>'
        '</svg></div>'
    )


# =====================================================================
# 无头浏览器探测与 PDF / 2x 自动裁边 PNG 导出
# =====================================================================


def find_chromium_binary() -> str | None:
    """探测本机可用的 Chromium 系浏览器（优先 KB_REPORT_BROWSER）。"""
    override = os.environ.get("KB_REPORT_BROWSER", "").strip()
    if override:
        if Path(override).is_file() and os.access(override, os.X_OK):
            return override
        resolved = shutil.which(override)
        if resolved:
            return resolved
        raise ExportError(f"KB_REPORT_BROWSER 指定的浏览器不存在或不可执行：{override}")

    candidates = (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    )
    for path in candidates:
        if Path(path).is_file() and os.access(path, os.X_OK):
            return path
    for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _require_browser(browser_bin: str | None) -> str:
    if browser_bin:
        if not (Path(browser_bin).is_file() and os.access(browser_bin, os.X_OK)):
            raise ExportError(f"指定的浏览器不可执行：{browser_bin}")
        return browser_bin
    detected = find_chromium_binary()
    if not detected:
        raise ExportError(
            "未检测到可用的 Chrome / Chromium / Edge 浏览器。"
            "请安装 Google Chrome，或通过环境变量 KB_REPORT_BROWSER 指定可执行文件路径。"
        )
    return detected


def export_a4_pdf(
    a4_html: str,
    out_pdf: Path,
    *,
    browser_bin: str | None = None,
    timeout_sec: int = 45,
) -> Path:
    """使用无头 Chromium 将 A4 HTML 导出为标准 A4 纵向 PDF。"""
    browser = _require_browser(browser_bin)
    out_pdf = Path(out_pdf)
    with tempfile.TemporaryDirectory(prefix="kb-report-a4-") as tmp:
        tdir = Path(tmp)
        html_file = tdir / "report-a4.html"
        pdf_file = tdir / "report-a4.pdf"
        html_file.write_text(a4_html, encoding="utf-8")

        cmd = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--no-pdf-header-footer",
            f"--print-to-pdf={pdf_file}",
            html_file.as_uri(),
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ExportError(f"导出 A4 PDF 超时（>{timeout_sec}s）") from exc
        except OSError as exc:
            raise ExportError(f"启动浏览器失败：{exc}") from exc

        if proc.returncode != 0 or not pdf_file.is_file():
            detail = (proc.stderr or proc.stdout or "").strip()[:400]
            raise ExportError(f"导出 A4 PDF 失败（rc={proc.returncode}）：{detail}")

        pdf_bytes = pdf_file.read_bytes()
        if len(pdf_bytes) < 100 or not pdf_bytes.startswith(b"%PDF-"):
            raise ExportError("生成的 PDF 文件头异常或体积过小")

        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        out_pdf.write_bytes(pdf_bytes)
    return out_pdf


def _is_sentinel_pixel(r: int, g: int, b: int) -> bool:
    sr, sg, sb = SENTINEL_RGB
    return abs(r - sr) <= SENTINEL_TOLERANCE and abs(g - sg) <= SENTINEL_TOLERANCE and abs(b - sb) <= SENTINEL_TOLERANCE


def _detect_content_height_stdlib(png_bytes: bytes) -> tuple[int, int, int] | None:
    """纯标准库解析非隔行 8-bit RGB/RGBA PNG，返回 (width, height, content_bottom_y)。"""
    if png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    idat_chunks: list[bytes] = []
    while pos + 8 <= len(png_bytes):
        length = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
        ctype = png_bytes[pos + 4 : pos + 8]
        cdata = png_bytes[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", cdata)
        elif ctype == b"IDAT":
            idat_chunks.append(cdata)
        elif ctype == b"IEND":
            break
    if bit_depth != 8 or interlace != 0 or color_type not in (2, 6):
        return None
    bpp = 3 if color_type == 2 else 4
    stride = width * bpp
    raw = zlib.decompress(b"".join(idat_chunks))
    rows: list[bytearray] = []
    prev = bytearray(stride)
    offset = 0
    for _ in range(height):
        ftype = raw[offset]
        offset += 1
        cur = bytearray(raw[offset : offset + stride])
        offset += stride
        if ftype == 1:
            for i in range(bpp, stride):
                cur[i] = (cur[i] + cur[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                cur[i] = (cur[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                cur[i] = (cur[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                cur[i] = (cur[i] + pr) & 0xFF
        rows.append(cur)
        prev = cur

    bottom = 0
    for y in range(height - 1, -1, -1):
        row = rows[y]
        hit = False
        for x in range(0, width, 4):
            i = x * bpp
            if not _is_sentinel_pixel(row[i], row[i + 1], row[i + 2]):
                hit = True
                break
        if hit:
            bottom = y + 1
            break
    return (width, height, bottom or height)


def _crop_png_bottom(src_png: Path, dst_png: Path) -> tuple[tuple[int, int], tuple[int, int]]:
    """按哨兵色裁切 PNG 底部多余背景，返回 (raw_size, cropped_size)。"""
    try:
        from PIL import Image, ImageChops  # type: ignore[import-not-found]
    except ImportError:
        raw_bytes = src_png.read_bytes()
        info = _detect_content_height_stdlib(raw_bytes)
        if info is None:
            dst_png.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_png, dst_png)
            return ((0, 0), (0, 0))
        width, height, bottom = info
        dst_png.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_png, dst_png)
        sips = "/usr/bin/sips"
        if bottom < height and Path(sips).is_file():
            subprocess.run(
                [sips, "--cropOffset", "0", "0", "-c", str(bottom), str(width), str(dst_png)],
                capture_output=True,
                text=True,
                check=False,
            )
        return ((width, height), (width, bottom))

    with Image.open(src_png) as img:
        rgb = img.convert("RGB")
        raw_w, raw_h = rgb.size
        bg = Image.new("RGB", rgb.size, SENTINEL_RGB)
        diff = ImageChops.difference(rgb, bg)
        mask = diff.convert("L").point(lambda v: 255 if v > SENTINEL_TOLERANCE else 0)
        bbox = mask.getbbox()
        crop_h = bbox[3] if bbox else raw_h
        crop_h = max(1, min(raw_h, crop_h))
        cropped = rgb.crop((0, 0, raw_w, crop_h))
        dst_png.parent.mkdir(parents=True, exist_ok=True)
        cropped.save(dst_png, format="PNG", optimize=True)
        return ((raw_w, raw_h), (raw_w, crop_h))


def export_dingtalk_png(
    dingtalk_html: str,
    out_png: Path,
    *,
    browser_bin: str | None = None,
    width: int = 720,
    scale: int = 2,
    timeout_sec: int = 45,
) -> tuple[Path, tuple[int, int]]:
    """使用无头 Chromium 渲染 2x 钉钉摘要长图并按内容实际高度自动裁边。"""
    browser = _require_browser(browser_bin)
    out_png = Path(out_png)
    with tempfile.TemporaryDirectory(prefix="kb-report-dt-") as tmp:
        tdir = Path(tmp)
        html_file = tdir / "report-dingtalk.html"
        html_file.write_text(dingtalk_html, encoding="utf-8")

        final_size = (0, 0)
        for attempt, viewport_h in enumerate((3600, 7600)):
            raw_png = tdir / f"raw-{attempt}.png"
            cmd = [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--no-first-run",
                "--no-default-browser-check",
                "--hide-scrollbars",
                f"--force-device-scale-factor={scale}",
                f"--window-size={width},{viewport_h}",
                f"--screenshot={raw_png}",
                html_file.as_uri(),
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise ExportError(f"导出钉钉截图超时（>{timeout_sec}s）") from exc
            except OSError as exc:
                raise ExportError(f"启动浏览器失败：{exc}") from exc

            if proc.returncode != 0 or not raw_png.is_file():
                detail = (proc.stderr or proc.stdout or "").strip()[:400]
                raise ExportError(f"导出钉钉截图失败（rc={proc.returncode}）：{detail}")

            raw_size, cropped_size = _crop_png_bottom(raw_png, out_png)
            final_size = cropped_size
            if raw_size[1] == 0 or cropped_size[1] < raw_size[1] - 8:
                break

    return out_png, final_size


# =====================================================================
# 共享样式：商务权威风 A4 正式报告 CSS + 深色头图钉钉战报 CSS
# =====================================================================

_A4_CSS = """
    :root {
      color-scheme: light;
      --navy: #0f172a;
      --navy-soft: #1e293b;
      --kb-bg: #e7ecf2;
      --kb-bg-subtle: #f4f6f9;
      --kb-surface: #ffffff;
      --kb-surface-muted: #f8fafc;
      --kb-text-strong: #0f172a;
      --kb-text: #334155;
      --kb-text-sec: #5b6779;
      --kb-text-muted: #7b8798;
      --kb-border: #e2e8f0;
      --kb-border-strong: #cbd5e1;
      --kb-brand: #007cef;
      --kb-brand-soft: #eff6ff;
      --kb-brand-border: #bfdbfe;
      --kb-ok: #15803d;
      --kb-ok-bg: #f0fdf4;
      --kb-ok-border: #86efac;
      --kb-fail: #b91c1c;
      --kb-fail-bg: #fef2f2;
      --kb-fail-border: #fca5a5;
      --kb-block: #b45309;
      --kb-block-bg: #fffbeb;
      --kb-block-border: #fcd34d;
      --kb-notrun: #64748b;
      --kb-notrun-bg: #f1f5f9;
      --kb-notrun-border: #cbd5e1;
      --kb-font-sans: "PingFang SC", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
      --kb-font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    }

    @page {
      size: A4 portrait;
      margin: 14mm 14mm 15mm 14mm;
      @top-left {
        content: "KuaiBuddy 正式测试报告";
        font-family: "PingFang SC", -apple-system, sans-serif;
        font-size: 7.2pt;
        font-weight: 600;
        letter-spacing: 0.03em;
        color: #5b6779;
        border-bottom: 0.6pt solid #cbd5e1;
        padding-bottom: 1.8mm;
        margin-bottom: 3mm;
      }
      @top-center {
        content: "";
        border-bottom: 0.6pt solid #cbd5e1;
        padding-bottom: 1.8mm;
        margin-bottom: 3mm;
      }
      @top-right {
        content: "__KB_A4_HEADER_RIGHT__";
        font-family: "PingFang SC", -apple-system, sans-serif;
        font-size: 7.2pt;
        font-weight: 600;
        letter-spacing: 0.03em;
        color: #5b6779;
        border-bottom: 0.6pt solid #cbd5e1;
        padding-bottom: 1.8mm;
        margin-bottom: 3mm;
      }
      @bottom-left {
        content: "时间口径：北京时间 (+08:00) · 离线归档受控副本";
        font-family: "PingFang SC", -apple-system, sans-serif;
        font-size: 7.2pt;
        color: #7b8798;
        border-top: 0.6pt solid #cbd5e1;
        padding-top: 1.8mm;
      }
      @bottom-center {
        content: "";
        border-top: 0.6pt solid #cbd5e1;
        padding-top: 1.8mm;
      }
      @bottom-right {
        content: "第 " counter(page) " / " counter(pages) " 页";
        font-family: "PingFang SC", -apple-system, sans-serif;
        font-size: 7.2pt;
        color: #0f172a;
        font-weight: 700;
        border-top: 0.6pt solid #cbd5e1;
        padding-top: 1.8mm;
      }
    }

    *, *::before, *::after { box-sizing: border-box; }
    html, body {
      margin: 0;
      padding: 0;
      background: var(--kb-bg);
      color: var(--kb-text);
      font-family: var(--kb-font-sans);
      font-size: 8.8pt;
      line-height: 1.48;
      -webkit-print-color-adjust: exact;
      print-color-adjust: exact;
    }

    /* 屏幕预览控制条（打印自动隐藏） */
    .preview-toolbar {
      position: sticky;
      top: 0;
      z-index: 20;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 10px 20px;
      background: var(--navy);
      color: #f8fafc;
      font-size: 13px;
    }
    .preview-toolbar .btn-print {
      border: 0;
      border-radius: 5px;
      padding: 6px 14px;
      font: inherit;
      font-weight: 600;
      color: #ffffff;
      background: var(--kb-brand);
      cursor: pointer;
    }
    .preview-toolbar .btn-print:hover { background: #0062bf; }

    /* A4 白纸容器 */
    .a4-sheet {
      width: 210mm;
      min-height: 297mm;
      margin: 18px auto 32px;
      padding: 12mm 14mm 15mm;
      background: #ffffff;
      box-shadow: 0 12px 36px rgba(15, 23, 42, 0.16);
      border-radius: 2px;
    }

    .mono { font-family: var(--kb-font-mono); }
    .tabular { font-variant-numeric: tabular-nums; }
    .muted { color: var(--kb-text-sec); }
    .align-right { text-align: right; }
    .align-center { text-align: center; }

    /* 页顶双色权威饰带 */
    .masthead-bar {
      height: 3pt;
      width: 100%;
      background: linear-gradient(90deg, #0f172a 0%, #0f172a 68%, #007cef 68%, #007cef 100%);
      margin-bottom: 11px;
    }

    /* 正式受控文头 */
    .doc-header {
      padding-bottom: 10px;
      margin-bottom: 10px;
      display: flex;
      justify-content: space-between;
      align-items: flex-end;
      gap: 14px;
    }
    .doc-brand-row {
      display: flex;
      align-items: center;
      gap: 8px;
      color: var(--navy);
      margin-bottom: 5px;
    }
    .doc-brand-divider {
      width: 1px;
      height: 12px;
      background: var(--kb-border-strong);
    }
    .doc-kicker {
      font-size: 7.6pt;
      font-weight: 700;
      color: var(--kb-brand);
      letter-spacing: 0.08em;
      text-transform: uppercase;
    }
    .doc-title {
      margin: 0;
      font-size: 16.5pt;
      line-height: 1.24;
      font-weight: 800;
      color: var(--navy);
      letter-spacing: -0.015em;
    }
    .doc-subtitle {
      margin: 3px 0 0;
      font-size: 8.3pt;
      color: var(--kb-text-sec);
    }

    /* 双线正式定级印章 */
    .verdict-stamp {
      flex-shrink: 0;
      min-width: 96px;
      text-align: center;
      padding: 6px 12px;
      border: 1.4pt double #334155;
      background: #f8fafc;
      color: #334155;
    }
    .verdict-stamp.tone-ok { border-color: var(--kb-ok); background: var(--kb-ok-bg); color: var(--kb-ok); }
    .verdict-stamp.tone-fail { border-color: var(--kb-fail); background: var(--kb-fail-bg); color: var(--kb-fail); }
    .verdict-stamp.tone-block { border-color: var(--kb-block); background: var(--kb-block-bg); color: var(--kb-block); }
    .verdict-stamp.tone-brand { border-color: var(--kb-brand); background: var(--kb-brand-soft); color: var(--kb-brand); }
    .verdict-stamp-label {
      display: block;
      font-size: 6.6pt;
      font-weight: 700;
      letter-spacing: 0.14em;
      opacity: 0.85;
      border-bottom: 0.5pt solid currentColor;
      padding-bottom: 2px;
      margin-bottom: 2px;
    }
    .verdict-stamp-value {
      display: block;
      font-size: 11pt;
      font-weight: 800;
      letter-spacing: 0.02em;
    }

    /* 受控档案表（无左右外框，上下深线） */
    table.meta-table {
      width: 100%;
      border-collapse: collapse;
      margin-bottom: 12px;
      font-size: 7.7pt;
      table-layout: fixed;
      border-top: 1.1pt solid var(--navy);
      border-bottom: 1.1pt solid var(--navy);
    }
    table.meta-table th, table.meta-table td {
      border-bottom: 0.5pt solid var(--kb-border);
      padding: 4px 7px;
      vertical-align: middle;
      overflow-wrap: anywhere;
    }
    table.meta-table tr:last-child th, table.meta-table tr:last-child td { border-bottom: 0; }
    table.meta-table th {
      width: 13%;
      background: #f6f8fb;
      color: var(--kb-text-sec);
      font-weight: 700;
      text-align: left;
      letter-spacing: 0.02em;
    }
    table.meta-table td {
      width: 37%;
      color: var(--kb-text-strong);
      background: #ffffff;
    }

    /* 章节标题（编号角标 + 底部细线） */
    .a4-section { margin-top: 12px; }
    .a4-h2 {
      margin: 0 0 7px;
      padding-bottom: 4px;
      border-bottom: 1pt solid var(--kb-border-strong);
      font-size: 10.6pt;
      font-weight: 800;
      color: var(--navy);
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 8px;
      break-after: avoid;
      page-break-after: avoid;
    }
    .a4-h2-main { display: inline-flex; align-items: center; gap: 7px; }
    .a4-sec-num {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      font-family: var(--kb-font-mono);
      font-size: 7.8pt;
      font-weight: 800;
      line-height: 1;
      color: #ffffff;
      background: var(--navy);
      padding: 2.5px 5.5px;
      border-radius: 2px;
      letter-spacing: 0.04em;
    }
    .a4-h2-meta {
      font-size: 7.4pt;
      font-weight: 500;
      color: var(--kb-text-sec);
    }
    .a4-h3 {
      margin: 8px 0 4px;
      font-size: 8.8pt;
      font-weight: 700;
      color: var(--navy-soft);
      break-after: avoid;
      page-break-after: avoid;
    }
    .section-desc {
      margin: 0 0 5px;
      font-size: 7.8pt;
      color: var(--kb-text-sec);
    }

    /* 克制的商务状态胶囊 */
    .pill {
      display: inline-flex;
      align-items: center;
      padding: 0.5px 6px;
      border-radius: 3px;
      font-size: 7.1pt;
      font-weight: 700;
      border: 0.6pt solid var(--kb-notrun-border);
      background: var(--kb-notrun-bg);
      color: var(--kb-notrun);
      white-space: nowrap;
      line-height: 1.45;
    }
    .pill-ok { background: var(--kb-ok-bg); color: var(--kb-ok); border-color: var(--kb-ok-border); }
    .pill-fail { background: var(--kb-fail-bg); color: var(--kb-fail); border-color: var(--kb-fail-border); }
    .pill-block { background: var(--kb-block-bg); color: var(--kb-block); border-color: var(--kb-block-border); }
    .pill-brand { background: var(--kb-brand-soft); color: var(--kb-brand); border-color: var(--kb-brand-border); }
    .pill-neutral, .pill-notrun { background: var(--kb-notrun-bg); color: var(--kb-notrun); border-color: var(--kb-notrun-border); }

    /* 摘要定性条（左侧 3pt 竖线，无外框重感） */
    .summary-box {
      padding: 8px 11px;
      border-left: 3pt solid #334155;
      background: #f8fafc;
      margin-bottom: 8px;
      break-inside: avoid;
    }
    .summary-box.tone-ok { border-left-color: var(--kb-ok); background: #f4fbf6; }
    .summary-box.tone-fail { border-left-color: var(--kb-fail); background: #fef5f5; }
    .summary-box.tone-block { border-left-color: var(--kb-block); background: #fffbf0; }
    .summary-box.tone-brand { border-left-color: var(--kb-brand); background: #f4f8ff; }
    .summary-headline {
      margin: 0;
      font-size: 9.4pt;
      font-weight: 800;
      color: var(--navy);
    }
    .summary-list {
      margin: 4px 0 0;
      padding-left: 15px;
      font-size: 8pt;
      color: var(--kb-text);
    }
    .summary-list li { margin-bottom: 1.5px; overflow-wrap: anywhere; }
    .summary-rec {
      margin-top: 5px;
      padding-top: 4px;
      border-top: 0.5pt solid rgba(15, 23, 42, 0.12);
      font-size: 7.9pt;
      color: var(--navy-soft);
    }

    /* 一体化横通 KPI 统计带 */
    .kpi-strip {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      border-top: 0.9pt solid var(--navy);
      border-bottom: 0.9pt solid var(--kb-border-strong);
      background: #fbfcfd;
      margin-bottom: 7px;
      break-inside: avoid;
    }
    .kpi-strip.cols-2 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .kpi-strip.cols-3 { grid-template-columns: repeat(3, minmax(0, 1fr)); }
    .kpi-cell {
      padding: 7px 10px;
      border-right: 0.6pt solid var(--kb-border);
      min-width: 0;
    }
    .kpi-cell:last-child { border-right: 0; }
    .kpi-label {
      font-size: 6.9pt;
      font-weight: 700;
      color: var(--kb-text-sec);
      letter-spacing: 0.03em;
      text-transform: uppercase;
    }
    .kpi-value {
      font-size: 14.5pt;
      font-weight: 800;
      color: var(--navy);
      line-height: 1.22;
      margin: 2px 0 1px;
    }
    .kpi-value.tone-ok { color: var(--kb-ok); }
    .kpi-value.tone-fail { color: var(--kb-fail); }
    .kpi-value.tone-block { color: var(--kb-block); }
    .kpi-value.tone-brand { color: var(--kb-brand); }
    .kpi-sub { font-size: 7pt; color: var(--kb-text-muted); }

    /* 语义色分列四态统计 */
    .state-split {
      display: flex;
      align-items: baseline;
      gap: 7px;
      flex-wrap: wrap;
      margin: 3px 0 1px;
    }
    .state-chip { font-size: 7.4pt; color: var(--kb-text-sec); white-space: nowrap; }
    .state-chip strong { font-size: 12.5pt; font-weight: 800; margin-right: 2px; font-variant-numeric: tabular-nums; }
    .state-chip.ok strong { color: var(--kb-ok); }
    .state-chip.fail strong { color: var(--kb-fail); }
    .state-chip.block strong { color: var(--kb-block); }
    .state-chip.notrun strong { color: var(--kb-notrun); }

    /* 精致四态比例条 */
    .dist-bar-wrap { margin-bottom: 6px; break-inside: avoid; }
    .dist-bar {
      display: flex;
      height: 5.5px;
      border-radius: 999px;
      overflow: hidden;
      background: #e2e8f0;
    }
    .dist-seg.ok { background: #16a34a; }
    .dist-seg.fail { background: #dc2626; }
    .dist-seg.block { background: #d97706; }
    .dist-seg.notrun { background: #cbd5e1; }
    .dist-legend-line {
      display: flex;
      gap: 12px;
      margin-top: 3px;
      font-size: 7pt;
      color: var(--kb-text-sec);
    }
    .dot { display: inline-block; width: 6px; height: 6px; border-radius: 50%; margin-right: 3px; vertical-align: middle; }
    .dot.ok { background: #16a34a; }
    .dot.fail { background: #dc2626; }
    .dot.block { background: #d97706; }
    .dot.notrun { background: #94a3b8; }

    /* 紧凑印刷参数表（替代高耗纸圆角灰卡片） */
    table.kv-table {
      width: 100%;
      border-collapse: collapse;
      border-top: 0.9pt solid var(--navy);
      border-bottom: 0.9pt solid var(--navy);
      font-size: 7.7pt;
      table-layout: fixed;
      margin-bottom: 4px;
      break-inside: avoid;
    }
    table.kv-table th, table.kv-table td {
      border-bottom: 0.5pt solid var(--kb-border);
      padding: 4px 7px;
      vertical-align: top;
      overflow-wrap: anywhere;
    }
    table.kv-table tr:last-child th, table.kv-table tr:last-child td { border-bottom: 0; }
    table.kv-table th {
      width: 16%;
      background: #f6f8fb;
      color: var(--kb-text-sec);
      font-weight: 700;
      text-align: left;
    }
    table.kv-table td {
      width: 34%;
      color: var(--navy);
      background: #ffffff;
    }
    table.kv-table td.tone-brand { color: var(--kb-brand); font-weight: 700; }
    table.kv-table td.tone-ok { color: var(--kb-ok); font-weight: 700; }
    table.kv-table td.tone-fail { color: var(--kb-fail); font-weight: 700; }
    table.kv-table td.tone-block { color: var(--kb-block); font-weight: 700; }

    /* 权威印刷三线表（Booktabs Style，无竖线） */
    .table-wrapper { width: 100%; overflow: visible; margin-bottom: 6px; }
    table.kb-table, table.a4-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 7.6pt;
      line-height: 1.38;
      margin-bottom: 6px;
      border-top: 1.2pt solid var(--navy);
      border-bottom: 1pt solid var(--navy);
    }
    table.kb-table caption, table.a4-table caption { display: none; }
    table.kb-table thead, table.a4-table thead { display: table-header-group; }
    table.kb-table tr, table.a4-table tr { break-inside: avoid; page-break-inside: avoid; }
    table.kb-table th, table.kb-table td,
    table.a4-table th, table.a4-table td {
      border-bottom: 0.45pt solid var(--kb-border);
      padding: 4px 6px;
      text-align: left;
      vertical-align: top;
      overflow-wrap: anywhere;
      word-break: break-word;
    }
    table.kb-table tbody tr:last-child th, table.kb-table tbody tr:last-child td,
    table.a4-table tbody tr:last-child th, table.a4-table tbody tr:last-child td { border-bottom: 0; }
    table.kb-table thead th, table.a4-table thead th {
      background: #f4f6f9;
      color: var(--navy);
      font-weight: 700;
      font-size: 7.3pt;
      white-space: nowrap;
      border-bottom: 0.8pt solid #94a3b8;
    }
    table.kb-table tbody th, table.a4-table tbody th {
      font-weight: 700;
      color: var(--navy);
      background: #ffffff;
    }
    table.kb-table tr.row-ok td, table.kb-table tr.row-ok th,
    table.a4-table tr.row-ok td, table.a4-table tr.row-ok th { background: #fbfefc; }
    table.kb-table tr.row-fail td, table.kb-table tr.row-fail th,
    table.a4-table tr.row-fail td, table.a4-table tr.row-fail th { background: #fff7f7; }
    table.kb-table tr.row-fail th:first-child, table.a4-table tr.row-fail th:first-child { box-shadow: inset 2.5pt 0 0 #dc2626; }
    table.kb-table tr.row-block td, table.kb-table tr.row-block th,
    table.a4-table tr.row-block td, table.a4-table tr.row-block th { background: #fffcf3; }
    table.kb-table tr.row-block th:first-child, table.a4-table tr.row-block th:first-child { box-shadow: inset 2.5pt 0 0 #d97706; }

    .a4-table-keep { break-inside: avoid; page-break-inside: avoid; }

    /* 通用报告积木块印刷化精修 */
    .compare-grid, .cards-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 9px;
      margin-bottom: 5px;
    }
    .compare-card {
      border-top: 2pt solid #94a3b8;
      border-bottom: 0.6pt solid var(--kb-border-strong);
      border-left: 0.5pt solid var(--kb-border);
      border-right: 0.5pt solid var(--kb-border);
      padding: 7px 9px;
      background: #ffffff;
      break-inside: avoid;
    }
    .compare-card.is-highlight {
      border-top-color: var(--kb-brand);
      background: #f8fbff;
    }
    .info-card {
      border-left: 2.5pt solid #94a3b8;
      background: #f8fafc;
      padding: 6px 9px;
      break-inside: avoid;
    }
    .info-card.tone-ok { border-left-color: var(--kb-ok); background: #f6fcf8; }
    .info-card.tone-fail { border-left-color: var(--kb-fail); background: #fef7f7; }
    .info-card.tone-block { border-left-color: var(--kb-block); background: #fffcf2; }
    .info-card.tone-brand { border-left-color: var(--kb-brand); background: #f5f9ff; }
    .compare-head, .info-card-head {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      gap: 6px;
      margin-bottom: 4px;
    }
    .compare-title, .info-card-title { margin: 0; font-size: 8.6pt; font-weight: 700; color: var(--navy); }
    .info-card-tag {
      font-family: var(--kb-font-mono);
      font-size: 6.4pt;
      font-weight: 700;
      letter-spacing: 0.08em;
      color: var(--kb-text-muted);
      text-transform: uppercase;
    }
    .compare-metrics { border-top: 0.5pt solid var(--kb-border); border-bottom: 0.5pt solid var(--kb-border); padding: 3.5px 0; margin-bottom: 4px; }
    .compare-metric-row { display: flex; justify-content: space-between; font-size: 7.7pt; padding: 1px 0; }
    .compare-metric-label { color: var(--kb-text-sec); }
    .compare-metric-val { font-weight: 700; color: var(--navy); }

    .bar-list { display: grid; gap: 6px; padding: 2px 0; }
    .bar-row { break-inside: avoid; }
    .bar-meta { display: flex; justify-content: space-between; font-size: 7.9pt; margin-bottom: 2px; }
    .bar-label { font-weight: 700; color: var(--navy); }
    .bar-val { font-weight: 800; color: var(--navy); }
    .bar-track { height: 6px; border-radius: 999px; background: #e8edf3; overflow: hidden; }
    .bar-fill { height: 100%; border-radius: 999px; background: var(--kb-brand); }
    .bar-fill.tone-ok { background: #16a34a; }
    .bar-fill.tone-fail { background: #dc2626; }
    .bar-fill.tone-block { background: #d97706; }
    .bar-fill.tone-neutral, .bar-fill.tone-notrun { background: #64748b; }
    .bar-note { font-size: 7pt; color: var(--kb-text-muted); margin-top: 1.5px; }

    .timeline { list-style: none; margin: 2px 0 0 4px; padding: 0 0 0 13px; border-left: 1.2pt solid #cbd5e1; display: grid; gap: 7px; }
    .timeline-item { position: relative; break-inside: avoid; }
    .timeline-item::before {
      content: "";
      position: absolute;
      left: -17.2px;
      top: 4px;
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--kb-brand);
      border: 1.5px solid #ffffff;
      box-shadow: 0 0 0 0.7pt #94a3b8;
    }
    .timeline-item.tone-ok::before { background: #16a34a; box-shadow: 0 0 0 0.7pt #86efac; }
    .timeline-item.tone-fail::before { background: #dc2626; box-shadow: 0 0 0 0.7pt #fca5a5; }
    .timeline-item.tone-block::before { background: #d97706; box-shadow: 0 0 0 0.7pt #fcd34d; }
    .timeline-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: 8pt; }
    .timeline-time { font-size: 7.2pt; color: var(--kb-text-muted); }
    .timeline-title { font-weight: 700; color: var(--navy); }
    .timeline-detail { font-size: 7.8pt; color: var(--kb-text); margin-top: 2px; white-space: pre-wrap; overflow-wrap: anywhere; }
    details.kb-details summary {
      font-family: var(--kb-font-mono);
      font-size: 6.9pt;
      font-weight: 600;
      color: var(--kb-text-sec);
      list-style: none;
      margin-top: 3px;
    }
    pre.kb-code {
      margin: 2px 0 0;
      padding: 4.5px 8px;
      border-left: 2pt solid var(--kb-border-strong);
      background: #f4f6f9;
      color: var(--navy);
      font-family: var(--kb-font-mono);
      font-size: 7pt;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
    }

    .callout {
      padding: 7px 10px;
      border-left: 3pt solid #64748b;
      background: #f8fafc;
      font-size: 7.9pt;
      break-inside: avoid;
    }
    .callout-ok { border-left-color: var(--kb-ok); background: #f4fbf6; }
    .callout-warn, .callout-block { border-left-color: var(--kb-block); background: #fffbf0; }
    .callout-fail { border-left-color: var(--kb-fail); background: #fef5f5; }
    .callout-brand, .callout-info { border-left-color: var(--kb-brand); background: #f4f8ff; }
    .callout-title { font-weight: 800; color: var(--navy); margin-bottom: 2px; }

    .fact-list { margin: 0; padding-left: 14px; font-size: 7.8pt; display: grid; gap: 2px; }
    .fact-list li { overflow-wrap: anywhere; }
    .fact-lead { font-weight: 700; color: var(--navy); }

    /* 用例分步核验小节（清爽无厚框 + 禁止跨页劈裂） */
    .case-block {
      border-top: 0.9pt solid #cbd5e1;
      border-left: 2.8pt solid #94a3b8;
      padding: 5px 0 2px 9px;
      margin-bottom: 9px;
      break-inside: avoid;
      page-break-inside: avoid;
    }
    .case-block.tone-ok { border-left-color: #16a34a; }
    .case-block.tone-fail { border-left-color: #dc2626; }
    .case-block.tone-block { border-left-color: #d97706; }
    .case-block-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin-bottom: 2px;
    }
    .case-block-title { font-size: 8.6pt; font-weight: 800; color: var(--navy); }
    .case-block-meta { font-size: 7.2pt; color: var(--kb-text-sec); margin-bottom: 3px; }
    .case-block-summary { font-size: 7.8pt; margin: 0 0 4px; color: var(--kb-text); }
    .case-block table.a4-table { margin-bottom: 2px; font-size: 7.2pt; border-top-width: 0.8pt; border-bottom-width: 0.8pt; }
    .case-block table.a4-table th, .case-block table.a4-table td { padding: 3px 5px; }

    /* 文末正式评审意见与签核栏 */
    .sign-section {
      margin-top: 12px;
      break-inside: avoid;
      page-break-inside: avoid;
    }
    .sign-opinion-bar {
      padding: 6px 9px;
      background: #f6f8fb;
      border-top: 1pt solid var(--navy);
      border-bottom: 0.6pt solid var(--kb-border-strong);
      font-size: 7.8pt;
      color: var(--navy);
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
    }
    table.sign-table {
      width: 100%;
      border-collapse: collapse;
      border-bottom: 1pt solid var(--navy);
      font-size: 7.6pt;
      break-inside: avoid;
    }
    table.sign-table th, table.sign-table td {
      border-right: 0.5pt solid var(--kb-border);
      padding: 5px 8px;
      text-align: left;
      width: 33.33%;
    }
    table.sign-table th:last-child, table.sign-table td:last-child { border-right: 0; }
    table.sign-table th {
      background: #fbfcfd;
      color: var(--kb-text-sec);
      font-weight: 700;
      border-bottom: 0.5pt solid var(--kb-border);
    }
    table.sign-table td {
      height: 34px;
      vertical-align: bottom;
      color: var(--kb-text-muted);
    }

    .doc-footer-note {
      margin-top: 10px;
      padding-top: 5px;
      border-top: 0.5pt solid var(--kb-border);
      font-size: 7pt;
      color: var(--kb-text-muted);
      display: flex;
      justify-content: space-between;
      gap: 8px;
    }

    @media print {
      html, body { background: #ffffff !important; }
      .preview-toolbar { display: none !important; }
      .a4-sheet {
        width: auto;
        min-height: 0;
        margin: 0;
        padding: 0;
        box-shadow: none;
        border-radius: 0;
      }
      .case-block { break-inside: avoid; page-break-inside: avoid; }
      .sign-section { break-inside: avoid; page-break-inside: avoid; }
    }
"""

_DINGTALK_CSS = """
    *, *::before, *::after { box-sizing: border-box; }
    html, body {
      margin: 0;
      padding: 0;
      background: __KB_DT_BG__;
      color: #334155;
      font-family: "PingFang SC", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
      font-size: 13.5px;
      line-height: 1.48;
      -webkit-font-smoothing: antialiased;
    }
    #dt-capture {
      width: 720px;
      margin: __KB_DT_MARGIN__;
      padding: 18px;
      background: linear-gradient(180deg, #eaeff5 0%, #dfe7f0 100%);
    }
    .dt-card {
      background: #ffffff;
      border: 1px solid #d4dde8;
      border-radius: 18px;
      overflow: hidden;
      box-shadow: 0 10px 28px rgba(15, 23, 42, 0.12);
    }

    /* 顶部语义色饰边 */
    .dt-accent-bar { height: 4px; width: 100%; background: #38bdf8; }
    .dt-accent-bar.tone-ok { background: linear-gradient(90deg, #16a34a 0%, #22c55e 100%); }
    .dt-accent-bar.tone-fail { background: linear-gradient(90deg, #dc2626 0%, #ef4444 100%); }
    .dt-accent-bar.tone-block { background: linear-gradient(90deg, #d97706 0%, #f59e0b 100%); }
    .dt-accent-bar.tone-brand { background: linear-gradient(90deg, #007cef 0%, #38bdf8 100%); }
    .dt-accent-bar.tone-neutral { background: linear-gradient(90deg, #475569 0%, #94a3b8 100%); }

    /* 深色商务品牌头图 */
    .dt-hero {
      position: relative;
      padding: 17px 22px 18px;
      background:
        radial-gradient(circle at 92% 10%, rgba(0, 124, 239, 0.34) 0%, rgba(0, 124, 239, 0) 50%),
        linear-gradient(135deg, #0b1628 0%, #132645 58%, #183663 100%);
      color: #f8fafc;
      display: grid;
      gap: 13px;
    }
    .dt-hero-top {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
    }
    .dt-brand {
      display: flex;
      align-items: center;
      gap: 9px;
      color: #ffffff;
      min-width: 0;
    }
    .dt-divider { width: 1px; height: 13px; background: rgba(255, 255, 255, 0.28); }
    .dt-kind { font-size: 12px; font-weight: 700; color: rgba(241, 245, 249, 0.92); letter-spacing: 0.05em; white-space: nowrap; }
    .dt-hero-badges { display: flex; flex-wrap: wrap; gap: 6px; justify-content: flex-end; }
    .dt-hpill {
      display: inline-flex;
      align-items: center;
      padding: 2px 9px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 600;
      color: #e2e8f0;
      background: rgba(255, 255, 255, 0.12);
      border: 1px solid rgba(255, 255, 255, 0.22);
      white-space: nowrap;
    }

    .dt-hero-title-row {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 14px;
    }
    .dt-title { margin: 0; font-size: 21px; font-weight: 800; color: #ffffff; line-height: 1.28; letter-spacing: -0.01em; }
    .dt-sub { margin: 5px 0 0; font-size: 12px; color: #cbd5e1; }

    /* 高对比结论大徽章 */
    .dt-verdict-badge {
      flex-shrink: 0;
      display: inline-flex;
      align-items: center;
      padding: 5px 13px;
      border-radius: 999px;
      font-size: 13px;
      font-weight: 800;
      white-space: nowrap;
      box-shadow: 0 2px 8px rgba(0, 0, 0, 0.22);
    }
    .dt-verdict-badge.tone-ok { background: #16a34a; color: #ffffff; }
    .dt-verdict-badge.tone-fail { background: #dc2626; color: #ffffff; }
    .dt-verdict-badge.tone-block { background: #f59e0b; color: #0f172a; }
    .dt-verdict-badge.tone-brand { background: #007cef; color: #ffffff; }
    .dt-verdict-badge.tone-neutral, .dt-verdict-badge.tone-notrun { background: #e2e8f0; color: #1e293b; }

    /* 嵌入头图的半透明结论框 */
    .dt-hero-summary {
      padding: 11px 14px;
      border-radius: 10px;
      background: rgba(255, 255, 255, 0.08);
      border: 1px solid rgba(255, 255, 255, 0.16);
    }
    .dt-headline { margin: 0; font-size: 14px; font-weight: 700; color: #ffffff; line-height: 1.45; }
    .dt-rec { margin: 5px 0 0; font-size: 12px; color: #cbd5e1; line-height: 1.45; }
    .dt-rec strong { color: #f8fafc; }

    .dt-body { padding: 17px 22px 16px; display: grid; gap: 15px; }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }
    .tabular { font-variant-numeric: tabular-nums; }

    /* 正文状态胶囊 */
    .pill {
      display: inline-flex;
      align-items: center;
      padding: 2px 9px;
      border-radius: 999px;
      font-size: 11.2px;
      font-weight: 700;
      border: 1px solid #cbd5e1;
      background: #f1f5f9;
      color: #475569;
      white-space: nowrap;
      line-height: 1.4;
    }
    .pill-ok { background: #ecfdf3; color: #15803d; border-color: #bbf7d0; }
    .pill-fail { background: #fef2f2; color: #b91c1c; border-color: #fecaca; }
    .pill-block { background: #fffbeb; color: #b45309; border-color: #fcd34d; }
    .pill-brand { background: #eff6ff; color: #007cef; border-color: #bfdbfe; }
    .pill-neutral, .pill-notrun { background: #f1f5f9; color: #64748b; border-color: #cbd5e1; }

    /* 左环右阵战报仪表区（KB-SUITE-001） */
    .dt-gauge-panel {
      display: grid;
      grid-template-columns: auto minmax(0, 1fr);
      gap: 16px;
      align-items: center;
      padding: 13px 15px;
      border-radius: 12px;
      background: #f8fafc;
      border: 1px solid #e2e8f0;
    }
    .dt-ring-box {
      display: flex;
      align-items: center;
      justify-content: center;
      padding-right: 14px;
      border-right: 1px solid #e2e8f0;
    }
    .dt-ring-svg { display: block; }
    .dt-stats-side { display: grid; gap: 10px; min-width: 0; }
    .dt-state-grid {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 8px;
    }
    .dt-state-tile {
      padding: 7px 9px;
      border-radius: 8px;
      background: #ffffff;
      border: 1px solid #e2e8f0;
      text-align: center;
    }
    .dt-state-num {
      font-size: 20px;
      font-weight: 800;
      line-height: 1.15;
      color: #0f172a;
      font-variant-numeric: tabular-nums;
    }
    .dt-state-tile.ok .dt-state-num { color: #15803d; }
    .dt-state-tile.fail .dt-state-num { color: #b91c1c; }
    .dt-state-tile.block .dt-state-num { color: #b45309; }
    .dt-state-tile.notrun .dt-state-num { color: #64748b; }
    .dt-state-lbl { font-size: 11px; color: #64748b; margin-top: 2px; font-weight: 600; }

    .dt-meta-chips {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      align-items: center;
    }
    .dt-chip {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 3px 8px;
      border-radius: 6px;
      background: #ffffff;
      border: 1px solid #e2e8f0;
      font-size: 11.5px;
      color: #334155;
      white-space: nowrap;
    }
    .dt-chip strong { color: #0f172a; font-weight: 700; }
    .dt-chip.ok { background: #f0fdf4; border-color: #bbf7d0; color: #15803d; }
    .dt-chip.fail { background: #fef2f2; border-color: #fecaca; color: #b91c1c; }
    .dt-chip.block { background: #fffbeb; border-color: #fcd34d; color: #b45309; }

    /* 通用报告无顶线指标格 */
    .dt-kpis { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 9px; }
    .dt-kpi {
      border: 1px solid #e2e8f0;
      border-radius: 10px;
      padding: 10px 12px;
      background: #f8fafc;
      min-width: 0;
    }
    .dt-kpi-head { display: flex; align-items: center; gap: 6px; font-size: 11.2px; color: #64748b; font-weight: 600; }
    .dt-kpi-dot { width: 7px; height: 7px; border-radius: 50%; background: #007cef; flex-shrink: 0; }
    .dt-kpi.tone-ok .dt-kpi-dot { background: #16a34a; }
    .dt-kpi.tone-fail .dt-kpi-dot { background: #dc2626; }
    .dt-kpi.tone-block .dt-kpi-dot { background: #d97706; }
    .dt-kpi.tone-neutral .dt-kpi-dot, .dt-kpi.tone-notrun .dt-kpi-dot { background: #64748b; }
    .dt-kpi-val { font-size: 21px; font-weight: 800; color: #0f172a; line-height: 1.2; margin: 4px 0 2px; white-space: nowrap; }
    .dt-kpi.tone-ok .dt-kpi-val { color: #15803d; }
    .dt-kpi.tone-fail .dt-kpi-val { color: #b91c1c; }
    .dt-kpi.tone-block .dt-kpi-val { color: #b45309; }
    .dt-kpi.tone-brand .dt-kpi-val { color: #007cef; }
    .dt-kpi-sub { font-size: 11px; color: #64748b; overflow-wrap: anywhere; }

    .dist-bar { display: flex; height: 8px; border-radius: 999px; overflow: hidden; background: #e2e8f0; }
    .dist-seg.ok { background: #16a34a; }
    .dist-seg.fail { background: #dc2626; }
    .dist-seg.block { background: #d97706; }
    .dist-seg.notrun { background: #cbd5e1; }

    .dt-sec-title {
      margin: 0 0 8px;
      font-size: 13px;
      font-weight: 800;
      color: #0f172a;
      display: flex;
      align-items: center;
      gap: 7px;
    }
    .dt-sec-title::before {
      content: "";
      width: 3px;
      height: 13px;
      border-radius: 2px;
      background: #0f172a;
      display: inline-block;
    }

    /* 左侧 4px 实色告警竖条 */
    .dt-alerts { display: grid; gap: 7px; }
    .dt-alert {
      display: flex;
      align-items: flex-start;
      gap: 9px;
      padding: 9px 12px;
      border-radius: 8px;
      font-size: 12.2px;
      line-height: 1.45;
      border: 1px solid #fecaca;
      border-left: 4px solid #dc2626;
      background: #fff8f8;
      color: #334155;
      overflow-wrap: anywhere;
    }
    .dt-alert.block { border-color: #fde68a; border-left-color: #d97706; background: #fffdf5; }
    .dt-alert-tag {
      flex-shrink: 0;
      padding: 1px 6px;
      border-radius: 4px;
      font-size: 10.5px;
      font-weight: 800;
      color: #ffffff;
      background: #dc2626;
      margin-top: 1px;
    }
    .dt-alert.block .dt-alert-tag { background: #d97706; }
    .dt-alert-text strong { color: #0f172a; }

    /* 现代轻盈明细表（无竖线） */
    .dt-table-wrap {
      border: 1px solid #e2e8f0;
      border-radius: 10px;
      overflow: hidden;
      background: #ffffff;
    }
    .dt-table { width: 100%; border-collapse: collapse; font-size: 12.2px; }
    .dt-table thead th {
      background: #f4f6f9;
      color: #475569;
      font-size: 11px;
      font-weight: 700;
      text-align: left;
      padding: 8px 11px;
      border-bottom: 1px solid #cbd5e1;
      white-space: nowrap;
    }
    .dt-table tbody td, .dt-table tbody th {
      padding: 8px 11px;
      border-bottom: 1px solid #eef2f6;
      text-align: left;
      vertical-align: middle;
      overflow-wrap: anywhere;
    }
    .dt-table tbody tr:last-child td, .dt-table tbody tr:last-child th { border-bottom: 0; }
    .dt-table tbody tr.row-fail td, .dt-table tbody tr.row-fail th { background: #fff8f8; }
    .dt-table tbody tr.row-fail th:first-child { box-shadow: inset 3px 0 0 #dc2626; }
    .dt-table tbody tr.row-block td, .dt-table tbody tr.row-block th { background: #fffdf5; }
    .dt-table tbody tr.row-block th:first-child { box-shadow: inset 3px 0 0 #d97706; }

    .dt-bar-list { display: grid; gap: 9px; }
    .dt-bar-meta { display: flex; justify-content: space-between; font-size: 12px; margin-bottom: 3px; color: #0f172a; }
    .dt-bar-track { height: 7.5px; border-radius: 999px; background: #e8edf3; overflow: hidden; }
    .dt-bar-fill { height: 100%; border-radius: 999px; background: #007cef; }
    .dt-bar-fill.tone-ok { background: #16a34a; }
    .dt-bar-fill.tone-fail { background: #dc2626; }
    .dt-bar-fill.tone-block { background: #d97706; }

    .dt-note-line {
      font-size: 11.6px;
      color: #64748b;
      background: #f8fafc;
      border: 1px dashed #cbd5e1;
      border-radius: 8px;
      padding: 7px 11px;
    }
    .dt-footer {
      padding: 11px 22px 13px;
      background: #f4f6f9;
      border-top: 1px solid #e2e8f0;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 6px 12px;
      font-size: 11px;
      color: #64748b;
    }
    .dt-footer strong { color: #0f172a; }
"""


def _wrap_a4_html(title: str, header_right: str, body_html: str) -> str:
    css = _A4_CSS.replace("__KB_A4_HEADER_RIGHT__", _esc(header_right).replace('"', "'"))
    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n<head>\n'
        '  <meta charset="UTF-8" />\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
        '  <meta name="color-scheme" content="light" />\n'
        f"  <title>{_esc(title)}</title>\n"
        f"  <style>{css}</style>\n"
        "</head>\n<body>\n"
        '  <div class="preview-toolbar">\n'
        f"    <span><strong>A4 正式测试报告预览</strong> · {_esc(header_right)}</span>\n"
        '    <button type="button" class="btn-print" onclick="window.print()">打印 / 另存为 A4 PDF</button>\n'
        "  </div>\n"
        '  <article class="a4-sheet">\n'
        f"{body_html}\n"
        "  </article>\n"
        "</body>\n</html>\n"
    )


def _wrap_dingtalk_html(title: str, card_html: str, *, standalone_preview: bool = False) -> str:
    bg = "#e4ebf3" if standalone_preview else f"rgb({SENTINEL_RGB[0]}, {SENTINEL_RGB[1]}, {SENTINEL_RGB[2]})"
    margin = "18px auto" if standalone_preview else "0"
    css = _DINGTALK_CSS.replace("__KB_DT_BG__", bg).replace("__KB_DT_MARGIN__", margin)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n<head>\n'
        '  <meta charset="UTF-8" />\n'
        '  <meta name="viewport" content="width=720, initial-scale=1.0" />\n'
        '  <meta name="color-scheme" content="light" />\n'
        f"  <title>{_esc(title)}</title>\n"
        f"  <style>{css}</style>\n"
        "</head>\n<body>\n"
        '  <div id="dt-capture">\n'
        f"{card_html}\n"
        "  </div>\n"
        "</body>\n</html>\n"
    )


# =====================================================================
# 共享印刷积木辅助：签核栏 & 紧凑双列参数表
# =====================================================================


def _render_sign_section(sec_num: int | None = None, *, title: str = "评审意见与签核") -> str:
    heading = _render_sec_heading(sec_num, title, "SIGN-OFF") if sec_num is not None else (
        f'<h2 class="a4-h2"><span class="a4-h2-main"><span>{_esc(title)}</span></span>'
        '<span class="a4-h2-meta">SIGN-OFF</span></h2>'
    )
    return (
        '<section class="sign-section">'
        f"{heading}"
        '<div class="sign-opinion-bar">'
        '<span><strong>评审意见：</strong>　□ 同意放行　　□ 有条件放行（附跟进单）　　□ 退回整改复测</span>'
        '<span class="muted">备注：____________________</span>'
        '</div>'
        '<table class="sign-table" aria-label="评审签核栏">'
        '<thead><tr><th>测试执行 / 报告编制</th><th>测试复核 / 质量门禁</th><th>研发 / 业务确认</th></tr></thead>'
        '<tbody><tr><td>签名 / 日期：____________</td><td>签名 / 日期：____________</td><td>签名 / 日期：____________</td></tr></tbody>'
        '</table></section>'
    )


def _render_kv_table(items: list[dict[str, Any]], rr_mod=None) -> str:
    """将键值对列表渲染为紧凑双列印刷参数表（2 对/行）。"""
    rows: list[str] = []
    for i in range(0, len(items), 2):
        pair = items[i : i + 2]
        cells: list[str] = []
        for it in pair:
            label = it.get("label", "")
            val = it.get("value", "")
            cls_list: list[str] = []
            if it.get("mono"):
                cls_list.append("mono")
            if it.get("tabular"):
                cls_list.append("tabular")
            if it.get("tone") and rr_mod is not None:
                cls_list.append(f"tone-{rr_mod._norm_tone(it['tone'], '')}")
            cls_attr = f' class="{" ".join(cls_list)}"' if cls_list else ""
            cells.append(f'<th>{_esc(label)}</th><td{cls_attr}>{_esc(val)}</td>')
        if len(pair) == 1:
            cells.append('<th></th><td></td>')
        rows.append(f'<tr>{"".join(cells)}</tr>')
    return f'<table class="kv-table"><tbody>{"".join(rows)}</tbody></table>'


# =====================================================================
# 通用报告（kb-generic-report.v1）A4 与钉钉双格式渲染
# =====================================================================


def render_generic_a4_html(payload: dict[str, Any], *, allow_internal: bool = False) -> str:
    """将 kb-generic-report.v1 渲染为商务权威风 A4 纸正式测试报告 HTML。"""
    rr = _load_render_report()
    errors = rr.validate_payload(payload, allow_internal=allow_internal)
    if errors:
        raise ValueError("\n".join(errors))

    meta = payload["meta"]
    summary = payload.get("summary") or {}
    kpis = payload.get("kpis") or []
    sections = payload.get("sections") or []
    env_label, _ = ENV_DISPLAY_MAP.get(meta["env"], (meta["env"], "brand"))
    st_default_label, st_tone = STATUS_LABEL_MAP.get(meta["status"], (meta["status"], "neutral"))
    st_label = meta.get("statusLabel") or st_default_label
    brand_svg = _extract_brand_svg()

    meta_rows = (
        f'<tr><th>报告类型</th><td>{_esc(meta["reportType"])}</td>'
        f'<th>目标环境</th><td>{_esc(env_label)}</td></tr>'
        f'<tr><th>任务标识</th><td class="mono">{_esc(meta.get("taskId") or "无（单次请求）")}</td>'
        f'<th>生成时间</th><td class="mono tabular">{_esc(meta.get("generatedAt") or "未标注")}</td></tr>'
        f'<tr><th>Run ID</th><td class="mono">{_esc(meta.get("runId") or "—")}</td>'
        f'<th>结论定级</th><td>{_pill(st_label, st_tone)}</td></tr>'
    )

    highlights_html = ""
    if summary.get("highlights"):
        highlights_html = (
            '<ul class="summary-list">'
            + "".join(f"<li>{_esc(item)}</li>" for item in summary["highlights"])
            + "</ul>"
        )
    rec_html = (
        f'<div class="summary-rec"><strong>结论与建议：</strong>{_esc(summary["recommendation"])}</div>'
        if summary.get("recommendation")
        else ""
    )

    kpi_html = ""
    if kpis:
        n_cols = 2 if len(kpis) == 2 else (3 if len(kpis) == 3 else 4)
        strip_cls = f"kpi-strip cols-{n_cols}" if n_cols != 4 else "kpi-strip"
        cells = []
        for kpi in kpis[:4]:
            tone = rr._norm_tone(kpi.get("tone"), "brand")
            sub = f'<div class="kpi-sub">{_esc(kpi["sub"])}</div>' if kpi.get("sub") else ""
            cells.append(
                f'<div class="kpi-cell">'
                f'<div class="kpi-label">{_esc(kpi["label"])}</div>'
                f'<div class="kpi-value tabular tone-{tone}">{_esc(kpi["value"])}</div>{sub}</div>'
            )
        kpi_html = f'<div class="{strip_cls}">{"".join(cells)}</div>'

    parts = [
        '<div class="masthead-bar"></div>',
        '<header class="doc-header">',
        '<div>',
        f'<div class="doc-brand-row">{brand_svg}<span class="doc-brand-divider"></span>'
        f'<span class="doc-kicker">正式测试报告 · {_esc(meta["reportType"])}</span></div>',
        f'<h1 class="doc-title">{_esc(meta["title"])}</h1>',
        f'<p class="doc-subtitle">{_esc(meta["subtitle"])}</p>' if meta.get("subtitle") else "",
        '</div>',
        f'<div class="verdict-stamp tone-{st_tone}">'
        '<span class="verdict-stamp-label">总体结论</span>'
        f'<span class="verdict-stamp-value">{_esc(st_label)}</span>'
        '</div>',
        '</header>',
        f'<table class="meta-table">{meta_rows}</table>',
        '<section class="a4-section">',
        _render_sec_heading(1, "执行结论与关键指标"),
        f'<div class="summary-box tone-{st_tone}">'
        f'<p class="summary-headline">{_esc(summary.get("headline") or meta["title"])}</p>'
        f'{highlights_html}{rec_html}</div>',
        kpi_html,
        '</section>',
    ]

    for idx, sec in enumerate(sections, 1):
        sec_num = idx + 1
        badge_html = ""
        badge = sec.get("badge")
        if isinstance(badge, dict) and badge.get("text"):
            badge_html = _pill(badge["text"], rr._norm_tone(badge.get("tone"), "neutral"))
        elif isinstance(badge, str) and badge.strip():
            badge_html = _pill(badge, "neutral")
        desc_html = f'<p class="section-desc">{_esc(sec["desc"])}</p>' if sec.get("desc") else ""

        if sec.get("type") == "kv_grid":
            content_html = _render_kv_table(list(sec.get("items") or []), rr_mod=rr)
        elif sec.get("type") == "cards":
            card_parts = ['<div class="cards-grid">']
            for item in sec.get("items") or []:
                if not isinstance(item, dict):
                    continue
                tone = rr._norm_tone(item.get("tone"), "neutral")
                tag_txt = _esc(item["badge"]) if item.get("badge") else ""
                summary_p = f'<p class="muted" style="margin:0 0 4px;font-size:7.8pt;">{_esc(item["summary"])}</p>' if item.get("summary") else ""
                bullets_ul = ""
                if item.get("bullets"):
                    bullets_ul = '<ul class="fact-list">' + "".join(f"<li>{_esc(b)}</li>" for b in item["bullets"]) + "</ul>"
                card_parts.append(
                    f'<div class="info-card tone-{tone}">'
                    f'<div class="info-card-head"><h3 class="info-card-title">{_esc(item.get("title", ""))}</h3>'
                    f'{f"<span class=\"info-card-tag\">{tag_txt}</span>" if tag_txt else ""}</div>'
                    f'{summary_p}{bullets_ul}</div>'
                )
            card_parts.append("</div>")
            content_html = "\n".join(card_parts)
        else:
            content_html = rr._render_section_content(sec, idx)
            content_html = content_html.replace('<details class="kb-details">', '<details class="kb-details" open>')

        parts.append(
            f'<section class="a4-section">'
            f'{_render_sec_heading(sec_num, sec["title"], badge_html)}'
            f'{desc_html}{content_html}</section>'
        )

    # 文末正式签核栏
    parts.append(_render_sign_section(len(sections) + 2, title="评审意见与签核"))

    footer_note = meta.get("footerNote") or "KuaiBuddy 统一测试报告规范 · 离线受控文档 · 北京时间 (+08:00)"
    parts.append(
        f'<footer class="doc-footer-note"><span>{_esc(footer_note)}</span>'
        f'<span class="mono">Schema: {rr.SCHEMA_VERSION}</span></footer>'
    )

    header_right = f"{meta['reportType']} · {meta['env'].upper()}"
    return _wrap_a4_html(f"{meta['title']} · A4 正式测试报告", header_right, "\n".join(p for p in parts if p))


def render_generic_dingtalk_html(
    payload: dict[str, Any],
    *,
    allow_internal: bool = False,
    standalone_preview: bool = False,
) -> str:
    """将 kb-generic-report.v1 渲染为深色品牌头图 + 高对比商务战报卡片 HTML。"""
    rr = _load_render_report()
    errors = rr.validate_payload(payload, allow_internal=allow_internal)
    if errors:
        raise ValueError("\n".join(errors))

    meta = payload["meta"]
    summary = payload.get("summary") or {}
    kpis = (payload.get("kpis") or [])[:4]
    sections = payload.get("sections") or []
    env_label, _ = ENV_DISPLAY_MAP.get(meta["env"], (meta["env"], "brand"))
    st_default_label, st_tone = STATUS_LABEL_MAP.get(meta["status"], (meta["status"], "neutral"))
    st_label = meta.get("statusLabel") or st_default_label
    brand_svg = _extract_brand_svg()

    # 提取警示/风险项（最多 4 条）
    alerts: list[tuple[str, str]] = []
    for sec in sections:
        if sec.get("type") == "callout" and rr._norm_tone(sec.get("tone"), "brand") in ("fail", "block"):
            kind = "fail" if rr._norm_tone(sec.get("tone"), "brand") == "fail" else "block"
            text = "：".join(p for p in (sec.get("heading"), sec.get("body")) if p)
            if text:
                alerts.append((kind, text))
        elif sec.get("type") == "table":
            for row in sec.get("rows") or []:
                if isinstance(row, dict) and rr._norm_tone(row.get("tone"), "") in ("fail", "block"):
                    kind = "fail" if rr._norm_tone(row.get("tone"), "") == "fail" else "block"
                    cells = row.get("cells") or []
                    name = cells[0].get("text", "") if cells and isinstance(cells[0], dict) else (cells[0] if cells else "")
                    note = cells[-1].get("text", "") if len(cells) > 1 and isinstance(cells[-1], dict) else (cells[-1] if len(cells) > 1 else "")
                    alerts.append((kind, f"{name}：{note}" if note else str(name)))
    alerts = alerts[:4]

    # 无顶彩线现代指标格
    kpi_cards = []
    if kpis:
        for kpi in kpis:
            tone = rr._norm_tone(kpi.get("tone"), "brand")
            sub = f'<div class="dt-kpi-sub">{_esc(kpi["sub"])}</div>' if kpi.get("sub") else ""
            kpi_cards.append(
                f'<div class="dt-kpi tone-{tone}">'
                f'<div class="dt-kpi-head"><span class="dt-kpi-dot"></span><span>{_esc(kpi["label"])}</span></div>'
                f'<div class="dt-kpi-val tabular">{_esc(kpi["value"])}</div>{sub}</div>'
            )
    else:
        kpi_cards.append(
            f'<div class="dt-kpi tone-{st_tone}">'
            '<div class="dt-kpi-head"><span class="dt-kpi-dot"></span><span>报告结论</span></div>'
            f'<div class="dt-kpi-val">{_esc(st_label)}</div></div>'
            '<div class="dt-kpi tone-brand">'
            '<div class="dt-kpi-head"><span class="dt-kpi-dot"></span><span>报告章节</span></div>'
            f'<div class="dt-kpi-val tabular">{len(sections)}</div></div>'
        )

    # 进度条摘要（取首个 bars 章节前 3 条）
    bars_html = ""
    for sec in sections:
        if sec.get("type") == "bars" and sec.get("items"):
            rows = []
            for item in sec["items"][:3]:
                if not isinstance(item, dict):
                    continue
                try:
                    pct = max(0.0, min(100.0, float(item.get("percent", 0))))
                except (TypeError, ValueError):
                    pct = 0.0
                tone = rr._norm_tone(item.get("tone"), "brand")
                rows.append(
                    f'<div><div class="dt-bar-meta"><strong>{_esc(item.get("label", ""))}</strong>'
                    f'<span class="tabular" style="font-weight:700;">{_esc(item.get("value", f"{pct:.1f}%"))}</span></div>'
                    f'<div class="dt-bar-track"><div class="dt-bar-fill tone-{tone}" style="width:{pct:.1f}%"></div></div></div>'
                )
            if rows:
                bars_html = f'<div><h3 class="dt-sec-title">{_esc(sec["title"])}</h3><div class="dt-bar-list">{"".join(rows)}</div></div>'
            break

    # 紧凑结果表（取首个 table 最多 6 行，否则回退摘要要点）
    detail_html = ""
    first_table = next((s for s in sections if s.get("type") == "table" and s.get("rows")), None)
    if first_table:
        raw_cols = first_table.get("columns") or []
        col_labels = [c["label"] if isinstance(c, dict) else str(c) for c in raw_cols[:4]]
        rows_all = first_table.get("rows") or []
        tbody_rows = []
        for row in rows_all[:6]:
            if isinstance(row, dict):
                rtone = rr._norm_tone(row.get("tone"), "")
                cells = row.get("cells") or []
            else:
                rtone = ""
                cells = row
            tr_cls = f' class="row-{rtone}"' if rtone in ("fail", "block") else ""
            tds = []
            for c_idx in range(len(col_labels)):
                cell = cells[c_idx] if c_idx < len(cells) else ""
                if isinstance(cell, dict):
                    if cell.get("pill") or cell.get("tone"):
                        inner = _pill(cell.get("text", ""), rr._norm_tone(cell.get("tone") or cell.get("pill"), "neutral"))
                    else:
                        inner = _esc(cell.get("text", ""))
                else:
                    inner = _esc(cell)
                tds.append(f'<th>{inner}</th>' if c_idx == 0 else f'<td>{inner}</td>')
            tbody_rows.append(f'<tr{tr_cls}>{"".join(tds)}</tr>')
        more_note = (
            f'<div class="dt-note-line" style="margin-top:6px;">其余 {len(rows_all) - 6} 条明细详见 A4 正式测试报告。</div>'
            if len(rows_all) > 6
            else ""
        )
        detail_html = (
            f'<div><h3 class="dt-sec-title">{_esc(first_table["title"])}</h3>'
            '<div class="dt-table-wrap"><table class="dt-table"><thead><tr>'
            + "".join(f"<th>{_esc(lbl)}</th>" for lbl in col_labels)
            + f'</tr></thead><tbody>{"".join(tbody_rows)}</tbody></table></div>{more_note}</div>'
        )
    elif summary.get("highlights"):
        lis = "".join(f"<li>{_esc(h)}</li>" for h in summary["highlights"][:4])
        detail_html = f'<div><h3 class="dt-sec-title">关键要点</h3><ul style="margin:0;padding-left:18px;font-size:12.5px;">{lis}</ul></div>'

    alerts_html = ""
    if alerts:
        items_html = "".join(
            f'<div class="dt-alert {kind}">'
            f'<span class="dt-alert-tag">{"失败" if kind == "fail" else "关注"}</span>'
            f'<span class="dt-alert-text">{_esc(txt)}</span></div>'
            for kind, txt in alerts
        )
        alerts_html = f'<div><h3 class="dt-sec-title">重点关注项</h3><div class="dt-alerts">{items_html}</div></div>'

    rec_html = f'<p class="dt-rec"><strong>建议：</strong>{_esc(summary["recommendation"])}</p>' if summary.get("recommendation") else ""
    time_text = meta.get("generatedAt") or "北京时间 (+08:00)"
    run_id = meta.get("runId") or meta.get("taskId") or "—"

    card = (
        '<div class="dt-card">'
        f'<div class="dt-accent-bar tone-{st_tone}"></div>'
        '<div class="dt-hero">'
        '<div class="dt-hero-top">'
        f'<div class="dt-brand">{brand_svg}<span class="dt-divider"></span><span class="dt-kind">测试执行战报</span></div>'
        f'<div class="dt-hero-badges"><span class="dt-hpill">{_esc(meta["reportType"])}</span><span class="dt-hpill">{_esc(env_label)}</span></div>'
        '</div>'
        '<div class="dt-hero-title-row">'
        f'<div><h1 class="dt-title">{_esc(meta["title"])}</h1>'
        f'{"<p class=\"dt-sub\">" + _esc(meta["subtitle"]) + "</p>" if meta.get("subtitle") else ""}'
        '</div>'
        f'<span class="dt-verdict-badge tone-{st_tone}">{_esc(st_label)}</span>'
        '</div>'
        f'<div class="dt-hero-summary"><p class="dt-headline">{_esc(summary.get("headline") or meta["title"])}</p>{rec_html}</div>'
        '</div>'
        '<div class="dt-body">'
        f'<div class="dt-kpis">{"".join(kpi_cards)}</div>'
        f'{alerts_html}'
        f'{detail_html}'
        f'{bars_html}'
        '</div>'
        '<div class="dt-footer">'
        f'<span>时间：<strong class="mono">{_esc(time_text)}</strong></span>'
        f'<span>标识：<strong class="mono">{_esc(run_id)}</strong></span>'
        '<span>完整证据详见 A4 报告</span>'
        '</div>'
        '</div>'
    )
    return _wrap_dingtalk_html(f"{meta['title']} · 钉钉执行简报", card, standalone_preview=standalone_preview)


# =====================================================================
# KB-SUITE-001 回归报告（kb-suite-001-report.v1）A4 与钉钉双格式渲染
# =====================================================================


def normalize_suite_model(report: dict[str, Any], catalog: dict[str, Any]) -> dict[str, Any]:
    """按单真源目录归一化 KB-SUITE-001 报告数据，口径对齐 kb-suite-001-report.html。"""
    meta = report.get("meta") or {}
    env_cfg = report.get("envConfig") or {}
    notes = report.get("notes") or {}
    raw_by_id = {c["id"]: c for c in (report.get("cases") or []) if isinstance(c, dict) and c.get("id")}

    domains = catalog.get("domains") or []
    cat_cases = catalog.get("cases") or []
    domain_by_id = {d["id"]: d for d in domains}

    merged_cases: list[dict[str, Any]] = []
    for cat_c in cat_cases:
        cid = cat_c["id"]
        rc = raw_by_id.get(cid)
        if rc:
            merged_cases.append(
                {
                    "id": cid,
                    "title": cat_c.get("title") or cid,
                    "shortLabel": cat_c.get("shortLabel") or cat_c.get("title") or cid,
                    "priority": cat_c.get("priority") or "",
                    "domainId": cat_c.get("domainId") or "",
                    "domainName": domain_by_id.get(cat_c.get("domainId", ""), {}).get("name", "未分类"),
                    "tags": list(cat_c.get("tags") or []),
                    "goal": cat_c.get("goal") or "",
                    "status": rc.get("status") or "not_run",
                    "summary": rc.get("summary") or "",
                    "durationMs": rc.get("durationMs"),
                    "metrics": rc.get("metrics") or {},
                    "threadIds": list(rc.get("threadIds") or []),
                    "runIds": list(rc.get("runIds") or []),
                    "cleanup": rc.get("cleanup") or {"status": "unknown", "note": "未记录"},
                    "steps": list(rc.get("steps") or []),
                    "calibrations": list(rc.get("calibrations") or []),
                    "evidencePaths": list(rc.get("evidencePaths") or []),
                }
            )
        else:
            merged_cases.append(
                {
                    "id": cid,
                    "title": cat_c.get("title") or cid,
                    "shortLabel": cat_c.get("shortLabel") or cat_c.get("title") or cid,
                    "priority": cat_c.get("priority") or "",
                    "domainId": cat_c.get("domainId") or "",
                    "domainName": domain_by_id.get(cat_c.get("domainId", ""), {}).get("name", "未分类"),
                    "tags": list(cat_c.get("tags") or []),
                    "goal": cat_c.get("goal") or "",
                    "status": "not_run",
                    "summary": "",
                    "durationMs": None,
                    "metrics": {},
                    "threadIds": [],
                    "runIds": [],
                    "cleanup": {"status": "not_needed", "note": "本次未执行"},
                    "steps": [],
                    "calibrations": [],
                    "evidencePaths": [],
                }
            )

    counts = {k: 0 for k in ("passed", "failed", "blocked", "not_run")}
    for c in merged_cases:
        st = c["status"] if c["status"] in counts else "not_run"
        counts[st] += 1

    total = len(merged_cases)
    executed = counts["passed"] + counts["failed"]
    pass_rate = (counts["passed"] / executed * 100.0) if executed > 0 else None
    cov_rate = ((counts["passed"] + counts["failed"] + counts["blocked"]) / total * 100.0) if total > 0 else 0.0

    cleanup_status = meta.get("cleanupStatus") or "unknown"
    cleanup_verified = cleanup_status in ("passed", "not_needed")
    is_demo = bool(report.get("isPlaceholderDemo"))

    if is_demo:
        verdict_label, verdict_tone = "结构演示数据", "neutral"
    elif counts["failed"] > 0:
        verdict_label, verdict_tone = "存在失败项", "fail"
    elif counts["blocked"] > 0:
        verdict_label, verdict_tone = "部分阻塞", "block"
    elif executed == 0:
        verdict_label, verdict_tone = "未执行", "notrun"
    elif counts["not_run"] > 0:
        verdict_label, verdict_tone = "局部通过", "ok" if cleanup_verified else "block"
    else:
        verdict_label, verdict_tone = ("全量通过", "ok") if cleanup_verified else ("清理待核实", "block")

    domain_stats = []
    for dom in domains:
        dom_cases = [c for c in merged_cases if c["domainId"] == dom["id"]]
        domain_stats.append(
            {
                "id": dom["id"],
                "name": dom["name"],
                "total": len(dom_cases),
                "executed": sum(1 for c in dom_cases if c["status"] in ("passed", "failed")),
                "passed": sum(1 for c in dom_cases if c["status"] == "passed"),
                "failed": sum(1 for c in dom_cases if c["status"] == "failed"),
                "blocked": sum(1 for c in dom_cases if c["status"] == "blocked"),
                "tagCount": len(dom.get("tags") or []),
            }
        )

    ai = report.get("aiSummary") if (cleanup_verified and not is_demo and counts["passed"] == total) else None
    if ai and ai.get("headline"):
        headline = ai["headline"]
        bullets: list[str] = []
        for sec in ai.get("sections") or []:
            for item in sec.get("items") or []:
                bullets.append(str(item))
        recommendation = ai.get("recommendation") or "回归功能检查通过，发版仍需按正式验收标准人工复核。"
    else:
        if counts["failed"] > 0:
            fail_ids = " / ".join(c["id"] for c in merged_cases if c["status"] == "failed")
            headline = f"共执行 {executed} 项：通过 {counts['passed']}、失败 {counts['failed']}（{fail_ids}）、阻塞 {counts['blocked']}、未执行 {counts['not_run']}。"
            recommendation = "存在失败项，暂不建议直接放行，请先排查失败用例并完成复测。"
        elif counts["blocked"] > 0:
            block_ids = " / ".join(c["id"] for c in merged_cases if c["status"] == "blocked")
            headline = f"共执行 {executed} 项：通过 {counts['passed']}、阻塞 {counts['blocked']}（{block_ids}）、未执行 {counts['not_run']}。"
            recommendation = "存在阻塞项，须解除依赖或人工复核确认后再做评审结论。"
        elif executed == 0:
            headline = f"测试集共 {total} 项用例，当前尚未执行。"
            recommendation = "请先执行目标用例并完成证据采集后重生成正式报告。"
        elif counts["not_run"] > 0:
            headline = f"局部执行 {executed}/{total} 项全部通过（通过率 100.0%），其余 {counts['not_run']} 项未执行。"
            recommendation = "未执行项不计入通过；如用于全量发版评审，请补测其余用例。"
        else:
            headline = f"全量 {total}/{total} 项用例全部通过（通过率 100.0%）。"
            recommendation = "回归功能检查通过，发版仍需按正式验收标准人工复核。"
        if not cleanup_verified:
            recommendation = f"数据清理状态为「{CLEANUP_LABEL_MAP.get(cleanup_status, cleanup_status)}」，请核查残留并复核基线。"
        if is_demo:
            recommendation = "本份报告为演示样例数据，仅供版式核对，不参与发版评审。"
        bullets = [
            f"实际耗时 {_fmt_duration(meta.get('durationMs'))}，积分消耗 {meta.get('pointsConsumed', '—')}，数据清理：{CLEANUP_LABEL_MAP.get(cleanup_status, cleanup_status)}。",
        ]
        if counts["not_run"] > 0:
            not_run_ids = [c["id"] for c in merged_cases if c["status"] == "not_run"]
            bullets.append(f"覆盖缺口：{len(not_run_ids)} 项未执行（{', '.join(not_run_ids[:8])}{' 等' if len(not_run_ids) > 8 else ''}）。")

    return {
        "meta": meta,
        "envConfig": env_cfg,
        "notes": notes,
        "cases": merged_cases,
        "counts": counts,
        "total": total,
        "executed": executed,
        "passRate": pass_rate,
        "covRate": cov_rate,
        "verdictLabel": verdict_label,
        "verdictTone": verdict_tone,
        "cleanupStatus": cleanup_status,
        "cleanupVerified": cleanup_verified,
        "isDemo": is_demo,
        "domainStats": domain_stats,
        "headline": headline,
        "bullets": bullets,
        "recommendation": recommendation,
    }


def _render_single_suite_a4_body(model: dict[str, Any], *, heading_prefix: str = "", include_header: bool = True) -> str:
    meta = model["meta"]
    env_cfg = model["envConfig"]
    notes = model["notes"]
    counts = model["counts"]
    brand_svg = _extract_brand_svg()
    env_raw = str(meta.get("env") or "preprod")
    env_label, _ = ENV_DISPLAY_MAP.get(env_raw, (env_raw, "brand"))
    suite_id = meta.get("suiteId") or "KB-SUITE-001"
    pass_rate_txt = f"{model['passRate']:.1f}%" if model["passRate"] is not None else "—"
    points_txt = f"{meta['pointsConsumed']}" if meta.get("pointsConsumed") is not None else "—"
    cleanup_lbl = CLEANUP_LABEL_MAP.get(model["cleanupStatus"], model["cleanupStatus"])
    cleanup_tone = "ok" if model["cleanupVerified"] else ("fail" if model["cleanupStatus"] == "failed" else "block")

    parts: list[str] = []
    if include_header:
        parts.extend(
            [
                '<div class="masthead-bar"></div>',
                '<header class="doc-header">',
                '<div>',
                f'<div class="doc-brand-row">{brand_svg}<span class="doc-brand-divider"></span>'
                f'<span class="doc-kicker">正式回归测试报告 · {_esc(suite_id)}</span></div>',
                f'<h1 class="doc-title">KuaiBuddy {_esc(suite_id)} 核心能力回归测试报告</h1>',
                f'<p class="doc-subtitle">目标环境：{_esc(env_label)} · 任务归档：{_esc(meta.get("taskId") or "无（单次请求）")}'
                f'{" · 【演示样例】" if model["isDemo"] else ""}</p>',
                '</div>',
                f'<div class="verdict-stamp tone-{model["verdictTone"]}">'
                '<span class="verdict-stamp-label">总体结论</span>'
                f'<span class="verdict-stamp-value">{_esc(model["verdictLabel"])}</span>'
                '</div>',
                '</header>',
            ]
        )

    git_sha = str(meta.get("gitCommit") or "—")[:12]
    dirty_txt = " (dirty)" if meta.get("worktreeDirty") is True else (" (clean)" if meta.get("worktreeDirty") is False else "")
    time_span = f"{meta.get('startedAt') or '—'} 至 {meta.get('finishedAt') or '—'}"
    parts.append(
        '<table class="meta-table">'
        f'<tr><th>测试集编号</th><td class="mono">{_esc(suite_id)}</td>'
        f'<th>目标环境</th><td>{_esc(env_label)}（Langfuse: <span class="mono">{_esc(meta.get("langfuseEnv") or "—")}</span>）</td></tr>'
        f'<tr><th>Run ID</th><td class="mono">{_esc(meta.get("runId") or "—")}</td>'
        f'<th>执行时间窗</th><td class="mono tabular">{_esc(time_span)}</td></tr>'
        f'<tr><th>总耗时 / 积分</th><td class="tabular">{_esc(_fmt_duration(meta.get("durationMs")))} / {_esc(points_txt)} 积分</td>'
        f'<th>数据清理状态</th><td>{_pill(cleanup_lbl, cleanup_tone)} <span class="muted">{_esc(meta.get("cleanupNote") or "")}</span></td></tr>'
        f'<tr><th>代码基线</th><td class="mono">{_esc(git_sha + dirty_txt)}</td>'
        f'<th>主用模型摘要</th><td class="mono">{_esc(meta.get("modelSummary") or env_cfg.get("primaryModel") or "未采集")}</td></tr>'
        '</table>'
    )

    bullets_html = "".join(f"<li>{_esc(b)}</li>" for b in model["bullets"])
    total = max(1, model["total"])
    p_w = counts["passed"] / total * 100
    f_w = counts["failed"] / total * 100
    b_w = counts["blocked"] / total * 100
    n_w = counts["not_run"] / total * 100

    # 01 执行结论与指标总览（签核栏移至报告末尾）
    parts.extend(
        [
            '<section class="a4-section">',
            _render_sec_heading(1, f"{heading_prefix}执行结论与指标总览", _pill(model["verdictLabel"], model["verdictTone"])),
            f'<div class="summary-box tone-{model["verdictTone"]}">'
            f'<p class="summary-headline">{_esc(model["headline"])}</p>'
            f'<ul class="summary-list">{bullets_html}</ul>'
            f'<div class="summary-rec"><strong>评审建议：</strong>{_esc(model["recommendation"])}</div>'
            '</div>',
            '<div class="kpi-strip">'
            f'<div class="kpi-cell"><div class="kpi-label">执行通过率</div>'
            f'<div class="kpi-value tabular tone-{model["verdictTone"]}">{_esc(pass_rate_txt)}</div>'
            f'<div class="kpi-sub tabular">{counts["passed"]} 通过 / {model["executed"]} 已执行</div></div>'
            '<div class="kpi-cell"><div class="kpi-label">互斥四态分布</div>'
            '<div class="state-split">'
            f'<span class="state-chip ok"><strong>{counts["passed"]}</strong>过</span>'
            f'<span class="state-chip fail"><strong>{counts["failed"]}</strong>败</span>'
            f'<span class="state-chip block"><strong>{counts["blocked"]}</strong>阻</span>'
            f'<span class="state-chip notrun"><strong>{counts["not_run"]}</strong>未</span>'
            '</div><div class="kpi-sub">单位：用例数</div></div>'
            '<div class="kpi-cell"><div class="kpi-label">全集覆盖进度</div>'
            f'<div class="kpi-value tabular tone-brand">{model["covRate"]:.0f}%</div>'
            f'<div class="kpi-sub tabular">{model["total"] - counts["not_run"]} / {model["total"]} 用例</div></div>'
            '<div class="kpi-cell"><div class="kpi-label">数据自清理</div>'
            f'<div class="kpi-value tone-{cleanup_tone}" style="font-size:13pt;">{_esc(cleanup_lbl)}</div>'
            f'<div class="kpi-sub tabular">耗时 {_esc(_fmt_duration(meta.get("durationMs")))} · {_esc(points_txt)} 积分</div></div>'
            '</div>',
            '<div class="dist-bar-wrap">'
            '<div class="dist-bar" aria-label="四态比例条">'
            f'<div class="dist-seg ok" style="width:{p_w:.1f}%"></div>'
            f'<div class="dist-seg fail" style="width:{f_w:.1f}%"></div>'
            f'<div class="dist-seg block" style="width:{b_w:.1f}%"></div>'
            f'<div class="dist-seg notrun" style="width:{n_w:.1f}%"></div>'
            '</div>'
            '<div class="dist-legend-line">'
            f'<span><i class="dot ok"></i>通过 {counts["passed"]}</span>'
            f'<span><i class="dot fail"></i>失败 {counts["failed"]}</span>'
            f'<span><i class="dot block"></i>阻塞 {counts["blocked"]}</span>'
            f'<span><i class="dot notrun"></i>未执行 {counts["not_run"]}</span>'
            '</div></div>',
            '</section>',
        ]
    )

    # 02 测试环境与基线配置（紧凑双列三行印刷表）
    env_items = [
        {"label": "主对话模型", "value": env_cfg.get("primaryModel") or "未采集", "mono": True},
        {"label": "备选 / 降级模型", "value": env_cfg.get("fallbackModel") or "未采集", "mono": True},
        {"label": "生图模型池", "value": env_cfg.get("imageGenModel") or "未采集", "mono": True},
        {"label": "视觉 / 追问模型", "value": env_cfg.get("visionFollowupModel") or "未采集", "mono": True},
        {"label": "上下文压缩阈值", "value": env_cfg.get("compactionThreshold") or "未采集", "mono": True, "tabular": True},
        {"label": "工具与沙箱限制", "value": env_cfg.get("toolLimits") or "未采集", "mono": True},
    ]
    parts.extend(
        [
            '<section class="a4-section">',
            _render_sec_heading(2, f"{heading_prefix}测试环境与基线配置", _esc(env_cfg.get("source") or "未采集")),
            _render_kv_table(env_items),
            '</section>',
        ]
    )

    # 03 能力域覆盖与用例执行明细
    dom_rows = []
    for d in model["domainStats"]:
        status_note = "全部通过" if d["executed"] > 0 and d["passed"] == d["total"] else (
            "含失败项" if d["failed"] > 0 else ("含阻塞项" if d["blocked"] > 0 else ("部分通过" if d["passed"] > 0 else "待执行"))
        )
        st_tone = "ok" if status_note == "全部通过" else ("fail" if d["failed"] > 0 else ("block" if d["blocked"] > 0 else ("brand" if d["passed"] > 0 else "notrun")))
        dom_rows.append(
            f'<tr><th>{_esc(d["name"])}</th>'
            f'<td class="align-center tabular">{d["tagCount"]}</td>'
            f'<td class="align-center tabular">{d["executed"]} / {d["total"]}</td>'
            f'<td class="align-center tabular">{d["passed"]} / {d["failed"]} / {d["blocked"]}</td>'
            f'<td class="align-center">{_pill(status_note, st_tone)}</td></tr>'
        )

    overview_rows = []
    not_run_cases = [c for c in model["cases"] if c["status"] == "not_run"]
    for c in model["cases"]:
        sl, st = STATUS_LABEL_MAP.get(c["status"], (c["status"], "notrun"))
        tr_cls = f' class="row-{st}"' if st in ("ok", "fail", "block") else ""
        metrics = c["metrics"]
        metric_parts = []
        if metrics.get("points") is not None:
            metric_parts.append(f'{metrics["points"]} 积分')
        if metrics.get("cacheHitRate") is not None:
            metric_parts.append(f'缓存 {metrics["cacheHitRate"]}%')
        if metrics.get("extra"):
            metric_parts.append(str(metrics["extra"]))
        cl_st = (c.get("cleanup") or {}).get("status", "unknown")
        overview_rows.append(
            f'<tr{tr_cls}>'
            f'<th class="mono">{_esc(c["id"])}</th>'
            f'<td>{_esc(c["title"])}</td>'
            f'<td class="align-center">{_pill(sl, st)}</td>'
            f'<td class="align-right tabular mono">{_esc(_fmt_duration(c["durationMs"]))}</td>'
            f'<td>{_esc("；".join(metric_parts) or "—")}</td>'
            f'<td class="align-center">{_esc(CLEANUP_LABEL_MAP.get(cl_st, cl_st))}</td>'
            f'<td>{_esc(c["summary"] or ("本次未执行" if c["status"] == "not_run" else "—"))}</td>'
            '</tr>'
        )

    executed_blocks = []
    for c in model["cases"]:
        if c["status"] == "not_run":
            continue
        sl, st = STATUS_LABEL_MAP.get(c["status"], (c["status"], "notrun"))
        step_rows = []
        for s in c["steps"]:
            s_lbl, s_tone = STATUS_LABEL_MAP.get(s.get("status", "passed"), (s.get("status", ""), "neutral"))
            step_rows.append(
                f'<tr><th>{_esc(s.get("name", ""))}</th>'
                f'<td class="align-center">{_pill(s_lbl, s_tone)}</td>'
                f'<td>{_esc(s.get("expected") or "—")}</td>'
                f'<td>{_esc(s.get("actual") or "—")}</td>'
                f'<td class="mono">{_esc(s.get("evidence") or "—")}</td></tr>'
            )
        steps_html = (
            '<table class="a4-table"><thead><tr>'
            '<th style="width:20%">检查步</th><th style="width:8%" class="align-center">状态</th>'
            '<th style="width:24%">正式预期</th><th style="width:28%">实测观察</th><th style="width:20%">证据</th>'
            f'</tr></thead><tbody>{"".join(step_rows)}</tbody></table>'
            if step_rows
            else ""
        )
        calib_html = (
            '<p class="muted" style="font-size:7.2pt;margin:3px 0 0;"><strong>实测校准：</strong>'
            + _esc("；".join(c["calibrations"]))
            + "</p>"
            if c["calibrations"]
            else ""
        )
        meta_bits = [f"耗时：{_fmt_duration(c['durationMs'])}"]
        if c["metrics"].get("points") is not None:
            meta_bits.append(f"积分：{c['metrics']['points']}")
        if c["metrics"].get("cacheHitRate") is not None:
            meta_bits.append(f"缓存命中：{c['metrics']['cacheHitRate']}%")
        cl = c.get("cleanup") or {}
        meta_bits.append(f"清理：{CLEANUP_LABEL_MAP.get(cl.get('status', 'unknown'), cl.get('status', 'unknown'))}")
        if cl.get("note"):
            meta_bits.append(str(cl["note"]))
        executed_blocks.append(
            f'<div class="case-block tone-{st}">'
            f'<div class="case-block-head"><span class="case-block-title"><span class="mono">{_esc(c["id"])}</span> · {_esc(c["title"])}</span>{_pill(sl, st)}</div>'
            f'<div class="case-block-meta">{_esc(" ｜ ".join(meta_bits))}</div>'
            f'<p class="case-block-summary"><strong>执行结论：</strong>{_esc(c["summary"] or c["goal"])}</p>'
            f'{steps_html}{calib_html}'
            '</div>'
        )

    parts.extend(
        [
            '<section class="a4-section">',
            _render_sec_heading(3, f"{heading_prefix}能力域覆盖与用例执行明细"),
            '<div class="a4-table-keep">',
            '<h3 class="a4-h3">3.1 核心能力域覆盖汇总</h3>',
            '<table class="a4-table"><thead><tr>'
            '<th>能力域</th><th class="align-center">能力标签数</th><th class="align-center">已执行 / 总数</th>'
            '<th class="align-center">通过 / 失败 / 阻塞</th><th class="align-center">域状态</th>'
            f'</tr></thead><tbody>{"".join(dom_rows)}</tbody></table></div>',
            '<div class="a4-table-keep">',
            '<h3 class="a4-h3">3.2 全量用例执行总表</h3>',
            '<table class="a4-table"><thead><tr>'
            '<th style="width:10%">编号</th><th style="width:20%">用例名称</th><th style="width:9%" class="align-center">状态</th>'
            '<th style="width:9%" class="align-right">耗时</th><th style="width:13%">关键指标</th>'
            '<th style="width:9%" class="align-center">清理</th><th style="width:30%">结论摘要</th>'
            f'</tr></thead><tbody>{"".join(overview_rows)}</tbody></table></div>',
        ]
    )
    if executed_blocks:
        parts.append('<h3 class="a4-h3">3.3 已执行用例分步核验明细</h3>')
        parts.extend(executed_blocks)
    if not_run_cases:
        parts.append(
            f'<p class="section-desc">注：未执行用例共 {len(not_run_cases)} 项（'
            f'{_esc("、".join(c["id"] for c in not_run_cases))}），均未计入通过率或失败率。</p>'
        )
    parts.append('</section>')

    # 04 观测轨迹、清理台账与事实边界
    trace_rows = []
    for c in model["cases"]:
        if c["status"] == "not_run":
            continue
        tids = ", ".join(c["threadIds"]) or "—"
        rids = ", ".join(c["runIds"]) or "—"
        cl = c.get("cleanup") or {}
        trace_rows.append(
            f'<tr><th class="mono">{_esc(c["id"])}</th>'
            f'<td class="mono">{_esc(tids)}</td>'
            f'<td class="mono">{_esc(rids)}</td>'
            f'<td>{_esc(CLEANUP_LABEL_MAP.get(cl.get("status", "unknown"), cl.get("status", "unknown")))}'
            f'{"：" + _esc(cl["note"]) if cl.get("note") else ""}</td></tr>'
        )
    trace_html = (
        '<div class="a4-table-keep"><table class="a4-table"><thead><tr>'
        '<th style="width:11%">用例</th><th style="width:25%">threadId</th>'
        '<th style="width:34%">runId 列表</th><th style="width:30%">数据清理核验</th>'
        f'</tr></thead><tbody>{"".join(trace_rows)}</tbody></table></div>'
        if trace_rows
        else '<p class="section-desc">当前无已执行用例的观测轨迹。</p>'
    )

    def _note_card(title: str, tag_en: str, items: list[str], fallback: str, tone: str) -> str:
        lis = "".join(f"<li>{_esc(x)}</li>" for x in (items if items else [fallback]))
        return (
            f'<div class="info-card tone-{tone}">'
            f'<div class="info-card-head"><h3 class="info-card-title">{_esc(title)}</h3>'
            f'<span class="info-card-tag">{_esc(tag_en)}</span></div>'
            f'<ul class="fact-list">{lis}</ul></div>'
        )

    parts.extend(
        [
            '<section class="a4-section">',
            _render_sec_heading(4, f"{heading_prefix}观测轨迹、清理台账与事实边界"),
            trace_html,
            '<div class="cards-grid">'
            + _note_card("已证实事实", "FACTS", list(notes.get("facts") or []), "详见上述分步核验与证据。", "ok")
            + _note_card("待验证推断", "INFERENCES", list(notes.get("inferences") or []), "暂无额外推断。", "brand")
            + _note_card("缺失证据与限制", "GAPS", list(notes.get("gaps") or []), "未执行项已在上表单独列出。", "block")
            + _note_card("口径校准记录", "CALIBRATIONS", list(notes.get("calibrations") or []), "暂无口径校准记录。", "neutral")
            + '</div>',
            '</section>',
        ]
    )

    # 05 正式评审意见与签核栏（置于报告末尾）
    if include_header:
        parts.append(_render_sign_section(5, title="评审意见与签核"))

    return "\n".join(p for p in parts if p)


def render_suite_a4_html(merged_payload: dict[str, Any], catalog: dict[str, Any]) -> str:
    """将 kb-suite-001-report.v1（含单环境/合并/--compare-envs）渲染为商务权威风 A4 HTML。"""
    env_reports = merged_payload.get("environmentReports")
    if isinstance(env_reports, list) and env_reports:
        brand_svg = _extract_brand_svg()
        models = [normalize_suite_model(rep, catalog) for rep in env_reports]
        envs_txt = " vs ".join(str(m["meta"].get("env", "")).upper() for m in models)
        cmp_rows = []
        for m in models:
            c = m["counts"]
            pr = f"{m['passRate']:.1f}%" if m["passRate"] is not None else "—"
            cmp_rows.append(
                f'<tr><th>{_esc(str(m["meta"].get("env", "")).upper())}</th>'
                f'<td class="align-center">{_pill(m["verdictLabel"], m["verdictTone"])}</td>'
                f'<td class="align-center tabular">{pr}</td>'
                f'<td class="align-center tabular">{c["passed"]} / {c["failed"]} / {c["blocked"]} / {c["not_run"]}</td>'
                f'<td class="align-center">{_esc(CLEANUP_LABEL_MAP.get(m["cleanupStatus"], m["cleanupStatus"]))}</td>'
                f'<td class="mono">{_esc(m["meta"].get("runId") or "—")}</td></tr>'
            )
        body_parts = [
            '<div class="masthead-bar"></div>',
            '<header class="doc-header"><div>'
            f'<div class="doc-brand-row">{brand_svg}<span class="doc-brand-divider"></span>'
            '<span class="doc-kicker">跨环境对比正式测试报告 · KB-SUITE-001</span></div>'
            f'<h1 class="doc-title">KuaiBuddy 跨环境回归对比报告（{_esc(envs_txt)}）</h1>'
            '<p class="doc-subtitle">各环境数据独立统计，不跨环境合并汇总。</p>'
            '</div><div class="verdict-stamp tone-brand"><span class="verdict-stamp-label">对比模式</span>'
            f'<span class="verdict-stamp-value">{len(models)} 个环境</span></div></header>',
            '<section class="a4-section">'
            + _render_sec_heading(1, "各环境结果横向对比总览")
            + '<table class="a4-table"><thead><tr><th>环境</th><th class="align-center">结论</th><th class="align-center">通过率</th>'
            '<th class="align-center">通过/失败/阻塞/未执行</th><th class="align-center">数据清理</th><th>Run ID</th></tr></thead>'
            f'<tbody>{"".join(cmp_rows)}</tbody></table></section>',
        ]
        for idx, m in enumerate(models, 1):
            env_name = str(m["meta"].get("env", "")).upper()
            body_parts.append(
                '<div style="break-before:page;page-break-before:always;"></div>'
                + _render_sec_heading(idx + 1, f"{env_name} 环境详细报告")
                + _render_single_suite_a4_body(m, heading_prefix=f"{env_name} · ", include_header=False)
            )
        body_parts.append(_render_sign_section(len(models) + 2, title="评审意见与签核"))
        body_parts.append(
            '<footer class="doc-footer-note"><span>KuaiBuddy 统一测试报告规范 · 跨环境对比受控文档</span>'
            '<span class="mono">Schema: kb-suite-001-report.v1</span></footer>'
        )
        return _wrap_a4_html(
            f"KB-SUITE-001 跨环境对比报告 ({envs_txt})",
            f"KB-SUITE-001 · {envs_txt}",
            "\n".join(body_parts),
        )

    model = normalize_suite_model(merged_payload, catalog)
    env_upper = str(model["meta"].get("env") or "preprod").upper()
    suite_id = model["meta"].get("suiteId") or "KB-SUITE-001"
    body = _render_single_suite_a4_body(model, include_header=True)
    body += (
        '\n<footer class="doc-footer-note">'
        '<span>KuaiBuddy 统一测试报告规范 · 离线单文件 · 北京时间 (+08:00)</span>'
        '<span class="mono">Schema: kb-suite-001-report.v1</span></footer>'
    )
    return _wrap_a4_html(f"{suite_id} · {env_upper} 正式测试报告", f"{suite_id} · {env_upper}", body)


def render_suite_dingtalk_html(
    merged_payload: dict[str, Any],
    catalog: dict[str, Any],
    *,
    standalone_preview: bool = False,
) -> str:
    """将 kb-suite-001-report.v1 渲染为深色品牌头图 + SVG 环形仪表战报截图 HTML。"""
    brand_svg = _extract_brand_svg()
    env_reports = merged_payload.get("environmentReports")

    if isinstance(env_reports, list) and env_reports:
        models = [normalize_suite_model(rep, catalog) for rep in env_reports]
        envs_txt = " vs ".join(str(m["meta"].get("env", "")).upper() for m in models)
        env_cards = []
        for m in models:
            c = m["counts"]
            t = max(1, m["total"])
            pr = f"{m['passRate']:.1f}%" if m["passRate"] is not None else "—"
            env_cards.append(
                '<div style="border:1px solid #e2e8f0;border-radius:12px;padding:12px 15px;background:#f8fafc;display:grid;gap:8px;">'
                '<div style="display:flex;justify-content:space-between;align-items:center;">'
                f'<strong style="font-size:15px;color:#0f172a;">{_esc(str(m["meta"].get("env", "")).upper())} 环境</strong>'
                f'{_pill(m["verdictLabel"], m["verdictTone"])}</div>'
                f'<div style="font-size:12.5px;color:#334155;">通过率 <strong class="tabular" style="color:#0f172a;">{pr}</strong> · '
                f'<span style="color:#15803d;font-weight:700;">{c["passed"]} 过</span> · '
                f'<span style="color:#b91c1c;font-weight:700;">{c["failed"]} 败</span> · '
                f'<span style="color:#b45309;font-weight:700;">{c["blocked"]} 阻</span> · '
                f'<span style="color:#64748b;font-weight:700;">{c["not_run"]} 未</span></div>'
                '<div class="dist-bar">'
                f'<div class="dist-seg ok" style="width:{c["passed"]/t*100:.1f}%"></div>'
                f'<div class="dist-seg fail" style="width:{c["failed"]/t*100:.1f}%"></div>'
                f'<div class="dist-seg block" style="width:{c["blocked"]/t*100:.1f}%"></div>'
                f'<div class="dist-seg notrun" style="width:{c["not_run"]/t*100:.1f}%"></div>'
                '</div>'
                f'<div style="font-size:12px;color:#64748b;">{_esc(m["headline"])}</div>'
                '</div>'
            )
        card = (
            '<div class="dt-card">'
            '<div class="dt-accent-bar tone-brand"></div>'
            '<div class="dt-hero">'
            '<div class="dt-hero-top">'
            f'<div class="dt-brand">{brand_svg}<span class="dt-divider"></span><span class="dt-kind">跨环境回归简报</span></div>'
            f'<div class="dt-hero-badges"><span class="dt-hpill">KB-SUITE-001</span><span class="dt-hpill">{_esc(envs_txt)}</span></div>'
            '</div>'
            '<div class="dt-hero-title-row">'
            '<div><h1 class="dt-title">KuaiBuddy 跨环境回归对比</h1>'
            '<p class="dt-sub">各环境独立统计，不跨环境混合计算通过率</p></div>'
            f'<span class="dt-verdict-badge tone-brand">{len(models)} 个环境</span>'
            '</div></div>'
            f'<div class="dt-body"><div style="display:grid;gap:10px;">{"".join(env_cards)}</div></div>'
            '<div class="dt-footer"><span>口径：<strong>北京时间 (+08:00)</strong></span><span>完整分步证据详见 A4 正式报告</span></div>'
            '</div>'
        )
        return _wrap_dingtalk_html(f"KB-SUITE-001 跨环境简报 ({envs_txt})", card, standalone_preview=standalone_preview)

    model = normalize_suite_model(merged_payload, catalog)
    meta = model["meta"]
    counts = model["counts"]
    total = max(1, model["total"])
    env_raw = str(meta.get("env") or "preprod")
    env_label, _ = ENV_DISPLAY_MAP.get(env_raw, (env_raw, "brand"))
    suite_id = meta.get("suiteId") or "KB-SUITE-001"
    cleanup_lbl = CLEANUP_LABEL_MAP.get(model["cleanupStatus"], model["cleanupStatus"])
    cleanup_tone = "ok" if model["cleanupVerified"] else ("fail" if model["cleanupStatus"] == "failed" else "block")
    dur_txt = _fmt_duration(meta.get("durationMs"))
    pts_txt = f"{meta['pointsConsumed']} 积分" if meta.get("pointsConsumed") is not None else "未统计积分"

    ring_tone = "ok" if model["verdictTone"] == "ok" else (
        "fail" if counts["failed"] > 0 else ("block" if counts["blocked"] > 0 else "brand")
    )
    ring_html = _render_ring_svg(model["passRate"], ring_tone, "执行通过率")

    alert_items = []
    for c in model["cases"]:
        if c["status"] == "failed":
            alert_items.append(
                '<div class="dt-alert fail">'
                '<span class="dt-alert-tag">失败</span>'
                f'<span class="dt-alert-text"><strong>{_esc(c["id"])} · {_esc(c["title"])}：</strong>'
                f'{_esc(c["summary"] or c["title"])}</span></div>'
            )
        elif c["status"] == "blocked":
            alert_items.append(
                '<div class="dt-alert block">'
                '<span class="dt-alert-tag">阻塞</span>'
                f'<span class="dt-alert-text"><strong>{_esc(c["id"])} · {_esc(c["title"])}：</strong>'
                f'{_esc(c["summary"] or c["title"])}</span></div>'
            )
    alerts_html = (
        f'<div><h3 class="dt-sec-title">异常与阻塞项置顶</h3><div class="dt-alerts">{"".join(alert_items)}</div></div>'
        if alert_items
        else ""
    )

    order = {"failed": 0, "blocked": 1, "passed": 2}
    executed_cases = sorted(
        [c for c in model["cases"] if c["status"] != "not_run"],
        key=lambda x: (order.get(x["status"], 9), x["id"]),
    )
    rows_html = []
    for c in executed_cases[:10]:
        sl, st = STATUS_LABEL_MAP.get(c["status"], (c["status"], "notrun"))
        tr_cls = f' class="row-{st}"' if st in ("fail", "block") else ""
        bits = [_fmt_duration(c["durationMs"])]
        if c["metrics"].get("cacheHitRate") is not None:
            bits.append(f"缓存 {c['metrics']['cacheHitRate']}%")
        elif c["metrics"].get("points") is not None:
            bits.append(f"{c['metrics']['points']}分")
        rows_html.append(
            f'<tr{tr_cls}>'
            f'<th class="mono" style="white-space:nowrap;">{_esc(c["id"])}</th>'
            f'<td>{_esc(c["title"])}</td>'
            f'<td class="tabular" style="color:#64748b;white-space:nowrap;">{_esc(" · ".join(bits))}</td>'
            f'<td style="text-align:right;">{_pill(sl, st)}</td>'
            '</tr>'
        )
    table_html = (
        '<div><h3 class="dt-sec-title">已执行用例结果一览</h3>'
        '<div class="dt-table-wrap"><table class="dt-table"><thead><tr><th>编号</th><th>能力项</th><th>耗时 / 指标</th><th style="text-align:right;">状态</th></tr></thead>'
        f'<tbody>{"".join(rows_html)}</tbody></table></div>'
        + (
            f'<div class="dt-note-line" style="margin-top:6px;">其余 {len(executed_cases) - 10} 项已执行用例详见 A4 正式测试报告。</div>'
            if len(executed_cases) > 10
            else ""
        )
        + '</div>'
        if rows_html
        else ""
    )

    not_run_cases = [c for c in model["cases"] if c["status"] == "not_run"]
    not_run_note = (
        f'<div class="dt-note-line">未执行用例（{len(not_run_cases)} 项）：{_esc("、".join(c["id"] for c in not_run_cases))}（均不计入通过率或失败率）。</div>'
        if not_run_cases
        else ""
    )

    hero_badges = [f'<span class="dt-hpill">{_esc(env_label)}</span>']
    if model["isDemo"]:
        hero_badges.append('<span class="dt-hpill">演示样例</span>')

    time_str = meta.get("finishedAt") or meta.get("startedAt") or "北京时间 (+08:00)"
    primary_model = str(model["envConfig"].get("primaryModel") or meta.get("modelSummary") or "未采集")
    run_id = str(meta.get("runId") or "—")

    card = (
        '<div class="dt-card">'
        f'<div class="dt-accent-bar tone-{model["verdictTone"]}"></div>'
        '<div class="dt-hero">'
        '<div class="dt-hero-top">'
        f'<div class="dt-brand">{brand_svg}<span class="dt-divider"></span><span class="dt-kind">测试执行战报</span></div>'
        f'<div class="dt-hero-badges">{"".join(hero_badges)}</div>'
        '</div>'
        '<div class="dt-hero-title-row">'
        f'<div><h1 class="dt-title">{_esc(suite_id)} 核心能力回归</h1>'
        f'<p class="dt-sub">任务：{_esc(meta.get("taskId") or "无（单次请求）")} · 模型：{_esc(primary_model)}</p></div>'
        f'<span class="dt-verdict-badge tone-{model["verdictTone"]}">{_esc(model["verdictLabel"])}</span>'
        '</div>'
        '<div class="dt-hero-summary">'
        f'<p class="dt-headline">{_esc(model["headline"])}</p>'
        f'<p class="dt-rec"><strong>建议：</strong>{_esc(model["recommendation"])}</p>'
        '</div>'
        '</div>'
        '<div class="dt-body">'
        '<div class="dt-gauge-panel">'
        f'{ring_html}'
        '<div class="dt-stats-side">'
        '<div class="dt-state-grid">'
        f'<div class="dt-state-tile ok"><div class="dt-state-num">{counts["passed"]}</div><div class="dt-state-lbl">通过</div></div>'
        f'<div class="dt-state-tile fail"><div class="dt-state-num">{counts["failed"]}</div><div class="dt-state-lbl">失败</div></div>'
        f'<div class="dt-state-tile block"><div class="dt-state-num">{counts["blocked"]}</div><div class="dt-state-lbl">阻塞</div></div>'
        f'<div class="dt-state-tile notrun"><div class="dt-state-num">{counts["not_run"]}</div><div class="dt-state-lbl">未执行</div></div>'
        '</div>'
        '<div class="dt-meta-chips">'
        f'<span class="dt-chip">覆盖 <strong>{model["total"] - counts["not_run"]}/{model["total"]}</strong>（{model["covRate"]:.0f}%）</span>'
        f'<span class="dt-chip">耗时 <strong>{_esc(dur_txt)}</strong></span>'
        f'<span class="dt-chip">消耗 <strong>{_esc(pts_txt)}</strong></span>'
        f'<span class="dt-chip {cleanup_tone}">清理：<strong>{_esc(cleanup_lbl)}</strong></span>'
        '</div>'
        '<div class="dist-bar">'
        f'<div class="dist-seg ok" style="width:{counts["passed"]/total*100:.1f}%"></div>'
        f'<div class="dist-seg fail" style="width:{counts["failed"]/total*100:.1f}%"></div>'
        f'<div class="dist-seg block" style="width:{counts["blocked"]/total*100:.1f}%"></div>'
        f'<div class="dist-seg notrun" style="width:{counts["not_run"]/total*100:.1f}%"></div>'
        '</div>'
        '</div>'
        '</div>'
        f'{alerts_html}'
        f'{table_html}'
        f'{not_run_note}'
        '</div>'
        '<div class="dt-footer">'
        f'<span>时间：<strong class="mono">{_esc(time_str)}</strong></span>'
        f'<span>Run：<strong class="mono">{_esc(run_id)}</strong></span>'
        '<span>完整证据详见 A4 报告</span>'
        '</div>'
        '</div>'
    )
    return _wrap_dingtalk_html(f"{suite_id} · 钉钉执行简报", card, standalone_preview=standalone_preview)
