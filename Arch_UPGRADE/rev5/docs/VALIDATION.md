# Rev5 验证与证据边界

## GU 原始 FP32 导出扩展（2026-12-23，本轮源码）

新增 [GU-RAW-FP32-1](GU_FP32_EXPORT.md)，仅为 K 分块保留矩阵部分和；官方 FP32 算子与默认块间合并留在 A。PE 输入和乘法器不扩为 FP32。

本轮资格单独绑定 `validation/gu-fp32-v1/inputs.json`。**新导出分支的 VCS 尚未执行，不继承下节旧提交的 PASS。** Python、静态及补充仿真的具体结果记录在同目录 `qualification.json`；整芯片、真实树/HUB/HDMA、综合/时序仍未验证。

`run_vcs.py --suite all` 已加入 GU 导出回归；独立入口为 `--suite gu-export`。历史账本、旧 VCS 数据与原研究报告保留。

## VCS 回传复核：当前状态（2026-12-23）

**单 Tile VCS 功能回归和六组时序采集均已通过。整个 Tile 的 Python 周期模型仍为 `not_calibrated`。**
本节结论限定于下述原提交；新增 GU 导出扩展以本文顶部及独立账本为准。后文保留回传前的验证记录，不改写旧证据。

- 最新时序运行：`vcs-rev5-20261223-205823-40839`，源码提交 `263fe9f3ce350e3b7bc26c64cdbe7128d96cf4c3`，VCS `V-2023.12_Full64`。
- 启动器、采集器退出码均为 0；ports、vec0、vec1、vec63、activation-tile、step 六组的编译/运行日志和 PASS 标记齐全。
- 本地重新分析全部 timing CSV，六份结果与服务器报告完全一致；499 个源码/契约、4 个冻结向量文件及 17 个实际刺激文件的哈希均匹配。
- 审核和文件哈希见 [VCS qualification.json](../validation/cycle-model-v2/evidence/vcs-20261223/qualification.json)，复现命令见 [证据说明](../validation/cycle-model-v2/evidence/vcs-20261223/README.md)。

请求接受记为 E0，visible 为 post/NBA 后可见，consume 为下游 pre 采样。36 个端口微测试事务包含连续请求和响应背压。

| 端口 | visible | 最早 consume | 最小相邻请求间隔 |
|---|---:|---:|---:|
| bank 写 | E0 | E1 | 2 |
| bank 读 | E2 | E3 | 4 |
| 共享乘法 | E4 | E5 | 6 |
| 共享加法 | E7 | E8 | 9 |
| 参数字读取 | E4 | E5 | 6 |

完整 Tile ACT 观察到 36 个旧配置事务在 E23 可见、180 个其他合法配置事务在 E63 可见；II=1。
向量 1191 个数值场景的 bank/加乘/参数请求次数均与 Python 模型匹配；594 个快信用场景的逐请求、事件入队、物理输出及租约边沿也精确匹配。
其余 597 个场景仍核对请求次数并通过 RTL 数值测试，但不用于周期相等断言：其测试台采用全局 cycle%19 信用返回，或显式停信用 500 拍，和该次模型配置不同。
对照环境为 row_delay=2、up_credit_period=1、main_ready_delay=0、coef_delay_mean/scale=39、release_delay=2；这些是测试台环境，不是实际 HUB/HDMA 延迟。

STEP 全矩阵覆盖六种格式 × 1–4 token、24 场景、48 phase；9818 flit / 877 phit 的 Rev4/Rev5 RTL shadow 对照通过。
额外测得 memory issue→return 固定 3 拍（108600 事务）、PE accept→commit 可见固定 35 拍（103680 事务）、STEP staging/hbank 请求→消费固定 2 拍。
STEP ACT accept(pre)→consume(pre) 为 24 拍，和 post E23 可见采用不同采样边界。
自主模型 phase 跨度诊断仍有 0/4/5/13/45/324 拍差异；没有重放相同原始输入时序，不能解释为纯模型误差，也未用统一偏移消除。

同批回传还包含先前完整功能运行 `vcs-rev5-20261223-170500-71482`：提交 `79a010bc42fe07552be5485e13415f74f78e5de7`、激活 v1 账本，完整六组功能回归均 PASS、退出码 0。
其中 ACT 单元日志记录 div=151374、tanh=65536、act=3958、cancelled=1174；该单元测试属于先前提交，不计作本次 timing 入口重新执行。
两次运行间 438 个 rtl/baseline 文件的字节相同，各自源码与账本身份分别保留。

最新编译日志保留 60 条 `USVS-ACWCFC` 警告，涉及 always_comb 中嵌套包函数调用的敏感列表按函数参数计算；无编译错误。动态结果不授予综合/时序资格。
实际 HUB/统计树/HDMA/CDC 等待、64 Tile 系统、综合/时序/PPA 仍未验证；缺失环境参数继续产生未定项。
本次只追加证据和更新状态文档，未改模型、RTL、探针或冻结输入；继续使用 cycle-model-v2 账本。

## Rev4 同级周期性能模型（2026-12-23）

模型与接口说明见 [CYCLE_MODEL.md](CYCLE_MODEL.md)。当前输入账本为
[`cycle-model-v2/inputs.json`](../validation/cycle-model-v2/inputs.json)：499 个源码/契约文件和 4 个冻结向量文件。
初始周期账本 v1、激活账本和迁移证据均保留。rtl/ 与 baseline/ 内的已有文件未因本轮周期模型建设而改动。
新增的是性能模型、testbench 探针/微测试、分析工具及启动流程。

| 检查 | 本轮状态与边界 |
|---|---|
| 本地模型、生成一致性、冻结清单 | 11 项检查全部通过；58 个 unittest 方法中 Windows 通过 49 个、跳过 9 个平台测试 |
| 原生 Linux tcsh 启动器 | 9 个方法全部通过；使用 fake runner 检查启动、锁、失败传播及日志收集，不是 VCS 仿真 |
| 静态语法/展开 | pyslang 12.2.0，40 文件，0 错误、536 条其他诊断保留 |
| 结构 | YACC 8 mul / 16 add / 2 banks；ACT 24 mul / 12 add / 8 div / 4 sigmoid / 8 tanh，无新增阵列 |
| Verilator 端口微测试 | 36 个完整事务；包括两种共享加法请求、连续请求和响应背压；严格核对延迟、最小请求间隔及覆盖 |
| Verilator 完整 Tile 时序采集 | 六组全部通过：端口、Tile 0/1/63、完整 Tile ACT、STEP 全矩阵；这是补充测量，不是 VCS 资格 |
| 整体周期模型校准 | **未授予**；STEP 继承近似，外部环境仍需显式配置；模型基线相同不等于 RTL 校准 |
| VCS 动态验收 | **未执行**；新的 `timing` 入口已实现，需在服务器实际测量 |
| 64 Tile、综合/时序、真实 HUB/HDMA/CDC 延迟 | 未执行或未实现，不从单 Tile 测量外推 |

本地模型/静态原始记录见 [model-static](../validation/cycle-model-v2/evidence/model-static)，
Linux 启动器记录见 [tcsh-launcher.log](../validation/cycle-model-v2/evidence/tcsh-launcher.log)。
第一次 Linux 测试未设置 REV5_TEST_CSH 而全部跳过的日志另存，不计为通过。

基线兼容测试覆盖六格式 × 1–4 token × bias 开/关，分别比较默认单 pass 与慢输入/慢信用三 pass。
ACT 测试比较八字完整位模式，包含负零改变路径；自定义配置的连续输入/排空/切换由已有 ACT 证据和完整 Tile 刺激补充。
向量模型测试覆盖独立/融合 Norm、ADD、beta、残差导出、全部四路 dtype 组合，局部元素数 1/7/8/9/31/32/33 和容量边界 5120。

三个 Tile 的 1191 个数值场景，bank 读/写、共享加/乘、参数请求次数均与模型一致。
其中 594 个 period=1 场景的逐请求边沿、事件入队、物理上行及租约边沿均精确匹配。
重现工具为 [check_vector_schedule.py](../validation/cycle-model-v2/evidence/check_vector_schedule.py)，
结果为 [Tile 0](../validation/cycle-model-v2/evidence/vector-schedule-tile0.json)、
[Tile 1](../validation/cycle-model-v2/evidence/vector-schedule-tile1.json)、
[Tile 63](../validation/cycle-model-v2/evidence/vector-schedule-tile63.json)。

对照环境是 row_delay=2、coef_delay_mean/scale=39、main_ready_delay=0、release_delay=2；
这些是现有 testbench 驱动边沿（统计后的 delay(37) 另含发送边沿），不是芯片 HUB 延迟。
慢信用场景的测试台按全局 cycle%19 返回，和模型“收到后至少等待 period 拍”的策略不同；
显式停信用 500 拍的三个场景亦单独排除于周期一致性断言，但请求次数仍核对。
它们均在真实 RTL 数值回归中执行，不能通过统一偏移变成模型精度 PASS。

### 端口延迟的当前证据

以下均以请求接受为 E0，visible 是 post/NBA 后，consume 是 pre 采样。

| 端口 | visible | 最早 consume | 最小相邻请求间隔 |
|---|---:|---:|---:|
| bank 写 | E0 | E1 | 2 |
| bank 读 | E2 | E3 | 4 |
| 共享乘法 | E4 | E5 | 6 |
| 共享加法 | E7 | E8 | 9 |
| 单个参数字 | E4 | E5 | 6 |

ACT 24/64 级分别对应 E23/E63 可见，四 lane、II=1。本轮完整 Tile 采集分别观察到 36/180 个事务，均严格匹配。继承 STEP 的常量包括
PE 接受→commit 可见 35 拍、同组重接受间隔 36、RRAM 请求→控制器采样返回 3、
STEP staging/hbank 请求到下游消费为 2（pre→pre 实测）、YACC 行 22、standalone DRAIN beat 间隔 7。
这些组件约定不构成完整 STEP 事务的校准；输入装载边沿和 standalone DRAIN 同 bank 仲裁的近似继续保留。

向量 compute_done 采用最终结果 bank 写响应被控制器消费的边沿；同一写入的数据可见边沿单独在事件中报告。

### 完整 STEP 和证据绑定

STEP 的 24 个场景、9818 个输入 flit、877 个输出 phit、48 个 phase 全部通过 Rev4/Rev5 RTL shadow 对照。
本轮逐事务探针另观察到：

| STEP 采样边界 | 事务数 | 边沿差 |
|---|---:|---:|
| memory_issue(pre) → memory_return(pre) | 108600 | 固定 3 |
| memory_issue(pre) → memory_consume(pre) | 108600 | 4..27，随排队/消费背压变化 |
| pe_accept(pre) → pe_commit_visible(post) | 103680 | 固定 35 |
| staging_request(pre) → staging_consume(pre) | 6080 | 固定 2 |
| hbank_request(pre) → hbank_consume(pre) | 2736 | 固定 2 |
| act_accept(pre) → act_consume(pre) | 864 | 固定 24；另一个探针测得 post E23 可见 |

STEP SRAM 的这项结果只测请求和消费边沿，不等同于向量 bank wrapper 的 E2 可见/E3 消费边界。
[STEP 诊断](../validation/cycle-model-v2/evidence/step-diagnostic.json) 保留每个 phase 的“首个 memory_issue → 最后 memory_consume”跨度。
RTL 实测减自主性能模型得到的差值为 0、4、5、13、45、324 拍，未拟合统一偏移。
**这不是同一输入序列下的模型误差测试**：模型没有重放 testbench 的原始 CMD/X/H/credit 边沿，差异包含驱动时序和继承的控制近似。
整段 finish/DRAIN 不据此授予校准。可通过同目录 `inspect_step_trace.py` 重现诊断。

总记录见 [qualification.json](../validation/cycle-model-v2/evidence/qualification.json)。
原始完整采集及日志保存在 `results/cycle-timing-20261223-v1-capture`；
当前分析结果位于 `results/cycle-timing-20261223-v2-analysis`。
本轮采集使用初始周期账本 v1 的本地 Products 快照，之后 v2 修正 V_BEGIN=0 的分析归类并加强微测试间隔/覆盖检查。
重分析已严格核对所有 RTL/baseline/探针字节与 CSV 哈希，再绑定当前 499 个输入源码；没有为了分析器改动重新执行模拟器。
这两个 manifest 分别保留采集和分析来源，不能将重分析计作新的 VCS/Verilator 仿真。

使用本机这批组件证据生成模型报告：

```text
python -B scripts/profile_cycles.py --environment rev4_compat --evidence results/cycle-timing-20261223-v2-analysis/manifest.json
```

接口会核对完整源码清单及哈希，并附加组件证据；整体 calibration 仍为 not_calibrated。
示例预算扫描与未定项报告保存在 `results/cycle-profile-v2`，不是硬件外部延迟的测量值。

### 获取尚未确定的周期

服务器同步并提交本次源码后，从 Rev5 目录运行 `csh -f scripts/launch_vcs.csh timing`，
通过 `csh -f scripts/launch_vcs.csh status` 查询。源码与 I/O 均放服务器本地 Products。
回传该次日志目录的 CSV、配置/manifest、source-commit、编译/运行日志、退出码和 latency JSON；
仅有 PASS 文本、空 trace、缺事件或超时均不足以通过。

HUB/统计树/HDMA 等待用环境 JSON 的预算做扫描。实际实现后分别测量 STAT 最末 phit→COEF、
MAIN_READY→首个残差及 DONE→RELEASE；跨时钟域到达时间统一换算为 Tile 采样边沿。
不指定相关输入时，报告保留未定项及局部时间线，受影响的绝对完成时刻为 null。


## 固定 ROM 激活改造（2026-12-23）

契约为 [ACT-FIXED-ROM-1](ACTIVATION.md)。本轮独立证据保存在
[`validation/activation-v1/evidence`](../validation/activation-v1/evidence)，
新输入账本为 [`inputs.json`](../validation/activation-v1/inputs.json)。
迁移前 `results/verification.json` 及其 manifest 是历史记录，未重写。

| 资格 | 本轮状态 |
|---|---|
| 独立模型、生成一致性、固定 ROM | PASS；38 个 unittest 方法中 30 个通过，Windows 跳过 8 个平台相关方法；这 8 个原生 tcsh 方法在 Linux 单独全部通过 |
| 静态语法/展开 | pyslang 12.2.0，38 文件，0 错误；503 条其他诊断保留 |
| 结构检查 | ACT 24 mul / 12 add / 8 div / 4 sigmoid / 8 tanh；无 ACT SRAM；YACC 8 mul / 16 add / 2 banks |
| Verilator 补充 ACT 单元 | PASS；151374 个除法结果、65536 个 tanh 编码、3958 个四 lane ACT 输出事务 |
| Verilator 补充完整 Tile 激活 | PASS；最终源码六组 CTRL/GU/ACT/HUP/D/Y、双 CTX 与控制错误检查通过 |
| Verilator 原 vector | PASS；Tile 0/1/63 分别检查 13173/12887/12371 phit，共 1191 数值 + 7 故障情景 |
| Rev4 全 Tile 逐周期对照 | PASS（Verilator 补充）；六格式 × 1–4 token 共 24 组，9818 flit / 877 phit / 48 phase，逐周期无差异 |
| VCS 单 Tile 动态验收 | **待用户手动执行**；接口、testbench、冻结刺激及完整回归入口已准备 |
| 64 Tile 系统 RTL、综合面积/时序 | 未执行，不从逻辑实例数推定 |

ACT 刺激共 20 组配置（四预设及 16 非预设）、5120 个四 lane 事务；
其中 1162 个在中途复位时被取消，剩余 3958 个逐位/逐周期检查。
另有 12 个除法在途事务被复位取消。覆盖连续输入、气泡、逐事务权重、
偏置、负/零 alpha、负零 beta/offset、非 BF16 限幅、极小 beta、特殊值和次正规数。
每个旧路径输出检查 24 周期，每个其他参数输出检查 64 周期；除法检查 29 周期。
所有 65536 个 BF16 分子分别除以 beta=4/25，并增加 20000 个完整 FP32 随机对、
特殊值组合及精确舍入中点/上下溢边界。期望值使用独立精确有理数计算，不读 DUT ROM。

完整 Tile 刺激包括 SwiGLU、OAI、SiTU、clamp10、自定义参数及再次 SiTU，
CTX 按 0/1 交替；发送 3858 flit，逐拍检查 348 个上行 phit 和 12 次 phase 完成。
非零 GU bias 独立给出 ACT 输入，矩阵权重设零；这验证真实控制/数据路径，
不替代原完整矩阵 STEP 对照。控制探针覆盖 7 种非法参数、两个 CTX 的忙时写保护、
reset 清空及未新增装表寄存器。

### 相对全 FP32 非线性参考的误差

完整 20 组明细见 [precision.json](../validation/activation-v1/evidence/model-static/precision.json)。每组固定种子采样 2048 次，
gate∈[-32,32]、up∈[-40,40]、weight∈[-2,2]、bias=0；两边 GU 和最终输出均 BF16 RNE，
仅非线性输入是否先舍入 BF16 不同。它不是全域误差上界或模型准确率报告。

| 配置 | BF16 输出不同次数 / 2048 | 最大绝对误差 | 最大相邻编码距离 | 最大非零参考相对误差 |
|---|---:|---:|---:|---:|
| clamp10 | 0 | 0 | 0 | 0 |
| SwiGLU | 0 | 0 | 0 | 0 |
| OAI | 945 | 0.0625 | 30 | 13.70% |
| SiTU | 346 | 1.0 | 1 | 0.78125% |

OAI 的大相对差值包含接近零的小输出；应同时看绝对误差。
SiTU 的最大绝对误差出现在较大输出，不能单用绝对误差判断精度。

### 调度器修复与 VCS 状态

Verilator 5.032 在原 issuer 的“整个 struct 非阻塞写入，随后字段写入”模式下，
出现 D k-block 越过 72 的现象。新的派生 `pe5_sched` 将终止 valid 合入 next-state，
再单次写回，保留原先赋值优先级；完整新 Tile 激活流程因此通过。
冻结 Rev4 没有改动，原全 Tile shadow 的正式动态资格仍须在 VCS 上确认；本轮最终源码的 Verilator 全矩阵对照已通过。
修复前的失败尝试一并保留，不计作 PASS；最终源码的冒烟和完整矩阵逐周期对照均通过，完整结果见 `evidence/verilator-step-full`。

远端入口仍为 `csh -f scripts/launch_vcs.csh`；`all` 已扩展为 ACT 单元、
完整 Tile 激活、三个 vector Tile 和 STEP shadow 六组。
只有本轮真实 VCS 退出码、全部 PASS 标志及 manifest 一致，才更新动态验收资格。
VCS 仿真由用户在服务器手动执行。远端启动器只快照已提交的 Git HEAD；运行前同步包含本次改动的提交。

## 迁移前的模型/静态记录（历史范围）

执行环境：Windows、本地 Python 3.13 / NumPy、pyslang 12.2.0。权威运行记录为 `results/verification.json`，包含执行命令和当前实现源文件 SHA256；各项日志单独保存。

### 已完成

- 19 个 Python unittest 方法通过。其中数值矩阵包含 8 个 D × 3 个 opcode × 8 种三路 dtype 组合；独立标量参考逐 primitive FP32 舍入，与功能模型按 bit 比较。另覆盖独立 Norm、常量/近常量、subnormal、数值错误、参数边界和释放/复位。
- D 覆盖 1、63、65、128、512、1536、7168、8192；包括空 Tile、非8倍数尾部和参数跨128B字边界。容量边界验证到 D=327680，越界拒绝。
- HUB模型检查64来源重排、重复统计、错误stage/epoch、空Tile零统计、全局溢出；物理phit编解码和64来源协议重放通过。它们不是64Tile RTL仿真。
- HDMA模型检查外层布局、长度/地址/容量、MAIN_READY残差栅栏、部分输出禁止成功完成、坏描述符顺序、doorbell、phase环绕、EGR消费前禁止复用槽位及reset。
- 冻结424个依赖文件和原42个扩展/结果文件哈希检查通过。源路径存在时同时核对源文件，未对原 Rev4 或旧原型写入。
- 32个RTL/testbench文件语法与展开检查0错误；保留警告/提示日志，不把静态检查当作综合或仿真。
- 展开 `tile_ffn_v5.yacc_u`，确认8个FP32乘法器、16个FP32加法器、2个SRAM实例；Norm/link/param模块没有额外浮点阵列。

### 已准备但未执行的动态验收

`tools/gen_vectors.py` 为 Tile 0、1、63 生成 **1191个数值情景 + 7个故障情景**；每个情景只实例化一个真实Tile，其余Tile的统计用于生成全局系数。文件覆盖四路dtype的全部16种组合。testbench检查每个上行phit、独占权切换、流水排空、输出信用耗尽、系数延迟、错epoch/身份、无信用发送、参数越界、非有限输入、提前release和运算中reset。

`tb_step_v5` 使用原全矩阵回归，并并列实例化原Rev4，比较同一输入下每个周期的up_valid、sync、err及有效payload/sideband。运行入口：

```sh
python scripts/run_vcs.py --suite all --step-suite full
```

**当前状态仍为“未完成动态验证”**：本机无VCS，runner记录not_run。Icarus补充尝试在冻结Rev4的package常量数组语法处停止，因此也没有成功的动态RTL结果。没有编辑原源码以适配该工具，没有将生成的测试情景计为已通过RTL测试。

### 尚不能宣称的结论

- STEP输出及周期不变：已有对照bench，待VCS通过。
- 新控制器在所有背压/复位组合下正确：有模型检查和RTL刺激，动态验收待完成。
- 全局64Tile统计树、HUB除法/开方和HDMA已完成芯片RTL：本阶段仅模型。
- 实际模型准确率、GPU RMSNorm bit一致、芯片频率/吞吐/面积/加速比：本阶段没有相应证据。

该历史向量路径的 finite 数值契约允许subnormal。RTL拒绝非有限输入和非有限中间结果；BF16导出溢出也必须报错并废弃整个操作。不存在用零替代缺失测量或用历史Rev4资格给Rev5自动背书的行为。
