# DEV-RTL-WORKSPACE-001：RTL 唯一开发目录

| 字段 | 内容 |
|---|---|
| ID | DEV-RTL-WORKSPACE-001 |
| revision | 2 |
| scope | 本机 RTL 及其 testbench、参考模型、生成器、接口规范、验证脚本；远端复验副本 |
| status | confirmed |
| source | 用户 2026-12-22 指令：复制 Rev5 到 Tile_eval、git push，以后 RTL 相关改动全部在该目录完成 |
| implementation | Tile_eval/AGENTS.md、docs/PROJECT_LAYOUT.md、Arch_UPGRADE/rev5、docs/REV5_SIMULATION.md |
| verification | docs/migration/rev5-import-20261222.json；迁移后检查证据另存，不覆盖历史结果 |

1. 本机唯一 RTL 工作根目录为 `C:/Users/Administrator/Dropbox/LNS_DSE/Tile_eval`；`/c/Users/Administrator/Dropbox/LNS_DSE/Tile_eval` 是 Git Bash 的同一位置。
2. 当前 Rev5 实现位于 `Arch_UPGRADE/rev5`，主顶层 `tile_ffn_v5`。旧中文路径不再开发 RTL；仅作历史溯源。
3. 原生 `rev4/` 与迁入的 `Arch_UPGRADE/rev4/`、Rev5 baseline、历史结果互不覆盖。来源 manifest 的旧路径和哈希保持不变。
4. Git 提交/推送在 Tile_eval 独立仓库中完成。迁入的历史结果即使匹配原 results 忽略规则，也应作为冻结验收依赖纳入版本；新运行的大型产物保留在独立结果目录。
5. 远端仿真检出明确提交并记录完整 SHA；运行目录位于服务器本地 Products，不在共享目录中执行仿真。许可证初始化沿用服务器已有环境，不猜测安装路径。
6. 当前 CentOS 7 / csh 远端入口为 `csh -f scripts/launch_vcs.csh`，查询使用 `csh -f scripts/launch_vcs.csh status`；不要 source 启动器，不要求切换 Bash。启动器快照本地 Git HEAD 到 Products，核验冻结输入并后台执行 `python3 -u scripts/run_vcs.py --suite all --step-suite full --frozen-vectors`，持久记录 PID、日志与退出码。现代环境重新生成刺激的入口仍为 `python scripts/run_vcs.py --suite all --step-suite full`。两者均包括 ACT 单元、完整 Tile 激活/CTRL、三个单 Tile 向量测试和 STEP shadow 对照，不是 64 Tile 全芯片 RTL。
7. 本次同步/规范更新不改变动态验证资格；只有实际 VCS 退出码、PASS 标记及结果 manifest 全部满足验收条件后才能更新状态。
