# GU-RAW-FP32-1：K 分块部分和导出

2026-12-23，依据用户本轮变更：官方需要 FP32 的模型运算留在 A；F 的矩阵 PE 不增加 FP32 输入乘法。仅增加 GU 原始 FP32 部分和导出配置，用于 BF16 Linear 的 K 分块。此变更取代研究中的“所有 Linear 都迁到 F”作为当前分工目标；冻结报告和历史资格不回写。

## 数值路径与分工

F：原输入量化、原权重/scale 格式 → 原 dot32/RF FP32 累加 → GU up snapshot → 原始 FP32 导出。

A：按 K 块顺序进行 FP32 相加 → 如需要则加一次 bias → 最后 BF16 RNE → 后续消费者。

默认跨块合并在 A，遵循 FP32 路径留 A 的边界。现有 F 向量 ADD 具备对应算术，但本分工不假设调用它，也不假设 STEP/Norm bank 零拷贝。Norm/ADD 的内部 FP32 算术不是此次新增的 FP32 矩阵乘法硬件。

导出原始 UP 结果，绕过 ACT 的输入 BF16 舍入、激活、route weight 和 H 输出舍入。它不是“把 BF16 结果扩展为 FP32”。保留的是现有量化矩阵乘法的结果，不能恢复输入量化误差，也不能保证分块求和与官方完整 GEMM 的累加顺序逐位相同。

## Tile 配置与协议

- CTRL 只读 `0x014=0x47554631`（GUF1）表示支持本契约；旧实现读零。软件和收集端必须先确认能力，不能只依赖写回 mode。
- CTX0 mode 地址 `0x140`，CTX1 为 `0x1c0`。新增 bit2 `GU_RAW_FP32`；mode=4 开启，mode=0 保留原 FFN。bit0/1 仍禁止，高位保留且必须为零。
- 保持 K=5120、每 Tile 36 gate + 36 up 列、64 Tile 共 2304 个 up 元素、原 VSPLIT=1。K/N 补零和分段仅是物理映射，不能改变模型维度。
- raw 仅接收 GU，1..4 token；BIAS_EN=0，各有效 token route weight 必须为 FP32 +1。不支持 raw D、块内 bias 或非单位权重；拒绝时不分配 H bank。
- raw 必须在无活动 CMD、无 H owner、YACC 不忙时提交；raw 活动期间拒绝所有后继 CMD，直到 GU 完成再提交下一块。CTX 忙写继续报错。这一串行限制保护唯一 snapshot 和 staging。
- up 保持 128-bit payload / 24-bit sideband。type[1:0]=0（UP_H），新增 bit20=1 表示 raw FP32；source[8:2]、tag[16:9]、last[17] 不变；其他位零。原 BF16 UP_H 的 bit20=0。不能按旧 BF16 H 格式解析。
- token 优先，每 token 36 列；每 phit 4×FP32，低位在前，共 9×n_tok phit；只在最后一拍置 last。支持信用耗尽，未握手时保持内容。NaN/Inf/负零等 snapshot 位模式不在导出时二次转换；后续 A 运算自行遵守模型数值契约。
- raw 不分配 H bank、不发 ACT、不要求 D 退休。最后一个 raw phit 被总线上行接受时产生 GU sync1。消费者收到完整包前不能把 sync1 当 Host 写回完成。
- 复用已有 72×4×32-bit GU snapshot；新增格式选择、计数器和导出 mux，不增加 FP32 乘法器、加法器或新数据 SRAM。面积/时序仍需综合验证。

树节点、HUB、HDMA 的真实硬件/驱动尚未实现这个新格式收集流程。本次提供 Tile RTL、Python packet codec 和数值组装参考；单 Tile 通过不能自动授予整芯片资格。

## DeepSeek-V4.1-Flash 新分工

以下 10 项保留 A：router；compressor.l2/l8/l14 各自的 wkv、wgate；hyper.hc_attn_fn、hyper.hc_ffn_fn；lm_head。它们不再是当前混合分工的 F 侧必要算子，也不能因此改写旧“全 Linear 在 F”结论。

其他 10 项仍为 BF16 Linear 迁移对象。8 项采用原 GU 候选映射，命令集成待验证。两个 K 分块项使用本扩展：

| 算子 | K 分块有效数 | N 分段有效数 | 每 token 芯片 GU 次数 | raw payload（含 padding） | 有效部分和 | 最终 BF16 输出 |
|---|---|---|---:|---:|---:|---:|
| attention.wo_b | 5120 + 3072 | 2304 + 2304 + 512 | 6 | 55,296 B | 40,960 B | 10,240 B |
| engram.wkv | 5120 + 1024 | 11×2304 + 256 | 24 | 221,184 B | 204,800 B | 51,200 B |

物理 raw UP_H 每次为 64×9=576 phit：9,216 B payload，另有 1,728 B sideband 等价位数；不含树/Host/PCIe 封装。原 36 个 BF16 值每 Tile 因 128-bit 对齐占 5 phit；raw 占 9 phit。最终 K 尾块的输入及权重补零，N 尾段仍发送完整物理片段，收集端裁掉 padding。

每 Tile 同时只导出一个 144 B/token up snapshot 视图；不把全部 LM head 或 N 输出驻留在 Tile。默认 A 按 N 段合并，可以流式处理；表中总字节不是 A 必须同时驻留的容量。

## 验证与复现

Python：`python -B -m unittest discover -s tests -p test_gu_export.py -v`。

全部本地检查：`python -B scripts/verify.py`。`PYTHONPATH` 可指定已安装的 pyslang 依赖目录。

补充 RTL：`python -B scripts/run_verilator.py --suite gu-export --outdir <新建的Linux本地目录>`。

正式 VCS：`python -B scripts/run_vcs.py --suite gu-export`；完整回归仍为 `--suite all --step-suite full`，其中已加入 GU 导出测试。服务器启动器在本地 Products 的 checkout 运行，不能在共享目录编译。

周期接口：`TileCycleModel(fmt=2,n_tok=1,environment='rev4_compat').run_gu_export()`。这是单次 GU 的继承近似，状态保持 estimated / not_calibrated；输入量化、Host 中转、A 合并与协议开销不得默认为零，完整 TPOT 保持未知。

当前扩展的证据单独记录于 `validation/gu-fp32-v1`，不继承 cycle-model-v2 的 VCS PASS。8 个 Python 方法覆盖格式/身份/长度拒绝、1..4 token、精度相消与最终舍入、K/N 边界和字节守恒。完整 Tile testbench 使用独立稀疏非零矩阵，检查 FP8/FP32-scale 与 BF16 权重、两个 CTX、1..4 token、背压、非法命令、忙写保护及在途复位。它不替代真实权重质量验收。
