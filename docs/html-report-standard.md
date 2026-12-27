# KuaiBuddy HTML 报告统一规范

本规范是本工作区所有 HTML 测试报告、排查报告、评测对比报告与预览 HTML Artifact 的**唯一视觉与结构标准**。目标是消除不同任务临时手写 HTML 导致的风格割裂、暗色模式缺失、移动端表格错乱与外发泄密风险。

> **核心原则**：视觉风格以 KuaiBuddy 前端设计体系（对齐 `ui-kuai-buddy/src/styles/tokens.css` 与 [KB-SUITE-001 基准模板](../.agents/skills/kb-suite-runner/assets/kb-suite-001-report.html)）为唯一真源；**优先数据驱动渲染，不再为单次报告手写独立风格页面**。

---

## 1. 模板路由表（按场景强制选型）

生成任何 HTML 报告或预览 Artifact 前，必须按场景路由到对应模板或渲染器：

| 报告场景 | 必须使用的入口 | 视觉基线 | 说明 |
|---|---|---|---|
| `KB-SUITE-001` 核心回归 / 多 Run 合并 / 跨环境对比 | `suite_helper.py check-and-render`（底层使用 [kb-suite-001-report.html](../.agents/skills/kb-suite-runner/assets/kb-suite-001-report.html)） | KuaiBuddy 视觉基准（原源） | 含能力域矩阵、双环形图、6 格环境配置与证据校验门禁，详见 [KB-SUITE-001 报告规范](../.agents/skills/kb-suite-runner/references/report-schema-and-style.md) |
| **其他所有报告**：发版预检、冒烟汇总、线上 Badcase 质量巡检、模型横向评测、Prompt Cache / 积分 / 记忆专项、故障时间线排查、对话复盘、Antigravity 预览 Artifact | [templates/report-base/render_report.py](../templates/report-base/render_report.py)（Schema `kb-generic-report.v1`） | 共享 [tokens.css](../templates/report-base/tokens.css) | 写结构化 JSON 后一键渲染为离线单文件 HTML，自带脱敏与凭据门禁，详见 [通用模板使用说明](../templates/report-base/README.md) |

> **禁止事项**：禁止脱离上述两个标准渲染入口手写自创配色（如随机渐变背景、独立绿色/紫色/赛博霓虹主题）、引入外部 CDN 字体/脚本/图表库，或在报告中硬编码仅浅色或仅深色样式。

---

## 2. 视觉语言与统一 Token 体系

所有模板共享同一套浅/深双色语义 Token，定义在 [templates/report-base/tokens.css](../templates/report-base/tokens.css) 中，并与 [kb-suite-001-report.html](../.agents/skills/kb-suite-runner/assets/kb-suite-001-report.html) 保持 1:1 同步（由自动化单测门禁校验）。

### 2.1 色彩语义表

| 语义角色 | CSS 变量 | 浅色基准（Light） | 深色基准（Dark） | 使用场景 |
|---|---|---|---|---|
| 页面画布 | `--kb-bg` / `--kb-bg-subtle` | `#fbfbfa` / `#f4f5f7` | `#141414` / `#1a1a1a` | 页面底色、表头/次级容器底色 |
| 卡片表面 | `--kb-surface` / `--kb-surface-muted` | `#ffffff` / `#f8fafc` | `#1f1f1f` / `#262626` | 卡片、顶栏、只读指标格、代码块底色 |
| 文本层级 | `--kb-text-strong` / `--kb-text` / `--kb-text-sec` / `--kb-text-muted` | `#172033` / `#344155` / `#667085` / `#778398` | `rgba(255,255,255,0.95 / 0.85 / 0.66 / 0.48)` | 标题、正文、次级说明、时间戳与占位 |
| 边框分隔 | `--kb-border` / `--kb-border-strong` | `#e5eaf1` / `#cfd8e4` | `rgba(255,255,255,0.11 / 0.19)` | 卡片边线、表格分隔线、按钮描边 |
| 品牌主色 | `--kb-brand` / `--kb-brand-hover` | `#007cef` / `#0062bf` | `#4da3ff` / `#70b7ff` | 主按钮、高亮链接、焦点轮廓、进度条默认色 |
| 通过 / 正常 | `--kb-ok` / `--kb-ok-bg` / `--kb-ok-border` | `#15803d` / `#ecfdf3` / `#bbf7d0` | `#4ade80` / `rgba(22,134,80,0.22)` / `rgba(74,222,128,0.36)` | `passed`、达标、正向提升 |
| 失败 / 阻断 | `--kb-fail` / `--kb-fail-bg` / `--kb-fail-border` | `#c83232` / `#fff1f0` / `#fecaca` | `#f87171` / `rgba(210,73,73,0.22)` / `rgba(248,113,113,0.38)` | `failed`、P0/P1 缺陷、告警拦截 |
| 阻塞 / 风险 | `--kb-block` / `--kb-block-bg` / `--kb-block-border` | `#b45309` / `#fffbeb` / `#f6d58a` | `#f6c453` / `rgba(180,83,9,0.24)` / `rgba(246,196,83,0.42)` | `blocked`、P2、待核实/风险提醒 |
| 未执行 / 中性 | `--kb-notrun` / `--kb-notrun-bg` / `--kb-notrun-border` | `#64748b` / `#f1f5f9` / `#cbd5e1` | `#94a3b8` / `rgba(148,163,184,0.14)` / `rgba(148,163,184,0.28)` | `not_run`、信息标签、基线参考 |

### 2.2 字体、圆角与层级

- **无衬线正文字体**：`"PingFang SC", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif`（零外链字体，确保离线与 PDF 导出一致）。
- **等宽字体**：`ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace`，用于 `runId`、`sessionId`、耗时、版本 SHA、命令与 JSON 片段。
- **等宽数字对齐**：所有 KPI 指标、百分比、耗时、积分与表格数值列必须使用 `.tabular`（`font-variant-numeric: tabular-nums`）。
- **圆角体系**：大卡片 `--kb-radius-lg: 14px`、内嵌容器 `--kb-radius-md: 10px`、按钮/输入框/表格壳 `--kb-radius-sm: 6px`、状态胶囊 `999px`。
- **阴影节制**：仅卡片使用轻量 `--kb-shadow-sm: 0 1px 2px rgba(15, 23, 42, 0.05)`，不用厚重发光或霓虹投影。

### 2.3 深浅色主题机制（现代 Web 规范）

所有 HTML 报告必须统一实现同一套无闪烁双态主题切换机制：
1. `<head>` 内声明 `<meta name="color-scheme" content="light dark" />`，紧随其后放一段极简同步内联 `<script>` 从 `localStorage.getItem("kb-report-color-scheme")` 恢复覆盖值（包在 `try/catch` 中），防止首屏闪烁（FOUC）。
2. `:root` 保持基础声明 `color-scheme: light dark`，通过 `:has(> head > meta[name="color-scheme"][content="dark"|"light"])` 把 `<meta>` 映射回 CSS `color-scheme`，并结合 `@media (prefers-color-scheme: dark)` 兜底与 `@supports (color: light-dark(white, black))` 现代分支；禁用 JS 时仍自动跟随系统主题。
3. 顶栏双态切换按钮统一复用 `localStorage` 键名 `kb-report-color-scheme`：切回当前系统一致的配色时**删除**存储键（恢复跟随系统）而非写死；监听 `window` 的 `storage` 事件实现多标签同步；不因 `matchMedia` 变化主动清除用户已固定的覆盖项。

---

## 3. 页面骨架与标准组件语法

### 3.1 统一页面骨架

1. **吸顶顶栏（`.topbar`）**：
   - 左侧：KuaiBuddy 官方单色矢量字标（`currentColor` 随主题切换）+ 分隔线 + 报告类型/标题 + 环境与状态胶囊（`.pill`）。
   - 右侧：统一操作按钮组（按模板能力提供 `导出 JSON`、`打印 / PDF` 与深浅色切换）。
2. **主内容容器（`.shell`）**：最大宽度 `1420px`，居中 `20px 24px 60px`，卡片垂直间距 `18px`。
3. **结论首屏（Hero + KPI）**：
   - 首屏必须一眼给出**结论标题 + 状态胶囊 + 一句话核心摘要 + 建议/放行口径**；
   - 紧接 3～6 格等宽 KPI 指标条（`.kpi-grid`），禁止把大段流水日志直接堆在首屏。
4. **模块化正文卡片（`.panel-card`）**：每张卡片只表达一个独立主题（环境配置、用例/维度明细、模型对比、指标柱状分布、排查时间线、风险与建议），使用通用渲染器内置的 8 类积木块组合。

### 3.2 响应式数据表格规范

- 表格外层必须包裹 `<div tabindex="0" role="region" aria-labelledby="..." class="table-wrapper">`，启用 `container-type: inline-size` 以保证键盘可滚与容器自适应。
- 使用 `border-collapse: separate; border-spacing: 0`，固定表头（`thead`）与首列行头（`tbody th`）。
- 当容器宽度 `< 640px` 时，通过 `@container (width < 640px)` 自动转为堆叠卡片视图：隐藏 `thead`，通过 `td[data-label]::before` 注入中文列标签，避免窄屏横向挤压或截断。

### 3.3 双格式交付规范（A4 正式测试报告与钉钉执行简报截图）

除 1420px 宽屏离线交互 HTML 外，两套报告渲染入口均已内置 [export_formats.py](../templates/report-base/export_formats.py)，支持在**通过同一套脱敏与凭据门禁后**一键导出以下两种标准交付物：

| 交付格式 | 参数 | 排版规格 | 适用场景 |
|---|---|---|---|
| **A4 纸正式测试报告**（PDF / 打印版 HTML） | `--a4-pdf <out.pdf>` / `--a4-html <out.html>` | `210mm × 297mm` A4 纵向版心（182mm 净宽）、原生 `@page` 页眉/页脚/页码、正式受控文头与档案元数据表、**三栏评审签核栏**、跨页不断表头、强制浅色印刷、代码块自动展开 | 发版评审归档、测试部正式交付、打印签字、邮件附件 |
| **钉钉执行结果简报截图**（2x 长图 PNG / 预览 HTML） | `--dingtalk-png <out.png>` / `--dingtalk-html <out.html>` | `720px` 逻辑宽 × `@2x` Retina（**1440px 物理像素宽**）、哨兵底色自动精确裁切底边空白；包含顶栏、主标题与结论胶囊、4 格核心 KPI、四态比例条、**异常/阻塞项置顶高亮**、紧凑结果表与北京时间页脚 | 钉钉群播报、手机/桌面聊天气泡免缩放一屏速览 |

- 交互版 HTML 的 `@media print` 也已统一升级为 A4 纵向强制浅色印刷模式，禁用 `sticky` 表头重叠与窄屏卡片折叠，`kb-suite-001-report.html` 在打印时自动展开全部主内容页签与已执行用例明细。
- 导出 PDF / PNG 依赖本机 Google Chrome / Chromium / Edge（可通过环境变量 `KB_REPORT_BROWSER` 显式指定路径）；无浏览器环境仍可正常输出 `--a4-html` 与 `--dingtalk-html`。

```bash
# 通用报告：一条命令同时输出交互 HTML + A4 正式报告 PDF + 钉钉 2x 长图 PNG
python3 templates/report-base/render_report.py \
  --data report.json \
  --out report.html \
  --a4-pdf report-a4.pdf \
  --dingtalk-png report-dingtalk.png

# KB-SUITE-001 回归报告：一条命令同时输出三份交付物（支持 --compare-envs）
python3 .agents/skills/kb-suite-runner/scripts/suite_helper.py check-and-render \
  --data "<RUN_DIR>/artifacts/report-data.json" \
  --out "<RUN_DIR>/artifacts/report.html" \
  --a4-pdf "<RUN_DIR>/artifacts/report-a4.pdf" \
  --dingtalk-png "<RUN_DIR>/artifacts/report-dingtalk.png"
```

---

## 4. 安全、脱敏与离线单文件红线

1. **零外链离线自包含**：生成的 HTML 报告必须可离线双击打开或通过 IM/邮件直接分享，严禁引入外部 CDN 的 `<link rel="stylesheet">`、`<script src="http...">`、Google Fonts 或远程图表库。
2. **严格服务端转义（零 XSS）**：由 Python 渲染器生成的正文一律经 `html.escape()` 转义；内嵌 `<script type="application/json">` 必须转义 `</` 为 `<\/`，防止闭合脚本标签注入。
3. **全文件凭据红线（不可绕过）**：任何报告（含本机内部排查）均严禁出现 Bearer Token、JWT（`eyJ...`）、Langfuse Key（`sk-lf-`/`pk-lf-`）或明文 `accessToken`/`refreshToken`/`password`/`secretKey`/`apiKey`/`authorization` 值。
4. **外发内部引用拦截**：默认外发模式下禁止暴露工作区内部路径与工程术语（`KB-SUITE-001.md`、`docs/knowledge.md`、`render_suite_report`、`.runtime/`、`AGENTS.md`、`Agent 实测归纳`、`.agents/skills/` 及知识编号 `K-\d{3,}`）。仅当确实生成**本机内部排查报告**时，可显式传 `--allow-internal` 放行内部路径引用（凭据红线仍强制阻断）。
5. **时间与事实口径**：所有展示时间统一为北京时间（`+08:00`）；明确区分已证实事实、待验证推断与缺失证据；未执行项不得计入通过。

---

## 5. 产物存放与防漂移门禁

- **存放位置**：真实运行产出的 HTML 报告与源 JSON 一律保存在对应 `.runtime/` 目录（遵循 [AGENTS.md](../AGENTS.md#任务与执行)），严禁提交 Git；如在 Antigravity 客户端对话中向用户展示 HTML 报告，需按宿主规范同时输出可预览的 HTML Artifact。
- **自动化防漂移校验**：[templates/report-base/test_render_report.py](../templates/report-base/test_render_report.py) 自动校验 `templates/report-base/tokens.css` 与 [kb-suite-001-report.html](../.agents/skills/kb-suite-runner/assets/kb-suite-001-report.html) 的核心浅/深色 Token 一致性。调整配色时须同步更新两处并运行全套单测。
