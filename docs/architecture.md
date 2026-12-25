# KuaiBuddy 系统架构与核心机制（beta 分支）

> 本文档基于 KuaiBuddy 各仓库 `beta` 分支源码核对整理，最近更新至 **`2026-12-24` v1.16 生产发布基线**（历史初版核对日期 `2026-11-18`；`dev1.13` 受管模型分组路由与峰谷计费、`dev1.15` 原生多模态与 `#93803` 增量快照、`dev1.16` 语音 WS / DWS / SCRM 录音分析 / 1h 音频与超限视频转码均已同步标注）。仅记录代码中可验证的结构、契约与机制，不替代正式产品需求。

## 1. 仓库与服务全景

| 仓库 | 定位 | 技术栈 | 默认端口 / 部署路径 | 核对版本（v1.16 `beta`） |
|---|---|---|---|---|
| `base` | 公共基础库（DTO/VO/Entity、枚举、`BizCode`、`enums/agent/ToolName`、受管模型存储、Dubbo API） | Java 21 / Maven | 库依赖 | `ff4e1b89` |
| `gateway` | 统一网关（路由转发、路径穿越防护、JWT 验签、Redis 黑名单、身份头注入） | Spring Cloud Gateway | `9900` | `6f44c272` |
| `service-agent` | 核心 Agent 运行引擎（ReAct 执行、AG-UI SSE、沙箱、记忆/增量快照、原生多模态、MCP、SCRM 录音分析、追踪） | Spring Boot 3.5.14 / Java 21 / AgentScope `2026.12.17-1-kst` / Fabric8 K8s `7.8.0` | `9903` | `09709311` |
| `web-agent` | 业务 BFF 与管理接口（会话、消息、实时语音 WS `/api/v1/voice/asr`、DWS 钉钉工作台、定时任务、文件、积分、后台管理） | Spring Boot / Java 21 | `9902` | `20ae034e` |
| `service-job` | 定时任务与周期结算（XXL-JOB 执行与自动重登、空闲沙箱回收、执行看门狗、会话暂停） | Spring Boot / Java 21 / XXL-JOB | `9901` | `cdb06cde` |
| `service-video` | 音视频媒体服务（1 小时超长音频无重编码分片转写、超规格视频转码标准化、视频合成与配音） | Spring Boot / Java 21 / FFmpeg | 内部服务 | `8ccd815d` |
| `ui-kuai-buddy` | 员工/客服工作台前端（对话、语音输入、产物预览面板、全局字号、钉钉工作台配置、自动化、文件库、视频、记忆、Tauri 桌面） | React 18 / Vite 6 / Antd 5 / `@agentscope-ai/chat` / `@ag-ui/client` / Tauri 2 | `/work`、`/console` | `af59d06c` |
| `ui-admin` | 公司管理后台（看板、客服账号、岗位、Skill、专家、模板、团队定时任务、订阅） | React 19 / Vite 8 / Tailwind 4 / shadcn / Redux Toolkit | `/admin` | `4c2a5ea0` |

- **配置与注册中心**：后端服务统一通过 `kb-nacos:8848` 加载 `common.yaml` 与 `${spring.application.name}.yaml`。

## 2. 网关鉴权与身份模型

依据 `gateway/.../AuthGlobalFilter.java`：
1. 白名单路径直接放行。
2. 非白名单请求校验 `Authorization: Bearer <token>` JWT 签名，并检查 Redis 黑名单 `buddy:auth:blacklist:<jti>`。
3. 校验 `userId` 与 `compId` 为非零整数声明（**允许负数 `userId` 作为内部虚拟用户**，例如千锤 `userId = -1`）。
4. 清除客户端可能伪造的 `X-User-Id`、`X-Comp-Id`、`X-Dept-Id`、`X-Role-Id`、`X-Login-Name`、`X-Is-Default`、`X-Admin-Access` 等请求头后，由网关重新注入可信身份头转发下游。
5. 管理后台 `ui-admin`（`/admin`）与工作台 `ui-kuai-buddy`（`/work/`）共享登录 Token。

## 3. Agent 运行生命周期与 AG-UI 协议

### 3.1 核心入口（`service-agent`）
`AgentController`（`/api/v1/agent`）：
- `POST /api/v1/agent/run`：发起 Agent 执行，返回 `text/event-stream`（AG-UI 事件流）。`runId` 由服务端通过 `IdUtil.fastSimpleUUID()` 生成，不依赖前端传入。
- `POST /api/v1/agent/run/observe?threadId=...`：重连/刷新后观察会话当前活跃 Run（事件重放 + 尾随 + 心跳）。
- `POST /api/v1/agent/run/cancel?threadId=...`：写取消意图，由中间件中断执行。
- `POST /api/v1/agent/run/active`：查询当前用户所有活跃 `threadId`（浏览器恢复入口）。
- `GET /api/v1/agent/maintenance`：查询平台运维窗口状态（升级期间拦截新 Run，返回 `BizCode.AGENT_MAINTENANCE = 4051`）。

### 3.2 执行与观察解耦（`RunLifecycle` / `RunObservation` / `RunRegistry`）
- `RunLifecycle` 按 `闸门（gate）→ Guard → Prepare → Execute → Cleanup` 阶段编排，独立订阅执行。
- `RunObservation` 负责 SSE 旁路转发与事件缓存，**浏览器刷新或 SSE 断连不会中断后端 Run 执行**，也不会改变 Run 终态（`RUNNING` → `SUCCEEDED` / `FAILED` / `CANCELLED`）。
- 定时任务执行走 `runScheduled`，挂载 `Execution(taskId, executionId)` 并启用挂钟软/硬超时控制（`withScheduledTimeout`）。

### 3.3 自定义 AG-UI 事件（`AguiCustomEvent.java`）
`agent_result`、`exceed_max_iters`、`hint_block`、`data_block_start`、`data_block_delta`、`data_block_end`、`tool_result_data`、`user_message_saved`、`request_stop`、`points_exhausted`、`usage`、`heartbeat`、`cancelled`、`follow_up_suggestions`。

## 4. 模型选择、上下文与容灾

依据 `ModelSelector.java` 与 `AgentFactory.java`（适用于关闭受管目录时的兜底模式）：
- **会话粘性与容量控制**：按 `CompanyUserKey + threadId` 在 Redis 维护主模型粘性绑定（`PIN_TTL = 3 小时`），同时按候选列表偏好序检查并发占用与冷却状态；若主模型异常触发 `markCooldown`，则单向迁移至下一个未冷却候选。
- **主备模型与上下文窗口**：每次装配同时构建 `PRIMARY` 与 `FALLBACK` 两个 `OpenAIChatModel`，默认上下文窗口 `128,000` tokens，并配置上下文压缩（`CompactionConfig`）与工具结果驱逐（`ToolResultEvictionConfig`）；超限时抛出 `ContextBudgetExceededException`（`BizCode 4054`）。

> **`dev1.13` 演进说明**：当 `kuaibuddy.model-management.enabled = true` 时，主对话、识图与追问改为由 `ManagedModelRoutingService` / `ManagedModelMiddleware` 执行受管模型目录、分组优先级（`专家 > 公司 > 平台默认`）、有序候选池同轮切换及峰谷两级倍率计费（`Role.PUBLIC_MAIN` 兜底不写 `pin`），详见 [模型分组路由与积分计费说明.md](模型分组路由与积分计费说明.md)。

## 5. 工具、Skill、沙箱与长期记忆

### 5.1 工具分类与静默工具（`enums/agent/ToolName.java`，`base@ff4e1b89`）
- **核心工具域**：
  - 定时任务：`create_schedule` / `update_schedule_info` / `update_schedule_frequency` / `delete_schedule` / `pause_schedule` / `resume_schedule` / `list_schedules`
  - 公开内容查询：`get_public_data_capabilities` / `get_public_data_query` / `search_public_content` / `get_public_account` / `list_public_account_posts` / `get_public_content` / `list_public_comments`
  - 视频制作与音视频分析：`import_video_links` / `get_video_capabilities` / `prepare_video` / `list_attachments` / `list_video_assets` / `get_video_plan` / `analyze_video_asset` / `upsert_video_script` / `get_video_canvas` / `generate_video_visual_asset` / `update_video_canvas_node` / `generate_video_shots` / `compose_video_final` / `cancel_video` / `revise_video_subtitles` / `generate_video_audio` / `get_video_audio` / `normalize_video_composition_input`（v1.16 转码超限视频）/ `extract_video_audio` / `get_video_extracted_audio`
  - 图片与识图：`text_to_image` / `image_to_image` / `analyze_image`（`dev1.15` 起当轮图片直入主对话多模态上下文，`analyze_image` 收敛为按需载图工具，见 [K-016](knowledge.md#k-016dev115-主对话原生多模态识图机制analyze_image-收敛定位及-langfuse-无图块排查口径)）
  - 文件与产物：`save_to_library` / `save_image_to_library` / `deliver_artifact`、`read_file` / `write_file` / `edit_file` / `grep_files` / `glob_files` / `list_files`
  - 命令执行：`execute_shell_command` / `execute`（运行于 K8s 沙箱）
  - 技能：`query_skill` / `save_skill` / `load_skill_through_path` / `skill_manage` / `propose_skill`
  - 计划、待办与澄清：`plan_enter` / `plan_write` / `plan_exit`、`todo_write`、`reset_equipped_tools`、`ask_user`
  - 记忆与会话：`memory_search` / `memory_get` / `memory_save`、`session_search` / `session_list` / `session_history`
  - 异步与多代理：`task_output` / `task_cancel` / `task_list` / `wait_async_results`、`agent_spawn` / `agent_send` / `agent_list` / `agent_generate`、`team`（注：子代理能力已在 `dev1.13` 取消／禁用）
  - 千锤（MCP + 本地工具）：`dialog_process_*`、`dialog_record_query`、`dialog_query_records`、`script_diagnostic_strategy_get_latest`、`faq_robot_template_*`、`qianchui_get_mcp_token`、`qianchui_diagnosis_ready`、`qianchui_load_diagnosis_card`、`qianchui_optimized_configs_ready`
- **静默工具（`SILENT_TOOL_KEYS`）**：`load_skill_through_path`、`qianchui_get_mcp_token`、`qianchui_load_diagnosis_card` —— **不落库、不透出 SSE**。
- **默认禁用与权限隔离**：`AgentFactory` 默认将 `web_search` 加入 `deny` 列表（未提供服务凭据时禁用）；`ToolkitFactory` 仅对非内部专家（`!internalAgent`）挂载 `analyze_video_asset` / `AudioAnalysisTool`。

### 5.2 Skill 作用域（`Scope.java`）
- `0 = GLOBAL`（全局内置）
- `1 = EXPERT`（专家内置）
- `2 = COMPANY`（公司自建）
- `3 = USER`（个人）
- Skill 元数据存 MySQL，运行时资源通过 `CosSkillRuntimeResourceLoader` 从 COS 水合加载。

### 5.3 沙箱、长期记忆与 v1.16 专项能力
- **K8s 沙箱**：`K8sSandboxAdapter` / `SandboxKeeper` / `SandboxRunGuard` 管理并发冷启动复用、环境变量注入、长耗时运行期 5 分钟 Redis 心跳续期（防 `#94188` 误回收，见 [K-020](knowledge.md#k-020长耗时沙箱-5-分钟-redis-心跳续期机制及-40524053-双根因排查边界)）及 `service-job` 空闲回收（`EvictIdleSandboxesJob`）。
- **长期记忆与增量快照（`#93803`）**：仅交互式对话挂载记忆工具；`AccountContextSnapshotMiddleware` 将 `## 长期记忆索引` 与个人连接器状态以 `<account_context_snapshot>` 块注入用户消息以保护前置 Prompt Cache（定时会话输出空占位标题行，不读取真实记忆，见 [K-017](knowledge.md#k-01793803-增量快照缓存机制收益边界及-harnesssession-state--个人-mcp-抖动瓶颈)）。
- **v1.16 新增交互与开放能力**：
  - **实时流式语音输入**：`web-agent` 提供 `/web/agent/api/v1/voice/asr` WebSocket（子协议 `kb-auth` 鉴权、单帧上限与空闲超时由 `VoiceWebSocketConfig` 配置）；
  - **钉钉工作台（DWS）**：支持扫码授权、管理员开通申请及办公群消息/文档/智能表格联动（对应 `BizCode 8013–8019`）；
  - **SCRM 通话录音分析**：开放 Exchange HMAC 签名异步分析接口（防重放、幂等、Prompt 注入防护）及每日跟进汇总；
  - **1 小时音频分片转写与超限视频转码**：`service-video` 支持超 480s 长音频无重编码自动分片转写及高分辨率/高帧率视频自动转码适配。

## 6. 前端与业务功能域

### 6.1 工作台 `ui-kuai-buddy`（`/work`、`/console`）
- `/chat/*`（`/chatnew/*`）：主对话控制台、晨报/经营速览、引导浮层（首次登录五步引导）、对话产物抽屉、视频工作区、消息内音频/视频内嵌播放、千锤诊断与优化配置卡片。
- `/automation`：定时任务与公共模板（支持钉钉/企业微信/飞书群机器人 Webhook 及公众号推送）。
- `/inspiration`（含案例收藏与复用，以提示词初始化新任务草稿）、`/library` & `/my-files`（文件库与个人文件）、`/points`（积分中心）、`/connectors`（连接器与个人 MCP）、`/channel-config`（渠道配置）、`/skill-manage`（技能管理）、`/ima-config`、`/advertiser-authorization`。

### 6.2 公司管理后台 `ui-admin`（`/admin`）
- `/`：公司数据看板（账号统计、调用量、积分消费趋势、排行榜）。
- `/members`：客服账号只读展示与岗位归属维护。
- `/subscription`：订阅方案、席位与本周期积分使用率。
- `/positions`：岗位管理（有成员归属时禁止停用/删除，后端返回 `4010`/`4013`）。
- `/skills`、`experts`、`templates`：能力资产启停与导入（单专家 `.codebuddy-plugin` ZIP、独立 Skill ZIP 校验 `SKILL.md`）。
- `/team-schedules`：团队定时任务管理（`7004` 成员仅可查看）。

## 7. 可观测性与业务错误码

### 7.1 Langfuse 属性映射（`BizTraceField.java`）
| 业务字段 | OTel ContextKey | Langfuse 属性名 |
|---|---|---|
| `agentId` | `kuaibuddy.agentId` | `langfuse.metadata.agent_id` |
| `agentCode` | `kuaibuddy.agentCode` | `langfuse.metadata.agent_code` |
| `compId` | `kuaibuddy.compId` | `langfuse.metadata.comp_id` |
| `userId` | `kuaibuddy.userId` | `langfuse.user.id` |
| `threadId` | `kuaibuddy.threadId` | `langfuse.session.id` |
| `runId` | `kuaibuddy.runId` | `langfuse.metadata.run_id` |

### 7.2 业务错误码分段（`BizCode.java`）
全量逐条映射见 [业务错误码全量映射](biz-codes.md)（最近核对：`2026-12-25`，`base@ff4e1b89`）：
- `8`：操作成功（`SUCCESS`）
- `1001–1999`：通用参数错误
- `2001–2999`：认证、RefreshToken、订阅/席位、StaffKey、Exchange 签名
- `3001–3999`：会话（`3001` 会话不存在）
- `4001–4499`：Agent 运行与维护（`4042–4043` 澄清卡、`4051` 运维窗口、`4052/4053` 沙箱异常、`4054` 上下文超限、`4055–4056` 视频输入与分段、`4057–4059` 长期记忆、`4060` 定时超时、`4061` 分析繁忙）、岗位/专家/模板/Skill/市场导入/视频(`4301–4319`)/公开数据
- `5001–5999`：文件上传与文件库配额
- `6001–6999`：积分账户与余额不足（`6001`）
- `7001–7999`：定时任务与团队定时任务
- `8001–8999`：连接器、个人 MCP（`8004–8012`）与钉钉工作台 DWS（`8013–8019`）
- `9001`：系统繁忙（`SYSTEM_ERROR`）
- `10001–10999`：渠道机器人配置与扫码
- `11001–11999`：广告授权（`11001–11004`）
- `12001–12999`：订阅修订号冲突（`12001`）
