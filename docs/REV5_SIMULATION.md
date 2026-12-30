# Rev5 远端同步与剩余完整仿真

本机唯一工作仓库：`C:/Users/Administrator/Dropbox/LNS_DSE/Tile_eval`；Rev5 入口为 `Arch_UPGRADE/rev5`。

## CentOS 7 / csh / Python 3.6.8：推荐入口

适用于已确认的 ecelvd711（CentOS 7、glibc 2.17）。启动器和后台 worker 均为原生 csh，可在 csh/tcsh 终端使用；不需要切换 Bash，也不需要设置 REV5_RUN / REV5_LOG、安装 pip、NumPy 或 pyslang。沿用服务器已有的 VCS/许可证环境，不猜测初始化脚本路径。

先在服务器现有 checkout 更新代码，确认 git pull 成功，再启动：

```csh
cd /staff/ee/eezhyzhao/Desktop/Tile_eval
git pull --ff-only
cd Arch_UPGRADE/rev5
csh -f scripts/launch_vcs.csh
```

直接执行 `csh -f`，不要 `source` 此脚本。也可以用 `tcsh -f` 调用入口；后台默认使用 `/bin/csh`，如不存在可先设置 `setenv REV5_CSH /实际路径/tcsh`。

启动器会立即输出工具检查、Python 版本、RUN、LOG、SOURCE_COMMIT 和 WORKER_PID，并打印可直接复制的 `tail -f` 命令。缺少 VCS 等必要工具时会明确报错并退出，不会静默启动。`STARTED` 只表示后台 worker 存活，不表示仿真通过。

### 工作目录、输入与防重复启动

- 启动器将**本地 Git HEAD 的已提交内容**通过 git archive 复制到服务器本地 `/staff/ee/eezhyzhao/Desktop/Products/vcs-rev5-<时间>-<PID>/source`；未提交修改不会进入仿真副本。脚本不自动 fetch、pull 或修改源码。
- 每次使用新的目录；同时保留 source.tar、source-commit.txt、完整源码、刺激、仿真产物和阶段日志。不要在运行期间修改该副本。
- 日志默认在 `/staff/ee/eezhyzhao/Desktop/Products/logs/vcs-rev5-<时间>-<PID>`，与既有日志回传流程兼容。
- 启动器先核验冻结输入，再通过 nohup 启动后台 worker。worker 在运行 Python runner 时持有 Products 下的 flock 锁；同一个 Products 目录中的重复启动会被拒绝（锁冲突退出码 75）。没有调度集群范围或不同 Products 目录之间的全局锁。
- 目录由参数传入 worker，状态持久化到文件。换终端后仍能查询，不依赖当前 shell 的 jobs 表或临时环境变量。

当前 requirements.txt 固定的 NumPy 2.3.3 与 pyslang 12.2.0 的 PyPI Linux wheel 要求 glibc >=2.27；只升级 Python 不能使这些 wheel 适配 glibc 2.17。参考：[NumPy 发布文件](https://pypi.org/project/numpy/2.3.3/#files)、[pyslang 发布文件](https://pypi.org/project/pyslang/12.2.0/#files)。

因此此入口固定使用 `--frozen-vectors`：核验 `Arch_UPGRADE/rev5/validation/activation-v1/inputs.json` 绑定的 RTL、模型、testbench、生成器及新旧刺激，包含 **20 组 ACT 配置、151374 个除法用例、65536 个 tanh 编码、完整 Tile 激活流程**和原 **1191 个数值 + 7 个故障刺激**；旧 STEP 全矩阵刺激仍由冻结的纯标准库发生器生成。哈希或文件清单变化会拒绝继续，不得修改历史 manifest 来绕过检查。后续 RTL 更新应在新版环境重新生成、验证并发布新快照。

### 查询状态和查看日志

在服务器 checkout 的 Rev5 目录运行：

```csh
csh -f scripts/launch_vcs.csh status
```

status 从 Products 中的 `rev5-latest-log.txt` 读取最近一次启动目录，无需重新设置 REV5_LOG。即使当前终端没有加载 VCS 环境，也能查询。

| 输出 | 含义 |
|---|---|
| NO_RUN | 当前 Products 没有启动记录 |
| RUNNING | worker PID 存活，尚无完成记录；不等于 VCS 已通过 |
| FINISHED / EXIT_CODE: 0 | runner 成功退出且日志收集完成，仍须检查下面的真实 PASS 证据 |
| FAILED / 非零 EXIT_CODE | 任务或日志收集失败，末尾显示 launcher.log |
| PREPARATION_FAILED | 快照或冻结检查失败，尚未启动 VCS |
| INCOMPLETE | 无活动 worker 且无完成记录，例如进程被杀死；不能当作成功 |

实时日志可复制启动时输出的 `tail -f` 命令。默认目录也可在 csh 中这样读取：

```csh
set rev5_log = "`cat /staff/ee/eezhyzhao/Desktop/Products/rev5-latest-log.txt`"
tail -f "$rev5_log/launcher.log"
```

Ctrl+C 退出 tail，不会停止已用 nohup 启动的仿真。编译或 STEP 刺激生成期间主日志可能暂时不增长；具体进度见 RUN/source/Arch_UPGRADE/rev5/results/vcs-<本次时间戳> 中的阶段日志。未运行 `status` 前，不要因 `jobs -l` 为空而重复启动。

### 可选配置（csh 语法）

仅在默认值不适用时设置；路径换成真实值，不要原样执行占位符：

```csh
setenv VCS /实际安装路径/bin/vcs
setenv REV5_PYTHON /实际路径/python3
setenv REV5_CSH /实际路径/tcsh
setenv PRODUCTS_DIR /服务器本地目录/Products
setenv LOGS_DIR /服务器本地目录/Products/logs
```

VCS 必须为 PATH 中可执行程序或绝对路径，不能仅是交互式 shell alias。Python 至少 3.6；`REV5_PYTHON` 是解释器路径，不是带参数的命令串。使用自定义 PRODUCTS_DIR 时，新终端查询 status 也需设置相同值；LOGS_DIR 从该 Products 的记录中恢复。仿真 I/O 不应放在 tsclient/Dropbox 共享路径。

## 动态回归内容和验收

worker 实际调用：

```csh
python3 -u scripts/run_vcs.py --suite all --step-suite full --frozen-vectors
```

使用 REV5_PYTHON 时，上述 python3 替换为所选解释器。runner 按顺序编译/运行 ACT 单元、完整 Tile 激活/CTRL 流程、Tile 0/1/63 vector，然后运行原全矩阵 STEP 回归及 Rev4 shadow 逐周期对比，共六组仿真。此入口复用哈希绑定的 STEP shadow bench，不重新运行 tools/gen_legacy_bench.py。VCS 每次向量编译/运行限时 1800 秒，STEP 刺激生成/运行限时 7200 秒；超时算失败。

runner 自身不支持 PRODUCTS_DIR/LOGS_DIR 重定向，启动器通过完整独立源码快照实现隔离。它也不支持旧 Rev4 的 --test、--waves 或 WAVES 参数。

全部通过必须同时满足：

1. 本次日志目录的 exit_code.txt 为 **0**。
2. **本次** results/vcs-*/manifest.json 的 dynamic_rtl 为 **passed**。
3. run-vec0.log、run-vec1.log、run-vec63.log 各有 **REV5_VECTOR_PASS**。
4. run-activation.log 有 **REV5_ACTIVATION_PASS**；run-activation-tile.log 有 **ACT_CONTROL_PASS** 和 **REV5_ACTIVATION_TILE_PASS**。
5. run-step.log 有 **PASS tile**，且所有日志均没有 shadow 差异、fatal 或 timeout。

worker 收集本次阶段日志和 manifest 到 LOG/vcs-<本次时间戳>/；完整产物仍在 RUN/source/Arch_UPGRADE/rev5/results 下。不得使用导入的历史结果、preflight 的 verification.json 或仅生成刺激来宣称 RTL 通过。失败后保留目录；修复在本机 Tile_eval 进行，提交后再从新的服务器快照复验。

## 完整模型/静态重算（现代 Linux，可选）

本节不是当前 CentOS 7 冻结回放的前置条件。需要兼容 requirements.txt 的 Python >=3.11 和系统运行库、pip/venv；在服务器本地另建明确提交的源码副本后，从该 Rev5 目录执行。以下同样是 csh 语法：

```csh
python3 -m venv .venv
source .venv/bin/activate.csh
python -m pip install -r requirements.txt
python tools/gen_legacy_bench.py
python scripts/verify.py
python -u scripts/run_vcs.py --suite all --step-suite full
```

每步检查成功后再执行下一步。该分支为前台运行，从生成刺激开始重新计算；不要将其在隔离副本内规范化的 STEP bench 混入旧冻结快照。离线服务器从已批准包源准备依赖，不随意降版本掩盖不兼容。静态检查的 dynamic_rtl=not_run 是正常状态。

## 归档与回传

确认 worker 已退出后，归档源码、提交 SHA、全部 manifest、日志、向量、rram.hex；不能只保存摘要。默认路径下的 csh 命令：

```csh
set rev5_run = "`cat /staff/ee/eezhyzhao/Desktop/Products/rev5-latest-run.txt`"
set rev5_log = "`cat /staff/ee/eezhyzhao/Desktop/Products/rev5-latest-log.txt`"
tar -czf "${rev5_run}-evidence.tgz" -C "$rev5_run" .
sha256sum "${rev5_run}-evidence.tgz" >! "${rev5_run}-evidence.tgz.sha256"
tar -czf "${rev5_run}-logs.tgz" -C "$rev5_log" .
sha256sum "${rev5_run}-logs.tgz" >! "${rev5_run}-logs.tgz.sha256"
```

现有 vdi_push_logs 服务若已配置，可用 `~/vdi_push_logs.sh --once` 回传 Products/logs 下的记录；它不能代替完整原始产物归档。共享目录仅用于复制回传。

## 验证范围

csh 启动器通过真实 Linux tcsh 的语法和流程测试，包括含空格路径、后台启动、状态查询、退出码、日志收集和锁竞争。测试中的 runner 为明确标记的替身，**不是 VCS 动态验证**。可在 Linux 设置 REV5_TEST_CSH 后运行 `python3 tests/test_csh_launcher.py -v`，只需要标准库和 git/tar/flock/nohup。

仍待实际 VCS 的是单 Tile 动态数值/故障回归与 STEP 周期一致性。64 Tile 统计树、真实 HUB 标量单元、HDMA/CDC/PCIe 驱动及综合时序属于后续实现，不会因为本次完整单 Tile 回归通过而获得资格。

## 固定 ROM 激活改造的资格

数值契约和资源见 [ACTIVATION](../Arch_UPGRADE/rev5/docs/ACTIVATION.md)，本轮证据见 [验证状态](../Arch_UPGRADE/rev5/docs/VALIDATION.md)。补充 Verilator 仿真与 VCS 资格分别记录；本机补充通过不替代上述六组真实 VCS PASS。迁移前的 `results/verification.json` 和旧 manifest 保留不变。

## ECE EDA7 / VCS 远程终端（用户确认：2026-12-30）

- VCS 的可用入口是 Omnissa 中的 **ECE EDA7** 桌面。使用 Computer Use / Skydive 打开现有 Omnissa 窗口并选择该桌面；不要猜测 SSH 主机名或把 SSH 不可达当作 VCS 不可用。
- 在远端 `/dfs/usrhome/eezhyzhao/Desktop/Tile_eval` 打开 Linux 终端。先执行 `source /usr/eelocal/synopsys/vcs-vv2023.12/.cshrc`，再运行 VCS。该初始化路径由用户确认，不是本机 Windows 命令。
- 每次运行使用服务器本地 Products 的独立目录，记录输入、源码哈希、VCS 版本、日志和退出码；按顺序执行，不停止已有作业。候选源码与原生 Rev4、正式 Rev5 的启动器及资格必须区分。
- 回传优先使用远端工程根目录的 `vdi_push_logs.sh`；仓库维护源为 `tools/logs_sync/vdi_push_logs.sh`。`bash ./vdi_push_logs.sh --tag <本次日志标签>` 只推送本次已结束的 Products/logs 记录；`--once` 扫描已完成记录，`--status` 检查服务。沿用既有推送配置，不打印密钥，不把启动推送当作已收到报告。
- 收到本地 `logs/<标签>` 后核对来源哈希、退出码、完整 PASS / 失败日志及校准记录，再更新验证状态。旧报告不能替代当前候选证据。
- 若当前会话未提供 Skydive / node_repl 运行接口，明确记录“远程桌面操作未执行”，继续可做的本地工作；不得用模拟日志或静态检查冒充 VCS PASS。
