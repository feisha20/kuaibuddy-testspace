# KuaiBuddy 可复用测试用例资产导航

本目录按**发版门禁、核心机制深测、能力域专项与底座选型**划分为 **4 大支柱（共 12 份零重叠持久用例集）**，确保同一验证目标有且仅有一个真源入口，不按迭代版本号堆砌碎片文件。

> 口径提醒：除获得团队正式确认与目标环境授权的测试外，草案与内部源码核对记录均不替代正式产品需求；跨环境核心自动化回归统一以 [KB-SUITE-001.md](KB-SUITE-001.md) 为单真源。

---

## 按测试目标快速选入口

| 你现在要做什么 | 直接打开 | 执行方式 |
|---|---|---|
| 发版前检查分支、Nacos、模型目录与依赖 | [KB-RELEASE-PREFLIGHT-001.md](KB-RELEASE-PREFLIGHT-001.md) | 只读预检（发版第 1 关） |
| 跑 10 分钟发版核心快速冒烟 | [KB-RELEASE-SMOKE-001.md](KB-RELEASE-SMOKE-001.md) | `run_suite.py` 核心 6 Case + 中文 Skill |
| 跑跨环境全量核心自动化回归并出 HTML 报告 | [KB-SUITE-001.md](KB-SUITE-001.md) | [kb-suite-runner](../../.agents/skills/kb-suite-runner/SKILL.md)（`run_suite.py`） |
| 人工在浏览器工作台验收交互与录禅道用例 | [KB-RELEASE-MANUAL-001.md](KB-RELEASE-MANUAL-001.md) | 人工浏览器（含 v1.16 前端 UI 项） |
| 深测 Prompt Cache / 长期记忆 / 路由计费 | [KB-CACHE-001.md](KB-CACHE-001.md) / [KB-MEMORY-001.md](KB-MEMORY-001.md) / [KB-POINTS-001.md](KB-POINTS-001.md) | 单模块深度回归 |
| 测网关安全、鉴权对抗、IDOR、SSRF、内嵌免登与 `workspaceScope`、沙箱并发 | [KB-SECURITY-001.md](KB-SECURITY-001.md) | 接口/脚本对抗（测试环境优先） |
| 测实时语音 WS、1h 音频转写、超限视频或视频创作 | [KB-MEDIA-001.md](KB-MEDIA-001.md) | 媒体协议/对话专项 |
| 测 SCRM 录音分析、钉钉 DWS（补权/门控）、小红书聚光、千锤编排、XXL-Job | [KB-INTEGRATION-001.md](KB-INTEGRATION-001.md) | 外部开放接口与集成专项 |
| 测私有化独立部署、商业授权、集团与公司双管理后台 | [KB-PRIVATE-001.md](KB-PRIVATE-001.md) | 四端全链路可勾选验收手册 |
| 横向对比评估多个 LLM 底座模型选型 | [KB-MODEL-EVAL-001.md](KB-MODEL-EVAL-001.md) | 7 维度 12 项基准评测 |

---

## 支柱 1：发版准出体系（每次发版按序过 3 关）

| 编号 | 资产文件 | 状态 | 定位与覆盖范围 |
|---|---|---|---|
| `KB-RELEASE-PREFLIGHT-001` | [KB-RELEASE-PREFLIGHT-001.md](KB-RELEASE-PREFLIGHT-001.md) | 已就绪（发版必查） | **第 1 关只读预检**：仓库分支同步、Nacos 配置、受管模型目录、专家/Skill 漂移、外部依赖探活与账号基线快照 |
| `KB-SUITE-001` | [KB-SUITE-001.md](KB-SUITE-001.md) | 单真源（代码耦合） | **第 2 关全量自动化回归**：跨 `test`/`preprod`/`prod`/`bloc` 6 大能力域、22 项能力标签、`CASE-01`～`CASE-10` 固定提示词与双/四方验收标准（直连 [run_suite.py](../../.agents/skills/kb-suite-runner/scripts/run_suite.py) 与 [render_suite_report.py](../../.agents/skills/kb-suite-runner/scripts/render_suite_report.py)） |
| `KB-RELEASE-SMOKE-001` | [KB-RELEASE-SMOKE-001.md](KB-RELEASE-SMOKE-001.md) | 已就绪（对齐 v1.16） | **10 分钟快速冒烟指南**：委托 `run_suite.py` 并发跑核心 6 Case，补 1 条中文 Skill 边界检查，并按变更面路由叠加专项 |
| `KB-RELEASE-MANUAL-001` | [KB-RELEASE-MANUAL-001.md](KB-RELEASE-MANUAL-001.md) | 已就绪（对齐 v1.16） | **第 3 关人工浏览器验收**：覆盖核心工作台 `MAN-001`～`008` 与 v1.16 前端交互 `MAN-009`～`013`（语音输入、DWS 扫码与补权/门控、产物多标签预览与字号、长音频播放、小红书聚光与嵌入适配），可直接拆解录入禅道 |

## 支柱 2：核心机制深测（单模块改动按需深挖，与主集零重叠）

| 编号 | 资产文件 | 状态 | 说明 |
|---|---|---|---|
| `KB-CACHE-001` | [KB-CACHE-001.md](KB-CACHE-001.md) | 已验证（对齐 `#93803`） | Prompt Cache 6 场景深测（静态前缀隔离、跨轮记忆增量保前缀、跨会话复用、单轮多步、同轮写记忆保缓存、压缩自愈）及内置 Langfuse 前缀核验脚本 |
| `KB-MEMORY-001` | [KB-MEMORY-001.md](KB-MEMORY-001.md) | 已校准 v1.16 | 长期记忆 21 条全量深测（`replace_ids` 原子合并、隐式记忆收集、100 码点 Emoji 边界、`4057–4059` 错误码、`Cache-Control: no-store`、满容、UI 交互与 XSS） |
| `KB-POINTS-001` | [KB-POINTS-001.md](KB-POINTS-001.md) | 可执行草案（对齐 `K-016`） | 受管模型分组路由与积分计费 14 条深测（成本倍率×分组倍率、峰谷/节假日、公共兜底、辅助模型分流、默认价与 `DEDUCT`/`CONSUME` 守恒对账 SQL） |

## 支柱 3：能力域专项回归（按持久能力域演进，去版本号化）

| 编号 | 资产文件 | 状态 | 说明 |
|---|---|---|---|
| `KB-SECURITY-001` | [KB-SECURITY-001.md](KB-SECURITY-001.md) | 已验证（v1.16+） | 安全、权限与并发隔离 7 大专项（网关防穿越/头剥离、语音 WS 鉴权对抗、SCRM 签名/防重放/Prompt 注入、DWS 越权/PAT 防钓鱼/非交互门控、Webhook SSRF、沙箱并行与冷启动锁/跨账号 IDOR、内嵌免登与 `workspaceScope` 及三域隔离） |
| `KB-MEDIA-001` | [KB-MEDIA-001.md](KB-MEDIA-001.md) | 已验证 / 按需回归 | 音视频与多模态创作 6 大专项（实时语音 WS 帧/超时边界、1h 音频无重编码分片转写/OSS 兼容与静音零扣费、超限视频转码适配、视频多轮续聊、9:16↔16:9 画幅边界、周期短视频定时任务） |
| `KB-INTEGRATION-001` | [KB-INTEGRATION-001.md](KB-INTEGRATION-001.md) | 已验证 / 按需回归 | 开放接口与外部生态集成 5 大专项（SCRM 录音分析正向与幂等、钉钉工作台 DWS 按需补权/门控与解绑、千锤对话流程编排与无人值守上下文、XXL-Job 自动重登、小红书聚光广告授权与权限缺口） |
| `KB-PRIVATE-001` | [KB-PRIVATE-001.md](KB-PRIVATE-001.md) | 已验证（v1.16+） | 私有化部署四端全链路验收 6 阶段可勾选清单（云端总后台、集团管理后台 `/bloc/`、公司管理后台 `/admin/`、员工主程序 `/work/`、全生命周期变更与避坑速查） |

## 支柱 4：底座模型选型评测

| 编号 | 资产文件 | 状态 | 说明 |
|---|---|---|---|
| `KB-MODEL-EVAL-001` | [KB-MODEL-EVAL-001.md](KB-MODEL-EVAL-001.md) | 已验证（预生产实测） | 7 维度 12 项（`MC-01`～`MC-12`）LLM 底座能力横向对比评测基准，支持同价/实扣双口径与 N 模型零改动扩展 |

---

## 维护与命名规范

- **新建或追加用例**：优先向上述 4 大支柱中对应的**持久能力域**文件追加，**禁止**再按迭代版本号新建 `KB-V117-001.md` 类一次性文件，也不要为单条场景建独立 `TC-xxx.md` 小文件。
- **单真源约束**：凡已由 [KB-SUITE-001.md](KB-SUITE-001.md) 与 `run_suite.py` 自动化覆盖的核心链路，其他文档仅做引用，不复制第二套提示词或内嵌脚本。
- **标准模板**：确需新增独立能力域专项集时，按 [_template.md](_template.md) 骨架编写并同步更新本索引。
