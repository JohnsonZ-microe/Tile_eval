# DeepSeek-V4.1-Flash TPOT and traffic accounting

Read-only composition of the current GU8 mapping evidence, raw-GU cycle model,
pinned official source and prior FFN/GPU/Host measurements. No production API,
RTL, opcode or historical evidence changes.

`analyze.py --out <new-directory>` produces Chinese Markdown, operator/traffic
CSV, PNG/SVG plots (Matplotlib), a complete JSON record, a GPU timing collection checklist and input/output
hash manifests. `--frequency-mhz 800` repeats with the independently archived
800 MHz FFN anchor. `--control-us` and `--link-gbps` expose budget assumptions.
`--workspace` selects the research workspace containing the frozen prior reports.
Use Python `-B`; output directories must not already exist.

The current10 placement includes two raw-GU matrices whose full model mapping
remains unverified. GU8 is also reported separately. Native FP32, K merging,
Norm/ADD and dynamic operators stay on A. Decode starts after 8192 cached tokens;
two adjacent phases capture the conditional compressed-key update.

The PCIe relay envelope is an explicit **budget contract**, not implemented
HDMA. Tile traffic is preserved (including sidebands, padding and dummy D).
Each synchronization stage has a 32 B application header and 32 B alignment.
Descriptor, completion and poll traffic is unknown. Host-GPU useful tensor
bytes are a separate ledger. Never call these bytes measured PCIe traffic.

F pass time is serial local service, not whole-chip latency. GPU transport
proxies come from old V3.2 RTX 6000D probes, with no claim of Flash calibration.
Every missing retained-GPU or integration time remains null. Full TPOT and
speedup remain null; the report supplies conditional expressions and break-even
thresholds. Common FFN service cancels from incremental comparisons.

From the Rev5 directory:

```text
python -B -m unittest discover -s studies/dsv41_tpot_traffic -p test_analysis.py -v
python -B studies/dsv41_tpot_traffic/analyze.py --out <new-result-directory>
python -B studies/dsv41_tpot_traffic/analyze.py --frequency-mhz 800 --out <new-800MHz-directory>
python -B studies/dsv41_tpot_traffic/verify.py --primary <new-result-directory> --sensitivity <new-800MHz-directory> --out <new-validation-directory>
```

Verification covers 12 accounting tests, 12 existing GU mapping tests, 8 raw
export tests, 12 cycle model tests, frozen inputs, input/output hashes and
frequency/byte conservation. This study does not rerun RTL or measure a GPU.
