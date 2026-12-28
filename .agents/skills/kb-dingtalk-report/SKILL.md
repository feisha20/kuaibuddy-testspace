---
name: kb-dingtalk-report
description: 通过本机钉钉 CLI（dws）将 KuaiBuddy 测试报告推送到指定钉钉群聊或单聊。默认只推送经脱敏门禁导出的钉钉 2x 截图报告（report-dingtalk.png），支持自动补图、群名精确消歧、幂等防重、投递回执核验与误发撤回；当用户要求把测试报告、回归截图或报告附件发到钉钉群或指定同事时使用。
---

# KuaiBuddy 测试报告钉钉推送

通过本机钉钉 CLI（`dws`）以当前已登录个人身份（`--as user`）安全推送 KuaiBuddy 测试报告到指定钉钉群聊或单聊。

## 默认策略与安全红线

1. **默认只推截图报告**：未另有说明时，**仅推送 `report-dingtalk.png` 钉钉 2x 长图截图**，不附加多余文字摘要，也不额外上传 HTML / PDF 文件附件。
   - **纯截图（默认）**：仅内联发送 `report-dingtalk.png`。
   - **简报摘要 + 截图**：仅在用户明确要求附带文字摘要时，在截图上方加 3～5 条脱敏核心结论。
   - **附加文件（HTML / PDF）**：仅在用户明确要求发送离线 HTML 或 A4 PDF 时，额外调用 `--msg-type file` 上传（将重命名副本放到 `.runtime/scratch/`，严禁修改原 Run 目录）。
2. **显式授权与目标确认**：向钉钉发送或撤回消息属于**外部系统写入**，须遵守 [工作区规范](../../../AGENTS.md#安全与环境红线)：
   - 必须获得用户本次明确推送授权，且目标群聊/接收人唯一确定后，才允许传 `--yes` 发起真实发送。
   - 若用户未指定目标、仅要求预览，或群搜索存在多个相近候选且无唯一精确同名匹配，一律只执行只读搜索与 `--dry-run`，停下请用户确认后再发送。
3. **对外脱敏红线**：遵循 [HTML 报告规范](../../../docs/测试报告规范.md#4-安全脱敏与离线单文件红线)：
   - `report-dingtalk.png` 必须由工作区标准渲染器在默认外发脱敏门禁下导出（不传 `--allow-internal`）。
   - 任何可见标题与摘要文本严禁出现 `.runtime/` 路径、内部文档/脚本名（如 `AGENTS.md`、`KB-SUITE-001.md`、`docs/已确认经验.md`）、内部经验编号（`K-xxx`）或任何 Token、密钥、密码及未脱敏客户信息。
   - 注：Markdown 内联本地图片语法中的工作区相对路径由 `dws` 在本地读取并上传，不会作为可见路径发到群内。
4. **不改历史运行与 Git**：不覆盖或改动 `.runtime/tasks/` 或 `.runtime/requests/` 历史运行目录中的已有文件；不自动执行 `git commit` / `git push`。

## 标准执行流程

所有 `dws` 命令必须在**仓库根目录**下执行（`dws` 要求本地图片和文件均为当前工作目录内的相对路径）。

### 步骤 1：检查 `dws` 安装与只读登录态

```bash
command -v dws && dws auth status --readonly -f json
```

- 确认已登录且 token 在有效期内；若未安装、未登录或已过期，直接向用户说明阻塞原因，请用户在本机完成 `dws` 登录，禁止绕过或伪造认证。

### 步骤 2：定位或补齐钉钉截图报告（`report-dingtalk.png`）

1. 定位目标 Run 的 `artifacts/report-dingtalk.png`（转为相对仓库根目录路径，如 `.runtime/tasks/.../artifacts/report-dingtalk.png`）。
2. 若目标 Run 仅有报告 JSON / HTML 而尚未导出 `report-dingtalk.png`，先按报告类型补齐（同时复用脱敏与凭据门禁）：
   - `KB-SUITE-001` 回归报告（详见 [kb-suite-runner](../kb-suite-runner/SKILL.md)）：
     ```bash
     python3 .agents/skills/kb-suite-runner/scripts/suite_helper.py check-and-render \
       --data "<RUN_DIR>/artifacts/report-data.json" \
       --out "<RUN_DIR>/artifacts/report.html" \
       --dingtalk-png "<RUN_DIR>/artifacts/report-dingtalk.png"
     ```
   - 其他通用报告（详见 [通用报告渲染器](../../../templates/report-base/README.md)）：
     ```bash
     python3 templates/report-base/render_report.py \
       --data "<RUN_DIR>/artifacts/report.json" \
       --out "<RUN_DIR>/artifacts/report.html" \
       --dingtalk-png "<RUN_DIR>/artifacts/report-dingtalk.png"
     ```
3. 导出依赖本机 Chrome / Chromium / Edge（可用 `KB_REPORT_BROWSER` 指定）；若缺少浏览器导致无法出图，如实回报阻塞，不私自改发未授权格式。

### 步骤 3：解析并消歧目标群聊或单聊（严禁猜群）

- **群聊搜索**：
  ```bash
  dws chat +chat-search --query "<群名称关键词>" -f json
  # 候选较多时可限定内部群或翻页：
  # dws chat +chat-search --query "<群名称关键词>" --group-type INTERNAL --page-all --page-limit 20 -f json
  ```
- **消歧规则**：
  - 仅当返回结果中存在**唯一精确同名群**（或用户已直接给出 `openConversationId`）时自动锁定；
  - 若出现多个相近群名（例如正式项目群与同名会议群并存）且无法唯一精确匹配，必须展示各候选的群名、群类型、成员数与 `openConversationId`，请用户确认后再发送。
- **单聊目标**：使用 `--user "<userId>"`、`--open-dingtalk-id "<openDingTalkId>"` 或 `--user-query "<姓名>"`（若重名或解析歧义，停下向用户确认）。

### 步骤 4：只读预演（`--dry-run`）

在真实发送前先执行一次 `--dry-run`，确认路径有效且被 `dws` 正确识别为本地内联图片（预期返回 `"imageCount": 1, "uniquePathCount": 1, "dry_run": true`）：

```bash
printf '![KuaiBuddy测试报告](<相对路径/report-dingtalk.png>)\n' | dws chat +messages-send \
  --as user \
  --chat-id "<openConversationId>" \
  --title "<对外安全标题>" \
  --body-stdin \
  --markdown - \
  --idempotency-key "00000000-0000-4000-8000-000000000001" \
  --wait-delivery \
  --dry-run \
  -f json
```

### 步骤 5：生成幂等键并正式发送

先生成独立 UUIDv4 作为 `--idempotency-key`（如 `python3 -c "import uuid; print(uuid.uuid4())"`），再按确认的形态发送：

1. **纯截图报告（默认）**：
   ```bash
   printf '![KuaiBuddy测试报告](<相对路径/report-dingtalk.png>)\n' | dws chat +messages-send \
     --as user \
     --chat-id "<openConversationId>" \
     --title "<对外安全标题，如：KuaiBuddy 测试报告>" \
     --body-stdin \
     --markdown - \
     --idempotency-key "<UUID_V4>" \
     --wait-delivery \
     --timeout 120 \
     --yes \
     -f json
   ```
   - 单聊将 `--chat-id "<openConversationId>"` 替换为 `--user` / `--open-dingtalk-id` / `--user-query`。
2. **简报摘要 + 截图（仅用户明确要求时）**：同一命令，通过 heredoc 在 stdin 中先写入对外脱敏后的精简要点（统一使用北京时间 `+08:00`），文末附 `![KuaiBuddy测试报告](<相对路径/report-dingtalk.png>)`。
3. **附加离线 HTML / A4 PDF 文件（仅用户明确要求时）**：
   - 先将源文件复制到 `.runtime/scratch/<YYYYMMDD>-<主题>/<易读中文文件名>.html`（或 `.pdf`），避免暴露泛用文件名或污染原 Run 目录；
   - 使用独立 `--idempotency-key` 上传发送（**切勿**加 `--wait-delivery`）：
     ```bash
     dws chat +messages-send \
       --as user \
       --chat-id "<openConversationId>" \
       --msg-type file \
       --file ".runtime/scratch/<YYYYMMDD>-<主题>/<易读中文文件名>.html" \
       --idempotency-key "<UUID_V4_FILE>" \
       --timeout 120 \
       --yes \
       -f json
     ```

### 步骤 6：核验投递回执与防重复发送

- **Markdown 图文消息**：检查返回 JSON 中的 `"deliveryStatus": "delivered"` 与 `"openMessageId"`。
- **文件消息**：发送接口返回的是 `"openTaskId"`（非最终消息 ID），须紧接查询投递状态以确认 `"sendStatus": "SUCCESS"` 并拿到 `"openMessageId"`：
  ```bash
  dws chat +messages-query-send-status --open-task-id "<openTaskId>" -f json
  ```
- **防重复红线**：若发送超时或返回未知状态，**严禁直接重发**；必须先只读拉取目标群最近消息核实是否已实际落群：
  ```bash
  dws chat +chat-messages --group "<openConversationId>" --limit 5 -f json
  ```

### 步骤 7：误发撤回（按需）

若用户要求撤回刚发出的某条消息（须在钉钉撤回时限内），优先使用快捷命令：

```bash
dws chat +messages-recall \
  --conversation-id "<openConversationId>" \
  --msg-id "<openMessageId>" \
  --yes \
  -f json
```

或使用底层原子命令（注意参数名为 `--message-id`）：

```bash
dws chat message recall \
  --conversation-id "<openConversationId>" \
  --message-id "<openMessageId>" \
  --yes \
  -f json
```

### 步骤 8：向用户汇报

用简洁通俗的中文回复以下已证实事实：
- 目标群名称 / 接收人与 `openConversationId`；
- 推送时间（北京时间 `+08:00`）、推送形态、送达状态与 `openMessageId`；
- 本地源文件（如 `report-dingtalk.png`、`result.md`）的可点击链接（按当前宿主协议适配：`file://` 或相对路径）。

## 实测避坑清单（`dws` 关键差异）

- **本地 PNG 不能用 `--msg-type image --file`**：`dws` 会直接报校验错（`--file 只支持 --msg-type file/audio/video`）；发送本地截图必须用 `--as user` 配合 `--markdown "![说明](<相对路径>)"`（`bot` / `webhook` 身份不支持本地 Markdown 图片）。
- **必须传工作区相对路径**：`--file` 与内联图片路径均不得使用绝对路径或 `..` 逃逸，执行命令前确认 `cwd` 为仓库根目录。
- **`--wait-delivery` 仅支持文本/Markdown**：给 `--msg-type file` 传 `--wait-delivery` 不可用，文件消息改用 `+messages-query-send-status --open-task-id` 查询最终投递结果。
- **撤回参数名差异**：快捷命令 `+messages-recall` 支持 `--msg-id`（兼容 `--message-id`）；底层原子命令 `chat message recall` **只接受 `--message-id`**，传 `--msg-id` 会报错。
- **组织未开消息解密时的落群核验**：`+chat-messages` 读取他人普通文本可能返回 `[加密消息，无法解码]`，但通过 `dws` 发出的富文本与文件消息仍可明文核对 `messageId`、`createTime`、`messageType` 与资源引用，可用于防重核验。
