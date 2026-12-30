# RF8-RRAM-II1-001：Rev4 兼容研究候选

状态：本地模型、静态语义和网页预览已验证；用户已执行首轮 VCS，原约束和仅 RF8 通过，连续读取完整 Tile 阶段失败。**新版候选检查器待 VCS 复验，完整 Tile 时序／数值校准未完成**。历史动画继续默认。此目录不包含 Rev5 向量、扩展激活或新增硬件功能。

## 固定契约

| 项目 | 原约束 | RF8＋连续读取 |
|---|---|---|
| PE 流水线 | 36 级 | 不变 |
| RF 读／提交 | E28／E35 | 不变 |
| 同 RF 目标最早重接受 | E36 | E8；E7 释放预约 |
| RRAM | 1024 bit，延迟 3 cycles | 不变；无反压时 II=1 |
| 在途 credit | 3 | 3，返回当拍允许复用 |
| RQ | 4 | 4，满队列真实出队当拍允许补入 |
| 遍历 | k 外层、列组内层 | 不变 |

RF8 不在 E7 提交结果，也不新增数值旁路。后继最早 E8 接受，到 E36 才读取 RF，晚于前驱 E35 提交。旧事务在 E35 不得再次清除后继预约。busy 仍取决于流水中是否有事务；复位取消、格式、mask、各 RF 目标的 k 累加顺序与舍入规则保持。

RRAM 的返回仍先写 RQ 寄存器，下周期才可由 PE 消费。读口允许连续请求不等于 PE 每周期都接受矩阵事务：scale/bias 占用读带宽，X/H 操作数、RF、有限队列及下游背压仍可停发。模型内部 append-before-pop 的暂态长度 5 不是第五个物理 RQ entry；每个边沿后的占用不得超过 4。

## 冻结与生成

- `sources.json` 绑定 298 个原始依赖；`frozen/` 为原字节。
- `prepare.py` 由冻结源派生 `variants/{baseline,rf8,rram_ii1,rf8_rram_ii1}`。仅更改 PE 预约释放、RRAM credit admission 与 RQ admission guard。
- 每种配置使用隔离编译根，保留原模块名以复用原 testbench 的层级观察；不能把四个根一起编译。
- `profiles.json` 同时用于 RTL 派生、周期模型和导出器。`candidate.py` 保留有限资源、返回采样边界、原串行 pass 顺序。它对冻结模块的 admission 函数仅在同步调用内临时替换，不支持多线程共享实例。
- `full_tile_predictor` 接收外部输入边沿及原始 RRAM 镜像，生成独立单 Tile 数值／时序预测。它与 64-tile 条件模型的资格分开；不能仅通过前者就宣称整芯片 RTL 通过。

## 条件预测（seed=1）

| 配置 | B1 cycles | B4 cycles | B20 cycles |
|---|---:|---:|---:|
| 同源原约束 | 62,592 | 224,338 | 1,018,635 |
| 仅 RF8 | 29,614 | 99,218 | 454,463 |
| 仅连续读 | 62,544 | 224,182 | 1,017,927 |
| RF8＋连续读 | 23,322 | 78,598 | 360,915 |

在 1 GHz 建模频率下，B4 候选 resident 为 78.598 μs；800 MHz 为 98.2475 μs。相对同源原约束约 2.854×。这不是硬件实测，也不是完整 AF TPOT；未获得物理频率／时序资格。

B4 的互不重叠关键路径如下，合计 78,598 cycles：命令／操作数准入 381、GU 42,415、ACT 1,500、H 通信 5,586、量化 75、D 就绪等待 25、D 21,470、Y 累加 6,282、最终 drain 864。九步导航窗口可能重叠，不能逐步直接相加。

历史 62,195／222,804／1,011,085 cycles 保持独立；当前冻结源码与历史回放存在版本差异（包括 Y 路径和采样边界），这些差异不计入候选收益。Attention 仍在 GPU；所有现有正式 AF TPOT 与 manifest 保持原样。

含通信回放沿用每方向共享 3.15 GB/s 的 PCIe 有效载荷假设、两个有限输出缓冲以及 DMA 完成释放；控制开销按每个逻辑 visit 加一次。提供 0/1/2/5/10/20/50 μs 扫描，不引入跨 pass 推测重叠。主机拷贝、GPU 工作和未建模准备不能填零或宣称已经包含。

## 本地复验

在本目录（完整 LNS_DSE 工程内）执行：

```text
python -B -m unittest discover -s . -p test_candidate.py -v
python -B run_vcs.py --verify-only
python -B audit_frozen.py --out validation/frozen-audit-NEW.json
python -B check_rtl.py --out validation/static-NEW
```

静态展开需要独立工具环境中的 pyslang 12.2.0。工程根执行 `npm test`；离线浏览器检查为 `tools/check-rf8-animation-browser.mjs`，沿用既有 `PLAYWRIGHT_MODULE_PATH` 配置。结果保留在 `validation/` 与工程 `reports/npu-animation/20261230-rf8-rram-ii1/`，失败日志不覆盖。

`validation-inputs-v1` 是重新生成的共同原始输入：24 个 Tile 场景，六种格式 × 1–4 token，原始 RRAM 107,238 words。PE 向量包含部分重叠列、非连续 mask、首块覆盖、连续依赖和各流水位置复位。RF8 与原间隔使用相同刺激/算术 oracle；由于复位到达的物理时刻不同，取消的在途事务数量可以不同，不能强求被复位丢弃的 commit 数相等。

## ECE EDA7 实际 VCS（修正后待复验）

用户确认的接入是 Omnissa → **ECE EDA7**；使用 Computer Use / Skydive 进入 Linux 终端。不是猜测的 SSH 地址。本会话未提供 `node_repl` / Skydive 操作接口，远端由用户手动执行；助手没有打开远程桌面或启动远端仿真。

候选目录及 `validation-inputs-v1` 同步到远端工程后，在远端终端执行：

```csh
cd /dfs/usrhome/eezhyzhao/Desktop/Tile_eval
source /usr/eelocal/synopsys/vcs-vv2023.12/.cshrc
python3 -u Arch_UPGRADE/rev5/studies/rf8_rram_ii1/run_vcs.py --tag vcs-rf8-ii1-20261230-r1
```

脚本只需 Python 3.6+ 标准库；不在服务器生成 NumPy／Fraction 刺激。先核对所有输入及派生源码哈希，检测当前账号已有 VCS/simv 时退出等待，不停止任何作业。它在服务器本地 `~/Desktop/Products/<tag>` 复制独立源码，四种配置按顺序执行：连续读检查、PE 数值向量、完整 Tile 的两组输入间隔／输出 credit 背压（gap=1/3、credit period=7/13）。每组要求实际退出码及 PASS，完整 CSV 与 manifest 写入 `Products/logs/<tag>`，最后才写 `exit_code.txt`。

完成后从远端工程根回传：

```csh
bash ./vdi_push_logs.sh --tag vcs-rf8-ii1-20261230-r1
```

远端根包装脚本若不存在，维护源为 `tools/logs_sync/vdi_push_logs.sh`。沿用既有配置，不显示 token。推送成功后还须核对本地 `Tile_eval/logs/<tag>` 中的报告，不能把脚本启动当作回传完成。完整 Products 原始产物也保留在服务器上。

本地收到报告后：

```text
python -B calibrate.py ../../../../logs/vcs-rf8-ii1-20261230-r1 --out validation/vcs-calibration-NEW
```

校准先独立导出外部 down/credit/reset 输入，用相同原始 RRAM 镜像预测，然后才比对实际 issue/return/consume/accept/commit、H/Y 包、buffer 生命周期、完成边沿及计数器。缺失通道、源版本不符、空 trace、未排空、仅时序未数值都不能获得通过资格。

## 发布门槛

当前网页提供四组**待校准预览**，默认仍为历史。VCS 运行、单 Tile 独立数值／周期校准及其与动画 pass profile 的时序绑定都通过后，才可生成新的不可变快照并更换默认。既有快照永不就地修改。综合、宏绑定和物理时序是独立资格；即使 VCS 通过也不能标为已实现 1 GHz。

## 2026-12-30：候选容量检查器修复

用户报告 `vcs-rf8-ii1-20261230-165034` 在 `rram_ii1-tile-gap1-credit7` 退出。
旧完整 Tile bench 的拍前容量断言要求 `issued-returned < 3` 且
`issued-consumed < 4`，没有计入候选允许的同拍返回 credit 和真实 consume。
本地已复现 `RQ probe pre-edge capacity violation`；远端原始日志尚待回传核验。

修复由 `prepare_benches.py` 从冻结 bench 派生到独立的 `benches-v2/`：

- 原约束和仅 RF8 保留严格拍前准入规则。
- 连续读两组仅在本拍实际 return/consume 时允许复用对应资源。
- 增加拍后在途数 <=3、RQ 占用 <=4 检查及同拍复用实际覆盖计数。
- 保留原注册返回边界、固定返回延迟、数据与 metadata 身份、PE/H/Y 数值和完成检查。
- 不改变 RTL、输入、cycle 模型、profiles 或历史快照；原 `variants/` 和 `frozen/` 字节保持。

新版 runner 默认核对并使用 v2 bench，记录其来源哈希；每阶段打印 START/日志位置，失败时打印日志末尾。
Git 拉取后无需在远端重新生成输入或 bench。旧 `vcs-rf8-ii1-package-v1.tgz` 仍是历史包，
**不包含此修复**；本次复验使用最新 Git checkout 和新的运行 tag，保留原失败目录。

验证入口：

```text
python -B prepare_benches.py --check
python -B -m unittest test_benches test_candidate -v
python -B run_vcs.py --verify-only
python3 check_bench_capacity.py --out /服务器本地新目录/checker-capacity
```

最后一项使用 Verilator，仅验证抽出的真实容量检查代码（318 个合法／非法边界用例），
不能替代完整 Tile 或 VCS。13 项 Python 回归、四组 pyslang 静态展开、Python 3.6 预检及
原字节审计均通过。证据见 `validation/checker-v2-*20261230*`。

本地 Verilator 5.032 完整 Tile 复验还在原约束与连续读两组上都出现
`PE accepted an orphaned slot descriptor`；用户回报原约束的 VCS 已通过。
该仿真器／环境差异尚未解决，日志和 trace 完整保留在
`validation/checker-v2-debug-20261230/`，不据此修改 RTL 或宣布候选动态资格通过。
仍须远端四组 VCS 完整通过并独立校准，网页默认继续保留历史回放。
