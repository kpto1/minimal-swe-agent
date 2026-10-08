# 架构与代码阅读顺序

本项目实现一个固定的 Python 标准库修复任务。模型提出动作，工具执行动作，控制器决定是否结束；测试提供行为证据。

## 从入口到验收

1. [`cli.py`](../swe_agent/cli.py) 解析命令，检查环境并选择 `ScriptedModel` 或 `OpenAIModel`。
2. [`workspace.py`](../swe_agent/workspace.py) 从 `examples/buggy_repo` 创建运行副本，记录原始内容摘要，最终生成 diff。
3. [`runner.py`](../swe_agent/runner.py) 先跑基线，再循环“预算检查 → 模型请求 → 参数解析 → 工具执行 → 结果回传”。
4. [`tools.py`](../swe_agent/tools.py) 校验工具名、参数类型、路径范围和大小限制。模型输出不能直接变成宿主机命令。
5. [`sandbox.py`](../swe_agent/sandbox.py) 启动受限 Docker 容器，由 [`test_driver.py`](../harness/test_driver.py) 执行固定 `unittest` 入口。
6. `finish` 只产生请求信号。控制器检查不可编辑文件、重跑公开测试与外部验收、核对验收前后摘要和预算，才可能标记 `verified`。

## 工具契约

| 工具 | 参数 | 关键限制 |
|---|---|---|
| `list_files` | 无 | 最多 100 个文件，有遍历与输出上限 |
| `read_file` | `path, start_line, end_line` | 行号从 1 开始，闭区间最多 200 行 |
| `search` | `query` | 区分大小写的字面搜索，最多 50 个命中 |
| `replace_text` | `path, old, new` | 现有 `src/**/*.py`；旧文本必须只出现一次 |
| `run_tests` | 无 | 固定公开测试，不接收任意命令 |
| `finish` | `summary` | 请求独立验收，不自行宣布成功 |

可读范围是根 `README.md`、`src/` 和 `tests/` 下指定文本类型。工具拒绝绝对路径、盘符、`..`、隐藏路径、符号链接及 Windows reparse 路径；文件上限为 128 KiB。替换使用同目录临时文件与原子提交，UTF-8 二进制读写避免意外转换整份文件的换行。

## 模型协议与状态

[`models.py`](../swe_agent/models.py) 使用 Responses API 的 function schema，`tool_choice="required"`、`parallel_tool_calls=False`。每轮要求恰好一个工具调用，以原 `call_id` 返回 `function_call_output`。

客户端使用 `store=False`，完整保留并回传历史，包括推理状态项；不是仅把 `output_text` 拼成聊天记录。日志与历史可能包含源码和工具输出，应按仓库数据保护。保存 `trace.jsonl` 和 `progress.json` 不代表已经实现断点恢复。

## 执行边界和失败语义

模型 key 留在控制程序侧。测试容器无网络、非 root、主文件系统只读，挂载工作区、测试驱动及验收目录为只读，并限制 CPU、内存、进程数、时间与输出量。临时写入限定在 `/tmp`。

这套限制用于教学执行隔离，不是绝对安全保证。外部验收目录不会通过文件工具暴露，但测试运行时被测代码仍可访问容器中的验收内容；测试报告也不是对恶意程序的防伪协议。

普通工具错误会作为观察返回模型。环境错误、无效协议、重复无进展动作和预算耗尽会结束运行并保存原因。token 用量在请求返回后才知道；超时检查与进程清理也有边界，因此总预算是软限制。

## 扩展前先确认什么

本例没有通用 `--repo` 或 shell 工具。迁移真实项目时，应同时改任务来源、复制规则、读写范围、依赖环境与验收方式，不能只替换 `task.txt`。先给新增行为写有意义的测试，再用独立任务比较效果。

当前 40 项自测覆盖文件工具、协议拼接、控制器、模拟 Docker 行为及受信测试驱动，包括首次基线中断或异常时保存报告的回归检查；固定演示、真实容器运行、真实模型修复是三种不同证据，报告时应分别注明。
