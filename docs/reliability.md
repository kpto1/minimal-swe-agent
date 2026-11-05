# 增强验收：测试依据、运行方法与可信边界

本版新增六项能力。适用对象仍是受信任的小型 Python 函数修复；未升级成任意仓库或恶意代码的通用安全平台。

## 1. 测试依据是明确需求，而不是模型说“完成了”

`tasks/*.json` 的 `contract` 指向 `benchmarks/<任务>/contract.json`。契约包含需求文本、每项需求对应的用例 ID、输入与预期返回值或异常类型。宿主逐项比较 JSON 值，不相信被测代码自报的通过率。布尔值 true 不等于整数 1；缺失、重复、多余观察结果均不能放行。

内置 slugify（13 例）、clamp（8 例）、stable_unique（7 例），合计 28 例。公开 unittest、外部 unittest 和函数黑盒契约是不同证据层。它们可能重叠，不能相加声称覆盖了更多独立业务场景。需求完整性最终仍需人审核。

自定义任务在旧版四个字段之外增加：`"contract": "../benchmarks/你的任务/contract.json"`。参照 clamp 文件编写，module 对应已有 `src/<module>.py`，function 是其中函数；只支持 JSON 可表达的入参与返回值和契约中列出的异常类型。不支持异步函数、网络、数据库、安装额外依赖或复杂对象。

## 2. 用已知错误检验测试是否能发现错误

三个已知正确实现是阳性对照，12 个手写错误实现是阴性对照。每项任务四个错误变体，例如忘记去除首尾分隔符、遗漏范围检查、排序破坏原有顺序。正确实现应通过，错误实现应被拒绝。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact mutations
```

期望报告 `positive_controls_passed=3`、`negative_controls=12`、`detected=12`、`environment_errors=0`、`status=passed`。Docker 启动失败或观察协议损坏属于环境异常，绝不算“发现错误”。这是精选错误集，不是全面 mutation score，也不是随机生成的全部错误空间。

## 3. 丢弃运行工作区，重新应用补丁

模型 finish 后，AgentPact 从原始快照在新的临时目录重建代码，精确应用 patch.diff，再次运行公开测试、独立验收和黑盒评分。上下文不符、位置错误、修改保护文件、添加或删除文件都拒绝。最终文件摘要必须相同。复验自动发生，无需网页额外操作。

已完成的新记录可独立重验，不调用模型：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact reverify "runs\运行ID"
```

先关闭使用同一 runs 目录的网页服务。缺失凭据的旧记录、被修改的记录不能直接重新签发；必须重新运行任务。复验结果在 recheck.json，网页有需求映射和逐项证据。原始模型执行耗时与预算不含后续复验，复验单独记录耗时；每次容器调用仍受超时和资源限制。

## 4. 多任务重复评估，保留失败和未执行的分母

```powershell
# 六次已知正确补丁对照，不调用模型，不代表 AI 能力。
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact suite --mode reference --repeats 2 --runs-dir runs\reference

# 六次真实模型运行，会消耗 API 额度；每次单独限额。
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact suite --mode run --provider deepseek --repeats 2 --max-steps 20 --max-tokens 30000 --runs-dir runs\real-eval
```

报告在对应 `runs目录/suites/*.json`；显示 planned、completed、not_run、passed、blocked_or_error、逐任务结果。所有完成的失败都计入成功率分母；中断不会抹掉已经执行的失败。区间仅作二项独立同分布假设下的参考；同题重复具有相关性，3 道题 6 次运行不能推出一般软件工程能力、生产可靠率或统计显著提升。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m agentpact compare-suites "runs\real-eval\suites\基线.json" "runs\real-eval\suites\候选.json"
```

对比前检查本机凭据，并重新核验各运行；任务、模式、预算、重复次数和环境必须一致。模型名允许不同，用于比较模型版本。返回码 2 表示不可比较，1 表示存在逐任务通过次数退化，0 表示未发现此类退化；0 不等于质量提高或候选全部通过。批量功能目前使用 CLI；单次记录可以通过 `serve --runs-dir 对应目录` 在网页查看。

## 5. 评分隔离的实际含义

`harness/observe_driver.py` 的容器只挂载候选 src、输入及观察器，未挂载预期答案、需求文本和 unittest 文件。预期答案与比较逻辑位于容器外的 `agentpact/contracts.py`。候选代码返回的数据都视为不可信，宿主校验结构并逐值评分。

这降低“修改 unittest 或伪造 passed 计数”的风险。观察器仍与候选代码共享进程，有限已知用例仍可被硬编码，候选也可能伪造观察结果。内置代码和正确答案是公开的，绝不是保密 benchmark。Docker 的限制也不是针对敌对租户的完整安全边界。强对抗场景需要额外的进程隔离、动态留出测试、独立可信执行基础设施与安全评审。

## 6. 固定环境与本机证据凭据

运行开始解析 Docker 标签的实际 sha256 镜像 ID，后续每次容器都使用此不可变 ID。记录架构、操作系统、Python、已安装依赖版本及 requirements-lock.txt 摘要。安装依赖使用固定版本清单；尚未提供每个 wheel 的供应链哈希校验，未固定宿主内核和硬件。跨机器完全可复现不是本版承诺。

宿主在完整复验后，用 `.agentpact/evidence.key` 签发 HMAC 凭据，绑定 manifest、original、report、trace、patch、contract、recheck。事后只修改这些文件或重算普通摘要，均无法获得有效凭据。密钥只存本机，被 Git 忽略且不导出到 ZIP。

HMAC 是共享密钥认证，不是可公开验证的数字签名、时间戳认证或不可否认性证明。拿到本机密钥的人能签发新凭据；有完整宿主权限的人仍可造假。删除密钥会使旧凭据无法验证。跨机器共享 ZIP 只能查阅内容，不能仅凭 ZIP 建立信任。不要把 API 密钥当作 HMAC 密钥，也不要上传任何密钥。

## 一次运行完整验收

开启 Docker Desktop，项目根目录执行：

```powershell
docker pull python:3.12-slim
.\.venv\Scripts\python.exe -X utf8 -B scripts/check_reliability.py
```

该命令执行 15 个对照、6 次参考运行、一次独立重验和对比自检，不调用模型。结束查看 `runs/reliability/reliability-summary.json`。要同时执行六次真实模型运行，追加 `--real-model`，读取本机 .env；总预算是六份单次预算，token 在调用边界检查，不能视为精确费用封顶。

新版正常通过共 14 条门控。旧版记录保留，但不会被当作新版验收通过。浏览器页面更新后需重启服务并刷新。
