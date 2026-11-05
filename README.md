# SWE-agent + AgentPact CI

一个可在本机使用的 Python 代码修复与验收工作台：**创建任务 → 模型调用受限工具 → Docker 测试 → 独立验收 → 门控 → 网页查看证据**。

支持 DeepSeek 和 OpenAI；内置不消耗 API 额度的固定演示。适用于受信任的小型 Python / unittest 任务，**不是任意仓库的通用自主编程平台，也不是公网多用户服务**。

新增六项可靠性能力：[增强验收与命令](docs/reliability.md) · [初学者学习路线](docs/learning-path.md)。包含需求映射、错误补丁对照、干净复验、多任务重复评估、容器外评分、环境固定与本机 HMAC 凭据。

## 第一次使用

**完整手把手说明：[docs/quickstart.md](docs/quickstart.md)**，涵盖下载安装、DeepSeek 密钥、网页操作、自定义任务、应用补丁、CI、故障排查和 macOS/Linux 命令。

Windows PowerShell，在项目根目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
docker pull python:3.12-slim
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact serve
```

先启动 Docker Desktop 的 Linux 容器引擎。在浏览器打开 **http://127.0.0.1:8765**，选择内置任务、固定演示，点击“开始运行”。无需 API key，但测试需要真实 Docker。固定演示不是模型解题成绩。

之后也可以双击 Windows 的 `start-console.cmd`。关闭终端会关闭服务；Ctrl+C 会取消队列并等待当前操作结束。数据保存在本机 `runs/`，刷新页面不会丢失。

## 已实现

| 能力 | 行为 |
|---|---|
| 任务配置 | tasks/*.json 配置源代码、任务描述、独立验收及需求契约；运行时复制，不改原仓库 |
| SWE-agent | 读文件、搜索、唯一精确替换、运行公开测试、请求最终验收 |
| 模型适配 | DeepSeek Chat Completions / OpenAI Responses；DeepSeek 多工具响应串行执行 |
| 执行限制 | 步数、时间、token 预算；Docker 限制网络、权限、CPU、内存与进程数 |
| AgentPact | 14 条证据门控；缺失、损坏、修改后的证据不能放行；提供 CLI 退出码 |
| 网页控制台 | 创建、排队、取消、历史、时间线、补丁、门控、导出、筛选、移动端布局 |
| 运行对比 | 检查任务、模式、实际环境、预算是否一致，再报告门控退化与指标变化 |
| 故障恢复 | 原子写入状态；重启标记未完成任务；同目录进程锁避免重复服务 |
| 本机访问 | 绑定 127.0.0.1；校验 Host、Origin、会话令牌；不接受网页任意命令或文件路径 |

## 配置真实模型

在根目录新建 `.env`（可参考 `.env.example`），DeepSeek 示例：

```dotenv
AGENT_PROVIDER=deepseek
DEEPSEEK_API_KEY=填写自己的密钥
DEEPSEEK_MODEL=deepseek-flash
```

`.env` 被 Git 忽略；不要上传密钥或粘贴到聊天。配置后重启控制台，选择“真实模型”。API 用量与 ChatGPT Plus 订阅分开计费。当前 DeepSeek 配置参见[官方文档](https://api-docs.deepseek.com/zh-cn/)。

OpenAI 对应字段是 `AGENT_PROVIDER=openai`、`OPENAI_API_KEY`、`OPENAI_MODEL`，使用账户有权限且支持工具调用的模型。[OpenAI Function calling](https://developers.openai.com/api/docs/guides/function-calling)。

## 命令行

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact doctor
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact smoke --provider deepseek
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact replay
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact run --provider deepseek --task slugify
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact gate "runs\运行ID"
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact compare "runs\基线ID" "runs\候选ID"
```

同一运行目录不能同时开启控制台与 CLI 任务。可用 `--runs-dir` 指定不同目录。时间和 token 在执行边界检查，是软限制，不是精确费用上限。

`run/replay/gate` 退出码：0 通过，1 阻止，2 环境或证据错误。比较无退化不代表候选通过，发布时仍须 gate 候选。原有 `python -m swe_agent` 教学 CLI 保留，但不生成 AgentPact 的任务清单和原始快照，不能直接作为完整 AgentPact 证据。

## 验证

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -X utf8 scripts/check_sdk_protocol.py
```

浏览器测试见完整操作说明。CI 包含 Windows/Linux 自测、SDK 离线协议、真实 Docker 固定演示及浏览器回归；默认不调用模型、不使用 API 密钥。

[增强版验收记录](docs/acceptance-v2.md) · [初版历史验收](docs/acceptance.md) · [原有执行器架构](docs/architecture.md) · [AgentPact 架构](docs/agentpact.md)

## 使用边界

- 仅支持小型 UTF-8 文本 Python 项目，测试使用标准库 unittest。复制非隐藏的 .py/.md/.txt，不支持任意项目依赖安装。
- 只允许修改已有 src/**/*.py；测试、配置与验收不可经工具编辑。固定演示仅支持内置 slugify。
- 验收与被测代码仍共享 Python 进程，不能视为抗恶意绕过的评测；文件摘要是完整性检查，不是数字签名。
- 模型请求会发送任务与读取的代码、工具输出到所选 API 服务；不要把密钥放进任务代码。证据 ZIP 也可能包含代码和日志。
- 本版不提供登录、多租户、自动续跑、远程部署或自动合并。请在本机受信任环境使用。

