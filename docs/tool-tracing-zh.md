# ClawCodex 任务和工具调用追踪

同一条测试命令跑了两遍。第一次工具调用耗时 18.1 秒，第二次耗时 96.6 秒。第二次有 80.7 秒在等待审批，占整次调用的 83.5%。Bash 本身只执行了 15.9 秒，比第一次的 16.6 秒还短。两次记录都显示成功。这个例子说明了为什么需要拆开显示审批和执行时间。

## 快速上手

本机从仓库根目录启动。若改过终端源码且尚未构建，先运行 `npm.cmd --prefix ui-tui run build`。

```powershell
conda activate clawcodex
Set-Location F:\RAG-Learning\clawcodex
python -m src.cli tui --workspace . --permission-mode default
```

先发一条请求，等回复完成后再输入斜杠命令。

> 请分别用 Read 读取 src/config.py、src/utils/tool_trace.py、src/tool_system/context.py，每个文件用一句话介绍，不要修改文件。

| 命令 | 用途 |
| --- | --- |
| `/trace task` | 看刚结束的一个任务，含统计和按开始时间排列的调用时间线 |
| `/trace tasks` | 从新到旧列出最多 50 个任务，找到要查的编号 |
| `/trace task 3` | 只看当前会话的第 3 个任务。`+200ms` 表示调用在任务开始约 200 毫秒后发起 |
| `/trace` 或 `/trace 5` | 显示最新任务摘要和跨任务的最近 10 次或指定次数的调用，按结束时间排列 |

要观察审批，另发一条请求。出现权限弹窗后先核对命令，稍等几秒再选择允许，结束后看 `/trace task`。如果权限规则已允许该命令，就没有人工等待时间。

> 请只调用一次 Bash，在前台运行 `python -B -m pytest -q -p no:cacheprovider tests/server/test_agent_server_workflows.py tests/server/test_agent_server_steering.py tests/server/test_agent_server_e2e.py`，报告测试结果，不修改源码。

## 运行中怎么看

前面的真实调用记录按新版格式显示如下。两条进度用记录中的审批时长和截图里的总时间重建，末尾是已完成记录。

```text
Executing 2.6s · approval 80.7s · total 83.3s
! Executing 12.8s · approval 80.7s · total 93.5s

Bash · python -m pytest […nM3670] · success
  96.6s total · 15.9s in tool
  Waiting for your approval 80.7s (83.5%) · Checking permissions 3ms
```

- 第一个时钟从终端收到当前阶段的消息开始估算。切换阶段后重新计时。`approval` 是此前累计的审批等待，`total` 是从工具开始校验算起的总时间。完成记录使用服务端计时。
- `Waiting for your approval` 表示正在等你操作。非审批阶段持续 10 秒会出现黄色的 `!`，提醒查看进度，不触发超时或重试。慢也可能是正常现象。
- `Checking Git paths` 表示正在查询本地 Git 路径。仅凭这个状态无法判断网络是否异常。
- `write unconfirmed` 表示尚未收到写入完成信号。`file written` 表示内置 Write 或 Edit 的写入操作已经返回成功。后续检查仍可能失败。Bash 或外部工具的写入不在这个标记的覆盖范围内。
- 短调用默认合并。耗时达到 1 秒、进入审批或已确认写入时单独显示。按 Ctrl+O 可展开详情。

## 怎么读任务摘要

一次任务对应服务端处理的一条普通前台用户请求，含多轮模型调用和工具调用。起点在提示提交钩子之后，终点在返回结果、异常或中断时。排队、临时的 `/btw` 和内部通知不计入任务。多条用户消息可以属于同一张业务工单。

```text
Task #1 · turn completed · 2.0s elapsed
  2/2 calls succeeded (100%)
  2.0s with tools · 6ms outside tools · 3.9s execution sum
  Longest call · Read slow.txt 2.0s
  Top stage · Tool body 3.9s (99.9% of summed call time)

Timeline · relative to task start
+2ms  Read · slow.txt [slow] · success
+4ms  Read · fast.txt [fast] · success
```

上面摘自并行实验。两个 Read 几乎同时开始，分别执行了约 2.0 秒和 1.9 秒。

| 字段 | 含义 |
| --- | --- |
| `elapsed` | 这一轮的实际经过时间 |
| `with tools` | 把所有已记录的工具调用区间合并，重叠部分只算一次，包括审批等待 |
| `outside tools` | 总时间减去上述区间，可能包含模型响应、调度、准备上下文等，无法单独推断模型耗时 |
| `in tool` / `execution sum` | 单次执行耗时及其跨调用之和，含执行内部嵌套的操作。并行时合计可能超过实际经过时间。`not executed` 表示未进入执行阶段 |
| `Longest call` | 按单次调用总耗时选择，包含审批。单次调用的详情里已能看到该时间 |
| `Top stage` | 各调用的阶段时长分别累加后，耗时最多的一项。占比的分母为累计调用时长，可能包含重叠。单次调用里的审批占比则以该次调用的总时长为分母 |
| `turn completed` | Agent 正常返回。请另看工具成功、报错、拒绝、取消数量。业务是否修好还要做独立验收 |

时间线通过完成事件到达服务端的相对时间减去该调用耗时来估算起点。时钟和显示精度会造成少量舍入差异。`/cost` 的工具执行累计沿用进程计数器，查询单次任务请用 `/trace task`。

## 历史与隐私

- 当前会话最多保存 200 条调用明细和 50 条任务摘要。明细先过期时会显示剩余条数，摘要保留完整计数。`/clear` 清空当前追踪，`/rewind` 保留已实际发生的尝试。
- 数据随正常会话保存写入 `tool_traces` 和 `task_traces`。中断或抛出异常后可先在当前会话查看。如果下次保存前关闭进程，这些记录可能丢失。
- `/resume` 恢复旧会话后可输入 `/trace 5`。仅在工具名和调用 ID 唯一匹配会话消息时尝试补充旧标签。旧会话缺少起止信息时保留原有调用，不推算任务时长。
- 追踪字段只额外记录经过筛选的文件名或已知命令短名，省略不识别或疑似敏感的目标。不会额外复制提示词、完整路径、脚本参数、输出或异常正文。文件名仍可能含有业务信息，原始会话也可能含有完整参数，分享前应先检查。

## 本地验证

在 Windows 临时目录中使用模拟模型，运行真实 Agent Server 工具，把事件交给终端 GatewayClient，核对磁盘文件、会话 JSON 和展示结果。以下为一次运行的结果，延迟由实验主动注入。

| 场景 | 观察结果 |
| --- | --- |
| 正常写入 | 执行 44 ms，文件存在 |
| 校验暂停 | 校验 2003 ms，暂停时文件不存在 |
| 写入后的自动检查暂停 | 自动检查 2001 ms，暂停时文件已存在 |
| 延迟批准 | 审批 2002 ms，工具执行 44 ms |
| 拒绝写入 | denied，未执行，未创建文件 |
| 读取不存在的文件 | error，失败阶段为 execution，Agent 仍可正常回复 |
| 并行读取 | 两次执行合计 3905 ms，重叠合并后约 2 秒 |

以下自动化测试覆盖计时、标签、并发、异常、会话恢复、终端渲染和命令分发，无需在线模型。具体耗时随机器和权限配置变化。

```powershell
python -B -m pytest -q -p no:cacheprovider tests/test_tool_trace.py tests/server/test_task_trace.py tests/server/test_cost_snapshot.py
npm.cmd --prefix ui-tui test -- src/__tests__/taskTrace.test.ts src/__tests__/toolTranscript.test.ts src/__tests__/gatewayClient.test.ts src/__tests__/createSlashHandler.test.ts src/__tests__/costSummary.test.ts
```

追踪可用于定位长等待、错误和并行重叠。想用同一份工单独立验收修复结果，可查看[工单快照、独立验收与版本对比](task-replay-zh.md)，在本地终端输入 `/eval` 查看已保存的评测。

