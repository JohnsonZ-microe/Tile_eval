# Rev4 隔离改造 — Arch_UPGRADE v0.2

本目录实际包含可执行功能模型和 RTL 基础改造。完整 RMSNorm/LayerNorm 硬件尚未接通；不能将“功能模型通过”读作“整芯片实现完成”。原 Rev4 固定 H=5120、D 输出 80 列的 FFN 路径未被泛化为 DeepSeek 全模型实现；向量路径独立按有效长度访问 y-bank。

## 文件与实现范围

| 文件 | 已实现内容 | 限制 |
|---|---|---|
| model/upgrade.py | 64 Tile 分片、BF16 RNE/FP32、ADD/融合 RMSNorm/三扫描 LayerNorm、RRAM 参数镜像、双 bank 生命周期 | 功能级，串行 lease；不是周期/背压仿真 |
| tests/test_upgrade.py | 多维度与精度组合、FP64 独立数学参考、尾部 NaN 污染隔离、残差保留、身份与容量检查 | 合成向量；不代表模型准确率或 GPU 逐位一致 |
| rtl/pe4_yacc_upgrade.sv | 在原 Rev4 两个 SRAM 实例前增加向量端口 mux、独占 lease 和冲突标志 | 未替换源工程 top；旧 live V 位必须清空，未实现驻留 STEP 直接交接 |
| rtl/pe4_vec_bank_port.sv | 256-bit raw 行读写、byte-enable、范围检查、单请求与持有响应 | 不管理 token 身份；身份由 HUB 调度层负责 |
| rtl/pe4_vec_add.sv | 完整装载主分支 A 后，逐行接残差，复用 pe3_add 单元设计，将结果写 B | 8 路独立 adder 实例，非 YADD 物理共享；需要外部全局 MAIN_READY barrier |
| rtl/pe4_vec_codec.sv | BF16/FP32 数据解包/打包，BF16 RNE | 包 framing、valid_count 和端口握手仍需上层处理 |
| rtl/pe4_param_reader.sv | RAW_FP32/128 B 参数字读出、范围与尾元素检查、有界 outstanding | RRAM arbiter、参数区 PGM/清单、Norm γ/β 暂存未接通 |
| rtl/arch_upgrade_pkg.sv | 确认的 opcode 常量、工作版 type/subtype 常量 | 不是 HDMA opcode dispatcher，不是已冻结线上编码 |
| tools/derive_yacc.py | 从冻结 baseline 重新生成 YACC 扩展 | --check 可检查派生文件是否漂移 |
| tools/check_rtl.py | 用 pyslang 做语法/展开检查 | 不运行 RTL，不做综合，不证明浮点或竞争时序正确 |
| tools/verify.py | 执行功能测试、源文件哈希与派生检查，导出结果与示例 trace | 结果见 results/，证据与未测项分开 |

原文件快照位于 baseline/rev4 与 baseline/rev3，22 个文件的来源及 SHA256 见 source_manifest.json；原源码目录未修改。新增 reader 不改变原 RRAM_LAT=3、y-bank LAT=2 的存储模型。

## 接口集成要求

1. 替换顶层实例时将 `pe4_yacc` 改为 `pe4_yacc_upgrade`，原端口保持语义；向量请求连接新 raw port。HUB/Tile 控制器先停止 STEP、清空原 live V、排空 PE/commit/drain/预取，再置 `vec_resources_free` 和 `vec_lock_req`。
2. 收到 grant 后允许主分支装载。`pe4_vec_add.main_loaded` 可供 HUB 收集；64 Tile 全部 MAIN_READY 后，才发送残差 valid。ADD 的上游输入是已经过规定分支舍入、提升到 FP32 的行；不能将未舍入 MoE 部分和直接输入。
3. 同一个 bank lease 内串行选择 ADD、Norm、读出消费者访问 raw port，不允许多控制器同时驱动。Norm 控制器当前未实现。融合时 ADD 的 `out_bf16=0`，由后续 Norm/导出决定舍入。
4. `pe4_param_reader` 连接共享 RRAM arbiter 的独占租约端。保证没有旧请求返回，lease 保持到 reader busy=0；PGM 写入与读计算互斥。Γ/β 暂存、参数版本和地址区间来自编译后的统一映射。
5. 错误时结果句柄无效。返回数据、完成标志和资源释放顺序要经动态仿真；本版冲突检测是集成保护，不能代替外部 scheduler。

## 复现

在本目录运行，Python 需要 NumPy；本机使用 C:/ProgramData/miniconda3/python.exe。以下 Python 命令不需要 GPU：

```powershell
python tools/verify.py
python tools/derive_yacc.py --check
python -m unittest discover -s tests -v
```

可选静态 RTL 检查依赖 pyslang 12.2.0。本地依赖放 .deps，不修改源工程环境：

```powershell
python -I -m pip --isolated install --disable-pip-version-check --no-input --no-cache-dir --target .deps pyslang==12.2.0
python tools/check_rtl.py
```

results/verification.json 保存 Python/NumPy 版本、测试数量、源码清单核对和数值诊断；results/example-layernorm-7168.json 保存可追溯的 bank/统计/参数读取记录；results/rtl-check.json 与 rtl-diagnostics.txt 保存静态检查结果及全部 warning。

动态 RTL 仿真、STEP 回归仿真、HUB/树网络集成、Norm 浮点 IP、真实模型权重测试、周期模型、综合和时序仍待完成。当地未发现可用 Verilog 仿真器，因此没有用静态检查替代它们的通过状态。
