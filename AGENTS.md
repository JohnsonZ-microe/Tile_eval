# Tile_eval 工程协作规则

先读 [工程目录](docs/PROJECT_LAYOUT.md)、[规格索引](docs/specs/README.md) 和所改版本的 SPEC / VALIDATION。

- 根据用户 2026-12-22 的明确要求，本机所有 RTL 相关开发统一在 `C:/Users/Administrator/Dropbox/LNS_DSE/Tile_eval` 完成；Git Bash 同一路径为 `/c/Users/Administrator/Dropbox/LNS_DSE/Tile_eval`。
- 当前 Rev5 的唯一开发入口为 `Arch_UPGRADE/rev5`；顶层 `tile_ffn_v5`，新增模块 `pe5_`。RTL、testbench、参考模型、生成器、接口规范及验证脚本均在此维护。
- 原 `D:/Documents/ChatGPT/AF分离数字近存加速器架构设计/Arch_UPGRADE` 仅作迁移前历史副本；不在旧目录继续修改 RTL 或形成双主副本。
- 原生 `rev4/`、迁入的 `Arch_UPGRADE/rev4/` 扩展原型、`Arch_UPGRADE/rev5/baseline/`、历史结果和来源 manifest 保留；不得为适配新测试修改冻结源码或重写历史证据。
- 生成文件先改 `tools/derive_sv.py`、`tools/top_vector.sv.inc` 或对应生成器，再生成并执行 `--check`；不要只修改生成的 RTL。
- 迁入材料受原始字节哈希约束；保留 `Arch_UPGRADE/.gitattributes` 的换行保护。新增来源使用新记录，不回写旧 manifest。
- 模型检查、静态展开、单 Tile 动态 RTL、64 Tile 系统 RTL、综合/时序资格分别记录。没有 VCS PASS 不得称为动态验证通过。
- VCS 仿真在已配置许可证的 Linux 环境运行，输入/中间产物放服务器本地 Products 下的独立目录；不能在 tsclient/Dropbox 共享目录运行大量仿真 I/O。参见 [完整仿真流程](docs/REV5_SIMULATION.md)。
- 当前 CentOS 7 远端流程优先使用原生 csh 启动器 `csh -f scripts/launch_vcs.csh` 及其 `status` 子命令；不能要求用户手工拼接 Bash 环境变量。启动器资格与实际 VCS 动态资格分开记录。
- 本仓库独立于上层 LNS_DSE Git 仓库。提交和推送限于当前任务，保留用户未提交修改；不使用强制推送。

权威工作目录规格：[DEV-RTL-WORKSPACE-001 revision 2](docs/specs/rtl-workspace.md)。
