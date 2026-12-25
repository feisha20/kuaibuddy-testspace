# KuaiBuddy 测试工作区

本文件是唯一项目规则源。收到请求先按目标选入口，已加载的内容不重复读。[README](README.md) 供人员安装、配置和手工操作时查阅。

## 按请求选入口

优先用项目内技能，按需读匹配的任务和小节。需要另一项能力时再打开对应入口。

| 用户要做什么 | 从哪里开始 | 何时补充资料 |
|---|---|---|
| 查 runId、traceId、会话失败或禅道 Bug 根因 | [kb-bug-analyse](.agents/skills/kb-bug-analyse/SKILL.md) | 先核对标识和环境，按证据缺口查库、观测或源码 |
| 查记录、统计、积分对账 | [kb-db-query](.agents/skills/kb-db-query/SKILL.md) | 只读 SQL 速查表中对应场景和执行约束 |
| 分析需求、设计用例或清单 | [kb-test-design](.agents/skills/kb-test-design/SKILL.md) | 对照需求和[已有用例](tests/cases/README.md)，只要求设计时不执行 |
| 登录、回读会话、执行单次专项测试 | [kb-test-execution](.agents/skills/kb-test-execution/SKILL.md) | 区分只读回查和发起新对话 |
| 核心回归、指定 CASE 或合并报告 | [kb-suite-runner](.agents/skills/kb-suite-runner/SKILL.md) | 仅预览用 `--dry-run`，仅查报告不重跑。回归复用 [TASK-005](tasks/TASK-005-核心能力跨环境回归.md) |
| 分析生产指定周期新建会话质量 | [TASK-004](tasks/TASK-004-生产环境指定周期对话质量分析.md) | 核实生产只读授权与本机全局 `kuaibuddy-staff` 可用性 |
| 读写禅道需求、任务、测试单、用例或缺陷 | [zentao-qa](.agents/skills/zentao-qa/SKILL.md) | 仅涉及禅道时读[禅道配置](README.md#禅道配置)，写入另核授权 |
| 生成测试/排查/对比 HTML 报告或预览 Artifact | [HTML 报告规范](docs/html-report-standard.md) | 按场景路由至 `kb-suite-runner`、Badcase 或[通用渲染器](templates/report-base/README.md)，禁止临时自创风格 |

探索、测试或排障前，按对象、错误码或场景检索 `tasks/`、`tests/` 和[已确认经验](docs/knowledge.md#按场景查阅)，同目标优先复用并注明依据。已知知识编号直接提取该条，否则用 `rg -n '^## K-[0-9]+' docs/knowledge.md` 定位标题。只读命中条目，核对适用条件和日期。需要环境、版本或正式依据时查[项目事实](docs/project.md)对应段落。

## 工具与安全边界

- 连接前核实目标环境、地址、角色、数据范围、工具可用性和本次授权。生产操作、外部写入、发送消息须有对应授权。任务、Run 和现有配置均不授予权限。仅在用户主动要求 UI 测试时启动浏览器。
- 显式选择[环境](docs/project.md#测试环境与权限)，仅用本工作区凭据。生产与预生产共用库和观测组，单独归属需交叉核实。KuaiBuddy 令牌按环境和身份隔离在 `.runtime/cache/kuaibuddy/`。禅道按站点和账号隔离并复用 `.runtime/cache/zentao/` 中的配置与防重账本。
- 本地进程按需加载配置，禁止在命令参数、对话、日志或报告中输出凭据。原始证据仅存本机，分享前脱敏，关键证据按团队约定人工归档至受控位置。
- 依据、环境或授权不足时说明缺口，继续可独立完成的工作。不凭猜测执行或判定业务正确性。

## 任务与执行

| 记录级别 | 适用范围 | 本机位置 |
|---|---|---|
| L1 快查 | 单条运行定位或只读 SQL，无外部写入。保留原始证据与简短结论，不建空 Run | `.runtime/scratch/<YYYYMMDD>-<中文主题>/` |
| L2 单次 | 深度排障、专项验证、含写入或需外发报告。无需任务定义，TASK_ID 填“无（单次请求）” | `.runtime/requests/<中文请求概要>/<RUN_ID>/` |
| L3 复用 | 周期或跨版本任务，按编号复用已有根目录，兼容仅含编号的旧目录 | `.runtime/tasks/<TASK_ID>-<中文任务概要>/<RUN_ID>/` |

- L2/L3 优先用 [init-run](README.md#创建运行目录) 新建独立 Run。RUN_ID 为 UTC 时间戳、中文本次概要和随机后缀，以连字符分隔。禁止覆盖、迁移或自动清理历史记录。
- 自动提炼“对象或模块＋验证目标”概要，建议 8～24 字，仅用中文、英文字母、数字和连字符。不要含账号、客户姓名、会话原文或其他敏感信息。
- 每个正式 Run 保存 `plan.md`、`execution.md`、`result.md` 和 `logs/`、`screenshots/`、`artifacts/`。计划写脱敏目标、范围及依据。记录环境、实际时间、完整 Git 提交号、工作树变更、用例、实际命令和证据。
- 时间筛选、记录及回复统一用北京时间（`+08:00`）。查询前按接口时区换算，UTC 原始时间转为北京时间展示。
- 结果分通过、失败、阻塞、未执行四类。区分事实、推断与缺失证据，未执行不得计为通过。
- 输出 HTML 报告或预览 Artifact 须遵循[HTML 报告规范](docs/html-report-standard.md)，使用指定模板或[通用渲染器](templates/report-base/render_report.py)数据驱动生成，执行脱敏与凭据门禁。

## 共享资产与变更

- Git 只保存可复用资产。计划、日志、截图、报告、临时代码、个人进度及交接记录留在 `.runtime/`。维护 `.gitignore`，禁止提交运行数据、凭据、浏览器会话、真实个人信息或未脱敏生产数据。
- 日常请求默认不建长期任务。稳定可复用的任务按[模板](tasks/_template.md)保存为 `tasks/<TASK_ID>-<中文任务概要>.md`，只写通用定义与资产引用。编号如 `TASK-005`，唯一且不复用。改名保留编号并同步引用，历史 Run 不变。
- 探索、测试或排障后按[知识积累流程](docs/knowledge-workflow.md)对照已有资产，正式 Run 在 `result.md` 链接候选或注明无。快查可就近记录，无新发现不建空文件。模板、样例和猜测不能作为业务规则。
- 新增或修改长期资产须经工程师确认，用户已明确要求时按范围实施。知识注明来源、验证状态、适用条件和核对日期，后续复用时复核。规范与历史经验冲突时列明依据并请求确认。
- 默认中文撰写说明、注释、文案和提交信息。macOS 使用 `python3`。不擅自删除或覆盖已有资产，不自动提交、推送或重建 Docker。项目技能只同步通用文件，不复制个人配置、凭据和账本，不自动引入其他全局技能。
