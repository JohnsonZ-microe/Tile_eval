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

## ECE EDA7 / VCS 远程终端（用户确认：2026-12-30）

- VCS 的可用入口是 Omnissa 中的 **ECE EDA7** 桌面。使用 Computer Use / Skydive 打开现有 Omnissa 窗口并选择该桌面；不要猜测 SSH 主机名或把 SSH 不可达当作 VCS 不可用。
- 在远端 `/dfs/usrhome/eezhyzhao/Desktop/Tile_eval` 打开 Linux 终端。先执行 `source /usr/eelocal/synopsys/vcs-vv2023.12/.cshrc`，再运行 VCS。该初始化路径由用户确认，不是本机 Windows 命令。
- 每次运行使用服务器本地 Products 的独立目录，记录输入、源码哈希、VCS 版本、日志和退出码；按顺序执行，不停止已有作业。候选源码与原生 Rev4、正式 Rev5 的启动器及资格必须区分。
- 回传优先使用远端工程根目录的 `vdi_push_logs.sh`；仓库维护源为 `tools/logs_sync/vdi_push_logs.sh`。`bash ./vdi_push_logs.sh --tag <本次日志标签>` 只推送本次已结束的 Products/logs 记录；`--once` 扫描已完成记录，`--status` 检查服务。沿用既有推送配置，不打印密钥，不把启动推送当作已收到报告。
- 收到本地 `logs/<标签>` 后核对来源哈希、退出码、完整 PASS / 失败日志及校准记录，再更新验证状态。旧报告不能替代当前候选证据。
- 若当前会话未提供 Skydive / node_repl 运行接口，明确记录“远程桌面操作未执行”，继续可做的本地工作；不得用模拟日志或静态检查冒充 VCS PASS。
