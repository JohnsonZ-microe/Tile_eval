# Arch_UPGRADE

版本：v0.1，2026-12-22。状态：架构扩展设计；RTL、驱动和性能模型尚待实现。

在现有 64-Tile RRAM 架构上，复用 y-bank、FP32 加乘单元和树形网络，增加独立向量 Add、RMSNorm、LayerNorm 及融合残差归一化。

用户确定的 ING opcode：`0x01 STEP`、`0x02 RMSNORM`、`0x03 LayerNorm`、`0x04 ADD`。shortcut 使用 ADD；融合 Add+Norm 使用归一化操作的模式位，不增加第五个计算 opcode。

- [设计规格与追加模块清单](SPEC.md)
- [机器可读的 opcode 设计表](ing_opcodes.json)
- [来源索引](SOURCES.md)

这些文件定义独立的 Arch_UPGRADE 情景。原产品网站、基础规范和历史评估结果尚未更新；本目录中的 opcode 表不是已接入硬件的解码器。
