# Rev4 单 Tile 完整 GU：PrimeTime PX 功耗流程

2026-12-29 新增 [foundry 存储适配](foundry/README.md)：X/XS 寄存器、41 片 DPSRAM、36 片分段 ROM。默认仍是本文原行为流程，新模式的资格见 foundry/VALIDATION.md。

本目录分析原生 `rev4/tile_ffn_v4`，不修改 `rev4/`、`rev3/` 或 Rev5 baseline。
这是 VCS 活动采集、DC 映射和 PrimeTime PX 功耗分析脚本，不是已经取得的功耗数字。
工具入口在唯一开发仓库 `Tile_eval/tools/rev4_gu_power`。
本次本地验证记录见 [VALIDATION.md](VALIDATION.md)。
2026-12-29 用户选择 SRAM/RRAM 均使用 foundry SRAM evaluation；
远端生成参数与两种权重容量口径见 [SRAM_COMPILER_REQUEST.md](SRAM_COMPILER_REQUEST.md)。
宏尚未生成/绑定，这一选择不会自动消除现有黑盒缺口。

## 工作负载与窗口

- 默认 FP4、4 token、seed=817、K=5120、160 个 K 块、36 Gate + 36 Up；bias 开启。
- 可选六种原生权重格式和 1/2/3/4 token；激活保持原始 FP8 E4M3 + UE8M0。
- 使用冻结 `model/vectors.py` 的原始完整尺寸场景，仅在进程内选择格式和 token 数。
- 保留完整原测试台的 GU、D、错误注入及逐拍黄金结果比较；只有 GU 窗口进入功耗分析。
- GU 从 CMD 在下降沿置上后的 1 ps 开始，到观察到阶段 SYNC 和最后一个 H_UP 后的下降沿 +1 ps 结束。
  包括输入装载、真实 backpressure、全部矩阵计算、ACT、H_UP 与收尾，不包括初始化、reset、D。
- 探针必须核对 `160 * ngroups` 次 PE 接收及提交、全部权重/scale/bias 读取、36 次 ACT 输入、完整 H_UP 拍数。
  无完整窗口或无原测试台 `PASS tile` 时不生成可用于 PX 的活动证据。
- 原测试台周期为 10 ns。脚本把完整窗口重定时到配置周期，保持所有逻辑周期与事件顺序。
  默认 1 ns/1 GHz，也可 1.25 ns/800 MHz。目标频率需要另外通过 STA，不因重定时自动成立。
- 激励是回归用合成数据，包含原有 NUMERIC 检查，不是模型真实张量；不能称为模型工作负载平均功耗。

## 服务器运行

使用已配置 VCS、DC 和带 PX 许可证的 `pt_shell` 的 Linux 本地目录。
Python 只需标准库，支持 3.6+。不在 Dropbox/tsclient 共享目录生成大量 I/O。
以下命令在仓库根目录执行，在 csh、tcsh、bash 中都可直接使用，不需要切换 shell。

先复制 `config.example.json` 到服务器本地，例如 `/staff/ee/eezhyzhao/Desktop/Products/gu_power_config.json`。
填写：

| 配置 | 含义 |
|---|---|
| `library_db` | 标准单元 `.db` 的绝对路径列表；记录字节哈希 |
| `corner_description` | 工艺、V、温度、库版本及 RC 假设；不能为空 |
| `operating_condition` | 可选库内 operating-condition 名称；留空使用库默认并复核报告 |
| `clock_buffer_lib_cell` | `library/cell` 形式的合法 buffer/inverter，建议专用 clock buffer |
| `clock_wire_load_model` / `clock_wire_load_library` | 虚拟时钟树的线负载模型及所属库 |
| `name_map_tcl` | 可选 RTL→gate 映射文件；默认使用本流程 DC 生成的映射 |
| `memory_energy_json` | 可选存储器事务能量模型；无模型则明确未知 |

原 Rev4 runner 的库目录线索为 TSMC 28HPC+ 9-track：
`/dfs/app/tsmc_icdc/tsmc028/28HPCplus_RF_20260129/Standard_Cell_1/core_cell_library/gate_length_30nm/9-track/tcbn28hpcplusbwp30p140_190a/TSMCHOME/digital/Front_End/timing_power_noise/CCS/tcbn28hpcplusbwp30p140_180a`。
这是历史路径线索，不代表已经选择或验证具体 PVT；不要猜测 `.db`、cell 或 wire-load 名称。
当前脚本要求库时间单位 1 ns、电容单位 1 pF；单位检查失败会停止。

```console
python3 -B tools/rev4_gu_power/run.py prepare --config /staff/ee/eezhyzhao/Desktop/Products/gu_power_config.json --out /staff/ee/eezhyzhao/Desktop/Products/rev4-gu-power-fp4-n4
python3 -B tools/rev4_gu_power/run.py preflight --run /staff/ee/eezhyzhao/Desktop/Products/rev4-gu-power-fp4-n4
python3 -B tools/rev4_gu_power/run.py all --run /staff/ee/eezhyzhao/Desktop/Products/rev4-gu-power-fp4-n4
```

也可分阶段运行；每个阶段的目录必须不存在，避免覆盖已有证据：

```console
python3 -B tools/rev4_gu_power/run.py vectors --run /staff/ee/eezhyzhao/Desktop/Products/rev4-gu-power-fp4-n4
python3 -B tools/rev4_gu_power/run.py simulate --run /staff/ee/eezhyzhao/Desktop/Products/rev4-gu-power-fp4-n4
python3 -B tools/rev4_gu_power/run.py synthesis --run /staff/ee/eezhyzhao/Desktop/Products/rev4-gu-power-fp4-n4
python3 -B tools/rev4_gu_power/run.py primetime --run /staff/ee/eezhyzhao/Desktop/Products/rev4-gu-power-fp4-n4
python3 -B tools/rev4_gu_power/run.py report --run /staff/ee/eezhyzhao/Desktop/Products/rev4-gu-power-fp4-n4
```

`simulate` 自动生成尚不存在的 vectors；如果已经生成则验证哈希后复用。
修改配置、重试失败阶段或改变 seed/格式/周期时创建新的 run 目录。
`preflight` 检查工具、库文件及必需时钟估算配置；`all` 会先执行同样检查，缺项时不会先启动昂贵仿真。
例如在 `prepare` 上增加 `--tokens 1 --format fp8-f32 --clock-period-ns 1.25`。
所有执行命令及工具 banner 留在对应日志；输入代码、库、活动和网表均绑定哈希。

## 输出

- `simulation/window.json`：完整 GU 周期、事件数、重定时说明。
- `simulation/gu_raw.vcd`、`gu.vcd`：原活动和裁剪/重定时后活动；dumpoff 的 X 不计入窗口。
- `simulation/memory_counts.csv`：18 个存储实例的 read/write/clock-cycle 计数。
- `synthesis/netlist.v`、`design.sdc`、`name_map.tcl`（工具支持时）。
- `primetime/reports/power_hierarchy.rpt`：五级原始层次功耗。
- `primetime/reports/leaf_power.csv`：每个叶单元的 internal/switching/leakage/total，单位 W。
- `summary/submodule_power.csv`：不重叠模块分组，mW、nJ/GU、未表征单元数。
- `summary/memory_power.csv`：存储器估算或明确未知。
- `summary/REPORT.md`、`summary/summary.json`：中文报告、资格、缺口和守恒检查。
- `primetime/reports/clock_tree_fanout_{8,16,32}.rpt`：独立的虚拟 CTS 功耗估算。

模块分组包括 PE dot32、scale、FP32 accumulate、RF/控制，ACT，quantizer，scheduler，bus/FIFO 控制，
X/XS staging，H buffer，Y accumulator，RRAM wrapper 和顶层其余逻辑。
根据每个叶单元唯一归属求和，避免层次父子重复累加。

## 存储器与时钟边界

DC 使用原有 `PE4_MEM_BLACKBOX`；禁止将 RRAM 大数组综合成触发器并当成真实 RRAM 功耗。
原代码尚未绑定物理 SRAM、RRAM 或 ROM。特别是 RRAM wrapper 整体被黑盒化，缺口不仅是阵列。
netlist 的 RRAM_WORDS=262144 与冻结测试台一致，属于仿真地址空间；不是实体宏容量/功耗假设。
所有未知项保留空值，整体 Tile 功耗不会由缺失项补零得出。

可选 memory JSON 按 0..17 的实例 ID 提供：

```json
{
  "0": {
    "read_pj": 0,
    "write_pj": 0,
    "clock_cycle_pj": 0,
    "leakage_mw": 0,
    "source": "替换为本实例真实能量参数和来源；这里的零仅为字段示例，不能直接使用"
  }
}
```

ID：0 RRAM；1..4 X；5..8 XS；9..10 H；11..12 Y；13 FIFO；14..17 sigmoid ROM。
能量定义：读/写事务能量不含另列的时钟能量；leakage 单独按整个 GU 时长计算。
每个宏都需要包含被黑盒替换的完整功能边界及外部可见引脚负载假设。
四路 sigmoid ROM 无 enable，**每周期都有读取**；FIFO read 是 dequeue 代理，异步读地址变化和写穿透需要物理宏进一步校准。
RRAM 使用请求接受次数作为物理读事务代理；不能把行为仿真中的无条件数组求值当成已知实体功耗。

时钟树调用 `estimate_clock_network_power`，以实际映射网表、库 buffer 和线负载建立虚拟树。
不启用 `-include_registers`，并保持结果与模块总数独立，避免重复计算寄存器内部功耗和 sink 负载。
不假定 RTL 没有更新寄存器时就关闭时钟；未实施的 clock gating 不计收益。
扇出 8/16/32 是结构敏感性，**不是经物理设计校准的上下界**。
宏 clock pin 尚无库电容，因此现阶段是已表征逻辑的时钟树估算，不是完整物理 Tile CTS 功耗。
缺少 buffer、线负载或工具命令时输出 UNKNOWN，不生成任意比例的数字。

## 验证和资格

```console
python3 -B -m unittest discover -s tools/rev4_gu_power/tests -v
```

单元测试覆盖窗口完整性、VCD 重定时、dumpoff 排除、截断拒绝、单位换算、未知存储器、叶单元唯一归属、
功耗分量守恒、Tcl 字符转义和脚本语法。它不替代真实 VCS/DC/PX 执行。
PrimeTime 必须检查 activity_read/activity_after 的映射覆盖、check_power 的黑盒/传播缺口，以及 timing 的目标频率资格。
任何显示功耗的表格都保持“条件估计”；不升级为门级毛刺分析、post-route、整芯片或硅实测。

API 参考：Synopsys《PrimeTime Suite Tool Commands R-2020.09》的
[estimate_clock_network_power](https://studylib.net/doc/27140599/cmd)（厂商手册镜像）；
[PrimeTime PX User Guide](https://picture.iczhiku.com/resource/eetop/sYkefefZjIyJFmbB.pdf)
的 RTL VCD time-based 与层次报告接口。实际服务器命令可用性仍由运行日志验证。
