# KuaiBuddy Agent 测试工作区

团队用 Git 共享测试方法和用例。每次执行的计划、日志、截图、报告和缓存留在本机 `.runtime/`。在仓库根目录打开 Agent，直接描述目标、环境和允许的操作。Agent 按 [AGENTS.md](AGENTS.md) 选择技能和记录方式。

## 首次使用

1. 准备 Git 和 Python 3。禅道脚本需要 Python 3.9+，对话 CLI 需要 Node.js 18+。创建运行目录只用 Python 标准库。
2. 按本次任务配置下方所需账号或工具。首次连接时核实环境、权限和数据范围。配置文件存在不代表已登录。
3. 可先做离线体检与静态自检，无需业务账号（根目录 [.env.example](.env.example) 已汇总禅道、多环境对话（`test`/`preprod`/`prod`/`bloc`）与观测配置模板）。

```bash
python3 tests/scripts/kb_doctor.py --offline
python3 tests/scripts/self_test.py --fast
git check-ignore -v .runtime/example.log
```

## 常用请求

- “查测试环境这个 runId 为什么失败，只读排查，给出依据和还不能确定的部分。”
- “根据这份需求设计多轮对话用例，先给草稿，不执行、不写禅道。”
- “预览预生产核心回归的 CASE-01 和 CASE-03，列出前置条件、积分消耗风险和清理范围，暂不执行。”

## 本机账号与环境配置

| 要使用的能力 | 准备工作 |
|---|---|
| 登录或发起对话 | 从[环境表](docs/项目说明.md#测试环境与权限)选本机配置，按[对话 CLI](.agents/skills/kb-test-execution/references/kuai-buddy-cli.md)填写并显式指定 `KB_ENV_FILE` |
| Langfuse、ELK | 参考[配置总模板](.env.example)填写根目录 `.env.observability`，核对[观测组](docs/项目说明.md#观测服务与环境) |
| 只读查库、查源码 | 按需连接 DBX、PWTest MCP，核实目标库或代码项目权限 |
| 生产周期分析 | [kb-prod-review](.agents/skills/kb-prod-review/SKILL.md) 依赖本机全局 `kuaibuddy-staff`，另需生产只读授权 |
| 推送报告到钉钉 | [kb-dingtalk-report](.agents/skills/kb-dingtalk-report/SKILL.md) 依赖本机钉钉 CLI（`dws`）登录态与目标群明确授权 |

### 禅道配置

使用[项目内禅道技能](.agents/skills/zentao-qa/SKILL.md)，无需安装全局副本。参考 [.env.example](.env.example) 在根目录配置 `.env`，保留已有文件。

- `ZENTAO_URL`、`ZENTAO_ACCOUNT`、`ZENTAO_PASSWORD` 分别指定入口、账号、密码。可选的 `ZENTAO_TOKEN` 一旦显式设置就不再用密码自动续期。
- 工具不会自动读取 `.env`。由本地加载器按需传入上述变量，禁止打印文件、环境或凭据。只有自己维护的可信 shell 赋值文件才可用 `set -a` 配合 `source .env` 导出，禁用 `set -x`。普通 dotenv 文件使用对应加载器。
- 先建配置父目录，从仓库根目录调用脚本时显式传 `--config .runtime/cache/zentao/config.json`。多站点或账号分别用独立子目录。配置和防重账本持久复用，不按普通缓存清理。无需另存环境中已有的密码。写入结果不确定时先回读核实。

## 创建运行目录

通常交给 Agent 按[任务与执行](AGENTS.md#任务与执行)自动分流：日常问答与轻量只读查询默认 **L0 零落盘直答**；大报文离线解析暂存 `.runtime/scratch/`；发起真实测试执行或交付正式报告才初始化独立 Run（只建本机记录，不连接业务环境）：

```bash
# 单次专项，保存到 .runtime/requests/
python3 .agents/skills/kb-suite-runner/scripts/suite_helper.py init-run \
  --summary 测试环境附件回读验证 --run-summary 图片附件回读 --env test

# 核心周期回归，按用例集编号归档到 .runtime/tasks/（兼容历史 --task-id TASK-005）
python3 .agents/skills/kb-suite-runner/scripts/suite_helper.py init-run \
  --task-id KB-SUITE-001 --summary 核心能力跨环境回归 --run-summary 预生产全量回归 --env preprod --init-report-json
```

脚手架预填时间和 Git 状态。按[回归技能](.agents/skills/kb-suite-runner/SKILL.md)使用新目录或由执行器自动创建。普通测试另有[手工建目录示例](tests/scripts/README.md#手工创建普通-run)。执行后核对 `result.md` 中的覆盖范围、证据和清理情况。

## 查找与共享资产

- 查依据用[项目说明](docs/项目说明.md)和[已确认经验](docs/已确认经验.md)。可复用发现按[知识流程](docs/知识积累流程.md)确认后入库。
- 查执行方法用[项目技能](.agents/skills/)、[用例导航](tests/cases/README.md)、[HTML 报告规范](docs/测试报告规范.md)、[通用报告模板](templates/report-base/README.md)、[脚本索引](tests/scripts/README.md)及[非敏感数据](tests/data/)。
- 用 `git status --short` 和 `git diff` 人工核对长期资产。忽略规则不会取消已跟踪文件。关键证据另存受控位置，至少保留到相关结论复核、缺陷处理或交付完成。Git 不同步个人执行记录。
- 项目技能只同步通用文件，不复制个人配置、凭据与防重账本。
