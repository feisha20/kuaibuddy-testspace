# KuaiBuddy 多环境对话 CLI

需要 Node.js 18 及以上，使用 Node.js 内置模块。命令示例从仓库根目录运行。

| 目标环境 | 本机配置 |
| --- | --- |
| 测试 | `KB_ENV_FILE=.env.test` |
| 预生产 | `KB_ENV_FILE=.env.preprod` |
| 生产 | `KB_ENV_FILE=.env.prod` |
| 私有化部署 | `KB_ENV_FILE=.env.bloc` |

每次调用都显式提供对应的 `KB_ENV_FILE`。配置文件使用 `url`、`companyid`、`usrname`、`password`，与本次授权的站点及账号核对后再使用。没有指定配置文件时，也可以通过进程环境完整提供 `KB_URL`、`KB_COMPANY_ID`、`KB_USERNAME`、`KB_PASSWORD`。该方式也支持用 `--url` 显式覆盖地址。两种配置方式互斥；配置缺失或方式冲突时，脚本在请求发出前退出。通过本机可信配置加载器注入凭据，避免把真实值写入命令、日志或报告。

```bash
node .agents/skills/kb-test-execution/scripts/kb_e2e.js --help
KB_ENV_FILE=.env.test node .agents/skills/kb-test-execution/scripts/kb_e2e.js login
```

- `login` 仅在任务需要时执行。输出含账号信息及隔离缓存路径 `tokenPath`（不含密码或令牌明文），运行记录仅保留脱敏结论。默认按环境标签与身份哈希隔离保存在 `.runtime/cache/kuaibuddy/token-<env>-<hash>.json`（`0600` 原子写入），彻底避免多环境、多账号并发切换时互相覆盖；仅当隔离文件未命中且历史单文件 `.runtime/cache/kuaibuddy-preprod/token.json` 的站点、公司与账号三项完全匹配且未过期时自动迁移复用。需要强制刷新时使用 `login --force`。
- `token-path` 无需联网登录，直接输出当前配置对应的隔离缓存文件路径（支持 `--json`），方便自动化脚本通过 `KB_ENV_FILE=... node ... token-path` 获取当前环境令牌文件路径（也支持 `KB_TOKEN_FILE` / `--token-file` 或 `KB_TOKEN_DIR` 覆盖）。
- `api <METHOD> <PATH> [--data <JSON> | --data-file <文件>] [--json]` 自动复用当前环境的隔离令牌向站内相对路径发请求（仅允许 `GET/POST/PUT/PATCH/DELETE` 且路径须以单 `/` 开头，不向外部 URL 发送令牌），请求默认超时 30 秒，可指定 `--timeout`。请求体可用 `--data-file -` 从标准输入读取。认证请求不跟随重定向。HTTP 失败时检查退出码与 `--json` 的 `status`，另需核对业务码。
- `ask` 发起一轮对话，使用 `--session <sessionId>` 可继续同环境同账号的已有会话。`batch` 串行读取 JSONL，适用于相互独立的批量用例。省略 `--out` 时，`batch` 在 `.runtime/scratch/kb-batch-<随机后缀>/` 创建仅当前用户可访问的独立目录，`--json` 输出中的 `artifacts` 给出实际路径。依赖上一轮输出的用例逐轮执行，检查终态后再继续。使用 `--out` 将产物放入当前 Run 的 `artifacts/` 下独立目录，记录实际 UTC 起止时间、会话 ID 和 runId。
- `sessions`、`messages` 回读会话，`agents`、`skills` 查询可用配置。辅助列表接口的业务失败按该接口记录，默认助手和对话能力依据各自的证据判断。已知环境观察见 [K-004](../../../../docs/已确认经验.md#k-004预生产与测试环境-agents-列表接口返回业务码-9001-不代表对话不可用)。
- 生产会话读取与发起对话分别按用户授权执行。`ask`、`batch` 会创建或更新会话，可能调用工具、消耗配额。**针对生产环境（`.env.prod` 或 `kuaibuddy.kuaishang.cn`）执行 `ask`、`batch` 或非只读 `api` 时，脚本在登录与发请求前强制要求显式传入 `--confirm-prod`**；`GET` 与只读列表/积分余额查询 `POST` 不受阻断。会话正文、SSE 事件和本地输出按敏感证据管理，分享前脱敏。
- 登录或请求失败时核对环境和身份。涉及会话写入且结果不明时，先查已有会话或运行证据，再决定是否重试。
