# Rev5 Tile 周期性能模型（REV5-CYCLE-PERFORMANCE-1）

## 用途与资格

`model/tile_cycles.py` 是 Rev4 同级、确定性的逐周期性能模型，使用 Python >=3.6 标准库。
它覆盖单 Tile 的 STEP/ACT、ADD、RMSNorm、LayerNorm，不是完整逐位、逐拍 RTL 软件替身。
原生 Rev4 与 Rev5 冻结副本的 tile_cycles.py 字节相同；STEP 隔离导入冻结副本。

结果状态 `estimated` 表示在已给出的外部环境下得到估计，不等于 RTL 验证通过。
`unresolved_environment` 表示缺少影响完成时刻的外部输入；绝对周期为 null，仍输出局部服务时间线。
`calibration=not_calibrated` 指整个模型；可用 `--evidence` 附加源码匹配的组件测量证据，不能提升为全 Tile 校准。
本轮测量状态见 VALIDATION.md，历史记录保持不变。

## API 与复现

在本 Rev5 目录执行：

```text
python -B scripts/profile_cycles.py --kind step --environment rev4_compat --activation clamp10
python -B scripts/profile_cycles.py --kind step --environment rev4_compat --activation situ --passes 6 --events --out results/cycles-situ.json
python -B scripts/profile_cycles.py --kind vector --opcode LAYERNORM --d 8192 --fused --beta --export-residual
python -B scripts/profile_cycles.py --kind vector --opcode RMSNORM --d 8192 --environment tests/cycle_environment.json --sweep coef_delay_scale=1,20,100 --out results/rms-sweep.json
```

第三条故意不指定外部延迟：输出未定项，不隐含理想外部零开销。第四条的 JSON 是明确标记的演示预算，不能当作实际芯片测量。
可添加 `--dtypes BF16,FP32,BF16,FP32`，依次为 MAIN、残差输入、输出、残差输出。
ACT 原始参数使用 `--activation-words` 指定八个逗号分隔 uint32（支持 0x）。

```python
from model.tile_cycles import TileCycleModel, profile, rev4_compat
step = TileCycleModel(fmt='fp4', n_tok=4, activation='situ',
                      environment=rev4_compat()).run_step(6)
print(step.finish_cycle, step.phases[0].sync1)
vec = TileCycleModel().run_vector('RMSNORM', d=8192, tile_index=0,
                                 environment={'row_delay': 1, 'up_credit_period': 1,
                                              'coef_delay_scale': 40})
print(vec.done_cycle, vec.release_cycle, vec.unresolved)
```

API 保留 `run_pass()`、`run_step(n_passes)`、`profile()` 和阶段/stall/counter字段。
新增 `run_vector()`，参数对应 CLI；ADD 必须 `fused=True`，beta 仅用于 LN，导出残差必须融合。
独立 Norm 与 ADD 的输出位置、融合 Norm 保留残差的位置均服从现有两 bank 方案。
每 Tile 有效数为 `max(0,min(ceil(D/64),D-tile*ceil(D/64)))`；每行 8 元素；每 32 元素填充一次 gamma/beta。
合法 D=1..327680；空 Tile 无 bank、算术或参数请求，但参加 ACK/STAT/COEF/DONE 流程。

默认 ACT 为旧 clamp10。只有八个配置字逐位等于旧元组才使用 24 周期；SwiGLU/OAI/SiTU 和其他合法元组都是 64 周期。
即使把旧元组中的正零改为负零，位模式不同也会选择 64 周期。ACT 四 lane、II=1；配置按 batch 固定。
延迟改变发生在继承调度器内部，不对整个 STEP 直接加 40 或 40×pass。

例如 fp4、4 token、无 bias、`rev4_compat`、两 pass 的模型边沿如下（不是 RTL 测量）：

| 路径 | GU0 最后 commit | GU0 sync1 | D0 首 issue | GU1 首 issue | D0 sync1 | 最终 finish |
|---|---:|---:|---:|---:|---:|---:|
| clamp10 | 5783 | 5862 | 6154 | 8728 | 8763 | 18447 |
| SiTU | 5783 | 5902 | 6194 | 8768 | 8803 | 18527 |

ACT 多 40 级不改变 GU 矩阵 commit，却推迟 H 输出、D 启动及后续阶段；第二个 GU 已在第一个 D 完成前发射。
本例两 pass 的差值为 80，但两 pass 总时间并非单 pass 的两倍（clamp10 单 pass finish=9709），调度器保留了跨 pass 重叠与末尾排空。

## 时间边界和外部环境

周期是边沿索引，持续时间是边沿之差；不自动额外加 1。
`pre` 为该边沿消费者采样，`post` 为该边沿 NBA 后寄存器可见。
STEP 的 E0 为继承模型的首个 CMD latch；向量 E0 为顶层采样 V_BEGIN。reset、权重/参数镜像装载和 CTX 编程不计。
向量假设初始 Tile 完全静默、无 live STEP bank；不提供 STEP live bank 零拷贝认领。

| 环境键 | 边界与约束 |
|---|---|
| x_gap / h_gap / hub_turn | STEP 继承模型的 X/H 到达间隔与 HUB 转发假设；不传则未定 |
| up_credit_period | >=1；STEP 保留 Rev4 debt timer；向量每次最多返 1 credit，不能早于对应物理 phit 被接收后 period 拍，且两次返回至少间隔 period 拍 |
| row_delay | >=1；收到授信 ACK 的物理上行 phit，到下一 MAIN/残差下行 flit 到达的间隔 |
| main_ready_delay | >=0；融合模式首个残差在 MAIN_READY 后额外等待全局屏障的时间，叠加 row_delay |
| coef_delay_mean / coef_delay_scale | >=1；本 Tile 统计包最后一个 phit 被接收，到对应系数下行到达；包含其他 Tile、树、HUB 和返回路径等待 |
| release_delay | >=1；DONE 的物理 phit 被接收，到 RELEASE 下行到达；缺少它不妨碍已知的 DONE 时刻，但释放时刻为 null |
| credit_pauses | 向量测试用有序不重叠 `[start,end)` 区间，暂停信用返回；不暂停已有信用允许的发送 |

缺失参数不替换为 0。局部 `segments` 从各段自己的首个请求 E0 计时，列出 req/visible/consume；它们排除链路等待和参数换页，不能相加冒充总周期。
已配置环境的 `stage_timeline` 给出阶段首尾事件；不同阶段/资源可能重叠。`resources` 的 busy_edge_intervals 是请求到响应消费的区间长度，不是新增壁钟开销。
`stalls` 是不同机制的计数，包含并发链路和控制器等待，不应整体相加。
`credit_pauses` 尚未接入冻结 STEP 模型，STEP 指定它会明确拒绝，不会悄悄忽略。

报告分别记录：
- compute_done_cycle：最后输出写回完成；STEP 为最后 YACC commit 的继承时序估计。
- last_output_cycle：最后一个结果 phit 在外部被采样；空 Tile 为 null。
- done_cycle / finish_cycle：向量 DONE phit 被采样；STEP done 是最后 sync1，finish 保留旧模型的终止语义。
- lease_release_cycle：租约下降沿后可见；release_cycle 是 RELEASE_ACK 在外部被采样。

STEP `drain=False` 时旧模型可能在 YACC 完全提交前返回，故 compute_done 可能晚于 finish；这是保留的旧 API 语义。
继承限制还有输入装载边沿抽象、standalone DRAIN 的 CRD-only yield，以及缺少 raw CTRL/CMD/X/H 自主重放。旧模型一致性不代表消除了这些近似。

## 当前延迟值与如何测得

| 请求 E0 | rsp_visible（post） | 最早 rsp_fire（pre） | 无背压最小请求间隔 |
|---|---:|---:|---:|
| 向量 bank 写 | E0 | E1 | 2 |
| 向量 bank 读 | E2 | E3 | 4 |
| 共享 FP32 乘法 | E4 | E5 | 6 |
| 共享 FP32 加法（两个端口） | E7 | E8 | 9 |
| 参数 start，单个 128B 字 | E4 | E5 | 6 |

这些值包括 wrapper 返回保持寄存器；例如乘法器自身四级不等于控制器四拍取得结果。
参数路径还包含 start→ISSUE、RRAM 请求和 HOLD。ACT 契约的 24/64 是流水级数，对应输入捕获 E0 到输出 post E23/E63；消费者再下一拍使用。
静默租约要求三个 quiet 边沿，完整 BEGIN→ACK 另外包含 link/Norm 寄存器和包发送。

工具 `tools/analyze_timing.py` 严格匹配每个端口请求的身份、可见延迟和消费顺序，分别报告返回保持、观测请求间隔及 reset 取消。
`vector_windows` 另列出实际 BEGIN→MAIN_READY/DONE/RELEASE_ACK、事件入队→物理 phit 和 STAT-last→COEF 的窗口；包对应依赖单发送槽及已注册总线边界，不授予整 Tile 模型校准。
`--require-ports` 还严格检查微测试的事务数、最小请求间隔及响应背压覆盖。微测试含连续请求、响应背压；观测到的最小间隔可能受刺激气泡影响，因此报告同时保留测试场景。

### 服务器测量

先同步并提交包含本次修改的源码；启动器仅归档本地 Git HEAD，未提交文件不会进入服务器快照。
在服务器已加载 VCS 许可证的 csh 环境，从 Rev5 目录运行：

```csh
csh -f scripts/launch_vcs.csh timing
csh -f scripts/launch_vcs.csh status
```

时序模式运行端口微测试、三个 Tile 向量、完整 Tile 激活和 STEP 全矩阵，共六组；使用冻结刺激，不需要 NumPy/pyslang。
仿真输入及中间文件均位于服务器本地 Products；不在 Dropbox/tsclient 上运行大量 I/O。
拿回对应日志目录中的 `*-timing.csv`、`*-latency.json`、`*-calibration.csv`（STEP/ACT）、`manifest.json`、`exit_code.txt`、编译和运行日志以及 source-commit。

```text
python -B tools/analyze_timing.py /path/ports-timing.csv --require-ports --out /path/ports-rechecked.json
python -B scripts/profile_cycles.py --environment rev4_compat --evidence /path/manifest.json
```

`--evidence` 要求完成状态及所有记录的源码哈希匹配，附加的是该次组件观察证据，不改写模型常数或提升整个 Tile 校准等级。
逐事务可见延迟不匹配、遗漏/重复事件、空 trace、未排空和超时都失败；不使用平均值或人为平移掩盖差异。

本地 Linux 补充测量入口（源码与输出均先放本地独立目录）：

```text
python3 -B scripts/run_timing.py --simulator verilator --suite all --outdir /local/Products/new-timing-run
```

HUB、树、HDMA 没有完整 RTL，目前不能给实际固定周期。先把预算写入环境 JSON 做敏感性扫描；实现后在目标 Tile 时钟边界记录本地 STAT-last→COEF、MAIN_READY→残差以及 DONE→RELEASE。
PCIe/Host/CDC 的真实等待需在对应仿真或硬件端点测量，跨时钟域应统一映射到 Tile 采样边沿；这些外部数据不能由 ACT 的除法级数推断。

## 冻结输入和验证

最终输入账本为 `validation/cycle-model-v2/inputs.json`；保留初始周期快照 `validation/cycle-model-v1/inputs.json`、激活快照和原迁移清单。
v2 修正分析器的 V_BEGIN=0 识别并增加已有 trace 重分析，RTL 与探针相对周期 v1 最终采集快照没有变化。
`tools/freeze_activation_inputs.py` 只创建新账本，不覆盖已有文件。后续修改必须选择新版本目录并更新 LEDGER；不回写历史证据。
生成 bench 的修改位于生成器及 `tools/timing_probe.sv.inc`，通过两个生成器的 `--check` 验证。
运行 `python -B -m unittest discover -s tests -v` 和 `python scripts/verify.py` 获取当前模型/静态证据。

已有采集在分析器更新后可以重新分析，无需重新运行不变的 RTL：

```text
python -B tools/reanalyze_timing.py /path/to/capture/manifest.json --outdir /path/to/new-analysis
```

重分析要求原采集成功、所有 RTL/baseline/testbench 哈希一致、CSV 哈希匹配；新报告分别绑定原始采集和当前分析源码。
它明确标记 analysis_only，不把重分析记作重新执行 VCS/Verilator。
