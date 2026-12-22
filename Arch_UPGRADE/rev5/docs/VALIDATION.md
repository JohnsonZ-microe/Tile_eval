# Rev5 验证与证据边界

执行环境：Windows、本地 Python 3.13 / NumPy、pyslang 12.2.0。权威运行记录为 `results/verification.json`，包含执行命令和当前实现源文件 SHA256；各项日志单独保存。

## 已完成

- 19 个 Python unittest 方法通过。其中数值矩阵包含 8 个 D × 3 个 opcode × 8 种三路 dtype 组合；独立标量参考逐 primitive FP32 舍入，与功能模型按 bit 比较。另覆盖独立 Norm、常量/近常量、subnormal、数值错误、参数边界和释放/复位。
- D 覆盖 1、63、65、128、512、1536、7168、8192；包括空 Tile、非8倍数尾部和参数跨128B字边界。容量边界验证到 D=327680，越界拒绝。
- HUB模型检查64来源重排、重复统计、错误stage/epoch、空Tile零统计、全局溢出；物理phit编解码和64来源协议重放通过。它们不是64Tile RTL仿真。
- HDMA模型检查外层布局、长度/地址/容量、MAIN_READY残差栅栏、部分输出禁止成功完成、坏描述符顺序、doorbell、phase环绕、EGR消费前禁止复用槽位及reset。
- 冻结424个依赖文件和原42个扩展/结果文件哈希检查通过。源路径存在时同时核对源文件，未对原 Rev4 或旧原型写入。
- 32个RTL/testbench文件语法与展开检查0错误；保留警告/提示日志，不把静态检查当作综合或仿真。
- 展开 `tile_ffn_v5.yacc_u`，确认8个FP32乘法器、16个FP32加法器、2个SRAM实例；Norm/link/param模块没有额外浮点阵列。

## 已准备但未执行的动态验收

`tools/gen_vectors.py` 为 Tile 0、1、63 生成 **1191个数值情景 + 7个故障情景**；每个情景只实例化一个真实Tile，其余Tile的统计用于生成全局系数。文件覆盖四路dtype的全部16种组合。testbench检查每个上行phit、独占权切换、流水排空、输出信用耗尽、系数延迟、错epoch/身份、无信用发送、参数越界、非有限输入、提前release和运算中reset。

`tb_step_v5` 使用原全矩阵回归，并并列实例化原Rev4，比较同一输入下每个周期的up_valid、sync、err及有效payload/sideband。运行入口：

```sh
python scripts/run_vcs.py --suite all --step-suite full
```

**当前状态仍为“未完成动态验证”**：本机无VCS，runner记录not_run。Icarus补充尝试在冻结Rev4的package常量数组语法处停止，因此也没有成功的动态RTL结果。没有编辑原源码以适配该工具，没有将生成的测试情景计为已通过RTL测试。

## 尚不能宣称的结论

- STEP输出及周期不变：已有对照bench，待VCS通过。
- 新控制器在所有背压/复位组合下正确：有模型检查和RTL刺激，动态验收待完成。
- 全局64Tile统计树、HUB除法/开方和HDMA已完成芯片RTL：本阶段仅模型。
- 实际模型准确率、GPU RMSNorm bit一致、芯片频率/吞吐/面积/加速比：本阶段没有相应证据。

当前 finite 数值契约允许subnormal。RTL拒绝非有限输入和非有限中间结果；BF16导出溢出也必须报错并废弃整个操作。不存在用零替代缺失测量或用历史Rev4资格给Rev5自动背书的行为。
