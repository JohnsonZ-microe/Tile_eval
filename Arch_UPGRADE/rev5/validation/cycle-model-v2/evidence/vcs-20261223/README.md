# VCS 回传审核（2026-12-23）

`qualification.json` 是此次新增证据索引，保存当前源码、原始回传和复制文件的 SHA256。它不替换 `../qualification.json` 中回传前的 Verilator/本地检查记录。
原始文件保留在仓库根 `logs/vcs-rev5-20261223-205823-40839/vcs-timing-20261223-125846-626737`。
本地重分析位于 Rev5 `results/vcs-timing-20261223-local-audit`；未重新运行模拟器。

## 复核方式

从 `Arch_UPGRADE/rev5` 运行，输出目录须为新目录：

```text
python -B tools/reanalyze_timing.py ../../logs/vcs-rev5-20261223-205823-40839/vcs-timing-20261223-125846-626737/manifest.json --outdir results/new-vcs-audit
python -B validation/cycle-model-v2/evidence/check_vector_schedule.py ../../logs/vcs-rev5-20261223-205823-40839/vcs-timing-20261223-125846-626737/vec0-timing.csv --tile 0 --root . --out results/new-vcs-audit/vector-schedule-tile0.json
python -B validation/cycle-model-v2/evidence/inspect_step_trace.py ../../logs/vcs-rev5-20261223-205823-40839/vcs-timing-20261223-125846-626737/step-calibration.csv --checks validation/cycle-model-v2/evidence/vcs-20261223/step-checks.json --root . --out results/new-vcs-audit/step-diagnostic.json
python -B scripts/profile_cycles.py --environment rev4_compat --evidence ../../logs/vcs-rev5-20261223-205823-40839/vcs-timing-20261223-125846-626737/manifest.json --out results/new-vcs-audit/profile-with-vcs.json
```

向量命令分别换成 vec1/--tile 1、vec63/--tile 63，得到全部 1191 个请求次数对照、594 个快信用边沿对照。597 个其余场景不用于边沿相等断言，原因在各 JSON 的 skipped_schedules 中逐项列出。
`step-checks.json` 来自此前本地 Products 中保留的完整刺激，字节哈希与此次服务器 manifest 完全相同：b6e43b90efe4ec0fc45ac2c915804ae90ecaf09a5931bc7f9b681f7f42c882ac。
全部 17 个实际刺激均已匹配当前冻结文件或此前本地 Products 同哈希文件；这些本地已有刺激不称作回传文件。

## 证据范围

六组 CSV 的本地重分析结果逐字段等于服务器报告。源码 499 项、冻结向量 4 项、启动器/采集器退出码和 PASS 标记均已检查。
测得 bank 写/读、乘、加、参数字的可见边沿为 E0/E2/E4/E7/E4，最早消费为 E1/E3/E5/E8/E5，最小请求间隔为 2/4/6/9/6；ACT 为 E23/E63、II=1。
向量匹配环境为 row_delay=2、up_credit_period=1、main_ready_delay=0、coef_delay_mean/scale=39、release_delay=2，仅代表测试台。STEP 自主 phase 诊断没有进行相同原始输入重放或固定偏移拟合。

先前完整功能运行的 ACT 单元日志保存为 `earlier-run-activation.log`，属于提交 79a010b；最新 timing 属于 263fe9f。其余早期日志和 manifest 的哈希保存在 qualification.json。
原始目录中由启动器一并复制的 20261222 `not_run` 旧 manifest 没有计作此次通过。

整个 Tile 模型仍为 not_calibrated；实际 HUB/树/HDMA/CDC 延迟、64 Tile 系统、综合/时序/PPA 未被本次审核覆盖。60 条 VCS USVS-ACWCFC 编译警告保留在日志中。
