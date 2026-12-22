# Tile_eval 工程目录

本机 RTL 工作根目录：`C:/Users/Administrator/Dropbox/LNS_DSE/Tile_eval`，Git Bash 路径 `/c/Users/Administrator/Dropbox/LNS_DSE/Tile_eval`。

| 目录 | 用途 |
|---|---|
| `Arch_UPGRADE/rev5/rtl/` | 当前 Rev5 RTL；顶层 tile_ffn_v5 |
| `Arch_UPGRADE/rev5/tb/` | 单 Tile 向量测试和 Rev4/Rev5 STEP 逐周期对照 |
| `Arch_UPGRADE/rev5/model/` | 数值、统计/HUB、HDMA 和集成参考模型 |
| `Arch_UPGRADE/rev5/tools/`、`scripts/`、`tests/` | 生成器、检查、VCS runner、Python 测试 |
| `Arch_UPGRADE/rev5/docs/` | Rev5 设计、bank、协议与验证边界 |
| `Arch_UPGRADE/rev5/baseline/` | 不可变依赖；由 source_manifest.json 约束 |
| `Arch_UPGRADE/rev4/` | 上一版扩展原型及结果，不等同于根目录原生 Rev4 |
| `Arch_UPGRADE/history/` | 迁移前版本文档，原字节保留 |
| `rev4/`、`rev3/`、`model/` | 原生 Tile 工程，本次迁移没有覆盖 |
| `docs/migration/` | 迁移清单、验证证据 |
| `.rev5-validation/` | 本机独立复验工作区，不提交 |

旧中文目录仅保留迁移前副本。以后修改必须发生在本仓库；远端仿真使用本仓库提交的独立工作副本，不能把服务器产物反向覆盖源码。

原清单、结果、日志中的历史绝对路径不批量替换。迁入文件使用 Git 字节保留属性，避免换行转换破坏冻结哈希。原生 Rev4 源码、旧扩展及所有冻结依赖均不得为了通过新验证而改写。
