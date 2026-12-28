# ELK 故障定位

先取运行标识和时间范围。将北京时间换为 UTC 或使用接口支持的时区偏移。仅在需要补充底层异常时做第二次查询。

1. **第 1 步（单轮骨架，勿加 `--level ERROR`）**：用 DBX 或 Langfuse 核对的窄时间窗搜 `--keywords <runId> --tag run`。
   - `RunDiagnostics`（`observe 阶段失败`）打在 **`WARN`** 级别；只查 `ERROR` 会漏掉所有阶段失败！
   - 从终端摘要直接获取：卡住或失败的 `stage`（`MODEL_HTTP` / `TOOLS` / `VIDEO_*` / `RUN_ABORT`）、耗时 `elapsedMs`、宿主机 **`host`** 及执行线程 **`boundedElastic-xxxx`**。
2. **第 2 步（同主机窄窗抓框架/中间件底层异常）**：将时间窗缩到故障点 **±5~10 秒**，锁定第 1 步拿到的 `host` 执行：
   `--host <host> --level WARN,ERROR --exclude "Runtime capabilities returned 404" "AGENTS.md not found" --tag warn`
   - 依据 `service-agent` `logback-spring.xml`，`io.agentscope.*` 等非 `cn.kst` 包只输出 `WARN`/`ERROR` 且**不带 `runId`**（如 `JdkHttpTransport` 上游 429/5xx 响应体、`ModelUtils` 重试、`CompactionMiddleware` 压缩日志），且 ES 中的 `logger` 会被 `%logger{36}` 缩写为 `i.a.*` / `c.k.k.*`（`elk_search.py --logger` 已自动展开缩写模式）。
   - 用第 1 步的 `boundedElastic-xxxx` 线程号在同 `host` 窄窗结果中对齐，核对底层异常，只有时间接近时不能认定因果。

> **ELK 排障两条必知规则**：
> - **`safeStack` 脱敏特性**：`RunDiagnostics.safeStack` 会剥离异常原始 message，仅保留 `异常类名 + [bizCode/httpStatus/sandboxCode] + 堆栈行号`；看到此类堆栈直接拿**类名 + 行号**查源码，不要在 ELK 盲搜错误文案。原始异常文案看 `[RunLifecycle] run 失败`（`ERROR`）或中间件日志。
> - **跨服务 `--index` 映射**：默认查 `service-agent`（如 `kst-logs-kuaibuddy_service_agent-*` / `tkuaibuddy_service_agent-*` / 私有化 `kstkuaibuddy_service_agent-*`）；私有化已核实其余四类索引：`kst-logs-kstkuaibuddy_web_agent-*`、`kstkuaibuddy_service_job-*`、`kstkuaibuddy_gateway-*`、`kstkuaibuddy_service_video-*`。网关鉴权查 `web-agent`/`gateway`、文件库/Skill 导入/积分接口查 `web-agent`、空闲沙箱回收/定时任务调度查 `service-job`。注意预生产日志采集边界见 [K-010](../../../../docs/已确认经验.md#k-010生产与预生产共用-langfuse--mysql-时的四维归属核验方法与跨环境扫描假象)。

从仓库根目录运行。示例中的 `<观测组>` 按已授权目标选择 `test`、`prd` 或 `bloc`，其余尖括号内容替换为实值。`<证据目录>` 指本次快查目录或正式 Run 的相应子目录。

```bash
# 第一步按运行标识定位主机，记录 elk_run.md 和 elk_run.json
python3 .agents/skills/kb-bug-analyse/scripts/elk_search.py --env "<观测组>" --keywords "<runId>" --time-from "<开始时间>" --time-to "<结束时间>" --tag run --format json --output-dir "<证据目录>"

# 第二步在同一主机缩小时间窗，记录 elk_warn.md
python3 .agents/skills/kb-bug-analyse/scripts/elk_search.py --env "<观测组>" --host "<host>" --level WARN,ERROR --exclude "Runtime capabilities returned 404" "AGENTS.md not found" --time-from "<开始时间>" --time-to "<结束时间>" --tag warn --output-dir "<证据目录>"
```

- `elk_search.py` 支持 `--keywords`、`--exclude`、`--host`（多主机逗号分隔）、`--level`（多级别逗号分隔如 `WARN,ERROR`）、`--logger`（自动兼容 Logback `%logger{36}` 缩写如 `io.agentscope` -> `i.a.*`）、`--index` 覆盖索引、`--tag` 分文件输出（`elk_<tag>.md`/`.json`）与 `--summary-lines` 终端堆栈降噪摘要；缺少配置时直接报错，不自动回退其他环境。
