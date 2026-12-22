# Arch_UPGRADE v0.2：双 bank 调度与 RRAM 参数

日期：2026-12-22。本文件区分用户已确认要求、为使原型可执行而采用的保守调度、仍待决策的硬件选择。设计对象是 Rev4 的独立扩展；基础版的 STEP 精度规则继续由旧协议控制。

## 1. 主分支、残差与输出如何安排

每 Tile 使用现有两块 y-bank，记为 A/B，各 640 行 × 8 个 FP32 = 20 KiB。BF16 在 bank 内也提升为 FP32 槽位保存；接口传输则可按 BF16 打包。输入/输出类型各自选择，不要求相同。主分支若来自 MoE，必须先完成包括跨芯片部分和在内的专家输出聚合，再按该模型规定完成分支舍入。

| 阶段 | Bank A | Bank B | GPU 残差与参数 | 完成条件 |
|---|---|---|---|---|
| 预留 | 租用/等待旧消费者释放 | 同时租用 | 尚不接受残差 | STEP、DRAIN、PE 与 RRAM 预取排空；旧 live tensor 无冲突 |
| 主分支装载 | 写入 branch；BF16 先提升到 FP32 | 预留，内容无效 | 不读残差 | 64 Tile 的 MAIN_READY 全部到齐；空 Tile 也应确认 |
| shortcut | 逐行读，原值暂时保留 | 写 `s=R32(branch+residual)` | 每 Tile 最多保留一行 8 元素残差，不能积压整向量 | 所有有效行写回得到确认；SUM_READY |
| LN 扫描 1 | 暂不覆盖 | 读 s，局部求和 | 不需要 γ/β | HUB 收齐各 Tile 统计，计算并广播 μ |
| LN 扫描 2 | 暂不覆盖 | 读 s，求 `(s−μ)²` 的局部和 | 不需要 γ/β | HUB 计算并广播 `a=rsqrt(var+ε)` |
| LN 扫描 3 | 写最终输出 `((s−μ)*a)*γ+β` | 读 s，始终不覆盖 | 从本 Tile RRAM 读取相应 γ/β 字 | 最后一行写回、每 Tile 完成确认 |
| 输出/新残差导出 | 读取输出，按 out_dtype 打包 | 读取 s，按 residual_out_dtype 打包 | 两路输出共用既有 EGR/Host 资源，仲裁计费 | Norm 已完成；输出及残差的最后消费者均完成 |
| 释放 | 释放 | 释放 | 队列可接受下一组 | 对应 operation/token/group/epoch 的引用归零 |

RMSNorm 从“shortcut”之后仅做平方和、生成输出两次扫描；它不求均值。三扫描规则对应 LayerNorm。shortcut 本身的读 A/写 B 是额外阶段，不包含在 LayerNorm 的三次扫描内。

```mermaid
flowchart LR
  M[聚合后的主分支] --> R[规定的分支舍入]
  R --> A[Bank A]
  GPU[GPU 残差 BF16/FP32] --> FIFO[一行残差 FIFO]
  A --> ADD[FP32 Add]
  FIFO --> ADD
  ADD --> B[Bank B: FP32 s]
  B --> ST[统计扫描与 HUB 系数]
  ST --> OUT[最终仿射计算]
  B --> OUT
  P[本地 RRAM γ/β] --> OUT
  OUT --> AOUT[Bank A: 最终输出]
  B --> RO[按需转换并导出新残差]
```

三个重要变体：

- **独立 ADD：** A+流式残差→B。输出 BF16 时，B 可以存 BF16 舍入后再提升的值；它不能再冒充未舍入的融合 Norm 输入。
- **独立 Norm：** 输入在 A，统计均读 A，最终输出写 B。无需残差 FIFO。
- **ADD 后接 Norm、要求保持融合精度：** ADD 必须输出 FP32 并保持 B，Norm 读取 B 并写 A。跨 opcode 的 resident-handle 交接仍需接入；当前功能模型用一次融合调用实现，不能靠 SRAM 中遗留数据隐式串联。

在融合 Norm 中，B 内 s 始终保留 FP32；导出 BF16(s) 不写回 B。分支 BF16 舍入、加法 FP32 舍入、最终 Norm 输出舍入是三个不同边界。

## 2. 容量、地址与有限暂存

令 `w=ceil(D/64)`，Tile t 的有效元素数为 `n_t=max(0,min(w,D−t*w))`，本地第 j 个元素对应全局 `t*w+j`。槽位地址为 `base_row+floor(j/8)`，lane 为 `j mod 8`。本原型 base_row=0；不支持任意交错布局。

必须满足 `ceil(w/8) ≤ 640`；数学上本布局最多容纳 D=327680，但这不是已验证模型范围或 STEP 支持范围。每个归一化 token/group 都有自己的 D、有效掩码、统计、参数 ID 和 epoch。D 不含 padding。空 Tile 贡献 0，并发送就绪/完成确认。

对于 D=7168：每 Tile 有 112 个元素，14 行；每向量 448 B。A、B 的实际有效数据总计 896 B/Tile，但首版保守租用全部两 bank，不将其余字节算作可并发 token 容量。

| 新增/复用数据暂存 | 容量依据 | 当前情况 |
|---|---:|---|
| ADD main-row 寄存器 | 8×FP32=32 B/Tile | RTL 已提供，也用于捕获 A 的读响应 |
| ADD residual-row 寄存器 | 32 B/Tile | RTL 已提供；只接收一行 |
| ADD result-row 寄存器 | 32 B/Tile | RTL 已提供，持有到写请求被接收 |
| bank portal 响应寄存器 | 32 B/Tile | RTL 已提供，响应被接收前不得覆盖 |
| RRAM reader 返回寄存器 | 128 B/Tile | RTL 已提供；只允许一个未返回读请求 |
| γ、β 当前字暂存 | 最多各 128 B/Tile | Norm 消费者仍需实现；保守预算不与 reader 返回寄存器混用 |
| 局部 FP32 统计、μ、a、行内求和流水 | 至少统计值、2 个系数及运算流水 | 待确定具体算术流水后计数 |
| HUB 单轮统计收集 | 64×4 B=256 B，另加 64-bit 位图与身份 | 待实现；LN 的两轮可串行复用 |

以上是显式数据缓冲项目，不能当作新增面积总和：还要计入浮点流水寄存器、tree FIFO、命令上下文、掩码、信用与 CDC。功能模型使用 NumPy 数组作数学参考，不模拟每个时钟的暂存占用和背压。

## 3. γ/β 在 RRAM 中怎样存与读

增加 **RAW_FP32 参数区**，独立于现有 FFN 权重格式。一个 1024-bit/128 B 字顺序存 32 个 FP32 参数，无 scale 字、无 FP8 压缩。地址单位是 128 B 存储字，而不是字节。每个 Tile 对应的 RRAM 区存其本地有效索引的 γ/β。末字 padding 初始化为零，并用有效元素数屏蔽。

以 D=7168 为例：γ 112×4=448 B，向上取整为 4×128=512 B；β 同样为 512 B。一个 LayerNorm 参数组需要 1 KiB/Tile、64 KiB/64 Tile；RMSNorm 仅 γ，需要 32 KiB/64 Tile。参数布局应记录 layer/norm_site/D/dtype/version、每 Tile 的 γ/β 起始字与参数区边界，并与 FFN 权重布局合并检查容量。原型的 4096 字参数分区只是测试配置，不代表芯片额外拥有免费 RRAM。

运行流程：初始化 PGM 写参数 → 操作头引用参数版本 → 排空 GU/D 预取并获得 RRAM lease → 读取本地 128 B 字 → 暂存有效 γ/β → 仿射阶段使用。不能把 γ/β 送入原 FP8/scale 解码器，也不能把管理 SPI READ 当作算子数据通路。

`pe4_param_reader` 接受绝对起始字、有效元素数、允许的参数区上下界；检查范围与 21-bit 地址上限，空 Tile 不发读。返回携带 count/offset/last，并在 out_ready=0 时保持。上游 arbiter 必须一直保持 RRAM lease，直到 busy=0；物理 RRAM 编程期间不允许计算读取。该 arbiter、版本失效与 PGM 扩展仍需接入。

## 4. type 扩展的工作草案

旧 type 位宽保持，下行保留 type=6/7、上行保留 type=3 用作扩展。编码尚未冻结；不能直接发给旧树节点。

| 方向/type 草案 | subtype 语义 | 用途 |
|---|---|---|
| 下行 6 VEC_CTRL | BEGIN / PARAM_REF / COEF / RELEASE | 命令、参数地址、μ/a、生命周期 |
| 下行 7 VEC_DATA | MAIN / RESIDUAL | 主分支与 GPU 残差，BF16/FP32 |
| 上行 3 VEC | STAT | 局部 sum 或 centered-square/square sum，FP32 |
| 上行 3 VEC | RESULT / RESIDUAL | 最终输出与新残差；各自带 dtype |
| 上行 3 VEC | ACK / ERROR | MAIN_READY、阶段完成、错误与资源状态 |

所有消息需能关联 operation/token/group/stage/tile/epoch、offset 和 valid_count；可以用上下文引用压缩，不能省略关联语义。接收端需检查重复 STAT、缺包、错误阶段、越界 offset 和旧 epoch。独立 DATA/CTRL 使用不同信用或保留控制消息资源，避免输出拥塞阻塞完成归约所需的 COEF。具体 FIFO 深度、超时、重试与线上位布局属于待决项。

## 5. 生命周期与错误收敛

本版为“一个 token/group 独占两 bank”，不是细粒度并发调度。禁止在 A/B 的输出仍被消费时开始新操作。若残差要跨层保留而下一操作又要使用 A/B，必须先完成残差导出或实现经过容量验证的 handle 迁移；不允许凭空增加第三块 bank。当前 Host 输入/输出闭环可以导出后重新输入，片内连续算子零拷贝仍待集成。

双 bank 原型仅在旧 V 位清空、commit/drain/读写管线空闲、外部 PE 资源已释放时授予 lease。请求端保持 lock_req 直到最后响应被接收；释放时若有未返回读取或未消费响应，grant 继续保留。复位清除 owner/valid/epoch，不要求清 SRAM。异常后部分写入内容不得发布为 READY；取消操作要排空在途事务再回收资源。

专家聚合完成不仅是软件布尔值：最终集成必须由真实生产者的完成事件证明，并覆盖本芯片和跨芯片部分和。本功能模型用 aggregated 检查这个前置条件，未实现专家/网络合并硬件。

## 6. 保留给下一次决策的事项

1. HUB rsqrt 的具体 IP/算法、精度、延迟和特殊值策略；FP32 reduction 树与是否允许 FMA；除以 D 用除法或倒数乘法。功能参考现用 FP32 除法：D=7168、输入全为 100 时，舍入后的 FP32 倒数乘法会产生 μ≈100.0000076，LN 输出误差约 0.00763，不能直接等同于除法。
2. 128 B 向量操作头预算的实际字段/位布局、能力位、EGR 错误码，以及 type/subtype 编码。
3. γ/β 参数区与完整模型权重的统一布局、RRAM 读口仲裁和每层参数版本。
4. 向量运算是否时分复用现有加乘单元。本次 ADD 原型实例化 8 路已有 pe3_add 单元，实现上复用的是单元设计，**没有完成与 YADD 的物理算术资源共享**；共享需要 mux/调度和重新验证。
5. 整体双 bank 独占是否升级为区间租用、驻留输出交接与多 token 并发，以及所需 FIFO 深度。
6. NaN/Inf/subnormal/溢出与异常响应。当前功能模型仅接受有限输入，非有限统计/输出会报错；不是最终 IEEE 全域契约。

这些选择未阻止本轮已确认数据流的功能建模与 Rev4 接口改造，但会决定完整 RTL、性能模型和 PPA。当前不填入猜测的 latency、面积或吞吐。
