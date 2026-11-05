# AgentPact + SWE-agent：从下载到第一次真实修复

> 新版增强验收以 [reliability.md](reliability.md) 为准：自定义任务必须增加 contract，正常通过为 14 条门控；旧记录需要重新运行。学习顺序见 [learning-path.md](learning-path.md)。

这是本机单用户工具。你可以运行小型 Python 修复任务、观察工具调用、查看代码补丁、检查门控及比较历史运行。先用内置演示学会操作，再接模型。固定演示不是 AI 成绩。

## 1. 准备软件（Windows）

1. 安装 Git、Python 3.11 或更新版本、Docker Desktop。安装 Python 时勾选 Add Python to PATH。
2. 启动 Docker Desktop，使用 Linux containers，等待引擎启动。若提示安装 WSL 或重启，按 Docker 提示完成。
3. 打开 PowerShell。不要把命令粘贴到 Python 的 >>> 提示符。
4. 如果从 GitHub 获取项目，执行下面两行。私有仓库需要登录有权限的 GitHub 账户。

```powershell
git clone https://github.com/kpto1/minimal-swe-agent.git
cd minimal-swe-agent
```

如果已经有项目文件夹，在资源管理器地址栏输入 powershell 并回车，就能在该文件夹打开终端。正确目录应能看到 README.md、agentpact、swe_agent、tasks。

## 2. 创建环境与自测

以下命令逐行运行，上一条结束后再运行下一条。无需 Activate.ps1，也不需要更改系统执行策略。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -v
docker pull python:3.12-slim
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact doctor
```

找不到 python 时可将第一条换成 py -3 -m venv .venv。自测结尾应为 OK；Windows 无符号链接权限时会明确跳过相应测试。doctor 中 docker.ok 应为 true。没有配置密钥不影响固定演示。

## 3. 启动网页

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact serve
```

保留这个终端，不要关闭。打开浏览器访问 http://127.0.0.1:8765 。这不是公网网址，只有本机能访问。

1. “任务”选择“修复 slugify 分隔符归一化”。
2. “执行方式”选择“固定演示”。
3. 点击“开始运行”。记录会出现在左侧，任务串行执行。
4. 等待状态变为“验收通过”。应看到公开测试 4 项、外部验收 8 项、Token 为 0。
5. 依次展开时间线事件、代码补丁、任务与配置、完整报告。
6. 绿色门控表示这些证据满足规则，不是对模型智能或任意恶意代码的安全保证。
7. 点击“导出证据 ZIP”保存报告、轨迹、补丁及测试日志。导出物可能包含任务代码和输出，分享前自行检查。

页面刷新后，左侧历史仍保留。运行中的任务可以点击“取消运行”；取消会等待当前受限操作结束，最长可能还需要一次模型请求或容器操作的时间。不要因为按钮已点击就认为容器瞬间停止。

关闭服务：回到终端按 Ctrl+C，等“取消队列”流程完成。下次运行同一 serve 命令即可。不能对同一个 runs 目录同时启动两个服务或 CLI 执行任务。意外退出后，旧的进行中任务会标记“运行中断”，不会自动续跑或冒充成功。

## 4. 配置 DeepSeek（不需要 OpenAI API 账户）

ChatGPT Plus 与开发者 API 分开计费。这个项目可以用 DeepSeek；DeepSeek 的 API 也需要可用余额。

1. 浏览器打开 https://platform.deepseek.com/ ，注册或登录。
2. 在 API 密钥页面创建密钥，如命名 agentpact-local。不要发到聊天，不要提交到 GitHub。
3. 检查可用余额；没有余额时按平台页面的小额充值选项操作。
4. 在项目根目录用记事本创建 .env，保存类型选择“所有文件”、UTF-8 编码。确认不是 .env.txt。
5. 填写三行：

```dotenv
AGENT_PROVIDER=deepseek
DEEPSEEK_API_KEY=替换成你的真实密钥
DEEPSEEK_MODEL=deepseek-flash
```

文件 .env 已被 Git 忽略。环境变量优先于 .env；修改配置后重启控制台。程序只加载已知配置项，不执行文件中的命令。

先关闭控制台，再进行最小连通性测试：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact smoke --provider deepseek
```

看到 ok: true，说明真实模型可以返回工具调用。这一步不执行修复，也不需要 Docker。它有少量 API 用量。

重新启动 serve，在网页选择“真实模型”、DeepSeek、deepseek-flash。确认预算后点击“开始运行”。真正成功必须同时看到状态“验收通过”和门控“通过”。不能只看模型声称已完成。

模型名和价格可能变化，参考官方文档：https://api-docs.deepseek.com/zh-cn/ 。项目使用非思考模式工具调用，多个工具请求会逐个经过控制器校验执行。

## 5. 如需使用 OpenAI

在 .env 中改成：

```dotenv
AGENT_PROVIDER=openai
OPENAI_API_KEY=你的开发者API密钥
OPENAI_MODEL=你账户可用且支持工具调用的模型名
```

执行 agentpact smoke --provider openai --model 你的模型名。不要把 ChatGPT 登录密码或会话令牌当成 API key。两种服务的密钥分别保存在不同字段，不会发送给另一家服务。

## 6. 比较两次运行

1. 对同一任务运行两次。保持模式、任务内容、测试集、镜像和预算一致；可以改变模型或实现。
2. 页面底部选择不同的基线和候选，点击“比较运行”。
3. 若基线门控通过、候选不通过，会标记门控退化。
4. 条件不一致会显示“禁止直接作回归结论”。固定演示与真实模型不直接比较。
5. 单次用时或成功不能证明统计显著提升。需要评估可靠性时应固定任务集、重复运行并记录失败分母。

## 7. 接入自己的小型 Python 任务

当前支持边界：UTF-8 文本，小型 Python 标准库项目；公开测试与验收使用 unittest；只允许修改已有 src/**/*.py。无任意 shell、联网安装、新文件创建或第三方依赖安装。复杂生产仓库不在本版范围。

先准备以下目录（验收目录必须在 repository 外）：

```text
my-task/
  repository/
    README.md
    src/
      calculator.py
    tests/
      test_calculator.py
  acceptance/
    test_acceptance.py
  task.txt
  contract.json
```

tests 与 acceptance 中的测试文件以 test_ 开头。测试可直接 import calculator。task.txt 写清要修复的行为、允许改动范围与边界案例。不要把验收答案放进可编辑代码中。

在项目 tasks/ 下新建 calculator.json（路径相对于这个 JSON 所在的 tasks 目录）：

```json
{
  "name": "修复计算器边界条件",
  "repository": "../my-task/repository",
  "acceptance": "../my-task/acceptance",
  "task_file": "../my-task/task.txt",
  "contract": "../my-task/contract.json"
}
```

contract.json 参照 benchmarks/clamp/contract.json 编写，将 module 改成 calculator，function 改成实际函数名，再根据任务需求填写输入、预期值及需求映射。不能照抄 clamp 的预期答案用于不同函数，详见 docs/reliability.md。

然后执行 agentpact tasks 检查 valid: true，刷新控制台。自定义任务选择“真实模型”；固定演示只适用于内置 slugify。任务文件只能由本机操作者配置，网页不提供任意文件路径或命令入口。

运行时会复制源文件与验收集，原始仓库不会被改写。只复制非隐藏的 .py、.md、.txt，忽略其他格式；最多 500 个文件、单文件约束见架构说明，总文本不超过 2 MB。需要 JSON 数据文件或依赖包的项目须先扩展任务包支持，不能假设已被复制。

## 8. 把补丁应用回自己的项目

检查代码补丁和测试结果后，在你的目标 Git 仓库中先运行 git status，确认没有需要保护的未提交更改。再执行：

```powershell
git apply --check "运行目录的绝对路径\patch.diff"
git apply "运行目录的绝对路径\patch.diff"
```

若第一条检查失败，不要强行应用；源仓库可能已经变化。应用后在目标项目重新运行测试，然后自己决定是否提交。AgentPact 不会自动修改原仓库或合并 PR。

## 9. CLI 与 CI

关闭控制台后，可直接运行：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact replay
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact run --provider deepseek --task slugify
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact gate "runs\运行ID"
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact compare "runs\基线ID" "runs\候选ID"
```

run/replay/gate：退出码 0 表示门控通过，1 表示门控阻止，2 表示环境/证据异常。compare：0 表示可比较且无门控退化，1 表示退化，2 表示不可比较或错误。比较结果为 0 不代表候选本身通过，发布时仍需单独 gate 候选。

CI 在 Linux 容器中执行固定演示与门控，另运行 Windows/Linux 自测、SDK 离线协议检查和浏览器交互测试。默认 CI 不调用模型、不读取 API 密钥。真实模型成绩来自单独的人工触发运行。

## 10. 常见问题

| 现象 | 怎么处理 |
|---|---|
| 找不到 Python | 重开终端，检查安装 PATH；尝试 py -3 |
| Docker 未就绪 | 启动 Docker Desktop，确认 Linux containers，再 docker pull python:3.12-slim |
| Docker permission denied / named pipe | 在自己的 PowerShell 中运行；受限代理沙箱可能无管道访问权 |
| 模型 SDK 缺失 | 使用 .venv 中的 python 安装 requirements.txt |
| 密钥已填但显示未配置 | 检查文件名是否 .env.txt、字段名、保存位置；重启服务 |
| 401 / AuthenticationError | 检查密钥是否正确、已撤销或含多余空格 |
| 402 / 余额不足 | 到对应 API 平台检查余额 |
| 429 / 限流 | 稍后再试，检查账户额度；不要无限重试 |
| 模型名无效 | 在官方文档确认当前名称及账户权限 |
| 端口 8765 被占用 | 关闭旧服务，或 serve --port 8766 并访问对应地址 |
| 目录已被占用 | 关闭使用同一个 runs 目录的 CLI 或控制台 |
| 未完成 / 预算耗尽 | 检查时间线及失败测试；修正任务或适当调整预算后新建运行 |
| 门控 evidence 错误 | 证据缺失或损坏，重新运行；不要手工把状态改为 passed |
| Windows 符号链接测试跳过 | 测试会明确报告，无需为运行演示更改系统权限 |

Linux/macOS 对应命令使用 python3 -m venv .venv 和 .venv/bin/python，后续 -m agentpact 参数相同。使用严格 umask 的 Linux 环境需要确保复制的文件对容器中的非 root 用户可读；可在专用终端使用 umask 022 后创建运行。

## 11. 测试与边界

执行自动化自测：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -X utf8 scripts/check_sdk_protocol.py
```

浏览器回归需要开发测试依赖，普通用户不必安装：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -X utf8 scripts/check_console.py
```

浏览器回归使用明确的假执行器，不调用模型、不证明 Docker 可用；真实容器和模型验收应分别运行 replay 与 run。该工具不能证明模型不会绕过测试，验收代码仍与被测代码共享 Python 进程。不要作为公网服务或不可信代码托管平台部署。
