# Tile_eval

当前新增架构为 **Arch_UPGRADE / Rev5**。本仓库是本机 RTL 相关改动的唯一开发位置：`C:/Users/Administrator/Dropbox/LNS_DSE/Tile_eval`。

- [Rev5 RTL 与模型入口](Arch_UPGRADE/rev5/README.md)：顶层 [tile_ffn_v5.sv](Arch_UPGRADE/rev5/rtl/tile_ffn_v5.sv)。
- [工程目录与保留策略](docs/PROJECT_LAYOUT.md)。
- [开发规范](AGENTS.md) 与 [工作目录规格](docs/specs/rtl-workspace.md)。
- [远端同步、完整 VCS 仿真和证据回收](docs/REV5_SIMULATION.md)。
- [原生 Rev4](rev4/README.md)：保持原实现和历史资格。
- [迁移逐文件哈希清单](docs/migration/rev5-import-20261222.json)。

Rev5 当前仅具备模型/静态验证证据；VCS 动态验收仍待运行。HUB、统计网络和 HDMA 当前是接口/测试模型，不代表芯片 RTL 已完成。历史文档里的旧绝对路径仅用于溯源，当前开发以本入口为准。
