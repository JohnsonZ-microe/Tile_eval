# 来源索引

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

SPEC 中的新模块、模式位、操作头、资源管理和验证要求是本次设计建议，不能据此认定现有硬件已经支持。
