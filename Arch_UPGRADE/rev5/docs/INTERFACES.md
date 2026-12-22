# Rev5 接入规范 v1

这里冻结的是本研究的 v1 模型/Tile 协议。原产品 Rev4 的固件、树节点和 HDMA 不会自动识别它；真实部署前需要能力协商、固件表项和对应 RTL。原来保留的 down type 6/7、up type 3 仅在 Rev5 启用。

```mermaid
flowchart LR
  GPU[GPU] --> HOST[Host pinned memory]
  HOST --> HDMA[HDMA model: ING opcode dispatch]
  HDMA --> HUB[HUB model: context / credits / 64 statistics slots]
  HUB -->|512b down: type 6 / 7| LINK[pe5_vec_link]
  LINK --> NORM[pe5_norm]
  NORM -->|exclusive lease| YACC[pe5_yacc: existing 8 MUL + 16 ADD]
  YACC <--> BANK[existing A / B SRAM]
  NORM --> PARAM[pe5_param_reader]
  PARAM <--> RRAM[existing local RRAM read port]
  NORM -->|STAT / output / residual / ACK| LINK
  LINK --> BUS[pe5_bus: shared physical up credits]
  BUS -->|128b up: type 3| HUB
  HUB -->|mu / a| LINK
  HUB -->|HD_TAG + offset| HDMA
  HDMA --> HOST
```

## Norm 控制器与共享硬件

`cmd_valid/ready` 接受一个 `pe5_pkg::command_t`，operation/token/group/epoch 和参数引用在整个操作期间保持不变。`lock_req/grant` 控制整 bank、算术和 RRAM 的独占权。`bank_req_* / bank_rsp_*` 提供 256-bit 行事务，`math_req_* / math_rsp_*` 提供一个在途的共享算术事务；请求和返回均保持到握手。`param_start_* / param_out_*` 启动 RAW_FP32 参数字读取。

LayerNorm：获取资源→MAIN→可选 ADD→求和→等待 μ→中心化平方和→等待 a→仿射输出→导出→DONE→RELEASE。RMSNorm 跳过求和/μ 阶段。每次只处理一个 token/group；不做组间统计复用。参数 ID/version 由 HUB 的 `ParameterBinding` 校验，并翻译成每 Tile 地址；Tile 再校验本地范围。Tile 没有独立的参数版本目录，不能自行发现 Host 提供的错误 ID 到地址映射。

## 下行消息

保持原 **512-bit payload + 32-bit sideband**。sideband[2:0] 为 6 (`VEC_CTRL`) 或 7 (`VEC_DATA`)，其余位必须为 0。所有整数小端，FP32 使用 IEEE bit pattern。消息通过 payload 的 Tile index 定址，未命中的 Tile 忽略。

### type 6：BEGIN（64 B）

| 字节偏移 | 字段 |
|---|---|
| 0 / 1 / 2 / 3 | subtype=0 / version=1 / opcode / flags |
| 4 / 8 / 12 / 16 | operation / token / group / epoch，各 u32 |
| 20 | D，u32 |
| 24 / 26 / 27 | local count u16 / Tile index u8 / dtypes u8 |
| 28 / 32 | gamma_base / beta_base，u32，RRAM 128 B 字地址 |
| 36 / 40 | 参数分区 begin / limit，u32，limit 不包含在内 |
| 44 / 48 / 52 / 56 | epsilon FP32 / parameter version / parameter ID / global element offset |
| 60–63 | 保留，0 |

flags：bit0 FUSE_ADD，bit1 RETURN_RESIDUAL，bit2 HAS_BETA，bit3 AGGREGATED；高四位 0。RETURN_RESIDUAL 要求 FUSE_ADD；HAS_BETA 仅 LN；独立 ADD 要求 FUSE_ADD 且禁止 RETURN_RESIDUAL/HAS_BETA。dtypes bit0/1/2/3 分别为 main/residual/output/residual-output，0=FP32、1=BF16。这里的分支 BF16 输入就是完成模型规定分支舍入之后的值。

### type 6：COEF / RELEASE

byte0 subtype=2（COEF）或 3（RELEASE），byte1 version=1；byte4/8/12/16 为 operation/token/group/epoch；byte26 为 Tile index。COEF 的 byte20 是 FP32 coefficient，byte24 是 stage（0=μ，1=a）；其余未用字节发送方置零。只有收到相应 STAT 后才能发送一份 COEF。RELEASE 必须在 DONE 或 ERROR 后，由 HUB 确认消费者已完成时发送。

### type 7：数据行

byte0 subtype=4 MAIN 或 5 RESIDUAL，byte1 version=1，byte2 Tile index，byte3 valid count（1..8）。byte4 operation、byte8 epoch、byte12 local element offset；byte16..47 是行数据（FP32 8×32bit 或 BF16 8×16bit，低位起），byte48..63=0。无效 lane 由 Tile 屏蔽。token/group 通过唯一活动 operation/epoch 上下文引用，不在数据包重复发送。

每 Tile 一行接收窗口。BEGIN ACK 返回第一行信用；每行 SRAM 提交后才返回下一行信用，最后一个 MAIN 行返回 MAIN_READY。HUB 收齐 64 个 MAIN_READY 后才能放行残差 DMA。空 Tile 直接 MAIN_READY，没有数据行。违反信用、重复行、错误 offset/epoch/type 使该操作无效。

## 上行消息与统计网络

保持 **128-bit payload + 24-bit sideband**。sideband：type[1:0]=3，source[8:2]，operation 低8位 tag[16:9]，last[17]，其余=0。默认 source=16+Tile index；HUB 使用显式 source→Tile 映射，不能直接截低6位。

第一 phit：kind u8、version=1 u8、stage u8、valid count u8、operation u32、epoch u32、local offset u32。

| kind | 内容与长度 |
|---|---|
| 8 STAT | header + 1 phit；payload 为 FP32 local statistic、u16 local valid count，其余 0。stage0=sum，stage1=square sum |
| 9 RESULT / 10 RESIDUAL | header + 1 个 BF16 行 phit，或 +2 个 FP32 行 phit |
| 11 ACK | 仅 header；stage 1 BEGIN、2 MAIN_ROW、3 MAIN_READY、4 RES_ROW、6 DONE、7 RELEASE。ROW 的 offset 表示下一行起点 |
| 12 ERROR | 仅 header；stage 1 HEADER、2 PROTOCOL、3 NUMERIC、4 BANK、5 PARAM；整操作失效 |

`ACK_SUM_READY=5` 保留枚举，当前实现不额外发送该 ACK；最后残差行提交后直接启动统计或 ADD 导出。最后残差行没有下一行信用，其完成由后续 STAT/RESULT/DONE 表达。

上行与旧 H/Y/STATUS 共用原 credit counter，packet 不能交错；向量 adapter 保持一个最大48B包。HUB 统计槽为64个FP32，接收位图为64bit，检查源、有效数、阶段、身份、重复。节点只路由，不做浮点求和。收齐后按 Tile 0..63 的相邻成对树（六级）归约，固定顺序不受到达顺序影响。Tile 内部先8元素成对树，再依行序累加，padding 不计入 D。

未来树 RTL 要同时修改：类型合法性、向量包上行仲裁、信用反馈和控制通道保留；现有逐拍无 ready 的下行接口不允许发送方无条件连续灌入行数据。本文的64来源 HUB 协议重放属于模型验证。

## HUB 标量请求/响应

`Collector(identity,D,stage)` 接收 `Statistic(identity,stage,tile,count,value)`，全64收齐后 `coefficient(epsilon)` 返回 FP32，并包装成每 Tile 的 COEF。未来 RTL 应使用同等字段的 ready/valid 请求和响应；latency 可变，Tile 一直停在 WAIT_COEF，不写死除法/开方周期。

记 R32 为 FP32 RNE：

```
mu = R32(S / FP32(D))
v  = R32(Q / FP32(D))
u  = R32(v + epsilon)
r  = R32(sqrt(u))
a  = R32(1.0 / r)
```

LN 的 Q 来自 `R32(R32(x−mu) × R32(x−mu))`；RMS 的 Q 来自 `R32(x×x)`。输出依次计算中心化（仅 LN）、乘 a、乘 γ、可选加 β，各步 FP32 舍入，最后按输出 dtype 舍入。这里明确是**先 FP32 sqrt，再 FP32 除法**；不等同于 GPU rsqrt 或一次舍入的理想倒平方根。没有预先舍入 1/D 后相乘，没有 FMA 合并。

## HDMA 外层和向量头

原 `chip_arch.md §5.2.2/5.2.3` 的 ING/EGR byte map 保持。ING byte0x25 的 1 委派给原 STEP 验证/执行路径，2/3/4 进入下述向量头。外层 flags 仍只有 IRQ bit0。输入和输出 Host 地址按64B对齐、范围小于2^39。第一圈 phase=1，每圈翻转；模型固定16项队列，一次一个活动向量，保留队列背压和 ING 顺序发布 EGR。

`in_addr` 指向128B小端头（v1），main/residual 为相对于 `in_addr` 的偏移：

| 偏移 | 字段 |
|---|---|
| 0 | magic=`VEC5` |
| 4 / 6 | version u16=1 / header bytes u16=128 |
| 8 / 9 / 10 / 11 | opcode / vector flags / dtypes / layer slot |
| 12 / 16 / 20 / 24 | step(operation) / token / group / D，各 u32 |
| 28 / 30 / 31 | logical layer u16 / visit_kind=4 / reserved=0；首版 logical layer=layer slot |
| 32 / 36 | main offset / main bytes |
| 40 / 44 | residual offset / residual bytes（未使用为0） |
| 48 / 52 / 56 / 60 | parameter ID / version / epsilon FP32 / reserved=0 |
| 64 / 68 | output offset=0 / output bytes |
| 72 / 76 | residual output offset / bytes（未使用为0） |
| 80–127 | reserved=0 |

input bytes 必须覆盖有效输入范围；各长度等于 D×该路元素字节数。main offset≥128并64B对齐，residual offset 在 main 结束后的64B边界或之后；两段不重叠。输出的残差段同样按64B对齐且位于 output 之后，全部包含在 out_cap 内。

`Hdma.start()` 向模型 HUB 返回 tag、identity、已解析header，**不返回 Host 地址**；`read()` 仅返回 tag+offset+length，残差 read 必须满足 MAIN_READY 屏障。`write()` 表示对应写事务已经得到完成响应，检查顺序/容量；`finish()` 在两路长度均完整后才发布 EGR。错误完成的 total_bytes=0、数据无效。模型的 tag 是不复用的软件事务句柄，用于暴露旧请求；未来 RTL 必须将句柄映射到原2bit HD_TAG表，并用已绑定的 epoch/operation 保护复用，不可直接把无界句柄当硬件位宽。

EGR 保持32B：step@0、total_bytes@4、queue_epoch@8、user_tag@12、sq_index@16、sq_head@18、logical_layer@20、layer_slot@22、visit_kind@23、status@24、detail@25、phase@31。新增 visit_kind=4 是向量扩展；旧STEP值0..3保留。成功只在全部输出及残差写回完成后；坏描述符和旧epoch的拒绝也排在前序事务后。

硬件后续工作：HDMA opcode 分派、参数表查找、分段搬运和完成栅栏，sys/core CDC 的 async FIFO，原 AXI 错误传播和 PCIe posted-write 顺序，驱动 capability/epoch 管理。当前没有这些芯片 RTL/驱动，也未给出它们的周期或带宽预测。
