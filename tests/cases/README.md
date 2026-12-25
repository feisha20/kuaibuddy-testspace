# KuaiBuddy 可复用测试用例资产导航

本目录按定位与成熟度划分为 **4 个资产层级**，方便测试工程师与 Agent 快速检索复用并区分正式执行依据与探索草案。

> 口径提醒：除获得团队正式确认与目标环境授权的测试外，草案与对话流设计样张均不替代正式产品需求；核心跨环境回归统一以 `KB-SUITE-001.md` 为单真源。

---

## 第 1 层：多环境核心回归单真源（`KB-SUITE-001`）

| 编号 | 资产文件 | 定位与覆盖范围 | 关联执行器 / 报告 |
|---|---|---|---|
| `KB-SUITE-001` | [KB-SUITE-001.md](KB-SUITE-001.md) | 跨 `test` / `preprod` / `prod` 通用回归主测试集（6 大能力域、22 项能力标签、`CASE-01`～`CASE-10` 固定提示词与双/四方验收标准） | [TASK-005](../../tasks/TASK-005-核心能力跨环境回归.md)、[run_suite.py](../../.agents/skills/kb-suite-runner/scripts/run_suite.py)、[render_suite_report.py](../../.agents/skills/kb-suite-runner/scripts/render_suite_report.py) |

## 第 2 层：发版专项检查清单

| 编号 | 资产文件 | 状态 | 用途说明 |
|---|---|---|---|
| `KB-RELEASE-PREFLIGHT-001` | [KB-RELEASE-PREFLIGHT-001.md](KB-RELEASE-PREFLIGHT-001.md) | 已就绪（发版必查） | 发版回归前的 6 项纯只读预检清单（仓库分支同步、Nacos 配置一致性、受管模型目录、专家/Skill 漂移、外部依赖探活与账号基线快照） |
| `KB-RELEASE-SMOKE-001` | [KB-RELEASE-SMOKE-001.md](KB-RELEASE-SMOKE-001.md) | 已更新（对齐 v1.16） | 基于 `beta` 源码与工具链编写的发版准出冒烟清单，覆盖核心对话、缓存、中文 Skill、联网、自动入库文生图（`K-009`）、定时隔离与增量快照记忆（`K-017`） |
| `KB-RELEASE-MANUAL-001` | [KB-RELEASE-MANUAL-001.md](KB-RELEASE-MANUAL-001.md) | 已就绪（人工测试） | 面向人工测试人员在浏览器工作台逐项执行的功能验收清单，可直接拆解录入禅道 |

## 第 3 层：模块专项用例与业务场景集

### 3.1 基础能力、版本专项与业务场景（7 项）

| 编号 | 资产文件 | 当前状态 | 说明 |
|---|---|---|---|
| `KB-V116-001` | [KB-V116-001.md](KB-V116-001.md) | 已验证（v1.16 专项） | v1.16 新增能力与安全对抗 8 大套件（网关防穿越、实时语音 WS、SCRM 录音分析、DWS 钉钉、1h 分片音频、超限视频转码、定时任务安全与沙箱并发/IDOR） |
| `KB-MODEL-EVAL-001` | [KB-MODEL-EVAL-001.md](KB-MODEL-EVAL-001.md) | 已验证（预生产实测） | 7 维度 12 项（`MC-01`～`MC-12`）LLM 底座能力横向对比评测用例集，支持同价/实扣双口径与 N 模型零改动扩展 |
| `KB-CACHE-001` | [KB-CACHE-001.md](KB-CACHE-001.md) | 已更新（预生产实测） | 适配 `#93803` 增量快照机制的 Prompt Cache 专项用例（静态前缀隔离、跨轮记忆增量保前缀、跨会话复用、单轮多步、同轮写记忆保缓存与压缩自愈） |
| `KB-BIZ-SCENARIOS-001` | [KB-BIZ-SCENARIOS-001.md](KB-BIZ-SCENARIOS-001.md) | 可执行草案（按需回归） | 从早期 `TC-001`～`TC-026` 提纯整合的 4 条增量业务场景（视频多轮续聊、9:16/16:9 画幅边界、周期视频任务、千锤对话流程编排）；其余已被主力集覆盖或过时的 22 份单文件已退场 |
| `KB-DIALOG-001` | [KB-DIALOG-001.md](KB-DIALOG-001.md) | 草案 | 基础对话与多轮上下文验证骨架，正式依据与断言待补齐 |
| `KB-MEMORY-001` | [KB-MEMORY-001.md](KB-MEMORY-001.md) | 草案 | 公司成员长期记忆功能测试方法与场景设计（跨会话召回已覆盖进 `KB-SUITE-001` `CASE-03`） |
| `KB-POINTS-001` | [KB-POINTS-001.md](KB-POINTS-001.md) | 可执行草案 | 受管模型管理下积分消耗专项测试用例（覆盖成本倍率 `<1/=1/>1`/小数、成本倍率×分组倍率叠加、峰谷与节假日、公共兜底、辅助模型、缺价默认价与账务守恒对账） |

## 第 4 层：标准用例模板

- [_template.md](_template.md)：新建通用测试用例时的标准 Markdown 骨架（含状态、需求/架构依据、前置条件与验证步骤）。
