# Rev5 远端同步与剩余完整仿真

本机工作仓库：`C:/Users/Administrator/Dropbox/LNS_DSE/Tile_eval`。
Rev5 入口：`Arch_UPGRADE/rev5`。本次迁移只完成同步准备和本地复验，没有自动启动远端 VCS。

## 1. 在已配置 VCS 的 Linux 终端准备独立目录

先沿用服务器已有的 VCS/许可证初始化方法；若原终端是 tcsh，完成初始化后进入 Bash。以下命令在 Bash 执行。Python 需 3.11 或更高；requirements.txt 固定 NumPy 2.3.3 和 pyslang 12.2.0。

```bash
set -euo pipefail
command -v "${VCS:-vcs}"
python3 --version

export REV5_TAG="vcs-rev5-$(date +%Y%m%d-%H%M%S)-$$"
export REV5_RUN="/staff/ee/eezhyzhao/Desktop/Products/$REV5_TAG"
export REV5_LOG="/staff/ee/eezhyzhao/Desktop/Products/logs/$REV5_TAG"
mkdir -p "$REV5_RUN" "$REV5_LOG"
git clone https://github.com/JohnsonZ-microe/Tile_eval.git "$REV5_RUN/source"
cd "$REV5_RUN/source"
git rev-parse HEAD | tee "$REV5_LOG/source-commit.txt"
```

核对 source-commit.txt 是本次推送的提交（或明确选择的后续提交），再继续。若服务器不能访问 GitHub，可用已同步的 tsclient 仓库：以 `git clone --no-hardlinks "$HOME/tsclient/Tile_eval" "$REV5_RUN/source"` 替代上面的 clone 命令；实际共享挂载点应先确认，不能同时执行两种 clone。仿真 I/O 始终在本地 Products 内。

```bash
python3 -m venv "$REV5_RUN/venv"
source "$REV5_RUN/venv/bin/activate"
cd "$REV5_RUN/source/Arch_UPGRADE/rev5"
python -m pip install -r requirements.txt

# 隔离副本内规范化生成的 STEP bench，然后保存本次静态证据。
python tools/gen_legacy_bench.py
python scripts/verify.py > "$REV5_LOG/preflight.log" 2>&1
cp results/verification.json "$REV5_LOG/preflight-verification.json"
```

preflight 必须成功；其 dynamic_rtl=not_run 是正常的，因为它只进行模型与静态检查。不要在原中文目录或迁移前原型中运行这些命令。离线服务器应从已批准包源准备 requirements 中的对应依赖，不更改版本来掩盖安装失败。

## 2. 启动全部剩余动态回归

接着在同一终端、同一 Rev5 目录执行：

```bash
nohup bash -c '
  python -u scripts/run_vcs.py --suite all --step-suite full
  rc=$?
  for result in results/vcs-*; do
    [ -d "$result" ] || continue
    # 导入的历史 not_run 记录保留在源码树；只收集本次 VCS 运行。
    [ -f "$result/generate-vector.log" ] || continue
    dest="$REV5_LOG/$(basename "$result")"
    mkdir -p "$dest"
    for file in "$result/manifest.json" "$result"/*.log; do
      [ -f "$file" ] && cp "$file" "$dest/"
    done
  done
  printf "%s\n" "$rc" > "$REV5_LOG/exit_code.txt"
  exit "$rc"
' > "$REV5_LOG/launcher.log" 2>&1 < /dev/null &
echo $! > "$REV5_LOG/launcher.pid"
```

真实结果位于 `source/Arch_UPGRADE/rev5/results/vcs-<本次时间戳>/`。runner 按顺序生成刺激、编译/运行 Tile 0、1、63，然后运行原全矩阵 STEP 回归及 Rev4 shadow 逐周期对比。VCS 默认每次向量编译/运行限时 1800 秒，STEP 刺激生成/运行限时 7200 秒；超时会失败，不能当作通过。

runner 目前不支持 Rev4 的 `--test`、`--waves`、`WAVES` 或 PRODUCTS_DIR/LOGS_DIR 重定向；因此上面先在 Products 下建立完整独立源码副本。不要在运行时修改这份副本。

## 3. 看进度并验收

```bash
tail -f "$REV5_LOG/launcher.log"
# 查看各阶段具体日志：
ls -dt results/vcs-*
# 对本次目录执行 tail -f <目录>/compile-vec0.log 或 run-vec0.log 等。
```

launcher 在子进程期间可能安静；以实际阶段日志和进程为准。全部通过必须同时满足：

- `$REV5_LOG/exit_code.txt` 为 0。
- **本次** `results/vcs-*/manifest.json` 的 dynamic_rtl 为 passed。
- run-vec0.log、run-vec1.log、run-vec63.log 各有 REV5_VECTOR_PASS。
- run-step.log 有 PASS tile，且无 shadow 差异、fatal、timeout。

不能用导入的历史结果、preflight 的 verification.json 或仅仅生成 1191+7 个刺激来宣称 RTL 通过。失败后保留完整目录；修复在本机 Tile_eval 进行，提交后使用新的服务器工作副本复验。

按需分段复验（不能代替完整最终验收）：

```bash
python scripts/run_vcs.py --suite vector
python scripts/run_vcs.py --suite step --step-suite full
```

## 4. 归档与回传

确认进程退出后，在另一个终端归档，保留源码、提交 SHA、全部 manifest、日志、向量、rram.hex；不要只有摘要。

```bash
export REV5_EVIDENCE="$REV5_RUN-evidence.tgz"
tar --exclude='./venv' -czf "$REV5_EVIDENCE" -C "$REV5_RUN" .
(cd "$(dirname "$REV5_EVIDENCE")" && sha256sum "$(basename "$REV5_EVIDENCE")" > "$(basename "$REV5_EVIDENCE").sha256")
# 另将 "$REV5_LOG" 日志目录一并回传；共享目录仅作复制目标。
```

现有 vdi_push_logs 服务若已配置，可用 `~/vdi_push_logs.sh --once` 回传 Products/logs 下的记录；它不能代替完整源代码与原始刺激归档。本次脚本写入 exit_code.txt 以兼容既有完成判定。

## 范围

仍待实际 VCS 的是单 Tile 动态数值/故障回归与 STEP 周期一致性。64 Tile 统计树、真实 HUB 标量单元、HDMA/CDC/PCIe 驱动及综合时序属于后续实现，不会因为本次全套命令通过而获得资格。
