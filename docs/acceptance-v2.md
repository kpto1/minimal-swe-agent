# 增强版验收记录：2026-11-05

验收代码提交：`0db5955623ecae82afa34063b07ec0e15869fc03`。对应 [GitHub Actions 41974287246](https://github.com/kpto1/minimal-swe-agent/actions/runs/41974287246) 的 8 个作业全部成功。后续文档提交不改变此处所指证据。

| 验证层 | 实际结果 | 证明范围 |
|---|---|---|
| 本地 Windows / Python 3.14 | 142 项执行，141 通过、1 项符号链接权限跳过 | 配置、控制器、补丁重建、宿主评分、凭据篡改、失败分母与 HTTP 行为 |
| 远端单元测试 | Linux/Windows × Python 3.11/3.14，4 个作业成功 | 跨系统基础回归 |
| SDK 协议 | 固定版及当前版 2 个作业成功；锁定依赖安装和 pip check 成功 | 离线真实 SDK 序列化，不调用模型 |
| 浏览器 | 1 个作业成功；本地桌面与手机布局检查通过 | 创建、取消、历史、门控、需求映射、导出与比较，明确使用 fake 执行器 |
| 真实 Docker 对照 | 3/3 正确实现通过，12/12 已知错误被发现，0 环境错误 | 精选错误集有区分能力，不代表覆盖全部错误 |
| 真实 Docker 重复参考运行 | 3 道任务各 2 次，共 6/6 通过新版门控 | 控制器、精确补丁、干净重建、容器外评分、HMAC 全链路 |
| 独立重验与比较自检 | 通过 | 不调用模型重新应用补丁与验证；签名摘要和底层运行一致 |

真实 Docker 由 GitHub Linux runner 执行。本地 agent 执行环境不能访问 Windows Docker named pipe；没有将此权限错误伪装成成功。用户自己的 PowerShell 可用 `python scripts/check_reliability.py` 重复验收。

本轮未调用真实模型做六次批量评价，不能把 6/6 参考运行解释为 DeepSeek 成功率。初版真实模型记录见 [历史验收](acceptance.md)，不能自动充当新版独立复验的证据。需要真实成绩时，在本机配置 .env 后执行：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B scripts/check_reliability.py --real-model
```

该命令先完成不收费的对照，再执行六次真实模型调用流程；会产生 API 费用。结果保存到 runs/reliability，不上传密钥、源码运行记录或签名密钥。

仍然存在的边界：有限公开用例可能被硬编码；观察器与候选共享进程；HMAC 不抵抗宿主或密钥被控制；Docker 不能替代完整敌对租户隔离；小样本与同题重复不能证明统计显著性。详细说明与命令见 [reliability.md](reliability.md)。
