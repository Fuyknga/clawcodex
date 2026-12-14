# 工单快照、独立验收与版本对比

遇到 Agent 说“已修好”，怎么知道结果是否可靠？先在修改之前保存一份工单和代码，给验收器准备一组独立的测试。每次重跑都从同一份代码开始，运行结束后交给同一套测试打分。

用 `/trace task` 看一次普通对话里工具发生了什么。用 `/eval` 查看主动保存的评测。这里的快照保存任务起点，不保存模型中间状态，也不会重放历史 Shell 命令。不能仅从旧的 `/trace` 记录恢复修改前的文件。

跨工单比较不同检查策略时，参见[策略自优化与独立复测](agent-evolution-zh.md)。仓库自带 8 张小型工单，运行 `python -m src.cli eval lab` 即可离线检查原始代码和参考修复。

## 先看订单同步案例

假设在 ClawCodex 仓库根目录使用 PowerShell，旁边有本地实验目录 `ordersync-incident-lab`。这个实验目录不随代码仓库分发。已经有 `ordersync` 的机器可以直接查看。

```powershell
python -m src.cli eval list
python -m src.cli eval show ordersync
python -m src.cli eval compare ordersync
```

也可以在重新启动的本地交互终端里输入 `/eval`、`/eval show ordersync` 或 `/eval compare ordersync`。这三个入口只查历史，不会发送工单、执行脚本或扣除模型额度。远程多会话客户端无法通过此接口读取本机记录。

对这个案例，原始版本通过 2/6，已有修复通过 6/6。两份代码相差 `worker.py`、`storage.py`。新增通过的四项覆盖翻页边界、迟到事件、断线重跑和旧账本升级。这里比较的是两份已有业务代码，可以验证验收器能检出已知缺陷。要比较两版 **ClawCodex**，还需要分别运行两版 Agent。

## 新建一张工单并离线验收

工作目录中放待修代码、公开说明和 `ticket.txt`。在目录外放一个可由 Python `unittest` 发现的验收文件。它会以 `acceptance` 模块加载，验收时工作目录为临时根目录，待测代码位于 `work/`，可直接导入。不要仅靠 `if __name__ == "__main__"` 里的脚本输出判断结果。

下面用新名字 `ordersync-demo` 演示。快照同名会拒绝创建。首条验收针对已知有缺陷的原始代码，退出码 1 是预期结果。

```powershell
$lab = '..\ordersync-incident-lab'
python -m src.cli eval snapshot ordersync-demo --workspace "$lab\original" --verifier "$lab\acceptance.py" --provider deepseek --model deepseek-flash
python -m src.cli eval verify ordersync-demo --label original
python -m src.cli eval verify ordersync-demo --workspace "$lab\work" --label repaired
python -m src.cli eval compare ordersync-demo
```

- `snapshot` 默认取 `ticket.txt` 的 UTF-8 内容作为任务。也支持 `--ticket 子目录/工单.txt` 或 `--prompt "任务正文"`。可以显式固定服务商、模型、最大轮数、Agent 超时和验收超时。默认上限是 20 轮、300 秒（含审批）、60 秒。
- `verify` 只在临时副本中运行验收，不启动模型。省略 `--workspace` 就检查原始快照。传入目录时记录该份产物的指纹、变动文件和验收结果，不归档外部目录全文。
- 要用编辑器手动尝试另一种修复，执行 `python -m src.cli eval restore ordersync-demo --to ..\ordersync-try`。目的目录必须尚不存在。改好后可以把它交给 `verify --workspace`。导出的工作目录不含独立验收脚本。

## 比较两次 Agent 运行

只有下面的 `run` 会主动向所配置的模型提交任务和相关上下文，可能产生费用。确认资料可以发送，模型凭据已配置。第一次运行后再修改 ClawCodex 的一项策略，然后运行第二次。标签仅作说明，程序不会切换 Git 分支。

```powershell
python -m src.cli eval run ordersync-demo --label before
# 在两次运行之间修改需要比较的 ClawCodex 策略
python -m src.cli eval run ordersync-demo --label after
python -m src.cli eval compare ordersync-demo
```

每次使用新进程、新会话和原始工作区副本。允许的工具为 Read、Glob、Grep、Edit、Write、Bash。使用默认权限策略，出现审批请求时核对具体参数，输入 `y` 仅允许当前调用。非交互输入不能自动回答审批。运行器关闭 MCP 接入、自动记忆召回和回合结束后的复盘，不写入普通会话历史。

报告分别显示 Agent 返回状态和独立验收结论。例如，用户拒绝了一次 Edit，模型正常结束，仍可能看到 `Agent success` 和 `FAIL` 同时出现。相反，工具报错后 Agent 纠正了操作，最终也可能得到 `PASS`。工具墙钟耗时会合并重叠区间，审批合计可能存在并行重叠，不能直接从总时长扣除。

`compare` 默认按开始时间选最近两次。选其他记录可先 `show`，再执行 `python -m src.cli eval compare ordersync-demo 旧运行ID 新运行ID`。顺序决定哪些用例属于修复、哪些属于回归。仅同一快照、测试编号一致且无跳过的有效验收结果参与逐项比较。各子命令支持 `--json`，执行 `python -m src.cli eval show ordersync-demo --json` 可以查看运行版本、用量和工具明细。

| 运行结论 | 含义 | verify / run 退出码 |
| --- | --- | --- |
| PASS | 所有执行的验收用例通过，无跳过 | 0 |
| FAIL | 存在断言失败 | 1 |
| ERROR、INCOMPLETE、TIMEOUT、CANCELLED 等 | 例如初始化异常、部分跳过、超时、取消或超出轮数，缺少完整成功证据 | 2 |

## 数据和限制

- 默认存储在用户配置目录的 `eval/<工单名>/`，可用 `CLAWCODEX_EVAL_DIR` 指定另一个目录。CLI 和交互终端要使用同一目录。快照包括 `work/`、`prompt.txt`、`acceptance.py` 和 `snapshot.json`。每次运行的 `runs/<运行ID>/result.json` 保存结果。Agent 正常结束且产物捕获成功时，旁边的 `work/` 保留验收前的代码，即使断言失败也能复查。
- 只选择经过检查的小型测试项目。复制会过滤常见凭据名、.env、版本库、依赖和缓存等。在 Git 仓库根目录还会遵循忽略规则，保留正常未跟踪文件和未提交改动。拒绝符号链接、Windows 重解析点和特殊文件。最多扫描 5 万个条目，保留 1 万个文件，单文件不超过 16 MiB，合计不超过 128 MiB。
- 文件名过滤无法识别正文里的密钥，快照和代码以明文存在本机。只运行可信工单、代码和验收器。**临时目录和 Python 独立进程不提供操作系统级沙箱**，无法阻止获准运行的命令访问目录外的文件或网络。使用测试数据，避免接触生产服务。
- SHA-256 校验文件内容、任务和验收器，能发现意外改动，无法防御主动伪造。不会冻结依赖包、操作系统、模型服务端版本或全部用户配置。运行版本记录尽可能包含 Git 提交和本地 Python 源码变动摘要。进行策略评测时保持环境、审批方式和预算一致，多次交替运行，并保留失败和超时结果。详见[设计与后续评测](task-replay-plan-zh.md)。
