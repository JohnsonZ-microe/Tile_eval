# Arch_UPGRADE · Rev5

本目录是新的开发入口，顶层为 `tile_ffn_v5`，新增模块采用 `pe5_` 前缀。Rev4 源码、冻结依赖、上一版扩展及其历史结果不作修改。

**交付状态：固定 ROM 激活 RTL、参考模型和接入规范已实现；模型与静态检查通过，VCS 动态验收尚未完成。** 本轮补充 Verilator 已通过 ACT 单元、完整 Tile 激活、三个 vector Tile 和全矩阵 Rev4 逐周期对照，逐项结果见 [验证状态](docs/VALIDATION.md)。冻结源码保持不变；不能据此宣称 STEP 周期一致、64 Tile 芯片 RTL 已验证或综合/时序已收敛。

## 周期性能模型

新增 Rev4 同级的单 Tile STEP/ACT/ADD/RMSNorm/LayerNorm 周期性能模型，入口为
`model/tile_cycles.py` 和 `scripts/profile_cycles.py`。外部等待缺失时保留未定项，
不输出伪精确总周期；原 Rev4 的时序近似仍明确列出。
使用、延迟表和服务器 `timing` 采集步骤见 [周期模型说明](docs/CYCLE_MODEL.md)。
组件实测、整 Tile 模型精度和 VCS 动态验收分别记录。

## 入口

- [设计约束](docs/SPEC.md)
- [Norm、HUB、统计网络与 HDMA 接口](docs/INTERFACES.md)
- [bank 生命周期、资源复用与有限缓冲](docs/BANKS.md)
- [验证结果与待完成项](docs/VALIDATION.md)
- [本轮验证证据](validation/activation-v1/evidence/qualification.json)
- [迁移前的机器可读历史记录](results/verification.json)
- [Rev4 来源及冻结哈希](source_manifest.json)

## 已落地内容

| 范围 | 实现 | 当前证据 |
|---|---|---|
| 激活 | `pe5_act`、`pe5_fdiv`、`pe5_tanh_rom`、派生 `pe5_sched` | 四 lane II=1，24/64 周期，1.0625 MiB 固定 ROM，无新增 ACT 表 SRAM |
| 算术共享 | `pe5_yacc` 将原 YACC 加乘输入复用给向量请求，跟踪在途结果 | 展开得到 8 个 FP32 乘法器、16 个 FP32 加法器、2 个 y-bank；额外向量阵列为 0 |
| 向量控制器 | `pe5_norm`：ADD、两扫描 RMSNorm、三扫描 LayerNorm、参数读取、结果/残差导出 | RTL 与 testbench 静态展开通过；VCS 待测 |
| Tile 接入 | `pe5_vec_link`、`pe5_bus`、`tile_ffn_v5`；原树物理宽度不变 | 单 Tile 接口和编解码已实现，树节点 RTL 未改造 |
| 数值基准 | `model/reference.py`、独立标量参考测试 | 逐步 FP32 舍入；保留 subnormal；有限输入契约 |
| HUB / 统计 | `model/hub.py`、`model/integration.py` | 64 槽、位图、身份与阶段检查、固定归约、协议重放模型测试 |
| HDMA | `model/hdma.py` | 64 B ING、版本化 128 B 向量头、32 B EGR、完成顺序与写回检查模型 |
| STEP 回归 | `tb/tb_step_v5.sv` | 复用原 Rev4 bench，加入 Rev4 shadow 逐周期对照；**未运行 VCS** |

两块 bank 均由向量操作独占。首版每 Tile 一次一个 token/group、一行一个算术请求，不做 STEP/Norm 重叠，也不将旧 STEP 的矩阵形状扩展为通用 Linear。

## 复现

在此目录运行，Python 需要 requirements.txt 中的 NumPy、pyslang 和 mpmath；模型/静态输出写入新的 results/activation-<timestamp>，不覆盖迁移前证据。

```powershell
C:/ProgramData/miniconda3/python.exe scripts/verify.py
```

在已配置 VCS 的环境运行：

```sh
python scripts/run_vcs.py --suite all --step-suite full
```

VCS runner 复用冻结的 Rev4 向量发生器、ROM、bench 和 `-full64 -sverilog` 方式，结果写到新建的 `results/vcs-<timestamp>`。STEP replay 同时驱动原 Rev4 与 Rev5，并比较每周期控制信号和有效上行 phit。向量 bench 实例化一个真实 Tile，其余 63 Tile 的统计由模型计算，不能称为 64 Tile RTL 仿真。

`tools/derive_sv.py`、`tools/derive_reference.py` 从冻结源可复现生成共享模块和参考模型。编辑这些生成器或 `tools/top_vector.sv.inc` 后重新生成；手写控制器和消息适配器位于 `rtl/pe5_norm.sv`、`rtl/pe5_vec_link.sv`。

本阶段没有发布芯片吞吐、面积、频率或端到端加速比。后续仍须完成 VCS 验收，以及真实统计树、HUB 标量单元、HDMA/CDC/驱动的集成。


## CentOS 7 / csh 冻结刺激入口

在服务器 Tile_eval checkout 更新到包含启动器的提交后，从本目录执行：

```csh
csh -f scripts/launch_vcs.csh
csh -f scripts/launch_vcs.csh status
```

两条命令分别启动、查询；不需要切换 Bash 或手工定义 REV5_RUN/REV5_LOG。启动器快照本地 Git HEAD 到服务器本地 Products，核验冻结刺激后后台运行完整 VCS，记录目录、PID、日志及退出码。status 的 STARTED/RUNNING 不是仿真 PASS。

此模式支持 Python 3.6.8，只需标准库，不需要 pip、NumPy 或 pyslang。核验绑定的 RTL、模型、bench 和刺激，源码变更时拒绝复用；旧 STEP 全量刺激仍使用冻结的标准库发生器。完整步骤、环境变量、验收和回传见 [仿真指南](../../docs/REV5_SIMULATION.md)。

Rev5 programmable activations: [contract and reproduction](docs/ACTIVATION.md). Adds fixed 64 KiB tanh ROM and no activation-table SRAM; VCS and supplementary simulation qualifications remain separate.
