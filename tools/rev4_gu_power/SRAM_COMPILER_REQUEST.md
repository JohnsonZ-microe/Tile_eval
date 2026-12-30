# Rev4 单 Tile：foundry SRAM 编译请求

日期：2026-12-29。按用户本次选择，SRAM 和原 RRAM 权重存储均使用 foundry SRAM 做 evaluation。
sigmoid 的四份 ROM 也列为初始化后只读的 SRAM 候选，使原黑盒存储边界都有宏模型来源。
这属于 SRAM 实现/代理评估，所得权重存储功耗不能命名为真实 RRAM 功耗。
本文不修改冻结 RTL，也不表示已完成宏绑定、时序适配或动态验证。

## 1. 原 RTL 的逻辑需求

以下均为“深度（words）× 位宽（bits）”，数量为每个 Tile 的逻辑实例数。
1RW 表示单端口读写互斥；1R1W 表示独立读、写地址，可同周期读写。

| 存储 | 深度 × 位宽 | 数量 | 总逻辑容量 | 宏端口需求 | 写掩码/访问说明 |
|---|---:|---:|---:|---|---|
| X staging | 2 × 512 | 4 | 512 B | 1R1W，同一时钟 | 每次完整写 512 bit；独立 token 阵列 |
| XS staging | 2 × 512 | 4 | 512 B | 1R1W，同一时钟 | 每次完整写 512 bit |
| H data bank | 72 × 1024 | 2 | 18 KiB | 先按 1R1W 保持现有接口 | 写入一个 256-bit lane，读取全部 1024 bit |
| Y accumulator bank | 640 × 256 | 2 | 40 KiB | 先按 1R1W 保持现有接口 | 全字写；不能在本次宏选型时默认为可降成 1RW |
| X/XS 输入 FIFO | 128 × 534 | 1 | 8,544 B | 1W + 异步 1R | 同周期 push/pop；534 = 512 payload + 22 metadata |
| 权重阵列，顶层默认 | 8192 × 1024 | 1 | 1 MiB | 1RW | 初始化写与计算读互斥；不需要计算期写入 |
| sigmoid 查表 | 65536 × 32 | 4 | 1 MiB | 每份 1RW，初始化后只读 | 四个独立读地址；不能合并为一个单读口 |

总数为 18 个逻辑实例。H/XS scale、PE RF、GU snapshot、D commit buffer、wscale holds、H_UP slot 等
当前为寄存器，不在这份 SRAM compiler 请求中；它们仍计入标准单元功耗。

H 的顶层合法写入总是一个完整 256-bit lane。如果直接编译 1024-bit 宏，应提供四个 256-bit 写分组，
或者更细粒度的 write mask；若按下面的 256-bit 宏分片，则只需分别控制各片 WE，无需 byte mask。

## 2. 可先尝试的物理宏组合

这是便于编译与拼接的候选，不是对远端 compiler 合法参数范围的确认。
只需生成下列独特规格的库视图；“数量”是后续 RTL 实例数，不需要重复生成相同宏文件。

| 候选名 | 端口 | words | bits/word | 每 Tile 数量 | 用途与组合 |
|---|---|---:|---:|---:|---|
| STG_64x128 | 1R1W，同钟 | 64 | 128 | 32 | 每个 X/XS 阵列 4 片并宽；只用地址 0/1 |
| H_128x256 | 1R1W，同钟 | 128 | 256 | 8 | 每个 H bank 4 片并宽；只用 0..71；写一个 lane 时仅选对应片 |
| Y_1024x128 | 1R1W，同钟 | 1024 | 128 | 4 | 每个 Y bank 2 片并宽；只用 0..639 |
| FIFO_DATA_128x128 | 1W + 异步 1R | 128 | 128 | 4 | FIFO 的 512-bit payload |
| FIFO_META_128x32 | 1W + 异步 1R | 128 | 32 | 1 | 22-bit metadata + 10-bit padding |
| WEIGHT_1024x128 | 1RW | 1024 | 128 | 64 或 2048 | 8 片并宽 × 8/256 组扩深，见下一节 |
| LUT_4096x32 | 1RW | 4096 | 32 | 64 | 每份 sigmoid 表 16 组扩深，共 4 份 |

若 staging compiler 不支持 64 行，应选其合法最小深度 Dmin，维持 128-bit 位宽和 32 个实例，
只使用前两行。不要把 2 行逻辑容量当作该宏的物理容量来计算 leakage。
若存在直接可编译的 2×512 register-file 宏，也可保留原尺寸，但需同样满足 1R1W 和时序。

上述候选使用 64 行 staging 时，X/XS、H、Y、FIFO 的物理容量分别为 32 KiB、32 KiB、64 KiB、8.5 KiB。
这是 padding 后真实容量；所有闲置行与未选中 bank 的 leakage 都要计入。

FIFO 必须特别确认：现有 RTL 的队头是组合读，不是普通同步 SRAM 的一周期读。
如果 compiler 只有同步读 1R1W，可以先为相同容量生成同步宏作为功耗代理，但必须标明时序不等价；
后续需要预取/FWFT 适配并重新验证，不能直接把同步宏接到旧接口后沿用原 GU 周期结论。
若 compiler 用 `2RW` 实现所需 `1R1W`，要明确记录实际使用的是 2RW 宏及其功耗，不能混标。

## 3. 权重阵列的两种容量口径

| 口径 | 逻辑尺寸 | 容量 | WEIGHT_1024x128 数量 |
|---|---:|---:|---:|
| 原生 `tile_ffn_v4` 顶层默认参数 | 8192 × 1024 | 1 MiB | 64 |
| 当前冻结 TB + 新功耗脚本保持的参数 | 262144 × 1024 | 32 MiB | 2048 |

32 MiB 是仿真地址空间，不是已确认的物理 Tile 容量。8192 也是 RTL 默认值，不自动代表最终芯片权重预算。
远端先生成一种 `1024×128 1RW` 宏即可，最终按选定容量重复实例化。
如果后续评价采用 1 MiB，需要在独立 evaluation wrapper/配置中统一宏地址映射与容量资格，
当前脚本仍是 262144 行，本文没有悄悄把它改成 8192。
本次单场景 FP4 向量含 GU+D+bias 共 2395 个有效权重字，并不表示物理权重阵列只有这些行。
更换格式/多个专家时，应按实际镜像最高地址校验；不可默认所有场景都能装进 8192 行。

权重宏一次逻辑读为 1024 bit，需要同一深度 bank 的 8 个 128-bit 宏同时读；
不是轮流读 8 次。深度 bank 的选择、输出 mux 和 pipeline 都要另外计入逻辑及时序。

## 4. compiler 选项与交付视图

- 工艺使用已有逻辑流程对应的 TSMC 28HPC+ SRAM compiler；具体 compiler flavor、bitcell、Vt、mux、
  aspect ratio 用远端实际合法选项，不由标准单元的 9-track 名称推断 SRAM 组织。
- 目标频率 1 GHz，另保留 800 MHz 检查；VDD/温度/PVT 与标准单元库一致，不能任意指定另一个供电。
- 不要求阵列 reset。提供普通工作态 CE/WE；本次不假设 retention、power-down 或新增 clock gating 收益。
- X/XS、H、Y 的外部接口保持 LAT=2；权重接口 LAT=3；sigmoid 查表保持当前一拍返回。
  compiler 的本征读时序与外围寄存器合起来满足这些接口，不能直接把 LAT=2/3 当作 compiler 的参数。
- 四份 sigmoid 表每个 GU 周期都进行读；只按选中地址的 bank 评估有效读，但其余 bank 仍保留待机/leakage。
  实际 CE、未选中 bank 时钟响应须以宏模型与 wrapper 连接为准。
- GU 中 H/Y 没有有效数据读写也不能把总功耗设为零；仍计 leakage 和实际 clock/standby 功耗。

请为每种合法候选导出：`.lib`（含完整 internal_power/leakage/clock pin capacitance）、`.db`（如支持）、
Verilog 功能模型、LEF、datasheet/编译配置摘要。GDS 可保留给后续物理设计，当前 PrimeTime 不以 GDS 为输入。
同一逻辑 PVT 的视图优先，TT/SS/FF 不混用；时钟 pin、CE/WE 极性、mask 粒度、读延迟和 sleep pin 均需保留说明。

真实宏生成后，还需要建立外部 evaluation wrapper 并接入综合/PX。
现有 `PE4_MEM_BLACKBOX` 桩不会仅因为把 `.db` 加入 link_library 就自动变成对应 foundry macro。

## 5. 本地来源

- `rev4/rtl/pe4_staging.sv`：X/XS 各四个 `WIDTH=512, DEPTH=2`。
- `rev4/rtl/pe4_hbuf.sv`：两组 `WIDTH=1024, DEPTH=72` 及 256-bit lane 写掩码。
- `rev4/rtl/pe4_yacc.sv`：两组 `WIDTH=256, DEPTH=640`。
- `rev4/rtl/pe4_bus.sv`：128×534 FIFO、异步队头、同步 push/pop。
- `rev4/rtl/tile_ffn_v4.sv`：`RRAM_WORDS=8192`；`rev4/tb/tb_tile_v4.sv`：262144。
- `rev4/rtl/pe4_act.sv`：4 份 65536×32 ROM、无读 enable。
- `rev4/rtl/pe4_sram.sv`：存储 wrapper 的端口及 LAT=2/3 外部时序。
- `rev4/docs/WIDTHS.md`：存储容量清单；FIFO 应以实际 `[533:0]` 的 534 bit 为准，忽略旧注释中的 533。
