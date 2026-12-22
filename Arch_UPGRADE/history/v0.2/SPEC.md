# Arch_UPGRADE — 向量运算与分布式归一化扩展 v0.2

日期：2026-12-22。v0.2 纳入本轮八点要求，并在本目录建立 Rev4 隔离改造。v0.1 保存在 history/v0.1；本版没有继承旧架构的性能或数值资格。

## 1. 范围与决定状态

| 项目 | 决定 | 状态 |
|---|---|---|
| 架构名称 | Arch_UPGRADE | 用户确定 |
| ING 0x01 | STEP，保留原有 FFN/MoE 语义 | 基础协议 |
| ING 0x02 | RMSNORM | 用户确定 |
| ING 0x03 | LayerNorm | 用户确定 |
| ING 0x04 | ADD，包括逐元素 shortcut | 用户确定 |
| Add+Norm 融合 | 0x02/0x03 的 FUSE_ADD 模式；可返回 BF16 残差副本 | 本次建议 |
| 数据路径 | Tile 本地向量计算，HUB 共享归约与 rsqrt | 本次建议 |
| 内部精度 | FP32；输入输出 BF16/FP32 可选，官方对照必须匹配边界 | 用户确定 |
| LayerNorm 初版 | 求均值、中心化平方和、输出，共三次扫描 | 用户确定 |
| 残差路径 | 主分支完整写 A → GPU 残差逐行进入 → 加法结果写 B | 用户确定 |
| 参数位置 | γ/β 持久存于 RRAM，按分片供各 Tile 使用 | 用户确定 |
| 聚合顺序 | 专家输出聚合完成 → 规定分支舍入 → shortcut | 用户确定 |
| 改造对象 | Rev4，独立副本和新增模块 | 用户确定 |
| 状态 | 功能模型、bank/ADD/参数读取 RTL 原型；整芯片 Norm 尚未接通 | 实现边界 |

本次建立独立规格；不覆盖原 STEP 快照或官方数值资格。两个新 Norm 操作均指定归一化轴长度 D；不得把所有模型的 Norm 误设为 7168 维。FP8 不作为本版 Norm/ADD 的直接输入格式。

## 2. 推荐模块结构

```mermaid
flowchart TD
  A[ING 解码与版本检查] --> B[HUB 向量调度与缓冲管理]
  B --> C[向量/参数装载与分片]
  C --> D[Tile y-bank 与操作数 FIFO]
  D --> E[Tile FP32 加乘/转换/局部归约]
  E --> F[上行统计包]
  F --> G["HUB：归约、乘 1/D、rsqrt"]
  G --> H[系数广播]
  H --> E
  E --> I[输出或残差工作区]
  I --> J[驻留消费者或 EGR DMA]
```

| 模块 | 复用部分 | 必须追加的内容 |
|---|---|---|
| ING/HDMA opcode dispatcher | 原 64 B 描述符、DMA、门铃 | 0x02..0x04 接受规则、能力检查、按 opcode 选择解析器 |
| HUB vector sequencer | 原上下文和调度基础 | ADD/Norm 阶段状态机、全局依赖、token/group/operation 标识 |
| vector load/store & scatter/gather | 原 HDMA 与树传输 | BF16/FP32 主分支与流式残差、分片写入、输出重排 |
| Tile bank access arbiter | y-bank 两个 1R1W 端口组 | 通用地址生成、读改写、别名检查，与 D commit/DRAIN 仲裁 |
| Tile vector arithmetic | FP32 加法、乘法、转换单元 | 第二操作数 mux、减法符号路径、x*x、缩放/仿射、舍入旁路 |
| Tile local reducer | 可时分复用 FP32 加法器 | 跨列/跨行归约、部分累加器、尾元素掩码 |
| Tile RRAM 参数读取及暂存 | 原 1024-bit RRAM 读口 | RAW_FP32 γ/β 参数区、地址/版本/尾掩码、与 MAC 读口仲裁；小型有界暂存 |
| HUB statistics collector | 原上行接收可复用 | 按 op/token/group 收集、64 位接收掩码、重复/缺包处理 |
| HUB scalar arithmetic | 新增 | 固定顺序 FP32 归约、乘 1/D、加 ε、rsqrt；无需通用 pow |
| 系数广播与全局 barrier | 原下行广播 | μ/a 载入、READY/DONE、统一阶段推进 |
| resident tensor manager | 原 bank owner/V 位为基础 | 张量句柄、epoch、就绪范围、引用计数、最后消费者释放 |
| 驱动/固件/编译器支持 | 原提交与完成框架 | 能力协商、参数缓存、操作打包、错误和资源诊断 |

平方复用 FP32 乘法器。除以 D 的功能参考采用 FP32 除法；硬件可以评估倒数乘法，但不能默认数值等价。本次发现 D=7168、常量输入 100 时，预先舍入 FP32(1/D) 再乘会使 μ 偏离 100，放大成约 0.00763 的非零 LayerNorm 输出。是否用除法、修正倒数或其他实现仍待决策。归一化只需每个向量一个逆标准差，初版建议在 HUB 配置共享 rsqrt；现有 YADD 是逐列累加，不自动提供横向求和。

复用现有 HDMA/AXI→HUB 通路；不要求为每个 Tile 新增 AXI 主端口。新增 CSR 的地址空间与中断分配仍需冻结。若算术单元放在 core_clk，则它与 Tile 同域；HDMA/sys_clk 命令和数据仍须经过合法 CDC。

## 3. ING 与操作头

外层 ING 保持 64 B，opcode 保持 byte 0x25。0x01 继续使用原 32 B STEP header 和 records；0x02..0x04 的 in_addr 指向独立的版本化向量操作头，建议按 64 B 对齐、初版预留 128 B。128 B 为布局预算，位宽/偏移及扩展描述表尚未冻结，不能直接作为驱动 ABI 使用。

新模式位放在操作头，不占用旧 ING flags 的保留位。共用 step_id、queue_epoch、user_tag、phase、out_addr/out_cap 与 39-bit Host 地址限制；地址与长度求和须检查溢出。旧硬件仍会拒绝新 opcode，驱动须先查询 capability/version，不能用软件表更新代替硬件实现。

操作头/张量表至少需要：

| 字段组 | 必须表达的信息 |
|---|---|
| 身份 | magic、版本、header_len、opcode、step/op ID、上下文版本 |
| 几何 | vector_count、归一化 D、分组/行步长、Tile 分片计划、有效元素数 |
| 两路输入 | HOST_INLINE 或 TILE_RESIDENT；dtype、offset/handle、stride、有效范围 |
| 输出 | HOST 或 TILE_RESIDENT；dtype、容量、布局；可选残差输出位置 |
| 参数 | γ/β 开关、FP32 参数来源、parameter_id、版本、ε、预配置 1/D |
| 模式 | FUSE_ADD、RETURN_RESIDUAL、KEEP_RESIDENT、允许的输入/输出别名 |
| 依赖 | producer handle、epoch、完整输出/跨芯片合并已完成标记 |
| 校验 | 精确有效 payload 长度、对齐填充规则、资源需求与范围检查 |

首版支持连续向量；任意 stride 或未实现组合在提交时拒绝。操作头通过 parameter_id/version 与各 Tile 的 RRAM 参数地址引用 γ/β，不在每 token 的 GPU 输入中附带参数。初始化沿用 PGM 管理流程并增加 RAW_FP32 区域描述，不额外占用计算 opcode。跨芯片专家部分和必须先在已定义的上游完成完整聚合，不能直接作为本版 Norm 输入。

旧 EGR 的每描述符一个完成、按 ING 顺序、所有 Host 写完成后发布等规则保留。新向量操作需要明确定义 visit_kind/类型识别和错误 detail；可通过 ING 序号及 user_tag 关联操作，不必扩展 EGR 长度。resident-only 成功完成可为 total_bytes=0，status=OK，且含义是所有 Tile 写入已提交、消费者可访问；这项扩展必须有能力版本。拒绝不产生部分可见张量。

## 4. 数值契约与数据流

R32(v) 表示规定 FP32 运算后的舍入；BF16 输出采用 RNE。下式描述计算意图，逐项 reduction tree、FMA 是否允许、rsqrt 误差界及异常数策略必须在算术规格中冻结。ε 来自对应模型上下文；DeepSeek 官方示例使用 1e-6，不能套用其他库的默认值。

### 4.1 ADD / shortcut

`s_i = R32(FP32(a_i) + FP32(b_i))`，然后按 out_dtype 输出 BF16 或 FP32。

shortcut 是 ADD 的数据依赖与残差保存用途，不是额外数学运算。独立 ADD 不隐含执行 Norm。若与随后 Norm 分成两个操作，必须将 FP32 s 保持驻留并由下一操作作为 FP32 输入消费，才能避免多一次 BF16 舍入。

### 4.2 RMSNORM

每 Tile 求 `q_t = sum_i x_i*x_i`；HUB 固定顺序合并 `q = sum_t q_t`，计算 `a = rsqrt(q/D+epsilon)` 并广播。Tile 再扫描原向量，依规定顺序计算 `(x_i*a)*gamma_i`，最终转换输出精度。功能参考逐步使用 FP32，除以 D 不替换成预先舍入的倒数乘法。

两次本地扫描、一次全局统计归约。不能对各 Tile 的分片独立归一化，也不能把 padding 当作有效元素计入 D。

### 4.3 LayerNorm

1. Tile 计算局部和；HUB 合并并求 `mu = sum(x)/D`，广播 mu。
2. Tile 扫描 `sum((x-mu)^2)`；HUB 合并得到方差 `var = sum((x-mu)^2)/D`，计算并广播 `a = rsqrt(var+epsilon)`。
3. Tile 输出 `((x_i-mu)*a)*gamma_i + beta_i`，最后转换精度。

方差使用 D，不使用 D-1。初版采用中心化方差的三次扫描，避免直接 `E[x^2]-E[x]^2` 的消减风险；Welford 是后续可评估优化。具体归约和除法实现仍不自动等价于 GPU kernel 的浮点顺序。

LayerNorm 的 affine beta 开关独立于 Linear 的 bias=false。关闭 Linear bias 不代表关闭 LayerNorm beta。

### 4.4 FUSE_ADD

0x02/0x03 可先执行两路 FP32 Add，将 FP32 s 作为本次 Norm 输入。RETURN_RESIDUAL 另行输出 BF16(s)，不覆盖 FP32 工作向量。ADD 不接受再次 FUSE_ADD 的歧义组合。

DeepSeek 官方对照路径要求：分支输出达到其 BF16 接口边界 → 提升至 FP32 与 BF16 残差相加 → 用未 BF16 舍入的 s 归一化 → 乘 FP32 γ → BF16 输出。MoE 的 FP32 聚合结果不能未经规定分支舍入就直接取代 BF16 分支输入。

不得将 residual 预填 y-bank 后逐个累加专家，宣称等价于官方 Add。先完成专家聚合，再执行规定的分支转换和 residual Add。多芯片 EP 必须在求平方/方差前合并同一元素的芯片部分和；sum_c(y_c^2) 不等于 (sum_c y_c)^2。

## 5. 64-Tile 映射与缓冲

示例：B=1、D=7168，均匀映射每 Tile 112 个有效元素。每个 FP32 向量分片为 448 B，正好 14 行（每行 8 个 FP32）。一个 FP32 γ 分片 448 B；LayerNorm β 分片再需 448 B。这个示例只是几何字节计算，不是新增面积或时延评估。

采用固定双 bank 调度：A 放已完成分支舍入的主分支；残差只进入一行 FIFO；A+残差的 FP32 和写 B。融合 Norm 前两次统计读取 B，最终输出读取 B 并写 A；B 保留为新残差，按需读出转换。独立 Norm 为 A→B，独立 ADD 为 A+流式残差→B。BF16 数据在 bank 内仍以提升后的 32-bit 槽存放，不能据此把容量翻倍。完整生命周期和容量公式见 [BANK_SCHEDULE.md](BANK_SCHEDULE.md)。

每 bank 为 20 KiB/256-bit/1R1W；两个 bank 原本用于计算/输出交叠，不能假定有一个永久空闲。本版原型整体租用两 bank，一次仅执行一个 token/group 的向量操作，禁止 STEP/DRAIN 与它交叠。之后是否按行/区间并发，留待性能取舍。γ/β 读口带宽也必须计入，不能只按 y-bank 32 B/cycle 估计吞吐。

resident tensor owner 建议状态：FREE → WRITING → READY → READING → RETIRED；身份包含 layer/operation/token/group/dtype/valid-range/epoch。缓冲提前预留到消费者完成，DMA 输出 capture、Norm 扫描与后续消费者完成分别构成释放条件。拒绝旧 epoch 句柄和未完成的生产者，异常必须回收资源。录入多操作链前预检资源，避免队头操作等待只能由队列后方消费者释放的空间。

旧 STEP 依旧保持原输出行为；要让 STEP 结果直接驻留给新 opcode，必须增加显式、版本化的 producer-hold/consumer-release 上下文机制及完成语义，不能只依赖“SRAM 里还有旧数据”。首版可先实现 Host 输入/输出闭环，再打开这一零拷贝链路。

Rev4 pe4_yacc 的 80 列/10 行固定扫描不能直接覆盖本例 112 列。需要以 local_valid_count、stride、bank capacity 驱动地址生成，不能只修改常量而忽略 STEP、DRAIN 和掩码。

γ/β 存在独立、版本化的 RRAM RAW_FP32 参数区域，每 128 B 字装 32 个 FP32 参数，不使用 FP8 权重解码或 scale。编程时按 Tile 的有效索引分片；运行时由 Tile 参数读取器读本地 RRAM，送仿射计算通路。以 D=7168 为例，每 Tile γ、β 各需 4 个字（各 512 B，其中 448 B 有效），两者共 1 KiB/Tile、64 KiB/芯片。这只是单组参数；完整模型的所有参数与 FFN 权重必须在同一容量清单中计费。读取与 GU/D 的 RRAM 请求互斥，先排空预取，再授予参数读口。旧 SPI 管理 READ 不作为逐 token 通路。

## 6. 树网络与同步

新增语义包括 VEC_BEGIN、MAIN_DOWN、RESIDUAL_DOWN、PARAM_REF_DOWN、STAT_UP、COEF_DOWN、RESULT_UP、RESIDUAL_UP、ACK/ERROR、RELEASE。工作草案采用下行 type=6 控制、type=7 数据，上行 type=3 向量扩展，再由 subtype 区分。编码及包头位布局仍待用户决策，不作为冻结 ABI；见 [tree_protocol_draft.json](tree_protocol_draft.json)。PARAM_REF 指向 RRAM 地址，不代表从 GPU 每次发送 γ/β。旧接收端会丢弃保留 type，必须同步更新 HUB、节点合法性检查、Tile 解析器及工具，不能只改 ING。

现有 H_UP/H 是 h 切片与广播，不能把它们隐式解释为残差/统计包。扩展头或上下文必须绑定 op/token/group/stage/source/epoch，处理 tag 回绕和旧包；不能仅按到达顺序判断归约归属。

HUB 用接收位图收齐需要的 Tile；局部值按 Tile ID 固定顺序归约，避免仲裁顺序改变数值。身份至少包括 operation/token/group/stage/epoch。无有效元素的 Tile 发送定义的中性统计量/完成响应，所有 Tile 共同推进阶段。主分支装载要有全局 MAIN_READY barrier，再向 Tile 放行残差数据。原型功能模型采用 8 元素行内成对树、行间顺序累加、HUB 按 Tile ID 成对树；这是可复现参考，不是已冻结的硬件归约顺序。Tile 端统计发送使用有界暂存；额外向量状态机与原 GU/D 仲裁算术单元、bank 和树流量。

RMSNorm 每 Tile 每向量的统计有效数据可为一个 FP32；三扫描 LayerNorm 为两轮各一个 FP32。上述只是算术载荷，实际消息的最小拍、头、填充、sideband、信用和广播消息均须计费。集中归约器还需计算所有并发 token/group 的队列和服务时间。

输出若供下一轮 GU，必须重新形成完整输入的广播/分块量化。112 元素 Tile 分界不总与 32 元素量化块对齐，跨界块需在 HUB 重组或使用明确定义的边界交换；不能各 Tile 随意重置量化块。

## 7. 不应遗漏的实现边界

| 问题 | 要求 |
|---|---|
| 参数和输入类型 | HOST/TILE_RESIDENT、BF16/FP32；FP8 用显式转换，不偷换 X 语义 |
| 算术复用 | 给现有 FP32 单元增加选择器/握手；ADD/Norm 绕过专家专用 w、bias、cast |
| 活跃 token | 统计与 owner 按 token/group 隔离；不同请求不能混加 |
| 数据有效性 | D 必须为正；几何、字节长、掩码、步长和容量一致 |
| 数值异常 | 固定 NaN/Inf、denormal、溢出、epsilon 合法性和 rsqrt 域行为 |
| 原位写 | 已读取后才覆盖；FUSE_ADD 的 FP32 s 与 BF16 residual 生命周期分开 |
| 回压和公平性 | D commit、DRAIN、向量访问、STAT/COEF 控制流量无饥饿和死锁 |
| 多芯片 EP | 先完整合并，再 Norm；基础架构现有 GPU 合并不能被默认为片内完成 |
| 频率/吞吐 | 保留 800 MHz、1 GHz 两档；共享乘法器各次使用、依赖和 22-cycle 旧行控制独立计费 |
| 面积与功耗 | 新缓冲、mul/add 复用 mux、rsqrt、控制状态与布线均需综合；当前无数值 |
| 模型边界 | 新精度情景独立资格；官方格式名称不代表新归一化已数值验证 |

## 8. 实现顺序与验收

1. 冻结向量操作头、能力寄存器、错误码、扩展包布局与 buffer handle。先建立按上述精度规则的独立软件参考。
2. 实现 opcode 解码、Host BF16/FP32 输入/输出和单 Tile ADD；检查两 bank/同 bank/原位/边界/异常。
3. 扩展 64-Tile 分片 ADD 与结果 gather，保持旧 STEP 回归通过。
4. 增加 local reducer、STAT collector、HUB rsqrt 和 COEF 广播，完成 RMSNorm；验证所有归约阶段和异常收敛。
5. 加入 FUSE_ADD/RETURN_RESIDUAL 与驻留链路，验证未舍入 FP32 s 和 BF16 残差副本。
6. 实现三扫描 LayerNorm，再评估 Welford/流水化优化。对接真实 Norm 维度与参数。
7. 扩展周期模型与 RTL 仿真，涵盖端口竞争、网络回压、同步、参数装载和 EP 合并后输入；再做综合/时序/PPA。

验收包括：非法 opcode/版本/长度拒绝、旧 STEP 不回归、64 Tile 覆盖且尾元素不计入 D、跨 token/epoch 不混合、重复/缺失 STAT 可检测、原位安全、bank 不提前释放、FIFO 有界、固定归约顺序、主分支 BF16 边界、FP32 s 保留，以及与独立参考的输出误差和错误状态一致性。LayerNorm 覆盖常量向量、近常量大均值、小方差、大动态范围；输入 NaN/Inf/denormal 按冻结策略验证。

## 9. 待冻结与证据状态

| 项目 | 当前状态 |
|---|---|
| 四个 ING opcode 及名称 | 已确定；见 ing_opcodes.json |
| 算子功能与推荐模块分工 | 本文已定义 |
| 128 B op-header 位宽/偏移与扩展表 | 尚未冻结 |
| 网络 type/subtype 编码、包头、消息计费 | 尚未冻结 |
| 新 CSR、能力位、EGR detail、固件 API | 尚未冻结 |
| FP32 归约树/倒数乘法/rsqrt 误差与特殊值策略 | 尚需独立参考与算术规格 |
| 参数缓存/工作区容量及并发上限 | 原型为独占双 bank、一次一个 token/group；完整模型 RRAM 容量清单待建立 |
| Rev4 功能模型 | 已实现：64 Tile、BF16/FP32、双 bank、三扫描 LN、RRAM 参数、身份/生命周期检查 |
| Rev4 RTL 原型 | 已实现 bank 独占接口、ADD、输入输出转换、RAW_FP32 参数读取；通过语法/展开检查，未进行动态 RTL 仿真 |
| Norm Tile FSM、统计网络、HUB rsqrt、HDMA/驱动接入 | 尚未实现；需要冻结接口和算术选择后继续接通 |
| 周期模型、综合、网站接入 | 本轮未实现；不能报告新硬件性能 |
| 新 latency、throughput、面积、功耗、端到端加速比 | 待建模/验证，不沿用旧结果 |

来源见 [SOURCES.md](SOURCES.md)。

## 10. 本轮要求的追踪

统一 revision=0.2，scope=Arch_UPGRADE/Rev4；source=本轮用户八点要求。

| ID | 确认要求 | 实现证据 | 验证状态 |
|---|---|---|---|
| AU-01 | A 主分支→GPU 残差→B 和 | model/upgrade.py、pe4_vec_add.sv | 功能测试通过；RTL 仅静态检查 |
| AU-02 | BF16/FP32 输入输出 | convert、pe4_vec_codec.sv | 功能模型覆盖混合类型；RTL 未动态仿真 |
| AU-03 | LN 三扫描、独立 token/group、排除 padding | _scan、Identity、BANK_SCHEDULE | 功能测试通过 |
| AU-04 | 聚合后分支舍入、再 shortcut | aggregated 门槛、main_dtype | 功能测试；真实专家生产者握手待接通 |
| AU-05 | 两 bank 调度 | BANK_SCHEDULE、lease 检查 | 功能测试；并发网络调度未实现 |
| AU-06 | 改造 Rev4 | baseline、source_manifest、rtl、derive_yacc | 原文件哈希检查；派生代码可复现 |
| AU-07 | RRAM γ/β、上下行类型扩展 | RramParameters、pe4_param_reader、tree_protocol_draft | RAW_FP32 功能测试；网络编码仅草案 |
| AU-08 | 未决项后续由用户决策 | BANK_SCHEDULE 第 6 节 | 未将草案冒充冻结规范 |
