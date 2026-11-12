# SWE-agent + AgentPact CI

**带独立验收与可视化的 Agent 代码修复工作台。**

SWE-agent 生成候选修改，AgentPact 检查补丁、测试与运行证据，再给出门控结果。你可以在网页中查看执行时间线、代码差异、需求与测试映射，以及每项检查为什么通过或阻止。

支持 DeepSeek / OpenAI，提供无需 API 密钥的固定演示。当前适用于本机、受信任的小型 Python / unittest 任务；通用 Agent 接入和真实发布拦截尚未实现。

[快速演示](#快速演示无需-api-密钥) · [两个模块的分工](#两个模块的分工) · [新增贡献与来源](#新增贡献与来源) · [验收证据](#验收证据通过意味着什么) · [完整操作说明](docs/quickstart.md)

## 两个模块的分工

| 模块 | 负责什么 | 实现入口 |
|---|---|---|
| **SWE-agent：生成候选修改** | 读取任务、调用受限工具、修改工作区副本、运行测试并请求最终验收 | [控制器](swe_agent/runner.py) · [工具](swe_agent/tools.py) · [Docker 执行器](swe_agent/sandbox.py) |
| **AgentPact：验证与判定** | 绑定任务和证据、从原始快照重建补丁、重复验收、在容器外核对契约结果、执行 14 条门控 | [复验](agentpact/verification.py) · [契约评分](agentpact/contracts.py) · [门控](agentpact/gate.py) |
| **网页控制台：查看与操作** | 创建和取消运行，展示历史、时间线、补丁、需求映射，比较与导出证据 | [本机服务](agentpact/server.py) · [前端](agentpact/web/) |

两者目前在同一仓库中协作，AgentPact 仍复用 SWE-agent 的部分执行基础设施。“独立验收”指验收文件位于可编辑工作区之外，并由宿主完成额外评分；不意味着已经实现独立部署或完全抗恶意的执行隔离。

```mermaid
flowchart TD
    A[任务、原始代码与验收契约] --> B[SWE-agent：读取代码并生成候选修改]
    B --> C[受限工具与 Docker 测试]
    C --> D{请求 finish：公开与外部测试通过？}
    D -->|未通过且预算允许| B
    D -->|通过| E[AgentPact：原始快照加补丁重建干净工作区]
    E --> F[重跑测试、容器外契约评分、记录环境与 HMAC 凭据]
    F --> G{14 条门控全部通过？}
    G -->|是| H[验收通过]
    G -->|否| I[阻止并保留失败证据]
    C -->|预算耗尽或环境异常| I
    H --> J[网页：时间线、补丁、需求映射与证据导出]
    I --> J
```

此流程给出本机验收结论与 CLI 退出码，不会自动合并 PR、部署或发布软件。

## 快速演示：无需 API 密钥

**演示任务：修复 `slugify()` 的连续分隔符与首尾分隔符处理。**

| 输入 | 原始错误结果 | 验收要求 |
|---|---|---|
| `"  Hello__World  "` | `"--hello__world--"` | `"hello-world"` |
| `"a\tb\nc"` | 保留制表符与换行 | `"a-b-c"` |

这是一段可自行复现的固定脚本演示，验证工具、容器和门控闭环，**不是模型自主解题视频或模型能力成绩**。环境准备完成后，按下面步骤即可体验；首次安装 Python、Docker 或下载镜像所需时间取决于本机环境和网络。

需要 Git、Python 3.11+ 和已启动的 Docker Linux 容器引擎。首次获取代码：

```powershell
git clone https://github.com/kpto1/minimal-swe-agent.git
cd minimal-swe-agent
```

如果仓库访问受限，需要先使用有权限的 GitHub 账户完成认证；已有本地副本则直接进入项目根目录。

**完整手把手说明：[docs/quickstart.md](docs/quickstart.md)**，涵盖下载安装、DeepSeek 密钥、网页操作、自定义任务、应用补丁、CI、故障排查和 macOS/Linux 命令。

Windows PowerShell，在项目根目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
docker pull python:3.12-slim
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact serve
```

1. 在浏览器打开 **http://127.0.0.1:8765**，确认 Docker 检查通过。
2. 选择 **“修复 slugify 分隔符归一化”** 和 **“固定演示”**，点击“开始运行”。
3. 观察运行从排队进入执行；结束后打开补丁，查看连续空白、下划线与连字符的归一化修改。
4. 检查 **14 条门控**与 **5 项需求映射**。正常演示应显示验收通过；若未通过，保留记录并查看失败原因，不要跳过检查。
5. 展开“干净环境复验与逐项评分”，查看用例返回值，再点击“导出证据 ZIP”。ZIP 用于查阅，不含本机 HMAC 密钥，不能独立证明真实性。

只想体验命令行时，可以用下面一条替代启动网页服务的命令：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact replay --runs-dir runs\readme-demo
```

程序打印运行目录及报告。成功的最终门控包含 `"status": "passed"`，固定演示模式标为 `"scripted_demo"`；环境或验证失败会返回非零退出码。这里描述的是预期结果，实际历史记录见下方验收证据。

之后也可以双击 Windows 的 `start-console.cmd`。关闭终端会关闭服务；Ctrl+C 会取消队列并等待当前操作结束。数据保存在本机 `runs/`，刷新页面不会丢失。

## 新增贡献与来源

本项目在仓库原有的 [Minimal SWE Agent 基线（1527ab6）](https://github.com/kpto1/minimal-swe-agent/tree/1527ab67d77517a36c1f8b9b9f17f9851509487b) 上扩展。此处的 SWE-agent 指本仓库执行器；本说明不将它认定为外部同名项目的官方版本或 fork。

| 来源层次 | 能力与贡献 |
|---|---|
| **既有基线，非本轮新增** | 受限工具、控制器预算、Docker 执行、公开与外部测试分离、原始快照、补丁与报告、固定 slugify 演示及基础自测 |
| **本轮新增的设计与工程实现** | 任务注册、AgentPact 门控、DeepSeek 适配、网页工作台；需求映射、错误补丁对照、干净复验、多任务重复评估、容器外评分、环境记录和本机 HMAC 凭据 |
| **本轮集成与验收工作** | 多工具调用兼容、取消状态竞争修复、SDK 协议验证、跨系统 CI、浏览器回归、真实 Docker 对照、操作说明和学习路线 |
| **AI 辅助开发披露** | 本轮代码、测试与文档由维护者提出目标并通过 AI coding agent 辅助实现、检查和修订；用户参与了本机真实模型与 Docker 操作。提交记录不是全部代码由维护者逐行手写、或已接受第三方独立审计的证明 |

实现记录：[初版工作台提交](https://github.com/kpto1/minimal-swe-agent/commit/2d34a24a7faa29548dea3d501915d9a6652e252b) · [增强验收提交](https://github.com/kpto1/minimal-swe-agent/commit/0db5955623ecae82afa34063b07ec0e15869fc03)。学习时建议沿着 [分阶段路线](docs/learning-path.md) 独立复现和解释关键机制。

## 验收证据：通过意味着什么

下表为 **2026-11-05 已记录的验收结果**，不是实时模型排行榜。完整记录包含适用版本、执行环境与未覆盖边界。

| 证据 | 已观察结果 | 能证明什么／不能证明什么 |
|---|---|---|
| [增强版真实 Docker 对照](docs/acceptance-v2.md) | 3 个正确实现通过；12 个精选错误实现全部被检出；0 环境错误 | 能区分这组已知错误，不能证明发现所有错误 |
| [三任务重复参考运行](docs/acceptance-v2.md) | 三道任务各两次，6/6 通过；独立重验通过 | 验证已知正确补丁的执行与门控链路，**不是 DeepSeek 成功率** |
| [初版真实 DeepSeek 修复](docs/acceptance.md#分层结果) | slugify 一次成功：7 步、12,238 token，公开 4/4、外部 8/8 | 证明当时一次真实模型流程成功；只有旧版 9 条门控，不自动满足新版 14 条 |
| [初版真实失败与修复记录](docs/acceptance.md#验收中发现并修复的问题) | 多工具调用不兼容曾导致未完成，门控阻止；之后修复适配器 | 保留失败事实，不只挑选成功记录展示 |
| [增强代码 CI](https://github.com/kpto1/minimal-swe-agent/actions/runs/41974287246) | 8 个作业全部通过；本地 142 项自测中 141 通过、1 项权限相关跳过 | CI 涵盖跨系统测试、SDK、真实 Docker 和浏览器；浏览器使用明确的 fake 执行器，不代表真实模型成绩 |

原始真实模型轨迹保留在维护者本机，没有公开上传；对应链接是验收摘要。新版真实模型六次批量成绩尚未在这些记录中采集。测试命令和进一步复验方法见 [增强验收说明](docs/reliability.md)，当前限制见 [使用边界](#使用边界)。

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
