# Rev5 验证与证据边界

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
