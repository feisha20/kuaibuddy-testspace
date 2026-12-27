#!/usr/bin/env python3
"""KuaiBuddy 多格式报告导出引擎（A4 纸正式测试报告 + 钉钉执行简报截图）。

纯 Python 3.9+ 标准库顶层导入，浏览器与 Pillow 均为按需探测/惰性导入：
1. A4 纸正式测试报告（`--a4-html` / `--a4-pdf`）：
   - 210mm × 297mm A4 纵向版心（182mm 净宽），带原生 `@page` 页眉/页脚/页码；
   - 包含受控档案文头、核心结论与三栏评审签核栏、环境基线、完整明细表及事实边界；
   - 屏幕预览呈实体白纸效果，打印/无头导出 PDF 自动隐藏工具栏与阴影。
2. 钉钉执行结果摘要长图（`--dingtalk-html` / `--dingtalk-png`）：
   - 720px 逻辑宽 × `@2x` Retina 渲染 = 1440px 物理像素宽，专为钉钉桌面/手机免缩放阅读优化；
   - 哨兵底色 `rgb(1, 254, 2)` 自动精确裁切底部视口空白，超长内容自动扩容视口重截。
"""

from __future__ import annotations

import html
import importlib.util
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
        # 采样步长加速扫描（每 4px 检一次足以命中卡片主体）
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
        # 容忍浏览器亚像素抗锯齿引起的细微色差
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
            # 若内容未触底说明已完整截到卡片底边，否则扩容视口重截一次
            if raw_size[1] == 0 or cropped_size[1] < raw_size[1] - 8:
                break

    return out_png, final_size


# =====================================================================
# 共享样式：A4 正式测试报告 CSS + 钉钉简报卡片 CSS（严格对齐 tokens.css）
# =====================================================================

_A4_CSS = """
    :root {
      color-scheme: light;
      --kb-bg: #eef1f5;
      --kb-bg-subtle: #f4f5f7;
      --kb-surface: #ffffff;
      --kb-surface-muted: #f8fafc;
      --kb-text-strong: #172033;
      --kb-text: #344155;
      --kb-text-sec: #667085;
      --kb-text-muted: #778398;
      --kb-border: #dce3ec;
      --kb-border-strong: #c2cddb;
      --kb-brand: #007cef;
      --kb-brand-soft: rgba(0, 124, 239, 0.08);
      --kb-brand-border: rgba(0, 124, 239, 0.28);
      --kb-ok: #15803d;
      --kb-ok-bg: #ecfdf3;
      --kb-ok-border: #bbf7d0;
      --kb-fail: #c83232;
      --kb-fail-bg: #fff1f0;
      --kb-fail-border: #fecaca;
      --kb-block: #b45309;
      --kb-block-bg: #fffbeb;
      --kb-block-border: #f6d58a;
      --kb-notrun: #64748b;
      --kb-notrun-bg: #f1f5f9;
      --kb-notrun-border: #cbd5e1;
      --kb-font-sans: "PingFang SC", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
      --kb-font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      --kb-radius-sm: 4px;
      --kb-radius-md: 8px;
      --kb-radius-lg: 10px;
    }

    @page {
      size: A4 portrait;
      margin: 15mm 14mm 16mm 14mm;
      @top-left {
        content: "KuaiBuddy 正式测试报告";
        font-family: "PingFang SC", -apple-system, sans-serif;
        font-size: 7.5pt;
        color: #667085;
        border-bottom: 0.5pt solid #dce3ec;
        padding-bottom: 2mm;
        margin-bottom: 3mm;
      }
      @top-center {
        content: "";
        border-bottom: 0.5pt solid #dce3ec;
        padding-bottom: 2mm;
        margin-bottom: 3mm;
      }
      @top-right {
        content: "__KB_A4_HEADER_RIGHT__";
        font-family: "PingFang SC", -apple-system, sans-serif;
        font-size: 7.5pt;
        color: #667085;
        border-bottom: 0.5pt solid #dce3ec;
        padding-bottom: 2mm;
        margin-bottom: 3mm;
      }
      @bottom-left {
        content: "时间口径：北京时间 (+08:00) · 离线归档受控副本";
        font-family: "PingFang SC", -apple-system, sans-serif;
        font-size: 7.5pt;
        color: #778398;
        border-top: 0.5pt solid #dce3ec;
        padding-top: 2mm;
      }
      @bottom-center {
        content: "";
        border-top: 0.5pt solid #dce3ec;
        padding-top: 2mm;
      }
      @bottom-right {
        content: "第 " counter(page) " / " counter(pages) " 页";
        font-family: "PingFang SC", -apple-system, sans-serif;
        font-size: 7.5pt;
        color: #344155;
        font-weight: 600;
        border-top: 0.5pt solid #dce3ec;
        padding-top: 2mm;
      }
    }

    *, *::before, *::after { box-sizing: border-box; }
    html, body {
      margin: 0;
      padding: 0;
      background: var(--kb-bg);
      color: var(--kb-text);
      font-family: var(--kb-font-sans);
      font-size: 9.5pt;
      line-height: 1.5;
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
      background: #172033;
      color: #ffffff;
      font-size: 13px;
    }
    .preview-toolbar .btn-print {
      border: 0;
      border-radius: 6px;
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
      padding: 15mm 14mm 16mm;
      background: #ffffff;
      box-shadow: 0 8px 30px rgba(15, 23, 42, 0.14);
      border-radius: 3px;
    }

    .mono { font-family: var(--kb-font-mono); }
    .tabular { font-variant-numeric: tabular-nums; }
    .muted { color: var(--kb-text-sec); }
    .align-right { text-align: right; }
    .align-center { text-align: center; }

    /* 正式文头 */
    .doc-header {
      border-bottom: 2px solid var(--kb-text-strong);
      padding-bottom: 10px;
      margin-bottom: 12px;
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 14px;
    }
    .doc-brand-row {
      display: flex;
      align-items: center;
      gap: 8px;
      color: var(--kb-text-strong);
      margin-bottom: 6px;
    }
    .doc-brand-divider {
      width: 1px;
      height: 13px;
      background: var(--kb-border-strong);
    }
    .doc-kicker {
      font-size: 8.5pt;
      font-weight: 700;
      color: var(--kb-brand);
      letter-spacing: 0.04em;
    }
    .doc-title {
      margin: 0;
      font-size: 16.5pt;
      line-height: 1.28;
      font-weight: 800;
      color: var(--kb-text-strong);
    }
    .doc-subtitle {
      margin: 3px 0 0;
      font-size: 9pt;
      color: var(--kb-text-sec);
    }
    .verdict-stamp {
      flex-shrink: 0;
      min-width: 96px;
      text-align: center;
      padding: 7px 12px;
      border-radius: 6px;
      border: 1.5px solid var(--kb-border-strong);
      background: var(--kb-bg-subtle);
      color: var(--kb-text-strong);
    }
    .verdict-stamp.tone-ok { border-color: var(--kb-ok); background: var(--kb-ok-bg); color: var(--kb-ok); }
    .verdict-stamp.tone-fail { border-color: var(--kb-fail); background: var(--kb-fail-bg); color: var(--kb-fail); }
    .verdict-stamp.tone-block { border-color: var(--kb-block); background: var(--kb-block-bg); color: var(--kb-block); }
    .verdict-stamp.tone-brand { border-color: var(--kb-brand); background: var(--kb-brand-soft); color: var(--kb-brand); }
    .verdict-stamp-label { font-size: 7.5pt; opacity: 0.85; display: block; }
    .verdict-stamp-value { font-size: 12pt; font-weight: 800; display: block; margin-top: 1px; }

    /* 元数据网格表 */
    table.meta-table {
      width: 100%;
      border-collapse: collapse;
      margin-bottom: 14px;
      font-size: 8.3pt;
      table-layout: fixed;
    }
    table.meta-table th, table.meta-table td {
      border: 0.75pt solid var(--kb-border);
      padding: 5px 7px;
      vertical-align: top;
      overflow-wrap: anywhere;
    }
    table.meta-table th {
      width: 14%;
      background: var(--kb-bg-subtle);
      color: var(--kb-text-sec);
      font-weight: 700;
      text-align: left;
    }
    table.meta-table td {
      width: 36%;
      color: var(--kb-text-strong);
    }

    /* 章节标题 */
    .a4-section { margin-top: 14px; }
    .a4-h2 {
      margin: 0 0 7px;
      padding: 4px 0 4px 9px;
      border-left: 3px solid var(--kb-brand);
      border-bottom: 0.75pt solid var(--kb-border);
      font-size: 11.2pt;
      font-weight: 800;
      color: var(--kb-text-strong);
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      break-after: avoid;
      page-break-after: avoid;
    }
    .a4-h3 {
      margin: 10px 0 5px;
      font-size: 9.5pt;
      font-weight: 700;
      color: var(--kb-text-strong);
      break-after: avoid;
      page-break-after: avoid;
    }
    .section-desc {
      margin: 0 0 6px;
      font-size: 8.4pt;
      color: var(--kb-text-sec);
    }

    /* 状态胶囊 */
    .pill {
      display: inline-flex;
      align-items: center;
      padding: 1px 7px;
      border-radius: 999px;
      font-size: 7.5pt;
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

    /* 结论框与 KPI 条 */
    .summary-box {
      padding: 9px 11px;
      border-radius: 6px;
      border: 0.75pt solid var(--kb-border-strong);
      background: var(--kb-surface-muted);
      margin-bottom: 9px;
      break-inside: avoid;
    }
    .summary-box.tone-ok { background: var(--kb-ok-bg); border-color: var(--kb-ok-border); }
    .summary-box.tone-fail { background: var(--kb-fail-bg); border-color: var(--kb-fail-border); }
    .summary-box.tone-block { background: var(--kb-block-bg); border-color: var(--kb-block-border); }
    .summary-box.tone-brand { background: var(--kb-brand-soft); border-color: var(--kb-brand-border); }
    .summary-headline {
      margin: 0;
      font-size: 9.8pt;
      font-weight: 700;
      color: var(--kb-text-strong);
    }
    .summary-list {
      margin: 5px 0 0;
      padding-left: 16px;
      font-size: 8.6pt;
      color: var(--kb-text);
    }
    .summary-list li { margin-bottom: 2px; overflow-wrap: anywhere; }
    .summary-rec {
      margin-top: 6px;
      padding-top: 5px;
      border-top: 0.5pt dashed var(--kb-border-strong);
      font-size: 8.5pt;
      color: var(--kb-text-strong);
    }

    .kpi-grid {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 7px;
      margin-bottom: 9px;
      break-inside: avoid;
    }
    .kpi-card {
      padding: 7px 9px;
      border: 0.75pt solid var(--kb-border);
      border-radius: 6px;
      background: #ffffff;
      border-top: 2.5px solid var(--kb-brand);
      break-inside: avoid;
    }
    .kpi-card.tone-ok { border-top-color: var(--kb-ok); }
    .kpi-card.tone-fail { border-top-color: var(--kb-fail); }
    .kpi-card.tone-block { border-top-color: var(--kb-block); }
    .kpi-card.tone-neutral, .kpi-card.tone-notrun { border-top-color: var(--kb-notrun); }
    .kpi-label { font-size: 7.4pt; color: var(--kb-text-sec); font-weight: 600; }
    .kpi-value { font-size: 13pt; font-weight: 800; color: var(--kb-text-strong); margin: 2px 0 1px; line-height: 1.2; }
    .kpi-sub { font-size: 7.2pt; color: var(--kb-text-muted); }

    /* 四态比例条 */
    .dist-bar {
      display: flex;
      height: 8px;
      border-radius: 999px;
      overflow: hidden;
      background: var(--kb-notrun-bg);
      margin-bottom: 9px;
    }
    .dist-seg.ok { background: var(--kb-ok); }
    .dist-seg.fail { background: var(--kb-fail); }
    .dist-seg.block { background: var(--kb-block); }
    .dist-seg.notrun { background: #cbd5e1; }

    /* 三栏正式签核栏 */
    table.sign-table {
      width: 100%;
      border-collapse: collapse;
      margin-top: 8px;
      font-size: 8.2pt;
      break-inside: avoid;
    }
    table.sign-table th, table.sign-table td {
      border: 0.75pt solid var(--kb-border);
      padding: 6px 8px;
      text-align: left;
    }
    table.sign-table th {
      background: var(--kb-bg-subtle);
      color: var(--kb-text-sec);
      font-weight: 700;
      width: 33.33%;
    }
    table.sign-table td {
      height: 36px;
      vertical-align: bottom;
      color: var(--kb-text-muted);
    }

    /* 通用与明细数据表 */
    .table-wrapper { width: 100%; overflow: visible; margin-bottom: 8px; }
    table.kb-table, table.a4-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 8pt;
      line-height: 1.4;
      margin-bottom: 8px;
    }
    table.kb-table caption, table.a4-table caption { display: none; }
    table.kb-table thead, table.a4-table thead { display: table-header-group; }
    table.kb-table tr, table.a4-table tr { break-inside: avoid; page-break-inside: avoid; }
    table.kb-table th, table.kb-table td,
    table.a4-table th, table.a4-table td {
      border: 0.6pt solid var(--kb-border);
      padding: 4.5px 6px;
      text-align: left;
      vertical-align: top;
      overflow-wrap: anywhere;
      word-break: break-word;
    }
    table.kb-table thead th, table.a4-table thead th {
      background: var(--kb-bg-subtle);
      color: var(--kb-text-strong);
      font-weight: 700;
      font-size: 7.7pt;
      white-space: nowrap;
    }
    table.kb-table tbody th, table.a4-table tbody th {
      font-weight: 600;
      color: var(--kb-text-strong);
      background: #ffffff;
    }
    table.kb-table tr.row-ok td, table.kb-table tr.row-ok th,
    table.a4-table tr.row-ok td, table.a4-table tr.row-ok th { background: #f4fbf6; }
    table.kb-table tr.row-fail td, table.kb-table tr.row-fail th,
    table.a4-table tr.row-fail td, table.a4-table tr.row-fail th { background: #fff6f5; }
    table.kb-table tr.row-block td, table.kb-table tr.row-block th,
    table.a4-table tr.row-block td, table.a4-table tr.row-block th { background: #fffcf2; }

    /* 通用积木块 A4 适配 */
    .kv-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 6px;
      margin-bottom: 6px;
    }
    .kv-item {
      border: 0.6pt solid var(--kb-border);
      border-radius: 5px;
      padding: 5px 8px;
      background: var(--kb-surface-muted);
      break-inside: avoid;
    }
    .kv-label { font-size: 7.3pt; color: var(--kb-text-sec); }
    .kv-value { font-size: 8.6pt; font-weight: 600; color: var(--kb-text-strong); overflow-wrap: anywhere; }
    .kv-value.tone-brand { color: var(--kb-brand); }
    .kv-value.tone-ok { color: var(--kb-ok); }
    .kv-value.tone-fail { color: var(--kb-fail); }
    .kv-value.tone-block { color: var(--kb-block); }

    .compare-grid, .cards-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 8px;
      margin-bottom: 6px;
    }
    .compare-card, .info-card {
      border: 0.75pt solid var(--kb-border);
      border-radius: 6px;
      padding: 8px 10px;
      background: var(--kb-surface-muted);
      break-inside: avoid;
    }
    .compare-card.is-highlight { border-color: var(--kb-brand); background: #f5f9ff; }
    .compare-head, .info-card-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 6px;
      margin-bottom: 5px;
    }
    .compare-title, .info-card-title { margin: 0; font-size: 9pt; font-weight: 700; color: var(--kb-text-strong); }
    .compare-metrics { border-top: 0.5pt solid var(--kb-border); border-bottom: 0.5pt solid var(--kb-border); padding: 4px 0; margin-bottom: 5px; }
    .compare-metric-row { display: flex; justify-content: space-between; font-size: 8pt; padding: 1.5px 0; }
    .compare-metric-label { color: var(--kb-text-sec); }
    .compare-metric-val { font-weight: 700; color: var(--kb-text-strong); }

    .bar-list { display: grid; gap: 6px; }
    .bar-row { break-inside: avoid; }
    .bar-meta { display: flex; justify-content: space-between; font-size: 8.2pt; margin-bottom: 2px; }
    .bar-label { font-weight: 600; color: var(--kb-text-strong); }
    .bar-val { font-weight: 700; color: var(--kb-text-strong); }
    .bar-track { height: 7px; border-radius: 999px; background: var(--kb-bg-subtle); border: 0.4pt solid var(--kb-border); overflow: hidden; }
    .bar-fill { height: 100%; border-radius: 999px; background: var(--kb-brand); }
    .bar-fill.tone-ok { background: var(--kb-ok); }
    .bar-fill.tone-fail { background: var(--kb-fail); }
    .bar-fill.tone-block { background: var(--kb-block); }
    .bar-fill.tone-neutral, .bar-fill.tone-notrun { background: var(--kb-notrun); }
    .bar-note { font-size: 7.4pt; color: var(--kb-text-muted); margin-top: 1px; }

    .timeline { list-style: none; margin: 0; padding: 0 0 0 12px; border-left: 1.5px solid var(--kb-border-strong); display: grid; gap: 7px; }
    .timeline-item { position: relative; break-inside: avoid; }
    .timeline-item::before {
      content: "";
      position: absolute;
      left: -16px;
      top: 4px;
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--kb-brand);
      border: 1.5px solid #ffffff;
    }
    .timeline-item.tone-ok::before { background: var(--kb-ok); }
    .timeline-item.tone-fail::before { background: var(--kb-fail); }
    .timeline-item.tone-block::before { background: var(--kb-block); }
    .timeline-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: 8.4pt; }
    .timeline-time { font-size: 7.6pt; color: var(--kb-text-muted); }
    .timeline-title { font-weight: 700; color: var(--kb-text-strong); }
    .timeline-detail { font-size: 8.1pt; color: var(--kb-text); margin-top: 2px; white-space: pre-wrap; overflow-wrap: anywhere; }
    details.kb-details summary { font-size: 7.6pt; font-weight: 600; color: var(--kb-brand); list-style: none; margin-top: 3px; }
    pre.kb-code {
      margin: 3px 0 0;
      padding: 5px 8px;
      border: 0.6pt solid var(--kb-border);
      border-radius: 4px;
      background: var(--kb-surface-muted);
      color: var(--kb-text-strong);
      font-family: var(--kb-font-mono);
      font-size: 7.2pt;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
    }

    .callout {
      padding: 8px 10px;
      border-radius: 6px;
      border: 0.75pt solid var(--kb-border);
      background: var(--kb-surface-muted);
      font-size: 8.3pt;
      break-inside: avoid;
    }
    .callout-ok { background: var(--kb-ok-bg); border-color: var(--kb-ok-border); }
    .callout-warn, .callout-block { background: var(--kb-block-bg); border-color: var(--kb-block-border); }
    .callout-fail { background: var(--kb-fail-bg); border-color: var(--kb-fail-border); }
    .callout-brand, .callout-info { background: var(--kb-brand-soft); border-color: var(--kb-brand-border); }
    .callout-title { font-weight: 700; color: var(--kb-text-strong); margin-bottom: 3px; }

    .fact-list { margin: 0; padding-left: 15px; font-size: 8.2pt; display: grid; gap: 2.5px; }
    .fact-list li { overflow-wrap: anywhere; }
    .fact-lead { font-weight: 700; color: var(--kb-text-strong); }

    .a4-table-keep { break-inside: avoid; page-break-inside: avoid; }
    .case-block {
      border: 0.75pt solid var(--kb-border);
      border-radius: 6px;
      padding: 7px 9px;
      margin-bottom: 8px;
      break-inside: avoid;
    }
    .case-block-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      padding-bottom: 4px;
      margin-bottom: 4px;
      border-bottom: 0.5pt solid var(--kb-border);
    }
    .case-block-title { font-size: 8.9pt; font-weight: 700; color: var(--kb-text-strong); }
    .case-block-meta { font-size: 7.5pt; color: var(--kb-text-sec); margin-bottom: 4px; }
    .case-block-summary { font-size: 8.2pt; margin: 0 0 5px; color: var(--kb-text); }
    .case-block table.a4-table { margin-bottom: 2px; font-size: 7.5pt; }

    .doc-footer-note {
      margin-top: 14px;
      padding-top: 6px;
      border-top: 0.6pt solid var(--kb-border);
      font-size: 7.5pt;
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
      .case-block { break-inside: auto; }
      .case-block-head { break-after: avoid; page-break-after: avoid; }
    }
"""

_DINGTALK_CSS = """
    *, *::before, *::after { box-sizing: border-box; }
    html, body {
      margin: 0;
      padding: 0;
      background: __KB_DT_BG__;
      color: #344155;
      font-family: "PingFang SC", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
      font-size: 13.5px;
      line-height: 1.5;
      -webkit-font-smoothing: antialiased;
    }
    #dt-capture {
      width: 720px;
      margin: __KB_DT_MARGIN__;
      padding: 16px;
      background: #eef1f5;
    }
    .dt-card {
      background: #ffffff;
      border: 1px solid #dce3ec;
      border-radius: 16px;
      overflow: hidden;
      box-shadow: 0 4px 16px rgba(15, 23, 42, 0.06);
    }
    .dt-topbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 13px 20px;
      background: #f8fafc;
      border-bottom: 1px solid #e5eaf1;
    }
    .dt-brand {
      display: flex;
      align-items: center;
      gap: 9px;
      color: #172033;
      min-width: 0;
    }
    .dt-divider { width: 1px; height: 14px; background: #cfd8e4; }
    .dt-kind { font-size: 13px; font-weight: 700; color: #344155; white-space: nowrap; }
    .dt-badges { display: flex; flex-wrap: wrap; gap: 6px; justify-content: flex-end; }
    .dt-body { padding: 18px 20px 16px; display: grid; gap: 14px; }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }
    .tabular { font-variant-numeric: tabular-nums; }

    .pill {
      display: inline-flex;
      align-items: center;
      padding: 2px 9px;
      border-radius: 999px;
      font-size: 11.5px;
      font-weight: 700;
      border: 1px solid #cbd5e1;
      background: #f1f5f9;
      color: #64748b;
      white-space: nowrap;
      line-height: 1.45;
    }
    .pill-ok { background: #ecfdf3; color: #15803d; border-color: #bbf7d0; }
    .pill-fail { background: #fff1f0; color: #c83232; border-color: #fecaca; }
    .pill-block { background: #fffbeb; color: #b45309; border-color: #f6d58a; }
    .pill-brand { background: rgba(0, 124, 239, 0.09); color: #007cef; border-color: rgba(0, 124, 239, 0.28); }
    .pill-neutral, .pill-notrun { background: #f1f5f9; color: #64748b; border-color: #cbd5e1; }
    .pill-lg { font-size: 13px; padding: 4px 12px; }

    .dt-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
    .dt-title { margin: 0; font-size: 20px; font-weight: 800; color: #172033; line-height: 1.3; }
    .dt-sub { margin: 4px 0 0; font-size: 12.5px; color: #667085; }

    .dt-verdict {
      padding: 12px 14px;
      border-radius: 10px;
      border: 1px solid #dce3ec;
      background: #f8fafc;
    }
    .dt-verdict.tone-ok { background: #ecfdf3; border-color: #bbf7d0; }
    .dt-verdict.tone-fail { background: #fff1f0; border-color: #fecaca; }
    .dt-verdict.tone-block { background: #fffbeb; border-color: #f6d58a; }
    .dt-verdict.tone-brand { background: rgba(0, 124, 239, 0.08); border-color: rgba(0, 124, 239, 0.28); }
    .dt-headline { margin: 0; font-size: 14.5px; font-weight: 700; color: #172033; line-height: 1.45; }
    .dt-rec { margin: 6px 0 0; font-size: 12.5px; color: #344155; }

    .dt-kpis { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 9px; }
    .dt-kpi {
      border: 1px solid #e5eaf1;
      border-top: 3px solid #007cef;
      border-radius: 10px;
      padding: 10px 11px;
      background: #ffffff;
      min-width: 0;
    }
    .dt-kpi.tone-ok { border-top-color: #15803d; }
    .dt-kpi.tone-fail { border-top-color: #c83232; }
    .dt-kpi.tone-block { border-top-color: #b45309; }
    .dt-kpi.tone-neutral, .dt-kpi.tone-notrun { border-top-color: #64748b; }
    .dt-kpi-label { font-size: 11.5px; color: #667085; font-weight: 600; }
    .dt-kpi-val { font-size: 20px; font-weight: 800; color: #172033; line-height: 1.25; margin: 3px 0 1px; white-space: nowrap; }
    .dt-kpi-sub { font-size: 11px; color: #778398; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

    .dist-wrap { display: grid; gap: 6px; }
    .dist-bar { display: flex; height: 10px; border-radius: 999px; overflow: hidden; background: #f1f5f9; }
    .dist-seg.ok { background: #15803d; }
    .dist-seg.fail { background: #c83232; }
    .dist-seg.block { background: #b45309; }
    .dist-seg.notrun { background: #cbd5e1; }
    .dist-legend { display: flex; flex-wrap: wrap; gap: 14px; font-size: 12px; color: #344155; }
    .dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 5px; vertical-align: middle; }
    .dot.ok { background: #15803d; }
    .dot.fail { background: #c83232; }
    .dot.block { background: #b45309; }
    .dot.notrun { background: #94a3b8; }

    .dt-sec-title {
      margin: 0 0 7px;
      font-size: 12.5px;
      font-weight: 800;
      color: #172033;
      letter-spacing: 0.01em;
    }

    .dt-alerts { display: grid; gap: 7px; }
    .dt-alert {
      padding: 8px 11px;
      border-radius: 8px;
      font-size: 12.5px;
      line-height: 1.45;
      border: 1px solid #fecaca;
      background: #fff6f5;
      color: #7f1d1d;
      overflow-wrap: anywhere;
    }
    .dt-alert.block { border-color: #f6d58a; background: #fffbeb; color: #78350f; }

    .dt-table-wrap {
      border: 1px solid #e5eaf1;
      border-radius: 9px;
      overflow: hidden;
      background: #ffffff;
    }
    .dt-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 12.5px;
    }
    .dt-table thead th {
      background: #f4f5f7;
      color: #667085;
      font-size: 11.5px;
      font-weight: 700;
      text-align: left;
      padding: 7px 10px;
      border-bottom: 1px solid #dce3ec;
      white-space: nowrap;
    }
    .dt-table tbody td, .dt-table tbody th {
      padding: 7px 10px;
      border-bottom: 1px solid #eef2f6;
      text-align: left;
      vertical-align: middle;
      overflow-wrap: anywhere;
    }
    .dt-table tbody tr:last-child td, .dt-table tbody tr:last-child th { border-bottom: 0; }
    .dt-table tbody tr.row-fail td, .dt-table tbody tr.row-fail th { background: #fff6f5; }
    .dt-table tbody tr.row-block td, .dt-table tbody tr.row-block th { background: #fffcf2; }

    .dt-bar-list { display: grid; gap: 8px; }
    .dt-bar-meta { display: flex; justify-content: space-between; font-size: 12px; margin-bottom: 3px; }
    .dt-bar-track { height: 7px; border-radius: 999px; background: #f1f5f9; overflow: hidden; }
    .dt-bar-fill { height: 100%; border-radius: 999px; background: #007cef; }
    .dt-bar-fill.tone-ok { background: #15803d; }
    .dt-bar-fill.tone-fail { background: #c83232; }
    .dt-bar-fill.tone-block { background: #b45309; }

    .dt-note-line {
      font-size: 12px;
      color: #667085;
      background: #f8fafc;
      border: 1px dashed #cfd8e4;
      border-radius: 7px;
      padding: 7px 10px;
    }
    .dt-footer {
      padding: 10px 20px 12px;
      background: #f8fafc;
      border-top: 1px solid #e5eaf1;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 6px 12px;
      font-size: 11px;
      color: #778398;
    }
    .dt-footer strong { color: #344155; }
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
    bg = "#eef1f5" if standalone_preview else f"rgb({SENTINEL_RGB[0]}, {SENTINEL_RGB[1]}, {SENTINEL_RGB[2]})"
    margin = "16px auto" if standalone_preview else "0"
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
# 通用报告（kb-generic-report.v1）A4 与钉钉双格式渲染
# =====================================================================


def _render_sign_table() -> str:
    return (
        '<table class="sign-table" aria-label="评审签核栏">'
        "<thead><tr><th>测试执行 / 报告编制</th><th>测试复核 / 质量门禁</th><th>研发 / 业务确认</th></tr></thead>"
        "<tbody><tr><td>签名 / 日期：____________</td><td>签名 / 日期：____________</td><td>签名 / 日期：____________</td></tr></tbody>"
        "</table>"
    )


def render_generic_a4_html(payload: dict[str, Any], *, allow_internal: bool = False) -> str:
    """将 kb-generic-report.v1 渲染为正式 A4 纸测试报告 HTML。"""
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
        cards = []
        for kpi in kpis:
            tone = rr._norm_tone(kpi.get("tone"), "brand")
            sub = f'<div class="kpi-sub">{_esc(kpi["sub"])}</div>' if kpi.get("sub") else ""
            cards.append(
                f'<div class="kpi-card tone-{tone}">'
                f'<div class="kpi-label">{_esc(kpi["label"])}</div>'
                f'<div class="kpi-value tabular">{_esc(kpi["value"])}</div>{sub}</div>'
            )
        kpi_html = f'<div class="kpi-grid">{"".join(cards)}</div>'

    parts = [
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
        '<h2 class="a4-h2"><span>一、测试结论与评审签核</span></h2>',
        f'<div class="summary-box tone-{st_tone}">'
        f'<p class="summary-headline">{_esc(summary.get("headline") or meta["title"])}</p>'
        f'{highlights_html}{rec_html}</div>',
        kpi_html,
        _render_sign_table(),
        '</section>',
    ]

    for idx, sec in enumerate(sections, 1):
        sec_num = _cn_index(idx + 1)
        badge_html = ""
        badge = sec.get("badge")
        if isinstance(badge, dict) and badge.get("text"):
            badge_html = _pill(badge["text"], rr._norm_tone(badge.get("tone"), "neutral"))
        elif isinstance(badge, str) and badge.strip():
            badge_html = _pill(badge, "neutral")
        desc_html = f'<p class="section-desc">{_esc(sec["desc"])}</p>' if sec.get("desc") else ""
        content_html = rr._render_section_content(sec, idx)
        # 纸质报告自动展开代码块便于归档审阅
        content_html = content_html.replace('<details class="kb-details">', '<details class="kb-details" open>')
        parts.append(
            f'<section class="a4-section">'
            f'<h2 class="a4-h2"><span>{sec_num}、{_esc(sec["title"])}</span>{badge_html}</h2>'
            f'{desc_html}{content_html}</section>'
        )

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
    """将 kb-generic-report.v1 渲染为 720px 钉钉执行简报卡片 HTML。"""
    rr = _load_render_report()
    errors = rr.validate_payload(payload, allow_internal=allow_internal)
    if errors:
        raise ValueError("\n".join(errors))

    meta = payload["meta"]
    summary = payload.get("summary") or {}
    kpis = (payload.get("kpis") or [])[:4]
    sections = payload.get("sections") or []
    env_label, env_tone = ENV_DISPLAY_MAP.get(meta["env"], (meta["env"], "brand"))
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

    # KPI 磁贴
    kpi_cards = []
    if kpis:
        for kpi in kpis:
            tone = rr._norm_tone(kpi.get("tone"), "brand")
            sub = f'<div class="dt-kpi-sub">{_esc(kpi["sub"])}</div>' if kpi.get("sub") else ""
            kpi_cards.append(
                f'<div class="dt-kpi tone-{tone}">'
                f'<div class="dt-kpi-label">{_esc(kpi["label"])}</div>'
                f'<div class="dt-kpi-val tabular">{_esc(kpi["value"])}</div>{sub}</div>'
            )
    else:
        kpi_cards.append(
            f'<div class="dt-kpi tone-{st_tone}">'
            f'<div class="dt-kpi-label">报告结论</div>'
            f'<div class="dt-kpi-val">{_esc(st_label)}</div></div>'
            f'<div class="dt-kpi tone-brand">'
            f'<div class="dt-kpi-label">报告章节</div>'
            f'<div class="dt-kpi-val tabular">{len(sections)}</div></div>'
        )

    # 进度条摘要（最多取首个 bars 章节的前 3 条）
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
                    f'<span class="tabular">{_esc(item.get("value", f"{pct:.1f}%"))}</span></div>'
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
            f'<div class="dt-alert {kind}"><strong>{"【失败】" if kind == "fail" else "【关注】"}</strong>{_esc(txt)}</div>'
            for kind, txt in alerts
        )
        alerts_html = f'<div><h3 class="dt-sec-title">重点关注项</h3><div class="dt-alerts">{items_html}</div></div>'

    rec_html = f'<p class="dt-rec"><strong>建议：</strong>{_esc(summary["recommendation"])}</p>' if summary.get("recommendation") else ""
    time_text = meta.get("generatedAt") or "北京时间 (+08:00)"
    run_id = meta.get("runId") or meta.get("taskId") or "—"

    card = (
        '<div class="dt-card">'
        '<div class="dt-topbar">'
        f'<div class="dt-brand">{brand_svg}<span class="dt-divider"></span><span class="dt-kind">测试执行简报</span></div>'
        f'<div class="dt-badges">{_pill(meta["reportType"], "neutral")}{_pill(env_label, env_tone)}</div>'
        '</div>'
        '<div class="dt-body">'
        '<div class="dt-head">'
        f'<div><h1 class="dt-title">{_esc(meta["title"])}</h1>'
        f'{"<p class=\"dt-sub\">" + _esc(meta["subtitle"]) + "</p>" if meta.get("subtitle") else ""}'
        '</div>'
        f'<span class="pill pill-{st_tone} pill-lg">{_esc(st_label)}</span>'
        '</div>'
        f'<div class="dt-verdict tone-{st_tone}"><p class="dt-headline">{_esc(summary.get("headline") or meta["title"])}</p>{rec_html}</div>'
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

    # 能力域覆盖汇总
    domain_stats = []
    for dom in domains:
        dom_cases = [c for c in merged_cases if c["domainId"] == dom["id"]]
        d_total = len(dom_cases)
        d_exec = sum(1 for c in dom_cases if c["status"] in ("passed", "failed"))
        d_pass = sum(1 for c in dom_cases if c["status"] == "passed")
        d_fail = sum(1 for c in dom_cases if c["status"] == "failed")
        d_block = sum(1 for c in dom_cases if c["status"] == "blocked")
        d_tags = len(dom.get("tags") or [])
        domain_stats.append(
            {
                "id": dom["id"],
                "name": dom["name"],
                "total": d_total,
                "executed": d_exec,
                "passed": d_pass,
                "failed": d_fail,
                "blocked": d_block,
                "tagCount": d_tags,
            }
        )

    # 自动摘要兜底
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
            f"本次实际耗时 {_fmt_duration(meta.get('durationMs'))}，积分消耗 {meta.get('pointsConsumed', '—')}，数据清理：{CLEANUP_LABEL_MAP.get(cleanup_status, cleanup_status)}。",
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
    dirty_txt = "（dirty）" if meta.get("worktreeDirty") is True else ("（clean）" if meta.get("worktreeDirty") is False else "")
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

    sec1_title = f"{heading_prefix}一、测试结论与评审签核" if not heading_prefix else f"{heading_prefix}结论与指标总览"
    bullets_html = "".join(f"<li>{_esc(b)}</li>" for b in model["bullets"])
    total = max(1, model["total"])
    p_w = counts["passed"] / total * 100
    f_w = counts["failed"] / total * 100
    b_w = counts["blocked"] / total * 100
    n_w = counts["not_run"] / total * 100

    parts.extend(
        [
            '<section class="a4-section">',
            f'<h2 class="a4-h2"><span>{_esc(sec1_title)}</span>{_pill(model["verdictLabel"], model["verdictTone"])}</h2>',
            f'<div class="summary-box tone-{model["verdictTone"]}">'
            f'<p class="summary-headline">{_esc(model["headline"])}</p>'
            f'<ul class="summary-list">{bullets_html}</ul>'
            f'<div class="summary-rec"><strong>评审建议：</strong>{_esc(model["recommendation"])}</div>'
            '</div>',
            '<div class="kpi-grid">'
            f'<div class="kpi-card tone-{model["verdictTone"]}"><div class="kpi-label">执行通过率</div>'
            f'<div class="kpi-value tabular">{_esc(pass_rate_txt)}</div>'
            f'<div class="kpi-sub tabular">{counts["passed"]} 通过 / {model["executed"]} 已执行</div></div>'
            f'<div class="kpi-card tone-ok"><div class="kpi-label">四态统计</div>'
            f'<div class="kpi-value tabular">{counts["passed"]}/{counts["failed"]}/{counts["blocked"]}/{counts["not_run"]}</div>'
            '<div class="kpi-sub">通过 / 失败 / 阻塞 / 未执行</div></div>'
            f'<div class="kpi-card tone-brand"><div class="kpi-label">全集覆盖进度</div>'
            f'<div class="kpi-value tabular">{model["covRate"]:.0f}%</div>'
            f'<div class="kpi-sub tabular">{model["total"] - counts["not_run"]} / {model["total"]} 用例</div></div>'
            f'<div class="kpi-card tone-{cleanup_tone}"><div class="kpi-label">数据自清理</div>'
            f'<div class="kpi-value">{_esc(cleanup_lbl)}</div>'
            f'<div class="kpi-sub tabular">耗时 {_esc(_fmt_duration(meta.get("durationMs")))}</div></div>'
            '</div>',
            '<div class="dist-bar" aria-label="四态比例条">'
            f'<div class="dist-seg ok" style="width:{p_w:.1f}%"></div>'
            f'<div class="dist-seg fail" style="width:{f_w:.1f}%"></div>'
            f'<div class="dist-seg block" style="width:{b_w:.1f}%"></div>'
            f'<div class="dist-seg notrun" style="width:{n_w:.1f}%"></div>'
            '</div>',
            _render_sign_table() if include_header else "",
            '</section>',
        ]
    )

    # 二、环境配置基线
    parts.extend(
        [
            '<section class="a4-section">',
            f'<h2 class="a4-h2"><span>{"二、测试环境与基线配置" if include_header else heading_prefix + "环境配置"}</span>'
            f'<span class="muted" style="font-size:7.5pt;font-weight:400;">{_esc(env_cfg.get("source") or "未采集")}</span></h2>',
            '<div class="kv-grid">'
            f'<div class="kv-item"><div class="kv-label">主对话模型</div><div class="kv-value mono">{_esc(env_cfg.get("primaryModel") or "未采集")}</div></div>'
            f'<div class="kv-item"><div class="kv-label">备选 / 降级模型</div><div class="kv-value mono">{_esc(env_cfg.get("fallbackModel") or "未采集")}</div></div>'
            f'<div class="kv-item"><div class="kv-label">生图模型池</div><div class="kv-value mono">{_esc(env_cfg.get("imageGenModel") or "未采集")}</div></div>'
            f'<div class="kv-item"><div class="kv-label">视觉 / 追问模型</div><div class="kv-value mono">{_esc(env_cfg.get("visionFollowupModel") or "未采集")}</div></div>'
            f'<div class="kv-item"><div class="kv-label">上下文压缩阈值</div><div class="kv-value mono tabular">{_esc(env_cfg.get("compactionThreshold") or "未采集")}</div></div>'
            f'<div class="kv-item"><div class="kv-label">工具与沙箱限制</div><div class="kv-value mono">{_esc(env_cfg.get("toolLimits") or "未采集")}</div></div>'
            '</div>',
            '</section>',
        ]
    )

    # 三、能力域覆盖与用例执行明细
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
            '<p class="muted" style="font-size:7.6pt;margin:4px 0 0;"><strong>实测校准：</strong>'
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
            '<div class="case-block">'
            f'<div class="case-block-head"><span class="case-block-title"><span class="mono">{_esc(c["id"])}</span> · {_esc(c["title"])}</span>{_pill(sl, st)}</div>'
            f'<div class="case-block-meta">{_esc(" ｜ ".join(meta_bits))}</div>'
            f'<p class="case-block-summary"><strong>执行结论：</strong>{_esc(c["summary"] or c["goal"])}</p>'
            f'{steps_html}{calib_html}'
            '</div>'
        )

    parts.extend(
        [
            '<section class="a4-section">',
            f'<h2 class="a4-h2"><span>{"三、能力域覆盖与用例执行明细" if include_header else heading_prefix + "用例执行明细"}</span></h2>',
            '<div class="a4-table-keep">',
            '<h3 class="a4-h3">3.1 核心能力域覆盖汇总</h3>',
            '<table class="a4-table"><thead><tr>'
            '<th>能力域</th><th class="align-center">能力标签数</th><th class="align-center">已执行 / 总数</th>'
            '<th class="align-center">通过 / 失败 / 阻塞</th><th class="align-center">域状态</th>'
            f'</tr></thead><tbody>{"".join(dom_rows)}</tbody></table></div>',
            '<h3 class="a4-h3">3.2 全量用例执行总表</h3>',
            '<table class="a4-table"><thead><tr>'
            '<th style="width:10%">编号</th><th style="width:20%">用例名称</th><th style="width:9%" class="align-center">状态</th>'
            '<th style="width:9%" class="align-right">耗时</th><th style="width:13%">关键指标</th>'
            '<th style="width:9%" class="align-center">清理</th><th style="width:30%">结论摘要</th>'
            f'</tr></thead><tbody>{"".join(overview_rows)}</tbody></table>',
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

    # 四、观测轨迹与事实边界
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
        '<table class="a4-table"><thead><tr>'
        '<th style="width:11%">用例</th><th style="width:25%">threadId</th>'
        '<th style="width:34%">runId 列表</th><th style="width:30%">数据清理核验</th>'
        f'</tr></thead><tbody>{"".join(trace_rows)}</tbody></table>'
        if trace_rows
        else '<p class="section-desc">当前无已执行用例的观测轨迹。</p>'
    )

    def _note_card(title: str, items: list[str], fallback: str, badge_tone: str) -> str:
        lis = "".join(f"<li>{_esc(x)}</li>" for x in (items if items else [fallback]))
        return (
            '<div class="info-card">'
            f'<div class="info-card-head"><h3 class="info-card-title">{_esc(title)}</h3>{_pill(title[:2], badge_tone)}</div>'
            f'<ul class="fact-list">{lis}</ul></div>'
        )

    parts.extend(
        [
            '<section class="a4-section">',
            f'<h2 class="a4-h2"><span>{"四、观测轨迹、清理台账与事实边界" if include_header else heading_prefix + "观测轨迹与事实边界"}</span></h2>',
            trace_html,
            '<div class="cards-grid">'
            + _note_card("已证实事实（Facts）", list(notes.get("facts") or []), "详见上述分步核验与证据。", "ok")
            + _note_card("待验证推断（Inferences）", list(notes.get("inferences") or []), "暂无额外推断。", "brand")
            + _note_card("缺失证据与限制（Gaps）", list(notes.get("gaps") or []), "未执行项已在上表单独列出。", "block")
            + _note_card("口径校准（Calibrations）", list(notes.get("calibrations") or []), "暂无口径校准记录。", "neutral")
            + '</div>',
            '</section>',
        ]
    )
    return "\n".join(p for p in parts if p)


def render_suite_a4_html(merged_payload: dict[str, Any], catalog: dict[str, Any]) -> str:
    """将 kb-suite-001-report.v1（含单环境/合并/--compare-envs）渲染为正式 A4 HTML。"""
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
            '<header class="doc-header"><div>'
            f'<div class="doc-brand-row">{brand_svg}<span class="doc-brand-divider"></span>'
            '<span class="doc-kicker">跨环境对比正式测试报告 · KB-SUITE-001</span></div>'
            f'<h1 class="doc-title">KuaiBuddy 跨环境回归对比报告（{_esc(envs_txt)}）</h1>'
            '<p class="doc-subtitle">各环境数据独立统计，不跨环境合并汇总。</p>'
            '</div><div class="verdict-stamp tone-brand"><span class="verdict-stamp-label">对比模式</span>'
            f'<span class="verdict-stamp-value">{len(models)} 个环境</span></div></header>',
            '<section class="a4-section"><h2 class="a4-h2"><span>一、各环境结果横向对比总览</span></h2>'
            '<table class="a4-table"><thead><tr><th>环境</th><th class="align-center">结论</th><th class="align-center">通过率</th>'
            '<th class="align-center">通过/失败/阻塞/未执行</th><th class="align-center">数据清理</th><th>Run ID</th></tr></thead>'
            f'<tbody>{"".join(cmp_rows)}</tbody></table>{_render_sign_table()}</section>',
        ]
        for idx, m in enumerate(models, 1):
            env_name = str(m["meta"].get("env", "")).upper()
            body_parts.append(
                f'<div style="break-before:page;page-break-before:always;"></div>'
                f'<h2 class="a4-h2" style="margin-top:0;"><span>{_cn_index(idx + 1)}、{_esc(env_name)} 环境详细报告</span></h2>'
                + _render_single_suite_a4_body(m, heading_prefix=f"{env_name} · ", include_header=False)
            )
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
    """将 kb-suite-001-report.v1 渲染为 720px 钉钉执行简报截图 HTML。"""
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
                f'<div style="border:1px solid #e5eaf1;border-radius:10px;padding:12px 14px;background:#ffffff;display:grid;gap:8px;">'
                f'<div style="display:flex;justify-content:space-between;align-items:center;">'
                f'<strong style="font-size:15px;color:#172033;">{_esc(str(m["meta"].get("env", "")).upper())} 环境</strong>'
                f'{_pill(m["verdictLabel"], m["verdictTone"])}</div>'
                f'<div style="font-size:13px;color:#344155;">通过率 <strong class="tabular">{pr}</strong> · '
                f'通过 <strong class="tabular">{c["passed"]}</strong> / 失败 <strong class="tabular">{c["failed"]}</strong> / '
                f'阻塞 <strong class="tabular">{c["blocked"]}</strong> / 未执行 <strong class="tabular">{c["not_run"]}</strong></div>'
                '<div class="dist-bar">'
                f'<div class="dist-seg ok" style="width:{c["passed"]/t*100:.1f}%"></div>'
                f'<div class="dist-seg fail" style="width:{c["failed"]/t*100:.1f}%"></div>'
                f'<div class="dist-seg block" style="width:{c["blocked"]/t*100:.1f}%"></div>'
                f'<div class="dist-seg notrun" style="width:{c["not_run"]/t*100:.1f}%"></div>'
                '</div>'
                f'<div style="font-size:12px;color:#667085;">{_esc(m["headline"])}</div>'
                '</div>'
            )
        card = (
            '<div class="dt-card">'
            f'<div class="dt-topbar"><div class="dt-brand">{brand_svg}<span class="dt-divider"></span><span class="dt-kind">跨环境回归简报</span></div>'
            f'<div class="dt-badges">{_pill("KB-SUITE-001", "brand")}{_pill(envs_txt, "neutral")}</div></div>'
            f'<div class="dt-body">'
            f'<div class="dt-head"><div><h1 class="dt-title">KuaiBuddy 跨环境回归对比</h1>'
            '<p class="dt-sub">各环境独立统计，不跨环境混合计算通过率</p></div>'
            f'<span class="pill pill-brand pill-lg">{len(models)} 个环境</span></div>'
            f'<div style="display:grid;gap:10px;">{"".join(env_cards)}</div>'
            '</div>'
            '<div class="dt-footer"><span>口径：<strong>北京时间 (+08:00)</strong></span><span>完整分步证据详见 A4 正式测试报告</span></div>'
            '</div>'
        )
        return _wrap_dingtalk_html(f"KB-SUITE-001 跨环境简报 ({envs_txt})", card, standalone_preview=standalone_preview)

    model = normalize_suite_model(merged_payload, catalog)
    meta = model["meta"]
    counts = model["counts"]
    total = max(1, model["total"])
    env_raw = str(meta.get("env") or "preprod")
    env_label, env_tone = ENV_DISPLAY_MAP.get(env_raw, (env_raw, "brand"))
    suite_id = meta.get("suiteId") or "KB-SUITE-001"
    pass_rate_txt = f"{model['passRate']:.1f}%" if model["passRate"] is not None else "—"
    cleanup_lbl = CLEANUP_LABEL_MAP.get(model["cleanupStatus"], model["cleanupStatus"])
    cleanup_tone = "ok" if model["cleanupVerified"] else ("fail" if model["cleanupStatus"] == "failed" else "block")
    dur_txt = _fmt_duration(meta.get("durationMs"))
    pts_txt = f"{meta['pointsConsumed']} 积分" if meta.get("pointsConsumed") is not None else "未统计积分"

    # 置顶失败/阻塞警示
    alert_items = []
    for c in model["cases"]:
        if c["status"] == "failed":
            alert_items.append(
                f'<div class="dt-alert fail"><strong>【失败】{_esc(c["id"])} · {_esc(c["title"])}：</strong>'
                f'{_esc(c["summary"] or c["title"])}</div>'
            )
        elif c["status"] == "blocked":
            alert_items.append(
                f'<div class="dt-alert block"><strong>【阻塞】{_esc(c["id"])} · {_esc(c["title"])}：</strong>'
                f'{_esc(c["summary"] or c["title"])}</div>'
            )
    alerts_html = (
        f'<div><h3 class="dt-sec-title">异常与阻塞项置顶</h3><div class="dt-alerts">{"".join(alert_items)}</div></div>'
        if alert_items
        else ""
    )

    # 紧凑已执行用例表（失败/阻塞排前面）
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
            f'<td class="tabular" style="color:#667085;white-space:nowrap;">{_esc(" · ".join(bits))}</td>'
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

    badges = [_pill(env_label, env_tone)]
    if model["isDemo"]:
        badges.append(_pill("演示样例", "neutral"))

    time_str = meta.get("finishedAt") or meta.get("startedAt") or "北京时间 (+08:00)"
    primary_model = str(model["envConfig"].get("primaryModel") or meta.get("modelSummary") or "未采集")
    run_id = str(meta.get("runId") or "—")

    card = (
        '<div class="dt-card">'
        '<div class="dt-topbar">'
        f'<div class="dt-brand">{brand_svg}<span class="dt-divider"></span><span class="dt-kind">测试执行简报</span></div>'
        f'<div class="dt-badges">{"".join(badges)}</div>'
        '</div>'
        '<div class="dt-body">'
        '<div class="dt-head">'
        f'<div><h1 class="dt-title">{_esc(suite_id)} 核心能力回归</h1>'
        f'<p class="dt-sub">任务：{_esc(meta.get("taskId") or "无（单次请求）")} · 模型：{_esc(primary_model[:34])}</p></div>'
        f'<span class="pill pill-{model["verdictTone"]} pill-lg">{_esc(model["verdictLabel"])}</span>'
        '</div>'
        f'<div class="dt-verdict tone-{model["verdictTone"]}">'
        f'<p class="dt-headline">{_esc(model["headline"])}</p>'
        f'<p class="dt-rec"><strong>建议：</strong>{_esc(model["recommendation"])}</p>'
        '</div>'
        '<div class="dt-kpis">'
        f'<div class="dt-kpi tone-{model["verdictTone"]}"><div class="dt-kpi-label">执行通过率</div>'
        f'<div class="dt-kpi-val tabular">{_esc(pass_rate_txt)}</div>'
        f'<div class="dt-kpi-sub tabular">{counts["passed"]} 通过 / {model["executed"]} 已执行</div></div>'
        f'<div class="dt-kpi tone-brand"><div class="dt-kpi-label">覆盖用例</div>'
        f'<div class="dt-kpi-val tabular">{model["total"] - counts["not_run"]}/{model["total"]}</div>'
        f'<div class="dt-kpi-sub tabular">覆盖率 {model["covRate"]:.0f}%</div></div>'
        '<div class="dt-kpi tone-brand"><div class="dt-kpi-label">耗时与积分</div>'
        f'<div class="dt-kpi-val tabular" style="font-size:17px;">{_esc(dur_txt)}</div>'
        f'<div class="dt-kpi-sub tabular">{_esc(pts_txt)}</div></div>'
        f'<div class="dt-kpi tone-{cleanup_tone}"><div class="dt-kpi-label">数据自清理</div>'
        f'<div class="dt-kpi-val" style="font-size:17px;">{_esc(cleanup_lbl)}</div>'
        f'<div class="dt-kpi-sub">{_esc(str(meta.get("cleanupNote") or "")[:20] or "核验记录见详情")}</div></div>'
        '</div>'
        '<div class="dist-wrap">'
        '<div class="dist-bar">'
        f'<div class="dist-seg ok" style="width:{counts["passed"]/total*100:.1f}%"></div>'
        f'<div class="dist-seg fail" style="width:{counts["failed"]/total*100:.1f}%"></div>'
        f'<div class="dist-seg block" style="width:{counts["blocked"]/total*100:.1f}%"></div>'
        f'<div class="dist-seg notrun" style="width:{counts["not_run"]/total*100:.1f}%"></div>'
        '</div>'
        '<div class="dist-legend">'
        f'<span><i class="dot ok"></i>通过 <strong class="tabular">{counts["passed"]}</strong></span>'
        f'<span><i class="dot fail"></i>失败 <strong class="tabular">{counts["failed"]}</strong></span>'
        f'<span><i class="dot block"></i>阻塞 <strong class="tabular">{counts["blocked"]}</strong></span>'
        f'<span><i class="dot notrun"></i>未执行 <strong class="tabular">{counts["not_run"]}</strong></span>'
        '</div></div>'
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
