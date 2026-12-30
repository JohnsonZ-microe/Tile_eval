# Rev4 VCS 负向测试退出码修复 — 2026-12-30

用户提供的 VCS V-2023.12_Full64 日志表明，H 逻辑地址 72 的越界写在 55,000 ps（55 ns）触发预期的 FOUNDRY write out of range，并由 $fatal 结束仿真。旧 runner 同时强制退出码非零，导致已拒绝的访问被误报为没有拒绝。旧 JSON 未保存该项退出码；根据报错条件和用户提供的日志，退出码 0 是逻辑推断，不是独立读取的原始返回码。

本次只修改 runner、测试及文档；冻结 RTL、适配 RTL、testbench、存储映射、正常态控制值及流水延迟均不变。

## 验收规则与记录

- 仅负向测试允许退出码 0；必须观察到 Fatal:/FATAL: 诊断及对应的精确拒绝信息。
- 支持诊断正文位于同一行或紧邻下一行，以及现有 contract model 碰撞后缀。
- 缺失/错误诊断、混入其他 fatal、FAIL/error、信号终止和超时均失败。仅有关键词或仅有非零退出码不通过。
- 正向测试仍要求退出码 0、既定 PASS/覆盖标记和无 fatal。
- 每项负向结果在验收前保存退出码、日志路径/哈希、诊断匹配和失败原因。存储检查失败也会保存全回归 manifest。

## 本地验证

50/50 工具测试 PASS：原 32 项，加 18 项负向验收回归。覆盖用户提供的诊断、退出码 0/1、wrapper/contract 碰撞、缺失及错误 fatal、负向测试继续执行至 FAIL、超时、信号终止、正向拒绝 fatal，以及两级失败 manifest 的保存。测试中的 Python 子进程只输出解析样例，不代表 RTL 仿真。

新的 contract-build 生成及来源/生成文件哈希检查 PASS。冻结来源校验 PASS。本次未修改 RTL，因此不重复已有的 RTL 静态展开或数值参考回归，也不沿用旧动态 PASS 作为本补丁的远端复验结果。证据及哈希见 [negative-rejection-20261230.json](negative-rejection-20261230.json)。

## 远端复验

在服务器本地 Tile_eval 副本根目录检出本补丁提交，使用新的输出目录：

~~~console
python3 -B tools/rev4_gu_power/foundry/build.py contract-build --out ../rev4-contract-build-20261230-r2
python3 -u -B tools/rev4_gu_power/foundry/regress.py --build ../rev4-contract-build-20261230-r2 --out ../rev4-contract-vcs-20261230-r2 --test all
~~~

生成器哈希包含 runner，旧 build 不能直接复用。保留旧日志；不得篡改 build.json 或覆盖旧结果。全部回归通过后，仍只取得接口契约替身的动态资格。厂商模型、实际库、DC/PT 及物理时序资格继续分别记录。

当前：修正后的完整 VCS 回归待远端复验。用户这次日志证明了预期越界拒绝发生；不能由此认定所有存储、完整 Tile 或厂商宏验证已经完成。
