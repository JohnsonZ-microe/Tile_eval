# Rev4：寄存器 staging 与 foundry SRAM／ROM 适配

本目录实现 2026-12-29 确认的存储方案。冻结 rev4/、rev3/ 和历史 baseline 保持原样；生成器在新目录产生三个覆盖文件、连接模块和独立文件列表。功耗工具默认仍使用原行为版本。

**这是适配代码交付，不是厂商宏动态验证完成。** 当前主机没有 VCS/DC/PT；九种 ROM 内容需要补编译，远端完整模型、库视图和正常 trim 值尚未接入。生产模式缺项明确失败，不回退成行为数组。

## 映射

| 存储 | 实现 | 每 Tile 数量 | 容量 |
|---|---|---:|---:|
| X staging | 每 token 两个 512-bit 寄存器 | 4 token | 512 B |
| XS staging | 同上 | 4 token | 512 B |
| H data | 80×128 DPSRAM，每 bank 八片并宽 | 16 | 20 KiB |
| Y data | 128×128 DPSRAM，五组扩深、两片并宽、两个 bank | 20 | 40 KiB |
| FIFO payload | 128×128 DPSRAM | 4 | 8 KiB |
| FIFO metadata | 128×32 DPSRAM，使用 22 bit | 1 | 0.5 KiB |
| sigmoid | 4096×32 ROM，九种内容、每种四份 | 36 | 576 KiB |

DPSRAM 共 41 片、68.5 KiB，ROM 共 36 片。容量不是面积。权重存储没有计入；顶层默认 8192 行、原 TB/功耗流程 262144 行不变，后者仍只是仿真地址空间。

X/XS 数据为 8192 bit，LAT=2 输出、地址和 valid 流水另计。FIFO 新增 534-bit 队头旁路数据及选择状态，逻辑容量仍为 128 项。

[inventory/registers.csv](inventory/registers.csv) 列出 PE RF、GU snapshot、D commit buffer、weight-scale holds、H_UP slot、H scale、operand holds、返回队列、bias/CTX、有效位和计数器。为维持当前并行访问和时序，本次保留这些寄存器；H scale 等可另做 SRAM 适配，不表示物理上永远必须用触发器。

[inventory/elaborated_state.csv](inventory/elaborated_state.csv) 补充逐变量的完整声明位数：对 always_ff 中非阻塞赋值的目标去重，包含算术流水和控制状态；排除宏模型内部及未绑定 RRAM wrapper。本次得到 5,686 个状态声明、435,901 个声明位。部分字段或数组元素可能在综合中被裁剪，不能把该值当成实际触发器数。复现 check_sv.py 会重新输出 state_registers.csv。

| 分组 | 状态声明位数 |
|---|---:|
| PE | 340,990 |
| scheduler | 34,493 |
| Y accumulator | 26,372 |
| X/XS staging（含接口流水） | 12,362 |
| ACT | 11,230 |
| H buffer | 9,349 |
| bus/FIFO 控制与旁路 | 896 |
| 顶层控制 | 209 |

清单是逻辑声明。DC/PT 输出 standard_sequential_cells.csv 和 standard_sequential_count.txt，后者是时序单元实例数，不能在未检查 MBFF/latch 定义时当成触发器位数。算术流水未在手工表中完全展开，部分和不称为全 Tile 寄存器总量。

## ROM 补编译

完整表 SHA-256 为 b041becb8f31067459f0f9d9935d10af7cbe036817dc010a6624b41b89c6692c。

[rom_content/pages.json](rom_content/pages.json) 记录九份内容及哈希。每份 .hex 为 4096 行、每行一个 32-bit word、固定 LF：

| 内容 | 地址高四位 |
|---|---|
| rom0 | 0、1、2、8、9、A |
| rom1 | 3 |
| rom2 | 4 |
| rom3 | 5、6 |
| rom4 | 7 |
| rom5 | B |
| rom6 | C |
| rom7 | D、E |
| rom8 | F |

九种内容使用现有 4096×32 ROM 几何，须通过 compiler 生成唯一且一致的 Verilog/Liberty/LEF/GDS cell 名称。同一内容在四路分别实例化。现有 TS3N28HPCPA4096X32M8FBS 只有在实际内容匹配后才可替代其中一项。

这些 .hex 是逐 word 参考内容。若 compiler 要求 Intel HEX，使用其已验证的转换工具并保留转换/编译记录；不能把完整 65536-word 文件交给 4096-word 宏，也不能只改仿真初始化文件充当新的物理 ROM。

~~~console
python3 -B tools/rev4_gu_power/run.py rom-split --out /dfs/usrhome/eezhyzhao/Desktop/Products/rev4-rom-pages
~~~

## 远端配置与命令

以下在服务器本地 Products 下的 Tile_eval 工作副本根目录执行，兼容 csh/tcsh。先将本次适配代码与冻结 Rev4 依赖放到该工作副本；不要在 tsclient/Dropbox 共享目录内产生仿真 I/O。宏留在用户指定的 SRAMs 目录；运行产物使用独立 Products 目录，拒绝覆盖已有结果。

复制 [macros.example.json](macros.example.json) 到 Products/rev4_macros.json，填写：

- 实际 PVT、nom_voltage_v、nom_temperature_c；标准单元库也应选择对应 PVT。
- 每项的完整 Verilog 模型列表、Liberty、DB；可选 LEF/GDS。
- 从手册/完整模型确认 RTSEL/WTSEL/PTSEL/TRB；填写 normal_pins、pin_source 和 pin_source_locator。模板没有猜测 trim 值。
- 每个 ROM 的真实唯一 cell、content_words、compile_record。

三种 DPSRAM cell 固定为用户提供的名字。检查器核对模块参数、pin map、目标 Liberty cell 的功耗组、钟端电容以及标称电压/温度；二进制 DB 的实际链接由 DC/PT 再检查。厂商模型的依赖应完整列出，不得混入测试替身。

~~~console
python3 -B tools/rev4_gu_power/run.py macro-inspect --manifest /dfs/usrhome/eezhyzhao/Desktop/Products/rev4_macros.json
python3 -B tools/rev4_gu_power/foundry/build.py generate --manifest /dfs/usrhome/eezhyzhao/Desktop/Products/rev4_macros.json --out /dfs/usrhome/eezhyzhao/Desktop/Products/rev4-foundry-build
python3 -B tools/rev4_gu_power/foundry/build.py check --out /dfs/usrhome/eezhyzhao/Desktop/Products/rev4-foundry-build
python3 -B tools/rev4_gu_power/foundry/regress.py --build /dfs/usrhome/eezhyzhao/Desktop/Products/rev4-foundry-build --out /dfs/usrhome/eezhyzhao/Desktop/Products/rev4-foundry-regression --test all
~~~

回归先做存储逐周期对照、四路 ROM 全地址及越界/碰撞拒绝测试，再复用原向量生成器和原 runner 的 PASS/覆盖检查。完整回归是 seed=817、suite=full，包含六格式×1–4 token 和 yacc_direct。仅测存储使用 --test storage。VCS 不可用时明确报告 NOT RUN。

负向测试以 VCS 的预期 Fatal: 诊断为依据：同一行或紧邻下一行必须是对应的越界/碰撞信息。VCS V-2023.12 在 $fatal 后返回 0 的情况允许通过此负向检查；缺失诊断、意外 fatal、FAIL/error、信号终止或超时仍失败。正向测试仍要求退出码为 0 且没有 fatal。每项负向结果保存退出码、诊断匹配、失败原因及日志路径/哈希；存储检查失败也会写顶层 manifest。

更新 runner 后，旧 build 的生成器哈希将不再匹配。请保留旧结果，用新的 --out 目录重新运行 contract-build（或生产 generate），再启动回归；不要修改旧 build.json 的哈希绕过检查。2026-12-30 退出码修复记录见 [validation/negative-rejection-20261230.md](validation/negative-rejection-20261230.md)。

功耗配置沿用原 config.example.json，填写标准单元库、corner、clock buffer 和线负载：

~~~console
python3 -B tools/rev4_gu_power/run.py prepare --config /dfs/usrhome/eezhyzhao/Desktop/Products/gu_power_config.json --memory-impl foundry --macro-manifest /dfs/usrhome/eezhyzhao/Desktop/Products/rev4_macros.json --out /dfs/usrhome/eezhyzhao/Desktop/Products/rev4-foundry-power
python3 -B tools/rev4_gu_power/run.py preflight --run /dfs/usrhome/eezhyzhao/Desktop/Products/rev4-foundry-power
python3 -B tools/rev4_gu_power/run.py all --run /dfs/usrhome/eezhyzhao/Desktop/Products/rev4-foundry-power
~~~

prepare 保存源码快照、宏来源哈希及独立覆盖文件。simulate 先要求实际宏存储测试通过。DC 显式链接并保护 41+36 个宏，核对综合前后数量。厂商模型用于仿真，综合通过真实 DB 链接；RRAM wrapper 仍单独黑盒化。

PT 的 macro_power.csv 是叶单元功耗的子集，不能再与 submodule_power.csv 相加。foundry 模式拒绝事务能量附加模型，避免重复统计。macro_clock_coverage.csv 检查宏 CLK 是否进入 sink 枚举；缺失保留缺口。虚拟 CTS 不等于实际 CTS，权重缺口使完整 Tile 功耗继续未知。

## 本地验证与资格

~~~console
python3 -B -m unittest discover -s tools/rev4_gu_power/tests -v
python3 -B tools/rev4_gu_power/foundry/build.py contract-build --out /absolute/new/contract-build
python3 -B tools/rev4_gu_power/foundry/check_sv.py --build /absolute/new/contract-build --out /absolute/new/static-check
~~~

check_sv.py 需要已有 pyslang。contract-build 仅生成明确标记的接口测试替身；其中 trim 零值不是真实宏配置。生产检查器和功耗入口拒绝此构建。

H/Y 保持 LAT=2，宏读请求先寄存，深度选择与返回同步。FIFO 在 pop 边沿读下一队头，仅首项/同拍替换旁路；满时同时 push/pop 仍拒绝 push。实际宏读写同地址会终止仿真，不依赖不确定行为。

资格分为生成/数据校验、静态展开、接口契约 RTL、厂商模型 VCS、DC/PT、物理时序/CTS。参见 [VALIDATION.md](VALIDATION.md)；旧 Rev4 PASS 不自动转移给新版本。
