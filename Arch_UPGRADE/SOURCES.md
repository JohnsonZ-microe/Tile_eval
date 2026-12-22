# 来源索引

当前开发为 Rev5：[来源哈希](rev5/source_manifest.json)、[实现与接入](rev5/README.md)。以下来源表保留用于历史背景；v0.2 原文另存 [history/v0.2/SOURCES.md](history/v0.2/SOURCES.md)。Rev5 采用先 FP32 sqrt 再 FP32 除法的标量基准，具体协议以 [Rev5 接口](rev5/docs/INTERFACES.md) 为准，不以本文旧草案状态描述为准。

读取日期：2026-12-22。基础规范和 Rev4 实现分别引用，不把二者时序视为相同。

| 编号 | 来源 | 支持的事实 |
|---|---|---|
| S1 | [chip_arch.md:500](D:/HKUST/AFD_Arch/rram_npu-main/rram_npu-main/docs/chip_arch.md:500) | 64 B ING、opcode 位于 0x25、原协议只接受 STEP |
| S2 | [chip_arch.md:482](D:/HKUST/AFD_Arch/rram_npu-main/rram_npu-main/docs/chip_arch.md:482) | 门铃、39-bit Host 地址、phase/epoch、按 ING 顺序完成 |
| S3 | [data_bus.md:1609](D:/HKUST/AFD_Arch/rram_npu-main/rram_npu-main/docs/data_bus.md:1609) | 每 Tile 两个 20 KiB y-bank、256-bit 行、1R1W、提交与 DRAIN 竞争 |
| S4 | [data_bus.md:996](D:/HKUST/AFD_Arch/rram_npu-main/rram_npu-main/docs/data_bus.md:996) | 现有 L1/L2 无算术单元；上行汇集、下行复制 |
| S5 | [data_bus.md:633](D:/HKUST/AFD_Arch/rram_npu-main/rram_npu-main/docs/data_bus.md:633) | X 是 FP8、H 是 BF16 h；现有包没有通用向量与归约语义 |
| S6 | [arith_cells.md:202](D:/HKUST/AFD_Arch/rram_npu-main/rram_npu-main/docs/arith_cells.md:202) | D epilogue 与 YADD 的固定输入、缩放及舍入路径 |
| S7 | [data_bus.md:221](D:/HKUST/AFD_Arch/rram_npu-main/rram_npu-main/docs/data_bus.md:221) | y-bank owner、V_snap、输出捕获后的释放条件 |
| S8 | [pe4_yacc.sv:1](C:/Users/Administrator/Dropbox/LNS_DSE/Tile_eval/rev4/rtl/pe4_yacc.sv:1) | Rev4 固定 80 列、10 行、640 行 SRAM 与现有控制接口 |
| S9 | [tile_cycles.py:33](C:/Users/Administrator/Dropbox/LNS_DSE/Tile_eval/rev4/model/tile_cycles.py:33) | Rev4 YACC_ROW=22；不能直接假设新模式达到一行每周期 |
| S10 | [DeepSeek 官方 model.py](https://huggingface.co/deepseek-ai/DeepSeek-V3.2/blob/main/inference/model.py#L272) | RMSNorm 内 FP32 残差相加，未 BF16 舍入的和用于归一化；γ/β 运行时为 FP32 |
| S11 | [官方源码本地归档:272](C:/Users/Administrator/Dropbox/LNS_DSE/reports/af-composition/20261118-expansion/official/deepseek-v3.2/inference/model.py:272) | 同一 RMSNorm/LayerNorm 实现的本地证据 |
| S12 | [PyTorch LayerNorm](https://docs.pytorch.org/docs/2.16/generated/torch.nn.LayerNorm.html) | 归一化轴、逐元素 γ/β、方差使用 correction=0 |

本轮用户八点要求是 v0.2 的设计输入；历史 v0.1 保存在 history/v0.1。源 Rev4/复用 Rev3 的 22 个文件与 SHA256 保存在 [rev4/source_manifest.json](rev4/source_manifest.json)，冻结副本在 rev4/baseline；派生和新增 RTL 在 rev4/rtl。功能模型、静态检查和未实现部分分别见 [rev4/README.md](rev4/README.md)。

本次实际核对 S11 本地官方归档中 RMSNorm/LayerNorm 的 FP32 参数与残差计算顺序；三扫描 LayerNorm 是本架构选择，不宣称 PyTorch/GPU 内核采取相同归约顺序。新 type/subtype 编码、HUB 归约和 rsqrt 分工仍是工作草案，不能据此认定旧硬件已经支持。
