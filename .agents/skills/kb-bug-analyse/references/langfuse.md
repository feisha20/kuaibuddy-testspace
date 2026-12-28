# Langfuse 运行取证

已知观测组时直接取摘要，无需探测。脚本仅支持按 `--run-id` 或 `--session-id` 查询，勿将 traceId 直接填作 runId。未明确落点时只能在获准的组内使用 `runid_probe.py`，不得自动轮询其他环境。

- 用 `--run-id` 时，第一步按 runId 和指定时间窗筛选，第二步按命中的 traceId 补全链路。调用前确认有权读取整条链路，补全可能包含时间窗之外或未标记 runId 的记录。日志及 Markdown 分列两次计数。摘要 JSON 的 `queryScope.matchedObservationCount` 是初筛记录数，`traceObservationCount` 是补全后记录数，使用量和错误统计按补全后的记录计算。单条 trace 摘要也保留相同字段。仅查时间窗内的 session 记录时使用 `--session-id`。
- 历史异常或已中断的 Run 不传 `--wait-root-end`。仅刚跑完自动化、还在等待异步收口时可加 `--wait-root-end 15`。
- 核对静默工具时注意 [K-003](../../../../docs/已确认经验.md#k-003静默工具调用不落库且不透出-sse排查需查-langfuseelk)。`load_skill_through_path`、`qianchui_get_mcp_token`、`qianchui_load_diagnosis_card`、`ping` 不落 `session_short_term_memory`。
- 只有摘要不足且具备原文读取权限时才取 IO。输出前脱敏。若未采集用量，不根据摘要中的零值推断模型无输出。

从仓库根目录运行。示例中的 `<观测组>` 按已授权目标选择 `test` 或 `prd`（私有化部署 `bloc` 服务端默认强制关闭 Langfuse 使用 `no-op tracer`，不经 Langfuse 排查；仅未来开启并配置 `KB_LANGFUSE_BLOC_*` 后才使用 `--env bloc`），其余尖括号内容替换为实值。`<证据目录>` 指本次快查目录或正式 Run 的相应子目录。

```bash
# 已知观测组时先取用量和工具摘要
python3 .agents/skills/kb-bug-analyse/scripts/langfuse_fetch.py --env "<观测组>" --run-id "<runId>" --include-usage --format summary

# 已核实 IO 权限后按需保存明细
python3 .agents/skills/kb-bug-analyse/scripts/langfuse_fetch.py --env "<观测组>" --run-id "<runId>" --include-io --format all --output-dir "<证据目录>"

# 仅在获准的指定组内探测
python3 .agents/skills/kb-bug-analyse/scripts/runid_probe.py --env "<观测组>" --run-id "<runId>"
```

- `langfuse_fetch.py` 使用 `/api/public/v2/observations` 游标分页并区分主运行与旁路：支持 `--fields`、`--include-usage`、`--include-io`、`--format md|json|summary|all` 与 `--wait-root-end <秒>`。
- `runid_probe.py` 只查询指定的 `--env` 观测组。退出码 `0` 表示命中，`1` 表示该范围内查询成功且没有记录，`2` 表示查询失败或参数、配置无效。失败时无法判断有无记录。任何一种结果均不能代表其他组的情况。

## 从 Python 调用

- Python 使用 `python3` 和标准库。三个脚本只在 CLI 解析参数后加载工作区根目录 `.env.observability`（由 `.gitignore` 忽略），已有进程环境变量优先，变量名见根目录 [.env.example](../../../../.env.example)。导入模块、查看 `--help` 和离线测试均不加载该文件。代码调用方按授权显式加载配置后，仍可用 `LANGFUSE_CONFIG[env]` 或 `ES_CONFIG[env]` 取对应组的配置。不得打印配置、密钥或 Authorization，也不从其他项目复制凭据或登录态。
