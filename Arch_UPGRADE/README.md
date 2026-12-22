# Arch_UPGRADE

当前开发版本为 **Rev5**，顶层 `tile_ffn_v5`，新增模块 `pe5_`。后续开发统一进入 [rev5](rev5/README.md)。

Rev5 已提供单 Tile RTL、共享 YACC 算术、RMSNorm/LayerNorm/ADD 控制器、HUB/统计/HDMA 参考模型和接口规范。模型测试与静态检查通过；**未完成 VCS 动态验证**，不继承 Rev4 的历史验证资格，不发布芯片性能或面积。

- [Rev5 设计与复现入口](rev5/README.md)
- [Norm、统计网络、HUB 标量和 HDMA 接入](rev5/docs/INTERFACES.md)
- [双 bank 生命周期与资源预算](rev5/docs/BANKS.md)
- [验证证据和待完成项](rev5/docs/VALIDATION.md)
- [Rev5 来源哈希清单](rev5/source_manifest.json)
- [保留的 Rev4 扩展原型](rev4/README.md)
- [v0.2 历史设计文档](history/v0.2/README.md)

ING opcode 为 `0x01 STEP`、`0x02 RMSNORM`、`0x03 LayerNorm`、`0x04 ADD`；融合残差由向量头模式位选择。原 Rev4 RTL、冻结副本、旧原型及其历史结果保持原样。
