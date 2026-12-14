# 用 SWE-bench Verified 验证一次策略对照

范围固定为 pytest-dev__pytest-5262。目标是验证从真实工单、两份独立补丁到 Docker 评分、离线复评的流程。只适用于受信任的本机试验目录。此处用 Windows、Python 3.11、Docker Desktop 的 Linux amd64 引擎和已配置好的 ClawCodex 环境。

## 一次性准备

在仓库根目录的 PowerShell 里运行，先激活 ClawCodex 环境。选仓库外的短路径存放原始数据、答案和实验记录。不要提交这个目录，也不要把它交给生成补丁的 Agent。首次安装需要网络和足够的磁盘空间。

```powershell
$r = 'F:\swe-pilot'
$py = "$r\venv\Scripts\python.exe"
python -m venv "$r\venv"
& $py -m pip install --index-url https://pypi.org/simple swebench==5.0.2
& $py -m pip check
& $py -m pip download --index-url https://pypi.org/simple --only-binary=:all: --no-deps --dest "$r\wheels" setuptools==68.0.0 setuptools-scm==7.1.0 wheel==0.44.0 packaging==23.1 typing_extensions==4.7.1 tomli==2.0.1
& $py -B -X utf8 -m eval.prepare_swe_pilot --runtime $r
docker pull swebench/sweb.eval.x86_64.pytest-dev_1776_pytest-5262@sha256:0d6480e4b7519e81cdc8359fedfeb5389e1949f31a8bc9da7869b0d66a7ce2a4
```

[准备脚本](../eval/prepare_swe_pilot.py) 校验 [Verified 数据版本](https://huggingface.co/datasets/SWE-bench/SWE-bench_Verified/tree/78f471bf655a3137b2e8a75af1501690ec009ec3)、[pytest 源码](https://github.com/pytest-dev/pytest/tree/58e6a09db49f34886ff13f3b7520dd0bcd7063cd) 和离线构建包。若上游归档内容变化，先核对差异，不要跳过校验。

## 校准评分器

下面两份结果目录须为空缺。每次测试启动断网、无主机挂载、限资源的新容器。评分采用官方脚本和解析函数，由本地适配器启动容器。一次正确的校准会先看到 fail 和退出码 1，再看到 pass 和退出码 0。环境错误单独记为 error，查看对应目录的 result.json 和 test_output.txt。

```powershell
$instance = "$r\private\pytest-dev__pytest-5262.json"
& $py -B -X utf8 -m src.evaluation.swe_grade --instance $instance --patch baseline --out "$r\reports\cal-baseline"
& $py -B -X utf8 -m src.evaluation.swe_grade --instance $instance --patch gold --out "$r\reports\cal-gold"
python -m src.cli eval swe --runtime $r
```

应看到原版 0/1 目标用例和 108/108 原有检查，官方参考补丁 1/1 和 108/108，预览显示 Calibration OK。两者仅用于校准。

## 生成补丁与离线验收

仅下一条带 `--live` 的命令会产生模型费用。它使用配置中的 deepseek/deepseek-flash，依次生成 base 和 siblings 两份补丁，每次最多 12 轮、240 秒。0.10 美元是两次尝试之间检查的估费阈值，单次可能超过。模型进程在主机上，使用只面向公开工作副本的 Read、Glob、Grep、Edit、Write，无 Bash、联网工具或执行测试能力。仅允许修改已读取的现有 src 生产 Python 文件。

```powershell
$run = python -m src.cli eval swe --runtime $r --live --budget-usd 0.10 --json | ConvertFrom-Json
$pair = $run.folder
```

评分前会检查题目、策略、补丁及校准记录。下次打开 PowerShell 时，可把 `$pair` 设置为已生成的 `$r\pairs\实验编号` 完整路径。重复以下命令只重新打分，每次生成新的 score 目录。不要在他人提供的运行目录下直接运行评分命令，评分会执行该目录中的 Python。

```powershell
$result = python -m src.cli eval swe --runtime $r --score $pair --json | ConvertFrom-Json
$result.comparison | Select-Object decision, reason
$result.folder
```

plan.json 保存预先选定的策略、版本与限制，attempt.json 保存调用计数、费用、时长和注入策略指纹，prediction.diff 是实际补丁。comparison.json 将每份补丁的测试结果送入已有选择器。相同解决题数且无退化时保留 base。只有一个验证样本，不自动部署策略，也不将该题反馈给策略生成器。扩大试验时应使用独立开发题提出候选，再用预先确定的验证题、回归题和留出题比较，参见 [策略迭代](agent-evolution-zh.md)。

## 更难的三个 pytest 案例

可选的 [多题试验脚本](../eval/run_swe_hard.py) 将 6197 作为本地开发题，将 5787 和 5631 作为验证题。三者来自 Verified 的公开测试分区，开发题不用于声称官方分数。每次试验用一个独立的受信目录。安装步骤和构建依赖沿用上文。以下命令从仓库根目录运行，使用已激活的 ClawCodex 环境。第一次拉取三个镜像时 Docker 的镜像存储需要额外磁盘空间。

```powershell
foreach ($n in '6197','5787','5631') {
    $id = "pytest-dev__pytest-$n"
    & $py -B -X utf8 -m eval.prepare_swe_pilot --runtime $r --case $id
    if ($LASTEXITCODE -ne 0) { throw 'Input verification failed' }
    $sha = python -B -c "from src.evaluation.swe_hard_cases import CASES; print(CASES['$id']['image_id'])"
    docker pull "swebench/sweb.eval.x86_64.pytest-dev_1776_pytest-$n@$sha"
    foreach ($patch in 'baseline','gold') {
        & $py -B -X utf8 -m src.evaluation.swe_grade --instance "$r\private\$id.json" --patch $patch --out "$r\reports\hard-$n-$patch"
        if ($LASTEXITCODE -gt 1) { throw 'Calibration error' }
    }
}
python -B -X utf8 -m eval.run_swe_hard --runtime $r
```

预览会锁定运行版本、输入指纹和所有候选规则。以下带 `--live` 的命令会使用模型额度，每次最多 24 轮、300 秒。累计估费达到 0.10 美元后停止新请求，最后一次可能越过阈值。相同实验已完成的尝试直接读取，重做须给两组加相同的 `--repeat 1`，随后也用该参数比较前两次。换全新实验请用新的运行目录。没有合格开发失败或提议放弃时，停止后续候选测试。

```powershell
python -B -X utf8 -m eval.run_swe_hard --runtime $r --case 6197 --live
python -B -X utf8 -m eval.run_swe_hard --runtime $r --action propose --live
foreach ($n in '5787','5631','6197') {
    python -B -X utf8 -m eval.run_swe_hard --runtime $r --case $n --action base --live
    python -B -X utf8 -m eval.run_swe_hard --runtime $r --case $n --action candidate --live
}
python -B -X utf8 -m eval.run_swe_hard --runtime $r --action compare
python -B -X utf8 -m eval.run_swe_hard --runtime $r --action compare --case 6197
```

输出目录为 `hard/exp01`。若只有开发题在全程只读、无拒绝且无补丁的情况下耗尽轮数，提议模块可使用这一过程信号。选择器始终排除未正常结束或含权限拒绝的比较。保留原始分数并单列此类记录，不调整默认策略。
