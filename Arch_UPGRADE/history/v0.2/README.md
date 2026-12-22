# Arch_UPGRADE

版本：v0.2，2026-12-22。状态：确认后的设计、可执行功能模型与 Rev4 RTL 基础改造；尚未完成整芯片 Norm 接入。

在现有 64-Tile RRAM 架构上，复用 y-bank、FP32 加乘单元和树形网络，增加独立向量 Add、RMSNorm、LayerNorm 及融合残差归一化。

用户确定的 ING opcode：`0x01 STEP`、`0x02 RMSNORM`、`0x03 LayerNorm`、`0x04 ADD`。shortcut 使用 ADD；融合 Add+Norm 使用归一化操作的模式位，不增加第五个计算 opcode。

- [设计规格与追加模块清单](SPEC.md)
- [双 bank 调度、RRAM 参数与待决项](BANK_SCHEDULE.md)
- [Rev4 改造、复现命令与验证边界](rev4/README.md)
- [机器可读的 opcode 设计表](ing_opcodes.json)
- [上下行 type/subtype 工作草案](tree_protocol_draft.json)
- [来源索引](SOURCES.md)

本轮确认：BF16/FP32 输入输出、主分支先写 A/残差流式进入/和写 B、三扫描 LayerNorm、先专家聚合再分支舍入与 shortcut、γ/β 驻留 RRAM。融合 Norm 读取 B 中的未舍入 FP32 和并将结果写 A；B 保留新残差。

Rev4 改动位于独立副本。源文件与冻结副本的清单见 rev4/source_manifest.json；旧 v0.1 设计保存在 history/v0.1。功能测试不代表 RTL 动态验证或模型任务准确率，静态 RTL 检查不代表综合和时序收敛；新 latency/TOPS/面积仍待测。原产品网站和历史结果未发布本次原型。
