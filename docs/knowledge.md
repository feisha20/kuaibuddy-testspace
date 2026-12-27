# KuaiBuddy 已确认测试知识

本文件收录有正式资料、源码核查或可追溯实测依据的测试经验。新增条目前先核对依据及适用条件；未确认观察、排查猜测和原始日志保留在 `.runtime/`。

## 按场景查阅

在仓库根目录检索标题，再按编号提取完整条目。标题就是索引，新增条目无需另维护编号清单。若标题未命中，改用错误码、接口或工具名搜索正文，检查所在条目的版本、环境和失效条件。

```bash
# 查运行标识和生产、预生产归属时，先定位相关标题
rg -n '^## K-[0-9]+：.*(标识|环境归属|共用)' docs/knowledge.md
# 仅展开选定条目，将编号替换为本次命中项
awk '/^## / {show = /^## K-(005|010)：/} show' docs/knowledge.md
```

## K-001：SSE 断连不中断后端 Agent 执行，需通过 observe/active 恢复或 cancel 取消
- 类型：排查经验
- 验证状态：已确认（源码核查）
- 适用模块与版本：`service-agent`（`beta` 分支 `3b72b2b`）、`ui-kuai-buddy`（`beta` 分支 `e9427a1`）
- 适用条件：所有通过 `/api/v1/agent/run` 发起的 Agent 执行会话
- 结论或建议：后端 `RunLifecycle` 独立订阅执行，`RunObservation` 负责 SSE 旁路转发与事件缓存。客户端断开 SSE 连接或刷新页面不会停止 Run，也不会改变 Run 终态（`RUNNING` → `SUCCEEDED`/`FAILED`/`CANCELLED`）。恢复观察应调用 `/api/v1/agent/run/observe?threadId=...` 或 `/api/v1/agent/run/active`，中止执行需显式调用 `/api/v1/agent/run/cancel`。测试并发或重连场景时不能将“断开请求”等同于“取消执行”。
- 依据：`service-agent` `AgentServiceImpl.java`、`RunLifecycle.java`、`RunObservation.java`、`AgentController.java`；`ui-kuai-buddy/CONTEXT.md`
- 关联任务／用例：[KB-SUITE-001](../tests/cases/KB-SUITE-001.md)（`CASE-08`；原历史任务卡 `TASK-001`/`TASK-005` 与草案 `KB-DIALOG-001` 已收敛退场）
- 确认人：Agent 代码核查（用户授权知识沉淀）
- 最近核对日期：2026-11-18
- 失效条件或复核提示：若后续调整 `RunObservation` 断连取消策略需重新核对

## K-002：主模型采用会话粘性与异常冷却单向迁移机制
- 类型：测试策略
- 验证状态：已确认（源码核查＋实测）
- 适用模块与版本：`service-agent` `ModelSelector.java`（`beta` 分支 `3b72b2b`）；`dev1.13` 启用受管模型目录后为 `ManagedModelRoutingService` / `ManagedModelMiddleware`
- 适用条件：多轮对话及并发压测场景
- 结论或建议：
  - `kuaibuddy.model-management.enabled = false` 时：`ModelSelector` 按 `CompanyUserKey + threadId` 在 Redis 缓存主模型绑定（`PIN_TTL = 3 小时`），并校验候选模型并发容量与冷却状态；若当前模型异常触发 `markCooldown`，会话会单向迁移至下一个未冷却候选，且 `AgentFactory` 另行装配 `FALLBACK` 备模型。
  - `dev1.13` 启用受管模型目录（`kuaibuddy.model-management.enabled = true`）后：改由 `ManagedModelRoutingService` 与 `ManagedModelMiddleware` 接管分组路由（`专家 > 公司 > 平台默认`）、有序候选池与同连接去重；粘性按 `environment + CompanyUserKey + threadId + revision` 隔离，且仅 `Role.GROUP` 成功写 `pin`、`Role.PUBLIC_MAIN` 兜底成功不写 `pin`。详见 [模型分组路由与积分计费说明.md](模型分组路由与积分计费说明.md)。
  - 排查同一会话回复风格或能力突变时，应按单个 `runId` 核查 Langfuse 中的实际模型，不能假设整段会话始终使用同一模型。
- 依据：`service-agent` `ModelSelector.java`、`AgentFactory.java`；`origin/dev1.13` 源码与 `2026-11-27` 测试环境实证整理（[模型分组路由与积分计费说明.md](模型分组路由与积分计费说明.md)）
- 关联任务／用例：[KB-SUITE-001](../tests/cases/KB-SUITE-001.md)、[KB-POINTS-001](../tests/cases/KB-POINTS-001.md)（原历史任务卡 `TASK-001` 已收敛退场）
- 确认人：Agent 代码核查（用户授权知识沉淀）
- 最近核对日期：2026-11-28
- 失效条件或复核提示：模型路由策略或 `PIN_TTL` 配置变更时需复核

## K-003：静默工具调用不落库且不透出 SSE，排查需查 Langfuse/ELK
- 类型：排查经验
- 验证状态：已确认（源码核查）
- 适用模块与版本：`base` `enums/agent/ToolName.java`（`beta` v1.16 `ff4e1b89`）、`service-agent`
- 适用条件：涉及 Skill 加载或千锤 MCP 协同的对话排查
- 结论或建议：`ToolName.SILENT_TOOL_KEYS` 中的工具（v1.16 已收敛为 `load_skill_through_path`、`qianchui_get_mcp_token`、`qianchui_load_diagnosis_card`；早期 `beta@6deda08` 曾含 `ping`）为静默工具，执行结果不落消息库、不通过 SSE 透出到前端。测试验证技能加载或千锤取令牌是否实际触发时，不能仅看前端对话展示或 `/api/v1/messages`，须通过 Langfuse trace 或 ELK 日志核实。
- 依据：`base` `src/main/java/cn/kst/kuaibuddy/base/enums/agent/ToolName.java#L167-L168`（`beta@ff4e1b89`）
- 关联任务／用例：[kb-bug-analyse](../.agents/skills/kb-bug-analyse/SKILL.md)
- 确认人：Agent 代码核查（用户授权知识沉淀）
- 最近核对日期：2026-12-25
- 失效条件或复核提示：`ToolName.SILENT_TOOL_KEYS` 名单增删时同步更新

## K-004：预生产与测试环境 `agents` 列表接口返回业务码 9001 不代表对话不可用
- 类型：已知缺陷 / 排查经验
- 验证状态：已确认（只读实测）
- 适用模块与版本：`preprod`（`.env.preprod`）与 `test`（`.env.test`）环境，通过 `kb_e2e.js` 调用
- 适用条件：使用 `kb-test-execution` 的对话 CLI 查询辅助列表时
- 结论或建议：实测在 `preprod` 与 `test` 环境执行 `kb_e2e.js agents` 均返回 `业务码 9001`（`SYSTEM_ERROR`），而同期 `kb_e2e.js skills` 可正常返回可用技能清单（`scope=0` 全局及 `scope=3` 个人技能）。排查或自动化脚本执行时不应因 `agents` 接口报错直接判定环境或默认助手不可用。
- 依据：2026-11-18 只读实测（`.runtime/scratch/20261118-beta代码扫描与环境核查.md`）及现行 [多环境对话 CLI 说明](../.agents/skills/kb-test-execution/references/kuai-buddy-cli.md)
- 关联任务／用例：[kb-test-execution](../.agents/skills/kb-test-execution/SKILL.md)
- 确认人：Agent 只读实测（2026-11-18）
- 最近核对日期：2026-11-18
- 失效条件或复核提示：待后续版本修复 `agents` 接口后复核

## K-005：Langfuse Trace 与 KuaiBuddy 业务标识精确映射规则
- 类型：排查经验
- 验证状态：已确认（源码核查）
- 适用模块与版本：`service-agent` `BizTraceField.java`（`beta` 分支 `3b72b2b`）
- 适用条件：使用 `kb-bug-analyse` 或 Langfuse 检索生产/预生产/测试运行轨迹时
- 结论或建议：`BizTraceField` 是 OTel 上下文到 Langfuse 属性的唯一映射源：会话 `threadId` 映射 `langfuse.session.id`；单次执行 `runId` 映射 `langfuse.metadata.run_id`；`userId` 映射 `langfuse.user.id`；`compId`、`agentId`、`agentCode` 分别映射 `langfuse.metadata.comp_id`、`agent_id`、`agent_code`。检索时优先使用 `runId` 或 `threadId` 精确过滤，避免在共享观测环境中混淆生产与预生产数据。
- 依据：`service-agent` `BizTraceField.java#L13-L38`
- 关联任务／用例：[kb-bug-analyse](../.agents/skills/kb-bug-analyse/SKILL.md)
- 确认人：Agent 代码核查（用户授权知识沉淀）
- 最近核对日期：2026-11-18
- 失效条件或复核提示：`BizTraceField.java` 字段变更时同步更新

## K-006：业务错误码（BizCode）全量映射与高频排查定位指南
- 类型：排查经验
- 验证状态：已确认（源码核查）
- 适用模块与版本：`base` `BizCode.java`（`beta` v1.16 `ff4e1b89`）及全网关/后端服务
- 适用条件：接口返回非 `8` 业务码、前端弹窗提示异常、或使用 `kb-bug-analyse` / `kb-test-execution` 排查失败原因时
- 结论或建议：KuaiBuddy 统一以 `8` 表示成功，错误码按千位分段归属不同业务域（全量对照表见 [业务错误码全量映射](biz-codes.md)）：
  - `1001–1999`：通用参数错误（`1001` 参数错误、`1002` 缺少参数）。
  - `2001–2104`：认证、订阅/席位及外部 Exchange 签名（`2004` refreshToken 重用告警、`2005/2006` 订阅或席位未开通、`2008` Staff Key 无效、`2101–2104` 签名/过期/重放）。
  - `3001`：会话不存在。
  - `4001–4499`：Agent 与核心业务，重点关注 `4006` 并发对话冲突、`4010/4013` 岗位因成员归属禁止停用/删除、`4042–4043` 澄清确认卡片状态、`4050–4061` 运行控制/运维窗口(`4051`)/沙箱异常(`4052`/`4053`)/上下文超限(`4054`)/视频输入与分段(`4055–4056`)/长期记忆(`4057–4059`，注意较早期 `beta@6deda08` 后移 2 位)/定时超时(`4060`)/分析任务已满(`4061`)、`4206–4210, 4216` Marketplace 导入、`4301–4319` 视频制作与音视频转写、`4401–4410` 公开内容查询。
  - `5001–5008`：文件上传与文件库配额/权限（`5007` 无权操作）。
  - `6001–6003`：积分账户与余额不足（`6001`）。
  - `7001–7006`：定时任务与团队任务权限（`7004` 企业任务成员只读）。
  - `8001–8019`：连接器与个人 MCP（`8004` 配置不支持、`8007` 认证失败、`8008` 30s 超时、`8009` 不可用、`8010/8012` 工具定义变化）及钉钉工作台 DWS（`8013–8019`）。
  - `9001`：系统繁忙（`SYSTEM_ERROR`）。
  - `10001–10005`：渠道机器人与扫码登录；`11001–11004`：广告授权上游异常与撤销不支持；`12001`：订阅修订号冲突。
- 依据：`base` `src/main/java/cn/kst/kuaibuddy/base/enums/BizCode.java`（`beta@ff4e1b89`），已整理至 [biz-codes.md](biz-codes.md)
- 关联任务／用例：[kb-bug-analyse](../.agents/skills/kb-bug-analyse/SKILL.md)、[kb-test-execution](../.agents/skills/kb-test-execution/SKILL.md)
- 确认人：Agent 代码核查（用户授权知识沉淀）
- 最近核对日期：2026-12-25
- 失效条件或复核提示：`BizCode.java` 枚举增删或文案调整时同步更新 [biz-codes.md](biz-codes.md)

## K-007：ego-browser 截图保存须使用 copyFileSync 复制临时文件路径
- 类型：工具经验
- 验证状态：已确认（实测验证）
- 适用模块与版本：`ego-browser` v2.2.1（macOS）
- 适用条件：使用 `ego-browser nodejs` 执行 `await page.screenshot()` 保存截图至本地目录时
- 结论或建议：`page.screenshot()` 返回的是临时 PNG 文件路径字符串，而非图片二进制 `Buffer`。切勿直接 `fs.writeFileSync(targetPath, await page.screenshot())`（会写入 76B 路径字符串导致图片损坏），应使用 `fs.copyFileSync(await page.screenshot(), targetPath)` 并可用 `file` 命令校验 PNG 文件头。
- 依据：2026-11-25 `MAN-004` 预生产 UI 测试实测验证（`PNG image data, 1500 x 798`）。
- 关联任务／用例：[KB-RELEASE-MANUAL-001.md](../tests/cases/KB-RELEASE-MANUAL-001.md)
- 确认人：用户确认沉淀
- 最近核对日期：2026-11-25
- 失效条件或复核提示：`ego-browser` 升级并变更 `page.screenshot()` 返回值类型时复核

## K-008：个人 Skill 软删复活沿用旧状态陷阱、隔离报错原文及 `_import` 静默加载口径
- 类型：排查经验／测试策略
- 验证状态：已确认（源码核查＋预生产实测）
- 适用模块与版本：`web-agent`（`AgentSkillStore.java`、`AgentSkillServiceImpl.java`）、`service-agent`（`UserSkillTool.java`），`beta` 分支及预生产当前部署
- 适用条件：涉及个人 Skill（`scope=3`）创建、覆盖、启停、删除自清理及跨会话触发加载验证的场景
- 结论或建议：
  1. **防软删停用复活**：`AgentSkillStore.findOwned` 查同名个人 Skill 包含软删行（`deleted=1`），`overwriteExisting` 复活时会沿用旧行的 `status`。若先 `userDisable`（`status=0`）后直接 `userDelete`，后续同名保存会复活为停用态。自动化测试须采用随机短名，且 `finally` 清理前若 `status != 1` 须先 `userEnable` 再 `userDelete`。
  2. **内置技能隔离报错原文**：对话内 `query_skill` 查询全局内置 Skill 时返回 `Error: Tool execution failed: Skill 不存在`（不含 `"4004"` 数字码，Langfuse Span `level="DEFAULT"`），自动化断言应匹配 `Skill 不存在`。
  3. **运行时 `_import` 静默加载**：个人 Skill 在新会话触发时，沿用 `K-003` 静默机制不透出 SSE `TOOL_CALL_START`，须在 Langfuse 中核验 `load_skill_through_path(skillId="<name>_import", path="SKILL.md")`；Web 导出 `/skill/userExport` 的 ZIP Base64 字段名为 `zipBase64`。
- 依据：`web-agent` `AgentSkillStore.java#L108-L150`、`SkillExportVO.java#L9-L12`、`service-agent` `UserSkillTool.java#L29-L71`；2026-11-26 预生产 `CASE-09` 全链路实测脱敏结论（`bad.txt` 返回 `4102`、全局重名返回 `4104`、新会话 Langfuse 命中 `<name>_import`、启停删除闭环通过）
- 关联任务／用例：[KB-SUITE-001.md](../tests/cases/KB-SUITE-001.md)（`CASE-09`）
- 确认人：用户确认沉淀（2026-11-26）
- 最近核对日期：2026-11-26
- 失效条件或复核提示：`AgentSkillStore.overwriteExisting` 状态沿用策略、个人 Skill 运行时 `skillId` 命名或 `ToolName.SILENT_TOOL_KEYS` 调整时复核

## K-009：AI 生图工具自动入库免二次保存、单张 K1 计费参考及文件库删后 COS 404 机制
- 类型：排查经验／测试策略
- 验证状态：已确认（源码核查＋预生产实测）
- 适用模块与版本：`service-agent`（`ImageGenTool.java`、`ImageGenPostProcessor.java`）、`web-agent`（`LibraryServiceImpl.java`），`beta` 分支及预生产当前部署
- 适用条件：涉及 `text_to_image` / `image_to_image` 生图测试、积分配额预估及文件库清理后的链接访问核查场景
- 结论或建议：
  1. **自动结算与入库**：`ImageGenPostProcessor.settleAndPersist` 在生图成功后自动触发积分扣减与永久 COS 入库并返回 `accessUrl`，工具契约要求无需再调用 `save_image_to_library`（回归校验其调用次数为 `0`）。
  2. **生图积分基线**：预生产实测单张最小规格（`count=1, resolution="K1", aspect_ratio="R_1_1"`）文生图与图生图均固定触发 1 笔独立 `-61.73` 积分 `DEDUCT`（两轮含推理共耗约 `125` 积分），含生图的回归测试建议账号余额门槛 `> 150` 积分。
  3. **文件库删除联动物理删 COS**：`LibraryServiceImpl.delete` 软删数据库记录后会紧接执行 `cosUtils.delete(a.getOssPath())` 物理删除 COS 对象；因此自清理完成后，原 `accessUrl` 返回 `HTTP 404` 属正常清理结果（历史聊天文本中遗留的链接会显示裂图，并非生图失败）；如需保留样图人工目视检查，应在清理前下载至本地 Run `artifacts/`。
- 依据：`service-agent` `ImageGenTool.java#L30-L85`、`ImageGenPostProcessor.java#L32-L39`、`web-agent` `LibraryServiceImpl.java#L83-L106`；2026-11-26 预生产 `CASE-10` 实测脱敏结论（清理前两图直连 `HTTP 200` `image/png`，清理后文件库为空且原 COS 链接均返 `HTTP 404`）
- 关联任务／用例：[KB-SUITE-001.md](../tests/cases/KB-SUITE-001.md)（`CASE-10`）
- 确认人：用户确认沉淀（2026-11-26）
- 最近核对日期：2026-11-26
- 失效条件或复核提示：生图模型候选池／积分定价调整，或 `LibraryServiceImpl.delete` 改为延迟异步清理 COS 时复核

## K-010：生产与预生产共用 Langfuse / MySQL 时的四维归属核验方法与跨环境扫描假象
- 类型：排查经验
- 验证状态：已确认（配置对照＋实测验证）
- 适用模块与版本：所有使用 `kb-bug-analyse` / `kb-db-query` 排查 KuaiBuddy 生产或预生产问题的场景
- 结论或建议：
  1. **四维交叉核验运行归属**：用户反馈标注的“生产/预生产”可能与实际运行环境不一致，在共享观测（`prd`）与共用 MySQL（`buddy_agent`）下不可仅凭口述或单一模型名定性，应按四维交叉核验：
     - **沙箱执行 URL**：对照 `nacos-kuaibuddy-生产` 与 `nacos-kuaibuddy-预生产` 的 `service-agent.yaml`；
     - **专家环境标识**：核查 `buddy_agent.agents.env`（预生产对应 `env-tag: test`）；
     - **ELK 实例宿主**：核对 `kst-logs-kuaibuddy_service_agent-*` 是否仅采集生产节点而未覆盖预生产节点；
     - **默认主模型配置**：仅作辅助佐证（会话切模或动态改配时不可单独定性）。
  2. **跨环境扫描假象**：因两环境共用 MySQL 但 Redis 隔离，生产 `service-job` 会扫到预生产新建的 `threadId` 并在 ELK 输出 `coldStoreAgentState Redis 中不存在 AgentState，跳过迁移`，此属跨环境共享库正常现象，不应误判为 ELK 漏采单条日志。
- 依据：`2026-11-26` 双 Run 排查脱敏结论（Nacos 两环境配置对照、MySQL `agents.env` 与 ELK 实例清单核实）
- 关联任务／用例：[kb-bug-analyse](../.agents/skills/kb-bug-analyse/SKILL.md)、[K-005](#k-005langfuse-trace-与-kuaibuddy-业务标识精确映射规则)
- 确认人：用户确认沉淀（2026-11-28）
- 最近核对日期：2026-11-28
- 失效条件或复核提示：若后续预生产接入独立 Langfuse/MySQL 或接入 ELK 日志采集时复核

## K-011：沙箱 `execute` 缺省 60s 交换超时叠加 legacy 协议触发 `4053` 熔断的定位方法
- 类型：排查经验
- 验证状态：已确认（源码核查＋实测验证）
- 适用模块与版本：`service-agent` 沙箱执行链路（`beta@3b72b2bb` 及引入沙箱超时契约后的预生产／生产环境）
- 结论或建议：`ToolkitFactory`（`#L60-L61, L145-L164`）对未传 `timeout` 的 `execute` 调用默认采用 `30s` 命令超时、HTTP 交换超时固定为 `timeout + 30s = 60s`（不受 Nacos `per-attempt-timeout-seconds` 直接覆盖）。当沙箱运行时不支持 capabilities 端点（ELK `CommandExecutor` 打印 WARN `Runtime capabilities returned 404; using legacy execution protocol without a guaranteed remote timeout.`）时，远端无法保证在 `30s` 主动终止并返回 `exitCode=124`，导致超 `30s` 命令拖至 ~`60s` 触发 `ExecStatusUnknownException`，由 `EnvInjectingK8sSandbox` 与 `RunLifecycle` 按 `BizCode 4053`（`SANDBOX_CONNECTION_UNKNOWN`）立即熔断整轮。排查 `4053` 优先三步核查：① Langfuse 检查 `execute` 是否缺省 `timeout` 且耗时卡在 ~`60s`（同轮显式传大 `timeout` 的长命令可作对照）；② ELK 核对是否存在 `Runtime capabilities returned 404` WARN；③ 下一轮验证沙箱内预期文件是否实际已落盘，区分“远端已落盘但回传未知”与“沙箱真实失联”。
- 依据：`service-agent` `ToolkitFactory.java#L60-L61, L145-L164`、`EnvInjectingK8sSandbox.java#L101-L133`、`RunLifecycle.java#L213-L227`；`2026-11-26` 预生产连续 3 轮未传 `timeout` 均在 ~`60s` 熔断而同轮显式传 `timeout=280`（耗时 `50.6s`）正常完成之脱敏实测及生产 ELK 404 WARN 证据
- 关联任务／用例：[kb-bug-analyse](../.agents/skills/kb-bug-analyse/SKILL.md)、[biz-codes.md](biz-codes.md)（`4053`）
- 确认人：用户确认沉淀（2026-11-28）
- 最近核对日期：2026-11-28
- 失效条件或复核提示：沙箱运行时升级支持 capabilities（返回 200）或调整 `SHELL_DEFAULT_TIMEOUT_SECONDS` / `SHELL_EXCHANGE_MARGIN` 时复核

## K-012：`kst-im-cli` 渠道统计限制与 KST/KICP「1句有效对话/获联率」口径核对
- 类型：排查经验／测试策略
- 验证状态：已确认（源码核查＋脱敏生产库交叉核对；在线报表个别后端 SQL 细节待进一步确认）
- 适用模块与版本：使用 `kst-im-cli` 及 KST/KICP 开展渠道看数与获联率核对的场景（重点涉及小红书及在线客服渠道）
- 结论或建议：
  1. **`kst-im-cli` 已知限制**：① `stats basic-board channel` 返回列受租户 `online_record.history_report` 看板列配置控制，未配绝对数列时仅靠比率反推易出现舍入偏差；② `history channel` / `history web` 仅返回开口对话（`VISITORSENDNUM > 0`），不含 0 开口会话，且 `--page` 分页存在返回重复结果的异常（需按天切分并留意单日 500 条截断风险）；③ 对曾经建卡（`WX_VISITORCARD`）的访客，`history channel` 可能将其此前未留联的前置会话也标为 `contacted: true`；④ `history channel` 未透出 `WX_DIALOGINFOHIS.DIALOGCLUES`（如 `渠道物料获联;`），不可用聊天关键词正则替代底层字段，且须注意“留号 + 物料获联”同会话重叠不能重复计入总线索。
  2. **「1句获联率」与小红书口径**：在 KST 在线客服（`KstAdmin` `MessageNoticeConditionEnum.java#L104-L118`、`getContactBy*WithOneRate`）与 KICP（`KstAdminUI/src/components/KicpMgr/CustomerData/data.jsx#L334,#L685-L752`、`RedisKicpSettingService.java#L1077-L1099`）中，「1句（一句话）获联率」指 **1句有效对话／开口对话（访客发言 `>= 1` 句，KICP 为 `(visitorRecordCount >= 1 && robotRecordCount >= 1) || hasEffective`）的获联率**，绝非 `VISITORSENDNUM == 1`；需与「1句话留电」（`phoneContact1Count` / `CONTACTVISITORMSGCOUNT = 1`，即访客首句留号且不含物料获联）区分。小红书物料获联的底层权威标识为 ClickHouse `ks_channel.WX_DIALOGINFOHIS.DIALOGCLUES` 含 `渠道物料获联;`（对应 KICP `ROBOT_HD_DIALOG_INFO.CHANNELMATERIALCONTACT = 1`）；进线笔记卡片与 `[留资]` 系统消息底层均计入 `RECTYPE=1`（`VISITORSENDNUM`）；0 开口会话可能源于平台/客服主动追粉邀约（`SUBTYPE = THIRD_CUST`），不能未经核查直接归因于访客未发言。
- 依据：`KstAdmin` `MessageNoticeConditionEnum.java#L104-L118`、`KstAdminUI` `CustomerData/data.jsx#L334,#L685-L752`、`RedisKicpSettingService.java#L1077-L1099` 及 `2026-11-25` 脱敏生产库交叉核对结论
- 关联任务／用例：[kb-bug-analyse](../.agents/skills/kb-bug-analyse/SKILL.md)、[kb-db-query](../.agents/skills/kb-db-query/SKILL.md)
- 确认人：用户确认沉淀（2026-11-28）
- 最近核对日期：2026-11-28
- 失效条件或复核提示：`kst-im-cli` 修复 `contacted` 判定或 `--page` 分页缺陷，或在线统计/KICP 口径调整时复核

## K-013：`kuaibuddy-staff` 会话级 Token 口径、`sessions.model_id` 初始归因边界与千锤双环境 `agentId` 隔离
- 类型：排查经验／测试策略
- 验证状态：已确认（源码核查＋生产只读实测）
- 适用模块与版本：`web-agent`（commit `bca85be` 及之后）、`service-agent`（`SessionServiceImpl.java`）及生产/预生产共用 `buddy_agent` 库查询场景
- 适用条件：使用 `kuaibuddy-staff` 接口统计会话 Token 用量、缓存命中率，或在共享库下按 `agentId` 区分生产与预生产千锤会话时
- 结论或建议：
  1. **会话级 Token 与缓存命中率口径**：`web-agent@bca85be` 已为 `POST /api/v1/staff/sessions` 新增 `inputTokens`、`cachedTokens`、`outputTokens`（由 `SessionModelCallUsageMapper.xml` 按 `session_id` 对 `session_model_call_usage` 求和，无用量记 `0`）。其中 `cachedTokens` 为 `inputTokens` 的子集，加权缓存命中率应按 `SUM(cachedTokens) / NULLIF(SUM(inputTokens), 0)` 计算（与 [常用只读排查 SQL 速查表](../.agents/skills/kb-db-query/references/common-queries.md) 一致，注意区分 Langfuse `usageDetails.input` 不含缓存的口径）。
  2. **`sessions.model_id` 初始归因边界**：`SessionServiceImpl.java#L155` 仅在新建会话时写入 `sessions.model_id`，同会话后续续聊不覆盖；而 `staff/sessions` 将该会话全部 `session_model_call_usage` 求和，因此发生冷却切模（见 [K-002](#k-002主模型采用会话粘性与异常冷却单向迁移机制)）或含追问/辅助子调用时，用量均归于初始 `modelId`。需单次调用级模型拆分时，须查 `session_model_call_usage.model_id` 或 Langfuse。
  3. **千锤双环境 `agentId` 隔离与消息角色**：沿用 [K-010](#k-010生产与预生产共用-langfuse--mysql-时的四维归属核验方法与跨环境扫描假象)，生产与预生产共用 MySQL `buddy_agent`，`staff/sessions` 不按 `agents.env` 自动过滤。`2026-12-02` 生产全量核查 `userId = -1` 会话确认：**生产千锤为 `agentId = 247`**、**预生产千锤为 `agentId = 641`**，统计生产千锤数据时须显式限定 `agentId = 247` 并排除 `641`。此外，`/staff/messages` 除 `user`/`assistant`/`tool` 外还返回 `reasoning` 与 `followup` 角色，统计对话轮次以 `role == "user"` 计数并与去重 `runId` 交叉核验。
- 依据：`web-agent` commit `bca85be`（`SessionModelCallUsageMapper.xml`、`StaffSessionVO.java`、`StaffQueryServiceImpl.java`）、`service-agent` `SessionServiceImpl.java#L155`；`2026-12-02` 生产 `agentId=247`（`2026-11-26 ~ 2026-12-02`，193 会话 / 16,952 消息，零违反 `cached <= input`、四维守恒全通过、`user` 轮次与去重 `runId` 100% 一致）脱敏统计结论
- 关联任务／用例：[kb-prod-review](../.agents/skills/kb-prod-review/SKILL.md)、[kb-db-query](../.agents/skills/kb-db-query/SKILL.md)、[K-002](#k-002主模型采用会话粘性与异常冷却单向迁移机制)、[K-010](#k-010生产与预生产共用-langfuse--mysql-时的四维归属核验方法与跨环境扫描假象)
- 确认人：用户确认沉淀（2026-12-02）
- 最近核对日期：2026-12-02
- 失效条件或复核提示：`staff/sessions` Token 聚合逻辑变更、生产/预生产分库隔离，或千锤专家新建/变更 `agentId` 时复核

## K-014：生产千锤 Agent（`agentId=247`）缓存命中率与工具返回体量／对话轮次实证规律
- 类型：排查经验／测试策略
- 验证状态：已确认（脱敏生产全量数据实证；超大体量下上下文压缩重写前缀与单步大结果净增量各自定量占比待 Langfuse step 级 trace 进一步拆解）
- 适用模块与版本：生产环境千锤 Agent（`agentId = 247`、`deepseek-v4-1-flash-261017`）对话诊断与流程配置场景
- 适用条件：分析或优化千锤 Agent 缓存命中率、排查公司或会话维度命中率偏低原因时
- 结论或建议：
  1. **单轮工具深度呈倒 U 型**：`2026-11-26 ~ 2026-12-02` 全量 193 会话（372 轮、5,542 工具调用，全局加权命中率 `87.56%`）中，单轮会话（100 条）在 `1-5` 次工具时因冷启动前缀未摊薄仅 `83.55%`，`6-15` 次达峰值 `90.91%`，`16-30` 次维持 `89.35%`，`31+` 次反跌至 `83.49%`。
  2. **累计工具返回体量（`toolResKB`）是比轮间间隔更核心的下拉因子**：全量按单会话累计 `toolResult` 字符量分桶，加权命中率单调下降：`<=50KB` `90.85%` → `50-150KB` `90.28%` → `150-300KB` `88.37%` → `300-450KB` `84.74%` → `>450KB` `82.92%`（控制 2 轮会话同样由 `<=150KB` 的 `91.22%` 降至 `>350KB` 的 `85.63%`）。当控制 `toolResKB <= 200KB` 时，多轮会话最大轮间间隔从 `<=5m`（`91.12%`）拉长至 `>60m`（`91.26%`）几乎无衰减；未控制前 `5-30m` 桶偏低（`87.52%`）系该桶集中了 `>350KB` 重诊断会话的混淆效应。
  3. **排查与优化优先级**：排查高消耗公司缓存命中率偏低（如 `<84%`）时，优先核查是否存在大量高工具返回体量（`>300KB`，高频来自 `运行命令`、`优化卡片`、`读取文件`、`获取流程`）或会话中断，其次再区分极短单轮（1-5 次工具）冷启动因素，避免未经控制变量直接归因于“多轮间隔超时”。至于 `>300KB` 会话命中下降中“大工具净增量”与 `CompactionConfig` / `ToolResultEvictionConfig` 前缀重写各自的定量占比，仍需连通 Langfuse 获取 step 级轨迹核实。
- 依据：`2026-12-02` 生产 `agentId=247` 近 7 天脱敏全量统计（193 会话 / 54 公司 / 714.43M Input Tokens，含控制变量对照）及 `service-agent` `AgentFactory.java#L289-L325`
- 关联任务／用例：[KB-CACHE-001](../tests/cases/KB-CACHE-001.md)、[K-013](#k-013kuaibuddy-staff-会话级-token-口径sessionsmodel_id-初始归因边界与千锤双环境-agentid-隔离)
- 确认人：用户确认沉淀（2026-12-02）
- 最近核对日期：2026-12-02
- 失效条件或复核提示：千锤主模型切换、上游 Provider KV Cache TTL／策略变化，或 `CompactionConfig` / `ToolResultEvictionConfig` 参数与工具返回裁剪策略调整时复核

## K-015：生产环境变更须先更新预生产再更新生产，防止双环境版本倒挂与不一致
- 类型：风险经验／发布与测试规范
- 验证状态：已确认（用户明确要求录入＋实测佐证）
- 适用模块与版本：KuaiBuddy 全模块（后端服务、Nacos 配置、Skill／专家配置等）预生产与生产发布及回归排查场景
- 适用条件：面向生产环境的任何代码发版、配置调整、Skill 或专家热更新，以及相关预生产验证与问题排查
- 结论或建议：
  1. **强制变更顺序**：更新生产环境（服务代码、Nacos 配置、Skill 或专家配置等）时，**必须先更新预生产环境并验证通过，再更新生产环境**，严禁跳过预生产直接改生产或仅更新生产不回同步预生产。
  2. **不一致与倒挂风险**：先更新生产会造成预生产与生产版本/规则倒挂，导致预生产回归结论失真、已修复问题在预生产误报复现，或基于预生产旧版配置得出错误的业务诊断建议。
  3. **核查习惯**：开展预生产回归或跨环境问题排查前，应先核对预生产与生产对应 Skill（`agent_skills.updated_at`）、Nacos 配置及服务版本是否对齐，排除环境倒挂干扰。
- 依据：用户于 2026-12-08 明确提出录入要求；2026-12-08 预生产千锤话术进化专家（`agentId=641`）排查实证（预生产 Skill `dialog-process-optimization-http` `id=1172` 停留于 `2026-11-30`，滞后于生产 `id=1051` 的 `2026-12-04` 版本，缺失后续空提示词节点按 `inheritedFrom` 继承首节点的规则，致 4/5 条诊断建议涉嫌误出 `CHANGE`）
- 关联任务／用例：[KB-RELEASE-SMOKE-001.md](../tests/cases/KB-RELEASE-SMOKE-001.md)、[K-010](#k-010生产与预生产共用-langfuse--mysql-时的四维归属核验方法与跨环境扫描假象)
- 确认人：用户确认沉淀（2026-12-08）
- 最近核对日期：2026-12-08
- 失效条件或复核提示：后续建立自动化的“预生产→生产”强制发布门禁及双环境 Skill／配置自动同步机制后复核

## K-016：`dev1.15` 主对话原生多模态识图机制、`analyze_image` 收敛定位及 Langfuse 无图块排查口径
- 类型：排查经验／测试策略
- 验证状态：已确认（源码核查＋测试环境实测）
- 适用模块与版本：`service-agent`（`origin/dev1.15` 提交 `51165ce0` 及之后版本，含 `AgentMessageConverter.java`、`MediaInputFormatter.java`、`ImageMessageProcessor.java`、`VisionTool.java`）
- 适用条件：验证或排查图片识别链路、工具调用情况，以及在 Langfuse / DBX / ELK 中核对多模态输入是否生效时
- 结论或建议：
  1. **当轮用户图片直入主对话多模态上下文**：`dev1.15` 起，用户当轮消息附带的 `image/*` 附件由 `AgentMessageConverter` 转为 `ImageBlock`（轻量内部引用）并与 `附件信息：{...}` 文本相邻拼入用户消息；出站发请求前由 `MediaInputFormatter` 与 `ImageMessageProcessor` 实时鉴权拉图并编码为多模态图片块直接送给主对话模型，**无需调用 `analyze_image`**，也不会触发外部独立视觉模型调用。
  2. **`analyze_image` 工具名保留但收敛为“按需载图工具”**：工具清单中仍会注册 `analyze_image`，但其内部已移除外部视觉模型问答逻辑，仅用于按需将**视频采样帧、历史被折叠图片或工作区本地图片**加载为 `TextBlock + ImageBlock` 注入主对话上下文，由主对话模型自行视觉理解。测试或排查时，不能仅因工具列表里仍见 `analyze_image` 就误判“旧版识图工具未移除”。
  3. **Langfuse `GENERATION.input` 不展开图片块的排查口径**：由于图片出站编码发生在 `MediaInputFormatter` 格式化阶段且不回写 `AgentState`，Langfuse 采集的 `GENERATION.input` 用户消息中可能仅展示文本和 `附件信息` JSON，看不到图片块本身。核实是否真正走主模型原生多模态识图时，应按四维交叉验证：① Langfuse 确认 `tools.sequence` 为空且无旁路视觉 trace；② `session_model_call_usage` 确认仅有主对话模型（及可选 `FOLLOWUP`）记录、无独立视觉模型计费；③ 核对主模型推理链/回复与图片细节匹配度及输入 token 规模；④ 结合 ELK 检查无 `TOOLS` 阶段且 `MODEL_CALL -> MODEL_HTTP` 存在合理图片出站准备耗时。
- 依据：`service-agent` `origin/dev1.15` 提交 `51165ce0`（`refactor(vision): 切换主对话原生识图并将 analyze_image 收敛为按需载图工具`）；`2026-12-14` 测试环境脱敏实测（`run_id=c2bc6e5cfe5c40e88cd58d8ed52a7f9a`，主模型 `deepseek-v4.1-flash-1017` 在 0 工具调用、0 独立视觉模型调用下准确识别英语词汇表图片及排版细节，`session_model_call_usage` 仅主模型与 `FOLLOWUP` 两条记录）
- 关联任务／用例：[kb-bug-analyse](../.agents/skills/kb-bug-analyse/SKILL.md)、[kb-db-query](../.agents/skills/kb-db-query/SKILL.md)
- 确认人：用户确认沉淀（2026-12-14）
- 最近核对日期：2026-12-14
- 失效条件或复核提示：后续若彻底删除 `analyze_image` 工具、变更图片出站折叠/编码策略，或 Langfuse/AgentScope 支持直接上报序列化 `ImageBlock` 时复核

## K-017：`#93803` 增量快照缓存机制收益边界及 `harness:session-state` / 个人 MCP 抖动瓶颈
- 类型：排查经验／测试策略
- 验证状态：已确认（源码核查＋预生产实测）
- 适用模块与版本：`service-agent`（`origin/dev1.15` 提交 `b5a0a8ea` `#93803` 及之后版本，含 `AccountContextSnapshotMiddleware.java`）
- 适用条件：分析或测试 `#93803` 之后的多轮、跨会话、记忆变更或个人 MCP 账号 Prompt Cache 命中率时
- 结论或建议：
  1. **同会话记忆写入保前缀已生效**：`#93803` 将 `## 长期记忆索引` 与 `个人连接器使用状态` 移入合成用户消息 `<account_context_snapshot>` 后，当 `tools` 列表稳定时，无论同轮调 `memory_save`（Step 2 `99.36%`）还是跨轮增量追加新记忆快照（Turn 2 `98.98%`），均能完整保住前置 KV Cache。统计注入快照数时须排除 `role=system`（规则文案自身提及该标签名）。
  2. **跨会话冷启动命中率上限受 `harness:session-state` 制约（~`9%–11%`）**：`messages[0]`（`role=system`，11,606 字符）末尾（第 `11,468` 字符）仍包含 `<context_item kind="session_state" source="harness:session-state">\nAgentStateStore session id: thread_<uuid>\nToday's date: ...`。由于模型前缀中 `tools` schema（约 `40,000` tokens）紧随 `system` 之后，每个新会话都会在 `thread_<uuid>` 处断掉前缀，导致新会话首步仅复用前 `4,096–4,992` tokens（实测 `11.09%`），无法跨会话复用 `tools`。
  3. **个人 MCP 瞬态掉工具直接击穿 `tools` 缓存**：个人 MCP 工具（`personal_mcp_*`）注册在 `tools` 列表中部（实测第 `36~38/91` 位）。若外部个人 MCP 在某轮初始化/拉取工具瞬态失败导致 `tools` 增删（如 `91 → 89 → 88`），其后全部 `tools` 与对话前缀均失效，命中率会从 `~98%` 骤降至 `26.5%–27.0%`。排查缓存突然暴跌时，除检查 `<account_context_snapshot>` 外，还须同步核对相邻轮次的 `tools` 数量与个人 MCP 可用性。
  4. **定时会话空占位标题行判定边界**：`AgentCapabilityAssembler.java#L122` 在 `memoryEnabled=false` 的定时会话中传 `Optional.of("")`，`AccountContextSnapshotMiddleware` 仍会在用户消息输出 `<account_context_snapshot>\n## 长期记忆索引\n当前无可见的长期记忆索引。` 空占位块，实际并未读取真实记忆或挂载记忆工具。自动化校验定时会话隔离时，不得仅判断 `"## 长期记忆索引" in str(inputs)`，须排除该空占位行并核对 `memory_*` 工具数为 0。
- 依据：`service-agent` 提交 `b5a0a8ea`（`AccountContextSnapshotMiddleware.java`、`AgentCapabilityAssembler.java#L122`）；`2026-12-15` 预生产 `deepseek-v4-1-flash` 五组专项实测（`CACHE-NEW-01` R2 `97.53%`/R3 `98.57%`、`CACHE-NEW-04` Step3 `99.55%`、`CACHE-NEW-05` Turn2 `98.98%`、`CACHE-NEW-03` 跨会话 `11.09%`、`CACHE-NEW-02` MCP 掉工具 `26.98%`）；`2026-12-24` v1.16 预生产发版准出冒烟 `SMOKE-005` 实测
- 关联任务／用例：[KB-CACHE-001](../tests/cases/KB-CACHE-001.md)、[KB-RELEASE-SMOKE-001](../tests/cases/KB-RELEASE-SMOKE-001.md)、[K-014](#k-014生产千锤-agentagentid247缓存命中率与工具返回体量对话轮次实证规律)
- 确认人：用户确认沉淀（2026-12-15；2026-12-25 补充第 4 条）
- 最近核对日期：2026-12-25
- 失效条件或复核提示：若后续将 `harness:session-state` 的 `threadId` 移出 `role=system`、变更 `tools` 与 `system` 序列化顺序、修改定时会话空占位文案，或个人 MCP 改为固定占位工具定义时复核

## K-018：`k3.2-flash` 32K 输出触顶截断工具 JSON、占位符复读与 150s 流式断连无法切兜底
- 类型：风险经验／排查经验
- 验证状态：已确认（源码核查＋脱敏生产实测）
- 适用模块与版本：`service-agent`（`AgentModelAssembler.java`、`ChatModelSettings.java`、`ManagedModelMiddleware`）、`base`（`ConnectionOptions.java`），`beta` v1.16 及生产接内网网关的 `k3.2-flash` 模型分组
- 适用条件：排查 `k3.2-flash`（或未配置显式 `maxTokens` 的受管模型）工具参数截断、长脚本写入失败、定时任务超时或流式中断问题时
- 结论或建议：
  1. **受管模型连接暂缺 `maxTokens` 透传**：`ChatModelSettings` 仅透传 `thinkingBudget` 与 `reasoningEffort`，`ConnectionOptions` 未定义 `maxTokens` / `maxCompletionTokens`（独立语音分析模块除外）。同源实测同一网关下 `deepseek-v4-1-flash` 单步可达 `77,396` tokens，而 `k3.2-flash` 在 `output + reasoning = 32,000` 处精确触顶（`finish_reason = length`），说明上限来自网关默认配置或上游渠道限制。
  2. **连锁故障形态**：单步触顶 100% 发生在写入大文件或长命令工具参数阶段（生产 14/14 次为 `write_file` 或 `execute`），直接导致 `AguiEventCollector` 报 `resolveToolArgs 无法解析合法 JSON`（切模后从 0 次增至 13 次），并在后续步骤诱发模型复读历史省略占位符 `[Omitted from history view only to save context...]` 被框架拒绝执行，进一步拉长定时任务耗时与积分消耗（生产 12-18～12-24 定时任务均耗从 `268.7s` 升至 `1,144.3s`，失败率 `6.7%`）。
  3. **长流式断连不切兜底**：模型返回首包后在流式传输阶段若因代理超时断连（实测 `150.1s` 报 `Connection prematurely closed DURING response`），`ManagedModelMiddleware` 按设计不切备用模型，直接失败终止。
  4. **排查与取证提示**：查 Langfuse `finish_reasons` 时需同时兼容嵌套 `metadata.attributes["gen_ai.response.finish_reasons"]` 与扁平键形态，并用 `session_short_term_memory` 中 `stopped at its output token limit` 文案交叉印证。
- 依据：`service-agent` `beta@074e5557` / `dev1.16@3c259cc5` 与 `base@1b036972` 源码核查；`2026-12-24` 生产 `buddy_agent`（`5,520` 次 `k3.2-flash` 调用、14 笔精确 `32,000` 触顶全量核对）及 ELK `prd` 脱敏实证
- 关联任务／用例：[kb-bug-analyse](../.agents/skills/kb-bug-analyse/SKILL.md)、[KB-MODEL-EVAL-001](../tests/cases/KB-MODEL-EVAL-001.md)
- 确认人：用户确认沉淀（2026-12-25）
- 最近核对日期：2026-12-25
- 失效条件或复核提示：`ConnectionOptions` 支持 `maxTokens` 透传、网关/上游放开 `k3.2-flash` 32K 上限与 150s 流式超时，或调整默认分组模型后复核

## K-019：`ScheduledTimeoutMiddleware` 第 4 轮纯文本收敛护栏剥离工具定义引发末步缓存雪崩与“未入库假成功”
- 类型：排查经验／测试策略
- 验证状态：已确认（脱敏生产实测）
- 适用模块与版本：`service-agent` `ScheduledTimeoutMiddleware`，定时任务（`source = 1` / `sched_*` 会话）长耗时执行场景
- 适用条件：排查定时任务数据库终态为 `SUCCEEDED` 但报告未保存到文件库、回复称“达上限”或最后一步异常高扣费时
- 结论或建议：
  1. **收尾护栏四回合机制**：定时任务逼近挂钟时长上限时，`ScheduledTimeoutMiddleware` 先连续 3 轮注入提前收尾提示；进入第 4 轮触发**纯文本收敛护栏**，直接从出站请求剥离全部工具定义（Langfuse 末步 `GENERATION.input` 由含 `tools` 的对象变为纯消息列表）。
  2. **双副作用识别特征**：剥离工具定义会同时导致①模型无法再调用 `save_to_library`（产物滞留沙箱、用户无在线链接，但数据库与定时任务记录仍为 `SUCCEEDED`）；②工具定义前缀被破坏引发 Prompt Cache 雪崩（生产实测 Step 32 `96.28%` → Step 33 `9.22%`，单步即占整轮费用 `26.4%`）。
  3. **排查动作**：遇到“定时任务显示成功但没给文档链接”或“最后一步缓存断崖”时，优先查 ELK `ScheduledTimeoutMiddleware` 日志与 Langfuse 末步是否缺 `tools`，勿轻信模型自述的“工具调用次数达上限”。
- 依据：`2026-12-21` 生产定时任务 `scheduled_task.id=678`（`execution.id=5050`，耗时 `1,672s`）脱敏 DBX、ELK 与 Langfuse 轨迹实证
- 关联任务／用例：[kb-bug-analyse](../.agents/skills/kb-bug-analyse/SKILL.md)、[K-014](#k-014生产千锤-agentagentid247缓存命中率与工具返回体量对话轮次实证规律)
- 确认人：用户确认沉淀（2026-12-25）
- 最近核对日期：2026-12-25
- 失效条件或复核提示：`ScheduledTimeoutMiddleware` 调整收尾轮数或改为保留 `save_to_library` / 占位工具定义以保缓存时复核

## K-020：长耗时沙箱 5 分钟 Redis 心跳续期机制及 `4052`/`4053` 双根因排查边界
- 类型：排查经验／测试策略
- 验证状态：已确认（源码核查＋预生产与测试实测）
- 适用模块与版本：`service-agent`（`SandboxStateStore`、`SandboxKeeper`、`EnvInjectingK8sSandbox`、`K8sSandboxAdapter`）、`service-job`（`EvictIdleSandboxesJob`），v1.16 及之后版本
- 适用条件：排查长耗时对话（`>2h`）沙箱中途失效（`4052`）或高负载命令中途报 `4053` 熔断时
- 结论或建议：
  1. **运行期 5 分钟心跳续期（防 `#94188`）**：早期版本仅在 Run 启动时登记 120 分钟活跃锁与 `touchIdle`，超 2 小时会被 `EvictIdleSandboxesJob` 误回收报 `4052`。v1.16 修复后，只要 `activeWebRunCount >= 1`，`service-agent` 每 5 分钟（实测精确 `+300,001 ms`）同步续期 Redis `buddy:sandbox:active:<compId>_<userId>` 成员过期时间与 `buddy:sandbox:idle:index`；Run 结束后立即清理活跃锁并刷新空闲时间，无僵尸锁。
  2. **`4053` 排查须区分两类根因**：除 [K-011](#k-011沙箱-execute-缺省-60s-交换超时叠加-legacy-协议触发-4053-熔断的定位方法) 的缺省 60s 交换超时外，当命令显式传了大 `timeout` 且未触发后台回收时，若 `sandbox-router` 报 `HTTP 500` 且紧随 `K8sSandboxAdapter` 日志 `unknown 无法确认沙箱可用 ... reason: Pod 归属不匹配或缺少运行状态`，高度指向沙箱 Pod 因高内存负载（如无头 Chromium / SwiftShader 软渲染）异常重启重建；因 `500` 非可恢复码且探活为 `UNKNOWN`，框架直接抛 `4053` 熔断。
- 依据：禅道 `#94188`（`2026-12-23` 预生产 Redis 毫秒级快照验证关闭）；`2026-12-23` 测试环境 `service-agent@dev1.16`（`bccd2c68`）`4053` 熔断 ELK 与 Langfuse 脱敏排查
- 关联任务／用例：[kb-bug-analyse](../.agents/skills/kb-bug-analyse/SKILL.md)、[K-011](#k-011沙箱-execute-缺省-60s-交换超时叠加-legacy-协议触发-4053-熔断的定位方法)
- 确认人：用户确认沉淀（2026-12-25）
- 最近核对日期：2026-12-25
- 失效条件或复核提示：沙箱活跃续期周期、空闲回收策略或 `EnvInjectingK8sSandbox` 可恢复状态码集合调整时复核

## K-021：1.16 音视频转写链路权限边界、COS 身份核验与跨服务日志排查口径
- 类型：排查经验／测试策略
- 验证状态：已确认（源码核查＋测试环境实测）
- 适用模块与版本：`service-agent`（`ToolkitFactory.java`、`VideoAssetLifecycleSupport.java`、`VideoMediaClient.java`）、`service-video`（`beta@8ccd815d`），v1.16 及之后版本
- 适用条件：测试或排查长音频上传转写（最高 1 小时 / 自动分片）、计费核对及 `4307`/`4308` 异常时
- 结论或建议：
  1. **内部专家不挂载音视频分析工具**：`ToolkitFactory` 按 `!internalAgent` 条件挂载 `analyze_video_asset` 与 `AudioAnalysisTool`。千锤话术进化专家等内部专家（`agents.internal = 1`）上传音频时因无官方工具，可能回退沙箱安装本地 `whisper`/`sherpa-onnx` 耗时数十分钟；排查“音频分析极慢”须先核对 `agent_id` 的 `internal` 标记。
  2. **COS 内容身份核验与失败护栏（`#94255`）**：`VideoAssetLifecycleSupport.contentIdentity` 已改为单例 `cos.getObjectMetadata(objectKey)` 并在异常时输出含 `attachmentId`/`objectKey`/`elapsedMs`/`statusCode`/`requestId` 的脱敏 `WARN` 日志（不含签名），配合 `mediaFallbackGuard` 阻止失败后无休止回退沙箱本地转写。
  3. **缓存、静音与跨服务日志口径**：① 相同音频跨会话二次转写命中缓存可毫秒级返回且零重复扣费；② 纯静音音频转写为空文本且 `charged_points = 0.00`；③ 超 480s 长音频由 `service-video` 自动无重编码分片调 MiniMax（59m41s 约 8 片）；④ `service-video` 的 `VideoProviderHttp` ELK 日志未携带 `attachmentId` / `mediaRequestId`，跨服务追踪时须结合 `video_call` 记录与时间窗定位。
- 依据：禅道 `#94223`、`#94255`（`service-agent` `dev1.16@22f5ac85`，`2026-12-24` 测试环境 59m41s MP3 8 片转写与 72 条专项对抗实测关闭）
- 关联任务／用例：[KB-MEDIA-001](../tests/cases/KB-MEDIA-001.md)（`MED-002`）、[kb-bug-analyse](../.agents/skills/kb-bug-analyse/SKILL.md)
- 确认人：用户确认沉淀（2026-12-25）
- 最近核对日期：2026-12-25
- 失效条件或复核提示：内部专家放开音视频分析工具、分片阈值变更或 `service-video` 补齐 `attachmentId` 日志 MDC 时复核

## K-022：上下文压缩（`CompactionConfig`）仅计历史 `2.5 字符/token` 估算边界、高熵文本风险与四维可观测判据
- 类型：排查经验／测试策略
- 验证状态：已确认（源码核查＋预生产实测）
- 适用模块与版本：`service-agent` `AgentFactory.java#L289-L316`（`CompactionConfig`）及所有启用自动上下文压缩的环境
- 适用条件：配置或压测上下文压缩阈值（`compaction.trigger-tokens`）、排查长会话压缩触发时机或异常偏高时
- 结论或建议：
  1. **静态估算与统计范围**：框架采用 `mixed-text-2.5chars-media-2048-v1`（纯文本按 `2.5 字符 = 1 token`）本地估算，且 `trigger-tokens` **仅统计对话历史消息**，不含约 `33.5k` 估算 tokens 的固定开销（System Prompt + Tools Schema + 运行时上下文）。
  2. **文本熵密度差异**：日常中文/JSON 业务对话真实/估算比约 `0.60～0.86`（估算偏保守，会提前压缩）；但高熵随机 ASCII、Base64 或长密文约 `1.44 字符/token`，真实 token 会反超估算 `1.5～1.7` 倍。压测压缩触发严禁使用随机 ASCII 乱码填充，且给较小窗口模型配置 `trigger-tokens` 时必须预留固定开销与高熵冗余空间。
  3. **四维可观测判据**：核实是否触发压缩需结合：① SSE `context_build` 出现 `transforms: ["history_compaction"]`；② Langfuse 出现独立摘要调用（如 `Context Extraction Assistant`）；③ 历史消息替换为结构化摘要（含 `## SESSION INTENT` 等小节）；④ 后续 `total_in` 断崖回落且缓存重建。ELK 查框架压缩日志 `i.a.h.a.m.CompactionMiddleware` 时须按同主机窄时间窗检索，不携带 `runId`。
- 依据：`service-agent` `AgentFactory.java#L289-L316`；`2026-11-06` 与 `2026-11-25` 预生产 `CASE-02` 22 轮实测对照
- 关联任务／用例：[KB-SUITE-001.md](../tests/cases/KB-SUITE-001.md)（`CASE-02`）、[kb-bug-analyse](../.agents/skills/kb-bug-analyse/SKILL.md)
- 确认人：用户确认沉淀（2026-12-27）
- 最近核对日期：2026-12-27
- 失效条件或复核提示：压缩估算算法改用真实 `prompt_tokens` 动态校准、变更 `countingMethod` 或调整摘要小节格式时复核

## K-023：长上下文（`>=110k`）历史工具裁剪、`todo_write` 回写与跨轮 `/技能` 切换击穿缓存机制及追问 `0` 输入统计约束
- 类型：排查经验／测试策略
- 验证状态：已确认（源码核查＋生产／预生产实测）
- 适用模块与版本：`service-agent`（`AgentFactory.java`、`PointsSettlementServiceImpl.java#L94-L103`）及 `agentscope-harness` 长多轮运行链路
- 适用条件：分析长多轮会话（`>=110k` tokens）Prompt Cache 断崖下跌、首轮加载的 Skill Schema 丢失，或基于 `session_model_call_usage` 统计缓存命中率时
- 结论或建议：
  1. **历史原地修改击穿前缀与丢契约**：长多轮（`>=110k` tokens）触发 `ToolResultEviction` / 微剪枝（`...(N chars pruned)...`）或 `todo_write` 原地回写历史消息（改为 `"Todo update recorded at revision..."`）时，不仅可能裁掉首轮加载的 Skill 文档 Schema 诱发后续参数报错，还会改写已缓存前缀致命中率断崖跌至 `17%–73%`。
  2. **跨轮 `/技能` 切换改写 `system`**：当 `SelectedSkills.prompt` 拼在 `sysPrompt` 中段时，第 1 轮选 `/技能`、第 2 轮不选会改写 `messages[0]` 并击穿后续全部缓存。
  3. **追问推荐固定记 `input_tokens = 0`**：`PointsSettlementServiceImpl.onToolUsageEnd`（`#L94-L103`）结算追问推荐（`FOLLOWUP`）时固定传 `(0, 0, outputTokens, totalTokens, ctx)` 写入 `session_model_call_usage`。SQL 统计缓存命中率**必须使用加权口径 `SUM(input_cached_tokens) / NULLIF(SUM(input_tokens), 0)`**，严禁按行算术平均。
- 依据：`service-agent` `AgentFactory.java`、`PointsSettlementServiceImpl.java#L94-L103`；`2026-11-25` 与 `2026-11-30` 生产／预生产 Langfuse 逐帧及 `buddy_agent` 明细对账实证
- 关联任务／用例：[KB-CACHE-001.md](../tests/cases/KB-CACHE-001.md)、[kb-db-query](../.agents/skills/kb-db-query/SKILL.md)、[K-014](#k-014生产千锤-agentagentid247缓存命中率与工具返回体量对话轮次实证规律)
- 确认人：用户确认沉淀（2026-12-27）
- 最近核对日期：2026-12-27
- 失效条件或复核提示：`agentscope-harness` 修复非幂等微剪枝与原地回写、`SelectedSkills` 移出 `messages[0]` 或 `onToolUsageEnd` 开始记录真实追问输入 Token 时复核

## K-024：沙箱产物入库工具契约边界（`save_to_library` 本地相对路径 vs `save_image_to_library` 仅 `http(s)` URL）
- 类型：排查经验／测试策略
- 验证状态：已确认（预生产实测）
- 适用模块与版本：`service-agent` 文件库入库工具（`save_to_library`、`save_image_to_library`）
- 适用条件：在沙箱中生成本地图片或文档后需交付至用户文件库返回在线 `accessUrl` 时
- 结论或建议：
  1. 沙箱本地生成的文件（含 `.png` 图片与报告文档）入库时，必须调用 `save_to_library` 并传入工作区相对路径。
  2. `save_image_to_library` 仅接受 `http/https` 协议的远程图片地址，传入沙箱本地路径会报协议不合法；此外 AI 生图工具成功生成后已自动结算并入库（见 [K-009](#k-009ai-生图工具自动入库免二次保存单张-k1-计费参考及文件库删后-cos-404-机制)），无需再调 `save_image_to_library`。
- 依据：`2026-11-25` 预生产 `CASE-04`（`runId=dbf23845a9b94160b8b27550463c7d6b`）Langfuse 工具入参与文件库 HTTP 200 / MD5 核验
- 关联任务／用例：[KB-SUITE-001.md](../tests/cases/KB-SUITE-001.md)（`CASE-04` / `CASE-10`）、[K-009](#k-009ai-生图工具自动入库免二次保存单张-k1-计费参考及文件库删后-cos-404-机制)
- 确认人：用户确认沉淀（2026-12-27）
- 最近核对日期：2026-12-27
- 失效条件或复核提示：`save_image_to_library` 扩展支持沙箱本地路径或工具合并时复核

## K-025：KuaiBuddy Web 工作台 ProseMirror 输入框 UI 自动化填字、加载策略与完成页脚判定
- 类型：工具经验／测试策略
- 验证状态：已确认（浏览器 UI 自动化实测沉淀）
- 适用模块与版本：`ui-kuai-buddy`（`/work/chat` 工作台对话页，React 受控 ProseMirror 编辑器 `.ProseMirror[contenteditable="true"]`）及 Playwright / `ego-browser` UI 测试场景
- 适用条件：获用户明确授权使用浏览器自动化在工作台发起单轮或多轮对话、采集页面回复与耗时/积分页脚时
- 结论或建议：
  1. **页面加载禁等 `networkidle`**：工作台存在长连接，`page.goto` 须用 `wait_until="domcontentloaded"` 并等待 `.ProseMirror[contenteditable="true"]` 就绪，否则易超时。
  2. **输入框必须走真实键盘事件**：编辑器为 React 受控 ProseMirror，直接用 `.fill()` 或 `.type()` 注入 DOM 不会同步内部状态（尤其第 2 轮起会提交空内容导致轮次错位）；应点击聚焦输入框、`Control+A` / `Meta+A` + `Delete` 清空后调用 `page.keyboard.insert_text(msg)`，按 `Enter` 后核验输入框已清空。
  3. **多轮完成判定看“新增页脚”且限定气泡作用域**：不能仅靠气泡数量 `+1`（流式占位符刚出现就会误判完成）；发送前记录既有 `已处理 X 步` 页脚数，轮询至页脚数增加且末条气泡脱离加载文案。若需点击气泡右上角菜单（如复制请求 ID），选择器必须限定在最后一条非空 assistant 气泡内部，避免误点左侧边栏的历史会话操作按钮。
- 依据：早期 Web 端多轮 UI 自动化评测实测踩坑归档（`kuaibuddy-eval-runner` 退役前收编）
- 关联任务／用例：[KB-RELEASE-MANUAL-001.md](../tests/cases/KB-RELEASE-MANUAL-001.md)、[K-007](#k-007ego-browser-截图保存须使用-copyfilesync-复制临时文件路径)
- 确认人：用户确认沉淀（2026-12-27）
- 最近核对日期：2026-12-27
- 失效条件或复核提示：`ui-kuai-buddy` 更换聊天输入框编辑器组件或调整回合完成页脚 DOM 结构时复核

## 知识条目模板（不是已确认知识）

```markdown
## K-<唯一编号>：<标题>
- 类型：风险经验／已知缺陷／排查经验／测试策略
- 验证状态：已确认
- 适用模块与版本：<填写>
- 适用条件：<触发条件与边界>
- 结论或建议：<可复用内容>
- 依据：<正式资料、可访问的缺陷链接、受控证据归档及必要 Run 标识>
- 关联任务／用例：<仓库内路径或编号>
- 确认人：<填写>
- 最近核对日期：<YYYY-MM-DD>
- 失效条件或复核提示：<版本、规则变更等>
```

其他成员无法直接访问本机 `.runtime/`。用于共享知识的关键依据应提供脱敏摘要或受控归档引用；失效条目保留编号并标记失效及替代条目。
