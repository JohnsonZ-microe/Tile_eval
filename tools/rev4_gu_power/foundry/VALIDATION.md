# Rev4 存储适配验证记录 — 2026-12-29

**状态：适配代码、构建入口、ROM 内容及本地检查已交付；厂商模型 VCS、DC、PT 和物理时序资格尚未取得。** 冻结 Rev4 的历史 PASS 不转移为本次宏绑定版本的 PASS。

## 已完成的实现

- X/XS：显式双行寄存器，四 token 并行读取，保持原 LAT=2、byte write enable 和无数据复位语义；数据阵列合计 8,192 bit。
- H/Y：A 写 B 读，低有效 bit mask；H 每 lane 对应两片宏，Y 五组扩深并保留同步 bank 选择；支持原 8×32 LAT=2/3 测试接口。有效地址越界和实际访问时刻的同地址跨端口读写会终止仿真。
- FIFO：保持 128×534-bit 队列、计数、SYNC0 和满队列拒绝 push。同步队头与首项/单项替换旁路独立实现。
- ROM：16 个逻辑页映射为九种内容，每路九片、四路 36 片；页选择与一拍宏输出同步。低 12 位作为宏内地址。
- 构建：独立文件列表及来源/输出/外部视图哈希，拒绝覆盖结果；生产模式拒绝缺项和契约测试替身。
- 功耗：DC/PT 核对 41+36 宏数量、链接单元、标准时序单元和 CLK sink 覆盖。宏叶单元功耗只计一次；RRAM wrapper 保持未绑定，完整 Tile 功耗未知。

## 本地证据

| 检查 | 结果 | 资格边界 |
|---|---|---|
| 存储适配与原功耗工具单元测试 | 32/32 PASS | Python 数据、构建及 Tcl 语法；不是 VCS |
| 冻结 Rev4 Python 参考与基础设施测试 | 122/122 PASS | 原数值/周期参考及源码契约；不是宏动态结果 |
| 静态展开 | 14 组正向配置 PASS | 使用明确标记的接口契约替身；不是厂商模型 |
| 不支持的 64×8 SRAM 几何 | 按预期拒绝 | 未解析 PE4_UNSUPPORTED_MEMORY_GEOMETRY，禁止行为数组回退 |
| ROM 页重建 | 65,536 word 逐字一致；九个交付文件哈希一致 | Python 对照原完整表；四路时钟行为待 VCS |
| FIFO 状态模型 | 30,000 随机转换及定向满/空/回绕用例 PASS | 独立 deque 对照；RTL 逐周期对照待 VCS |
| frozen 目录 | git diff 无变化，来源哈希匹配 | rev3、rev4、Arch_UPGRADE/rev4、Rev5 baseline |
| 完整向量生成与检查 | 24 场景 PASS；2,866 条算术向量、9,818 flit、877 beat、107,238 权重字 | 六格式、1–4 token；不代表 RTL 已执行 |

静态展开包括 storage、reject、cells、math、compute、protocol、memory、yacc、control、tile、promotion、yacc_direct、power_probe 和 inventory。modules 与 math 使用相同静态顶层，但远端仍分别执行两个运行契约。正向检查只有冻结源码已有的 empty-if/static-initializer 警告；负向几何检查日志中的编译错误是预期结果。

实例树核对：16 片 TSDN28HPCPUHDB80X128M4MWA、24 片 TSDN28HPCPUHDB128X128M4MWA、1 片 TSDN28HPCPUHDB128X32M4MWA；九种 ROM 各四片。契约替身中的 ROM 名称不是 compiler 的生产 cell 名称。

逐状态变量的 [elaborated_state.csv](inventory/elaborated_state.csv) 包含 5,686 个声明、435,901 个声明位。它统计 always_ff 非阻塞赋值目标的完整声明，排除宏模型内部及未绑定 RRAM wrapper；部分字段/元素可被综合裁剪。实际 FF、MBFF、latch 数量和面积仍未知，不能以此位数替代。

本机原始日志和命令分别保存于仓库内：

- .rev5-validation/rev4-foundry-20261229/final-v4/：最终构建、14 组静态检查、寄存器枚举、32 项单测、哈希复核。
- .rev5-validation/rev4-foundry-20261229/final-v2/：122 项原参考测试、完整向量、compute trace 和 vector_check。

[validation/local-20261229.json](validation/local-20261229.json) 保存结果摘要、证据哈希和构建资格。仓库 HEAD 只是工作副本基点，本次版本以具体源码哈希为准。

## 远端测试已编写，尚未执行

新增存储 TB 对照原 SRAM/FIFO：双行连续及并发读写、byte mask、H 最后一行、Y 五段边界、LAT=2/3、FIFO 首项/单项替换/满空/停顿/回绕/溢出/复位。ROM 四路各扫 65,536 地址，共 262,144 次比较，包含 NaN、Inf 和有符号零。负向 TB 检查越界写与实际跨端口碰撞。原 memory 测试覆盖所有 token、XS 索引、H bank 生命周期；原 yacc/yacc_direct 检查 Y bank 与重叠时序。

完整 runner 复用原 PASS 和覆盖标记检查，选择全部 11 项原测试，并使用 seed=817、suite=full 的六格式×1–4 token 向量。新适配只有获得相应 VCS 日志及 manifest 后，才能升级到单 Tile 动态资格。

## 尚缺的输入与资格

| 项目 | 当前状态 |
|---|---|
| 三种 DPSRAM 的完整厂商 Verilog、Liberty、DB 及 PVT | 未接入，仅已知模块接口与远端目录 |
| RTSEL/WTSEL/PTSEL/TRB 正常态及来源位置 | 待从完整模型/手册确认；模板保留 null |
| 九种 ROM 的 compiler 输出与一致 cell 名称 | 逐 word 内容已交付，待补编译；现有 ROM 未证明内容匹配 |
| 厂商模型 VCS / 接口替身动态仿真 | 本机无 VCS，NOT RUN |
| DC 宏数量、标准时序单元、面积和目标缓冲无数组残留 | 检查脚本已接入，实际综合 NOT RUN |
| PT 分模块功耗、宏时钟负载与虚拟时钟树 | 脚本已接入，实际分析 NOT RUN |
| 目标频率、实际 CTS、布局布线寄生 | 未验证 |
| RRAM 权重阵列物理绑定 | 本次不实现；综合缺口保持显式 |

生产 foundry 模式缺项会失败，不会以契约替身或行为数组填补。完整 Tile 功耗、实际触发器数及硬件频率不输出虚构数值。配置步骤和远端命令见 [README.md](README.md)。
