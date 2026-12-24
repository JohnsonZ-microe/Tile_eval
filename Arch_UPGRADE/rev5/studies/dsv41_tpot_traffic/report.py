"""Chinese report for an evidence-qualified partial latency model."""


def render(d):
    schemes = d['schemes']
    cur = schemes['current10']['mean']; eight = schemes['gu8']['mean']; old = schemes['ffn-only']['mean']
    inc = cur['increment']; p = d['proxy']; cond = d['conditions']
    f = lambda x: f'{x:,.3f}'
    rows = [
        '# DeepSeek-V4.1-Flash：当前 AF 分工的 TPOT、逐算子延迟与 PCIe 流量', '',
        f"本报告针对固定版本的文本单 token decode：B=1、初始 context={cond['initial_context']}、R=4。"
        f"主频 {cond['frequency_mhz']:g} MHz，Host↔F 每方向有效负载带宽 {cond['link_GBps']:g} GB/s。"
        'A 侧沿用旧研究 RTX 6000D／pinned Host 环境，但没有 Flash 的逐算子实测。', '',
        '**结论：当前映射增加的 F 计算与通信已经可以给出条件预算；完整 TPOT 和加速比仍不能由现有证据唯一确定。** '
        f"按串行 pass、完整 Host 重放预算，10 项迁移增加 F 本地服务 {inc['F_local_ms']:.3f} ms/token，"
        f"Host↔F 链路预算 {inc['link_ms']:.3f} ms/token。加入旧软件栈的打包/拷贝代理后，"
        f"迁出的 A 侧 Linear 至少要节省 **{inc['increment_subtotal_ms']:.3f} ms/token + 未知集成净开销**，才有收益。"
        '这不是已测的 Flash 加速效果。', '',
        '## 1. 对照方案与资格', '',
        '|方案|F 侧|A 侧及资格|', '|---|---|---|',
        '|FFN-only|原 routed/shared FFN|其余全部在 A；保留旧条件架构模型资格|',
        '|GU8|FFN + 8 项 mode=0 GU 映射|wo_b、engram.wkv 暂留 A；8 项只有布局/命令/单 Tile 合成用例证据|',
        '|Current10（当前分工目标）|FFN + GU8 + wo_b/engram.wkv 的 raw GU|FP32 运算、K 合并、Norm/ADD/RoPE/动态注意力都在 A；两项 raw 全模型映射及物理 HDMA 尚未完成|', '',
        'Current10 是用户最近确定的分工目标，不能称为已经跑通的全模型部署。GU8 单列，避免把 raw GU 原语资格等同于两项完整映射。'
        '所有新增矩阵采用既有 FP8/FP32-scale 转换轨，官方格式原生等价及真实权重精度未验证。', '',
        '不复用旧 V3.2 投影/残差迁移的 279 ms 作为 Flash TPOT，也不把网页里的 100 μs/layer 占位数当作 GPU 测量。'
        '所有 pass 按当前 Host 脚本串行执行；未假设 N 分段多芯片并发、输入跨算子复用或 F→F 零拷贝。'
        '权重驻留是预算前提，完整 checkpoint 的映像、物理放置及 A 侧多 GPU 容量/通信仍未验证。', '',
        f"单是两个 Engram 哈希表，按官方 FP8 权重和每 32 元素一个 UE8M0 scale 就约需 **{d['engram_tables_bytes']/1e9:.3f} GB**。"
        '旧 RTX 6000D 测量是隔离层/边界探针，并没有验证 Flash 全模型驻留。分片、查表放置及可能的 offload 必须补充，相关通信未藏在零耗时假设中。', '',
        '## 2. F 侧逐算子 breakdown', '',
        '![已计入的迁移成本与 Host-F 流量预算](breakdown.png)', '',
        '|算子|平均调用/token|GU pass/调用|每次调用本地 μs|每 token 本地 ms|新增 Host↔F MB/token|',
        '|---|---:|---:|---:|---:|---:|']
    for r in cur['rows']:
        rows.append(f"|{r['operator']}|{r['calls']:g}|{r['GU_passes_per_call']:g}|{r['F_local_us_per_call']:.3f}|{r['F_local_ms']:.6f}|{(r['H2F_bytes']+r['F2H_bytes'])/1e6:.6f}|")
    rows += [f"|合计|{inc['calls']:g}|—|—|**{inc['F_local_ms']:.6f}**|**{(inc['H2F_bytes']+inc['F2H_bytes'])/1e6:.6f}**|", '',
        '这里的本地时间不是整芯片或端到端算子延迟：', '',
        '- GU8 每 pass 的 10,748 拍来自新映射单 Tile Verilator 合成测试。分解为 GU/导出 5,902、测试台间隔 2、D 清理 2,777、提交等待 2,048、discard-DRAIN 11、最终 fence 8 拍。'
        '包含清理的后半段不能删掉。',
        f"- raw GU 每 pass {d['raw_cycle_reference']['total_cycles']:,} 拍，调用现有周期模型，环境 x_gap=2、up_credit_period=19。它是 estimated / not_calibrated，未与 GU8 的 RTL 测量混称同等资格。",
        '- 上述两类都未覆盖 CTX 编程、64 Tile 树/HUB 收集、真实 DMA、Host 包处理和缺失同步。它们列在 U 未知项；不能按零解释。',
        '- FFN 的 gate/up、ACT、down 和 expert combine 是关联流水，现有端到端 FFN 证据不能无损拆成独立三个 GEMV。'
        f"共同 FFN 条件锚点是 **{old['historical_ffn_anchor_ms']:.6f} ms/token**，含旧模型 ingress/egress 与调度；不等于当前 Rev5 RTL 周期。"
        '它在对照的增量中抵消，未再次加一次 FFN PCIe 时间。', '',
        'FFN-components.csv 另外保留 6 行固定矩阵：routed gate/up/down 各 240 次/token，shared gate/up/down 各 40 次/token。'
        '其单独 latency 缺测，未把聚合 FFN 时间按 MAC 比例强行分配。', '',
        '## 3. A 侧逐算子 breakdown', '',
        'Flash 的 A 侧逐算子实际 latency 均缺测。下表提供必要的算子账本及可核算的权重读取工作量。'
        '“1 TB/s 等效读时”只是每次从显存读一遍权重/scale 的归一化成本，不是 RTX 6000D 的实测速率、roofline 完整下界或算子预测。'
        '缓存、激活访问、FP32 实际吞吐、kernel launch、TP 与 Host offload 均未包括。', '',
        '|保留 A 的固定矩阵|调用/token|K × N|原生执行格式|权重/scale MB/token|1 TB/s 等效读时 ms/token|实际延迟|',
        '|---|---:|---|---|---:|---:|---|']
    retained_weight = 0
    for o in d['operators']:
        if o['current_side'] != 'A':
            continue
        b = o['native_weight_read_bytes_per_call'] * o['mean_calls_per_token']; retained_weight += b
        rows.append(f"|{o['operator']}|{o['mean_calls_per_token']:g}|{o['K']} × {o['N']}|{o['native_A_format']}|{b/1e6:.6f}|{b/1e9:.6f}|未知|")
    rows += [f'|合计|—|—|—|{retained_weight/1e6:.6f}|{retained_weight/1e9:.6f}|未知|', '',
        '|保留 A 的非矩阵/合并阶段|平均调用/token|范围|实际延迟|', '|---|---:|---|---|']
    for o in d['A_retained']:
        rows.append(f"|{o['operator']}|{o['calls']:g}|{o['shape']}|未知|")
    rows += ['',
        f"迁出的 10 项矩阵共避免约 {inc['moved_A_weight_bytes']/1e9:.6f} GB/token 的单遍权重/scale 读取工作量。"
        '在假设 1 TB/s 有效读带宽下，其等效读时数值同为毫秒；不能据此直接断言 GPU Linear 实际耗时。'
        '完整逐行记录、原模型模块来源及待测字段见 A-breakdown.csv 和 gpu-latency-needed.json。', '',
        '## 4. PCIe traffic：计数边界与增量', '',
        '**实际新 Linear PCIe 流量尚无可运行 HDMA 路径或抓包，因此以下为可复算的预算，不是实测字节数。** '
        '三种边界分别保留：GPU↔Host 有效输入/结果、Tile 内部封包、Host↔F 完整重放包。'
        '主比较采用第三种；不能把它与只统计最终 BF16 张量的数字混用。', '',
        '每普通 GU pass：下行 17 CTX + GU + 83 X/XS、随后 D+72 zero-H、随后 DRAIN；'
        '合计 175 个 68 B 包。上行 320 HUP + 64 discard-Y，共 384 个 19 B phit。'
        'raw GU：下行 101 个 68 B 包，上行 576 个 19 B phit。'
        '这里含 Tile sideband；没有把广播下行再乘 64。', '',
        '预算封装沿用旧研究的 **32 B 应用头、32 B 对齐**：每个阶段单独封装，普通 GU 下行三包、上行两包；raw 各一包。'
        '所以普通 GU 每 pass 下行 12,064 B、上行 7,360 B；raw 下行 6,912 B、上行 10,976 B。'
        '这是显式的 Host relay 预算合同，不是已实现的 Linear PCIe opcode。'
        '描述符、完成通知、sync/poll 与 TLP/DLL 字节未知，另记未知，不进入此表。3.15 GB/s 已是有效负载预算，不重复扣链路编码效率。', '',
        '|方案（两相位平均）|Host→F B/token|F→Host B/token|合计 MB/token|比 FFN-only 增量 MB|增加百分比|总量倍数|',
        '|---|---:|---:|---:|---:|---:|---:|']
    for scheme in ['ffn-only','gu8','current10']:
        r = schemes[scheme]['mean']; s = r['increment']; h = d['historical_baseline']
        rows.append(f"|{scheme}|{h['input_bytes_per_token']+s['H2F_bytes']:,.0f}|{h['output_bytes_per_token']+s['F2H_bytes']:,.0f}|{r['relay_total_bytes']/1e6:.6f}|{r['relay_delta_bytes']/1e6:.6f}|{r['relay_delta_percent']:.3f}%|{r['relay_ratio']:.3f}×|")
    rows += ['',
        f"Current10 相对 GU8 再增加 {(cur['relay_total_bytes']-eight['relay_total_bytes'])/1e6:.6f} MB/token，"
        '来自 40 次 wo_b 和 2 次 Engram 的 K 分块输入与 FP32 部分和导出。'
        'wo_b 每调用 raw payload 55,296 B，Engram 每调用 221,184 B；这些是 Tile payload，外加 sideband/头后才得到上表。', '',
        f"在 CPU 去除 padding 并组装输出、GPU 每个逻辑算子只量化/拷贝一次的预算下，新增 GPU→Host 有效量化张量 {inc['useful_input_bytes']/1e6:.6f} MB/token，"
        f"新增 Host→GPU 有效结果/FP32 部分和 {inc['useful_output_bytes']/1e6:.6f} MB/token。"
        '它们是另一条 PCIe 链路的负载；若计算两条链路的总端口流量，应相加，不应简单把 Host↔F 总量乘二。'
        '零 D 数据和 CTX 可由 CPU 产生；FP32 合并仍在 GPU/A。CPU 打包耗时未知。', '',
        f"若“PCIe 总流量”包括 GPU↔Host 和 Host↔F **两条链路，每条链路计一次**，当前预算从 {old['both_pcie_legs_total_bytes']/1e6:.6f} 增至 "
        f"**{cur['both_pcie_legs_total_bytes']/1e6:.6f} MB/token**，增加 **{cur['both_pcie_legs_delta_bytes']/1e6:.6f} MB/token（{cur['both_pcie_legs_delta_percent']:.3f}%）**。"
        'GPU↔Host 基线沿用原 5312 B 输入记录（含 32 B 原应用头）及 10240 B 输出，每层一组；新增矩阵的头/补零在 CPU 侧生成，因此不重复上传到 GPU。'
        '两条链路的时间不能都用 F 端 3.15 GB/s 相除；GPU↔Host 已另用旧拷贝时间代理。', '',
        f"context 表示已缓存 token 数，首个 decode 的 start_pos={cond['initial_context']}。偶数 start_pos 时 ratio=2 压缩器还未凑满新组，indexer.wk 仅 l20 调用；"
        '奇数 start_pos 调用 l2/l8/l14/l20 四次。两相位均值 2.5 次；wkv/wgate 的 FP32 投影仍每 token 执行，不随 wk 一起减半。', '',
        '|start_pos|indexer.wk 次数|Current10 Host↔F B/token|新增 F 本地 ms|', '|---|---:|---:|---:|']
    for r in schemes['current10']['phases']:
        wk = next(x for x in r['rows'] if x['operator']=='indexer.wk')
        rows.append(f"|{r['start_pos']}|{wk['calls']}|{r['relay_total_bytes']:,.0f}|{r['increment']['F_local_ms']:.6f}|")
    rows += ['',
        '## 5. TPOT 条件表达式与盈亏阈值', '',
        '将原 FFN-only 中保留不变的 A 侧工作记为 **R**，10 项待迁移 GPU 矩阵的实际总耗时记为 **L**，'
        '未量化的集成、合并、驻留/TP 和代理误差记为 **U**。单位均为 ms/token。'
        '使用旧 FFN 条件服务和旧 GPU 边界调用代理得到：', '',
        f"- 原 FFN-only：`TPOT = {old['conditional_known_constant_ms']:.6f} + R + L + U_old`。",
        f"- Current10：`TPOT = {cur['conditional_known_constant_ms']:.6f} + R + U_current`。",
        f"- 盈亏条件：`L > {inc['increment_subtotal_ms']:.6f} + U_current - U_old`。", '',
        '**这些式子不是完整 TPOT 数值预测。** 公共常数沿用了旧架构 FFN 锚点；若当前 Rev5 FFN 服务实测为 F，两个式子都要加 '
        f"`F - {old['historical_ffn_anchor_ms']:.6f}`，对上述增量阈值无影响。未知 U 没有默认为零；额外控制档位 0 μs 只代表敏感性基准。", '',
        '|Current10 常数分项|ms/token|来源/资格|', '|---|---:|---|',
        f"|公共 FFN 服务|{old['historical_ffn_anchor_ms']:.6f}|原条件架构模型，已含原 Host-F 序列化|",
        f"|公共 FFN GPU 打包/拷贝/解包代理|{old['baseline_boundary_proxy_ms']:.6f}|V3.2 MoE 边界测量 × 40，跨形状代理|",
        f"|新增 F 本地执行|{inc['F_local_ms']:.6f}|GU8 RTL 边沿 + raw 模型；未含真实系统收集|",
        f"|新增 Host-F 序列化|{inc['link_ms']:.6f}|完整重放包 / 有效负载带宽；与计算串行|",
        f"|新增 GPU 输入量化/打包代理|{inc['proxy_pack_ms']:.6f}|每逻辑算子一次 × 旧环境中位数|",
        f"|新增 GPU-Host 拷贝代理|{inc['proxy_copy_ms']:.6f}|每逻辑算子一入一出 × 旧环境中位数|",
        f"|额外提交控制预算|{inc['control_ms']:.6f}|{cond['control_us']:g} μs/Host 下行阶段提交|",
        '|保留 A、K 合并、CTX/物理树/HDMA、CPU 包处理、TP|未知|不得填零|', '',
        f"旧环境代理每调用：pack={p['pack']['ms']*1000:.3f} μs，D2H={p['d2h']['ms']*1000:.3f} μs，H2D={p['h2d']['ms']*1000:.3f} μs。"
        '它们取原 61 层各相应探针均值的中位数，不根据 Flash 维度线性缩放。'
        '原输入探针长度 1536/7168/16384，Flash 并不相同，尤其 wo_a 输入及大结果超过原探针；因此只作为旧 Python 软件栈固定调用成本情景，不能当作实测或保证上/下界。'
        '一次逻辑调用聚合 group/N/K 输入的 GPU 打包是预算假设，当前 CPU 参考适配并未提供该优化 GPU 实现。', '',
        '为了看清软件栈的影响，另列“只含已计入的 F 本地 + 链路”部分阈值；它未包括任何打包、拷贝、merge 或未知集成，不能冒充完整盈亏条件。', '',
        '|每提交额外控制 μs|GU8 完整已计入部分阈值 ms|Current10 完整已计入部分阈值 ms|Current10 仅 F+链路+控制 ms|',
        '|---:|---:|---:|---:|']
    scan = d['control_sensitivity']
    for control in [0,1,2,5,10,20,50]:
        a = next(x for x in scan if x['scheme']=='gu8' and x['control_us']==control)
        b = next(x for x in scan if x['scheme']=='current10' and x['control_us']==control)
        rows.append(f"|{control}|{a['known_break_even_A_saved_ms']:.6f}|{b['known_break_even_A_saved_ms']:.6f}|{b['hardware_link_only_ms']:.6f}|")
    rows += ['',
        f"Current10 每 token 有 {inc['submissions']:g} 次新增 Host 下行阶段提交：每 mode0 pass 为 GU/输入、D/零 H、DRAIN 三次；raw 为一次。"
        '这不是每个 flit 收一次控制延迟，也不是每个逻辑 Linear 只收费一次。额外控制时间与未知固定同步开销分开。', '',
        '## 6. 可复现与下一项测量', '',
        '计算代码位于 Dropbox 的 `Arch_UPGRADE/rev5/studies/dsv41_tpot_traffic`，未修改 RTL、原周期模型、旧报告或冻结清单。'
        'inputs.json 绑定代码、官方源码、旧测量及映射时序的 SHA-256；outputs.json 绑定本次产物。'
        '逐项 GPU 采样待填清单为 gpu-latency-needed.json，null 表示缺测。', '',
        '```powershell',
        "$rev5 = 'C:/Users/Administrator/Dropbox/LNS_DSE/Tile_eval/Arch_UPGRADE/rev5'",
        "& 'C:/ProgramData/miniconda3/python.exe' -B \"$rev5/studies/dsv41_tpot_traffic/analyze.py\" --out '<新的输出目录>'",
        "& 'C:/ProgramData/miniconda3/python.exe' -B \"$rev5/studies/dsv41_tpot_traffic/analyze.py\" --frequency-mhz 800 --out '<新的800MHz输出目录>'",
        "& 'C:/ProgramData/miniconda3/python.exe' -B -m unittest discover -s \"$rev5/studies/dsv41_tpot_traffic\" -p test_analysis.py -v",
        '```', '',
        '要把表达式收敛为可报告的完整 TPOT，需要 Flash 的 A 侧逐阶段测量、两项 raw 的完整映像/收集映射，以及实际 CTX/Host/tree/HDMA 时序。'
        '本报告已给出每个矩阵/保留阶段、消息边界及缺测项，不把模型验证、补充单 Tile 仿真、VCS、64 Tile 系统或模型质量混为一项资格。', '']
    return '\n'.join(rows)
