# Minimal SWE Agent

一个能读代码、修改代码、运行测试并请求独立验收的最小 Python SWE agent。任务固定为修复示例仓库中的 `slugify()`：归一化连续空白、下划线和连字符，保留其他字符。

重点是理解完整闭环。每次运行都会复制原始示例，输出补丁与证据；模型说“完成”不会直接成为成功结果。

```mermaid
flowchart LR
    A[任务与工作区副本] --> B[控制器检查预算]
    B --> C[模型选择工具]
    C --> D[校验参数并执行]
    D -->|结果与 call_id| B
    C -->|finish| E[公开测试与外部验收]
    E -->|未通过| B
    E -->|通过且预算允许| F[补丁与验证报告]
```

## 获取项目

需要 **Git、Python 3.11+**。容器演示和完整运行还需要已启动的 Docker（Windows/macOS 使用 Docker Desktop 的 Linux 容器）。私有仓库需先使用有访问权限的 GitHub 账户完成 Git 身份认证。

```sh
git clone https://github.com/kpto1/minimal-swe-agent.git
cd minimal-swe-agent
```

## 最短上手：先自测，再跑固定演示

自测仅使用 Python 标准库，不需要 API key、OpenAI SDK 或 Docker。

**Windows PowerShell：**

```powershell
python -m venv .venv
$agentPython = (Resolve-Path '.\.venv\Scripts\python.exe').Path
& $agentPython -X utf8 -B -m unittest discover -s tests -v
```

启动 Docker 后继续：

```powershell
docker pull python:3.12-slim
& $agentPython -X utf8 -B -m swe_agent doctor
& $agentPython -X utf8 -B -m swe_agent replay
```

直接使用虚拟环境解释器，无需执行 `Activate.ps1` 或更改执行策略。若 `python` 不可用但 `py` 可用，可用 `py -3 -m venv .venv` 创建环境。

**macOS/Linux（Bash）：**

```bash
python3 -m venv .venv
.venv/bin/python -B -m unittest discover -s tests -v
docker pull python:3.12-slim
.venv/bin/python -B -m swe_agent doctor
.venv/bin/python -B -m swe_agent replay
```

`replay` 执行预先写好的 7 步动作，不调用模型，但**确实需要 Docker 执行测试**。成功时应看到 `mode: scripted_demo`、`status: verified`、`total_tokens: 0`。这是流程验证，不是模型解题成绩；缺少 Docker 时不会回退到宿主机运行被修改代码。

Linux 若使用严格的 `umask 077`，容器用户可能读不到生成的副本。可在独立终端先执行 `umask 022` 再运行演示，使新建的演示目录可遍历、文件可读；不要递归修改个人目录权限。

## 接入真实模型

先安装依赖，再设置当前终端的环境变量。`smoke` 发出一次真实 API 请求，不需要 Docker；`run` 同时需要模型 API 和 Docker，可能产生 API 费用。密钥不要写进源码、命令字面量或 Git 提交。

**Windows PowerShell：**

```powershell
& $agentPython -m pip install -r requirements.txt
$agentKey = Read-Host 'OpenAI API key' -AsSecureString
$env:OPENAI_API_KEY = [System.Net.NetworkCredential]::new('', $agentKey).Password
Remove-Variable agentKey
$env:OPENAI_MODEL = 'gpt-5.4-mini'
& $agentPython -X utf8 -B -m swe_agent smoke
& $agentPython -X utf8 -B -m swe_agent run
```

**macOS/Linux 的 Bash**（macOS 默认若是 zsh，可先运行 `bash`）：

```bash
.venv/bin/python -m pip install -r requirements.txt
read -r -s -p 'OpenAI API key: ' OPENAI_API_KEY
printf '\n'
export OPENAI_API_KEY
export OPENAI_MODEL='gpt-5.4-mini'
.venv/bin/python -B -m swe_agent smoke
.venv/bin/python -B -m swe_agent run
```

模型名是代码默认教学选项，不保证你的账户有权限；可修改 `OPENAI_MODEL` 或传入 `--model`。配置说明见 [OpenAI 官方 Function calling 文档](https://developers.openai.com/api/docs/guides/function-calling)。

## 命令与结果

| 命令 | 用途 |
|---|---|
| `doctor` | 检查 Python、SDK/key 是否存在、Docker 和镜像 |
| `check` | 运行原始示例基线；原始 bug 导致退出码 1 是预期结果 |
| `replay` | 固定脚本修复，不调用模型 |
| `smoke` | 单独检查真实 API 连通性 |
| `run` | 让模型自行决定工具动作 |

`doctor` 不验证 API 额度或模型权限，这由 `smoke` 检查。`run` 默认最多 30 轮、300 秒、累计 40,000 token，可通过 `--max-steps`、`--max-seconds`、`--max-tokens` 修改。时间和 token 是执行边界上的**软限制**，不是严格费用上限。

终端会打印运行目录 `runs/<时间与编号>/`。查看：

- `workspace/`：实际修改后的副本；原始 `examples/buggy_repo/` 不变。
- `patch.diff`：代码差异；`report.json`：状态、结束原因和验收结果。
- `trace.jsonl`：模型与工具轨迹；`test-logs/`：完整测试输出。

成功应为 `mode: real_model`、`status: verified`。环境失败、预算耗尽或模型未完成都应保留失败原因，不能用一句“已修复”替代验收。

## 六个工具与实现边界

`list_files` 列文件；`read_file` 按行读取；`search` 做字面搜索；`replace_text` 唯一精确替换；`run_tests` 运行固定公开测试；`finish` 请求最终验收。

只允许修改工作区中已有的 `src/**/*.py`，测试只读。没有任意 shell、联网安装、通用仓库入口、自动续跑、向量数据库或多 Agent。容器限制网络、权限和资源；外部验收仅对文件工具隐藏，被测代码与测试仍共享 Python 进程，不能视为对抗性防伪评测。详见 [架构与代码阅读顺序](docs/architecture.md)。

## 验证记录

本机标准库自测：**40 项，39 项通过、1 项跳过**。跳过项是 Windows 无创建符号链接权限；另有模拟 reparse 检查。自测使用假模型及模拟执行器，与真实环境验证分开。

**真实 Docker 固定演示已在 GitHub Actions 通过**：公开测试 4/4、外部验收 8/8、工作区摘要一致、模型 token 为 0。**真实模型 API 尚未运行**，仍需在自己的环境按 `smoke → run` 验证模型访问和自主修复能力。

GitHub Actions 会运行 Windows/Linux 自测及不调用模型的真实 Docker 演示；查看仓库 Actions 页确认实际结果。CI 不需要 API 密钥，也不会调用模型产生 API 费用。
