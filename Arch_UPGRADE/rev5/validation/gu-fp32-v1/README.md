# GU FP32 导出增量证据

当前源码账本：`inputs.json`，506 个源码/契约及 4 个冻结向量文件。旧 `cycle-model-v2` 和旧 VCS 证据不变。

`qualification.json` 由 `check_qualification.py` 在全部所需本地证据齐备后生成。它核对当前源文件哈希、刺激哈希、退出状态和日志 PASS，不从原 VCS 结果继承资格。

```powershell
& 'C:/ProgramData/miniconda3/python.exe' -B validation/gu-fp32-v1/check_qualification.py --model-results validation/gu-fp32-v1/evidence/model-static
```

证据目录：

- `evidence/model-static`：11 项完整本地检查；66 个 Python 测试，Windows 57 通过、9 平台跳过；pyslang 静态展开与结构。
- `evidence/tcsh-launcher.log`：9 个原生 Linux 启动器测试，使用 fake runner，不是 VCS。
- `evidence/verilator-gu-export`：新导出分支，独立稀疏矩阵参考，FP8/FP32-scale 与 BF16 权重 × 1..4 token；180 phit、7 个控制/复位检查、2352 次背压保持检查。
- `evidence/verilator-step`：原 Rev4/Rev5 全 STEP shadow，六格式 × 四 token 数。
- `evidence/verilator-activation-tile`：原完整 ACT/CTRL/GU/HUP/D/Y 流程。
- `evidence/verilator-vector`：原 Tile 0/1/63 向量数值/错误/资源生命周期。

GU、STEP、ACT 的首次仿真在 Linux `/tmp/rev5-gu-clean-ztgvi_m6` 独立快照运行，其证据已复制保存。首轮向量 runner 退出 0，但 /tmp 为 tmpfs，WSL 退出后未及时复制的向量日志丢失，因此不使用该轮授予可复核资格。三个向量 Tile 在持久 ext4 的 `/var/tmp/Products` 独立目录并行重跑，使用 `run_vector_supplement.py` 在进程退出前自动保存日志、退出码和清单。编译中间文件不放回 Dropbox。

计量补充：`GU_FP32_EXPORT.md` 的算子通信表按单次调用、B=1 计算，不含跨层重复；不是整模型每 token 的总通信量。

本轮 `VCS=not_run_for_this_revision`、`whole_chip=not_run`、`model_calibration=not_calibrated`，没有面积/时序/PPA 结论。Verilator 的 PASS 是补充动态证据，不能替代正式 VCS 或 64 Tile/树/HUB/HDMA 验收。
