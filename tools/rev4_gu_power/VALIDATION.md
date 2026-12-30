# 本次脚本验证：2026-12-29

| 检查 | 结果 | 资格边界 |
|---|---|---|
| Python 单元测试 | 11/11 PASS | 窗口、重定时、拒绝覆盖、缺失功耗拒绝、分组/能量/单位、Tcl 转义 |
| 原生 Rev4 TB + 新探针静态展开 | PASS，0 errors、3 条原有 warnings | pyslang 12.2.0；不等于 VCS 动态通过 |
| Python 3.6 语法解析 | PASS | 当前 Python 的 3.6 grammar 检查；不是 CentOS 运行认证 |
| 完整 FP4、4-token 参考向量生成 | PASS | 复用冻结生成器，未运行 RTL |
| VCS / Design Compiler / PrimeTime PX | **未运行** | 当前主机未发现这三个可执行文件 |
| 功耗与时钟树数值 | **尚无** | 需要服务器工具/许可证及具体工艺库、buffer、线负载配置 |

生成的参考场景：K=5120、160 个 K 块、36 Gate + 36 Up、bias 开启；
1,440 次 PE 事务、1,602 次 RRAM 读取、18 拍 H_UP。
完整原测试台还会执行 D 与原有错误检查，向量共 645 个下行 flit、59 个预期上行 beat。
功耗探针只打开 GU 窗口，不能把整场景全部时间平均成 GU 功耗。

源码与向量哈希、本地测试原始日志保存在：
`Tile_eval/.rev5-validation/rev4-gu-power-20261229/checks.json` 及同目录日志。
参考输入位于 `functional-fp4-n4/vectors/`。

没有修改 `rev4/`、`rev3/`、冻结 baseline 或历史 VCS 记录。
已有 Rev4 2026-11-18 的 VCS PASS 不能自动转移为本次新探针的动态资格。
未来服务器报告应继续区分：活动自检通过、综合完成、PT 条件功耗、宏建模、实际 CTS/布线和整芯片签核。
