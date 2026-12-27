# KuaiBuddy 通用 HTML 报告渲染模板（`report-base`）

本目录提供工作区统一的**样式 Token 库**与**通用单文件 HTML 报告渲染器**，落实现代 Web 规范与 [KuaiBuddy HTML 报告统一规范](../../docs/html-report-standard.md)。

适用于除 `KB-SUITE-001` 主回归（走 `kb-suite-runner`）之外的**全部测试与排查报告**：发版预检、冒烟汇总、线上 Badcase 质量巡检、模型横向评测、Prompt Cache / 积分 / 记忆专项验证、线上事故时间线复盘与 Antigravity 预览 Artifact。

## 文件说明

| 文件 | 作用 |
|---|---|
| [tokens.css](tokens.css) | 共享浅/深双色设计 Token 与基础组件样式（与 `kb-suite-001-report.html` 保持 1:1 同步） |
| [report.html](report.html) | 离线单文件 HTML 骨架（含 KuaiBuddy 矢量字标、无闪烁双态主题切换、JSON 导出与打印适配） |
| [render_report.py](render_report.py) | 纯 Python 3.9+ 标准库 CLI：校验 `kb-generic-report.v1` JSON、执行凭据与脱敏门禁并服务端转义渲染单文件 HTML / 调度双格式导出 |
| [export_formats.py](export_formats.py) | 共享双格式导出引擎：A4 纸正式测试报告（`--a4-html` / `--a4-pdf`）与钉钉执行简报 `@2x` 自动裁边截图（`--dingtalk-html` / `--dingtalk-png`） |
| [sample.json](sample.json) | 虚构非敏感示例数据，展示全部 8 种正文积木块 |
| [test_render_report.py](test_render_report.py) | 单元测试 + 样式 Token 一致性防漂移门禁 |

## 快速使用

```bash
# 1. 渲染内置虚构示例（用于预览视觉效果）
python3 templates/report-base/render_report.py --sample --out .runtime/scratch/demo-report.html

# 2. 校验并渲染自己的报告数据（默认启用外发脱敏与凭据门禁）
python3 templates/report-base/render_report.py \
  --data .runtime/requests/xxx/artifacts/report.json \
  --out .runtime/requests/xxx/artifacts/report.html

# 3. 仅校验 JSON 结构与脱敏红线（不输出文件）
python3 templates/report-base/render_report.py --data report.json --check-only

# 4. 本机内部排查报告允许包含工作区路径引用（凭据红线仍强制阻断）
python3 templates/report-base/render_report.py \
  --data .runtime/scratch/xxx/incident.json \
  --out .runtime/scratch/xxx/incident.html \
  --allow-internal

# 5. 一键导出 A4 纸正式测试报告（PDF）与钉钉 2x 执行简报截图（PNG）
python3 templates/report-base/render_report.py --sample \
  --out .runtime/scratch/demo-report.html \
  --a4-pdf .runtime/scratch/demo-a4.pdf \
  --dingtalk-png .runtime/scratch/demo-dingtalk.png

# 6. 运行渲染器单测与跨模板 Token 一致性检查
python3 -m unittest discover -s templates/report-base -p 'test_*.py' -v
```

## 数据结构速查（`kb-generic-report.v1`）

```json
{
  "schemaVersion": "kb-generic-report.v1",
  "meta": {
    "title": "报告主标题",
    "subtitle": "副标题说明（可选）",
    "reportType": "发版预检 | 专项验证 | 模型对比 | 故障排查 | 效果复盘 | 质量分析",
    "env": "preprod",
    "status": "passed | failed | blocked | risk | info",
    "statusLabel": "自定义状态胶囊文案（可选）",
    "generatedAt": "2026-12-25 16:40:00 +08:00",
    "taskId": "无（单次请求）",
    "runId": "可选运行 ID",
    "badges": [{ "text": "v1.16", "tone": "brand" }],
    "footerNote": "页脚口径说明（可选）"
  },
  "summary": {
    "headline": "一句话核心结论",
    "highlights": ["关键事实 1", "关键事实 2"],
    "recommendation": "放行建议或下一步动作（可选）"
  },
  "kpis": [
    { "label": "指标名", "value": "6 / 6", "sub": "补充说明", "tone": "ok" }
  ],
  "sections": [
    { "title": "章节标题", "desc": "可选章节导语", "badge": { "text": "只读", "tone": "neutral" }, "type": "kv_grid | table | comparison | bars | timeline | callout | cards | list", "..." : "..." }
  ]
}
```

### 8 种标准积木块（`sections[*].type`）

| `type` | 适用场景 | 关键字段 |
|---|---|---|
| `kv_grid` | 环境信息、Nacos 配置、执行基线 | `items: [{ label, value, mono?, tone? }]` |
| `table` | 用例结果表、对账明细、参数对比表 | `caption?`, `columns: [{ label, align?, mono?, tabular? }]`, `rows: [{ tone?, cells: [string \| { text, pill?, mono?, tabular? }] }]` |
| `comparison` | 模型横向对比、环境差异、优化前后对照 | `items: [{ title, badge?, badgeTone?, highlight?, metrics?: [{ label, value, mono? }], bullets?: [string] }]` |
| `bars` | 缓存命中率、耗时分布、通过率占比 | `items: [{ label, value, percent, tone?, note? }]` |
| `timeline` | 故障排查过程、多轮工具调用时间线 | `items: [{ time, title, badge?, tone?, detail?, codeTitle?, code? }]` |
| `callout` | 风险提醒、阻塞说明、结论公告 | `tone: info\|ok\|warn\|fail`, `heading?`, `body?`, `items?: [string]` |
| `cards` | 分组发现、待关注项、优化建议卡片 | `items: [{ title, badge?, tone?, summary?, bullets?: [string] }]` |
| `list` | 有序/无序要点清单 | `ordered?: boolean`, `items: [string \| { lead, text }]` |

完整示例可直接参考 [sample.json](sample.json)。
