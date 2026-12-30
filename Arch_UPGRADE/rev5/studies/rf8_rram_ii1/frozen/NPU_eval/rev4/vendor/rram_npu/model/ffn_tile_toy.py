#!/usr/bin/env python3
"""Reduced FFN phase on 2 tiles: maps every FFN step to tiles and checks it.

Toy configuration (NOT spec numbers): T=2 tiles, H=4, I=4, R=2 tokens per pass,
top-2 routed experts per token plus the shared expert. Quantizers, RRAM word
packing, biases and the BF16 cast are left out so the arithmetic stays readable.

The tiled computation (column split of gate/up, h all-gather, column split of
down, FP32 y bank) is checked against the same FFN computed unsplit.

Usage:
  python3 model/ffn_tile_toy.py                       # print the trace
  python3 model/ffn_tile_toy.py --html docs/product_intro/06-ffn-tile-mapping.html
"""
import argparse
import math
import random

T, H, I, R = 2, 4, 4, 2          # tiles, hidden, intermediate, tokens per pass
C_I = I // T                     # gate/up columns per tile (intermediate)
C_H = H // T                     # down output columns per tile (hidden)
SHARED_W = 1.0
PASS_ORDER = ['E0', 'E1', 'E2', 'S']   # S = shared expert, runs once per token
NAMES = {'E0': 'routed E0', 'E1': 'routed E1', 'E2': 'routed E2', 'S': 'shared'}

rng = random.Random(7)
VALS = [-1, -0.75, -0.5, -0.25, 0.25, 0.5, 0.75, 1]


def mat(rows, cols):
    return [[rng.choice(VALS) for _ in range(cols)] for _ in range(rows)]


EXPERTS = ['E0', 'E1', 'E2', 'S']
W = {e: {'g': mat(H, I), 'u': mat(H, I), 'd': mat(I, H)} for e in EXPERTS}
X = [[1.0, -0.5, 2.0, 0.5], [0.5, 1.0, -1.0, 2.0]]
# (expert, normalized weight) per token; top-2 routed, weights sum to 1
ROUTE = {0: [('E0', 0.6), ('E1', 0.4)], 1: [('E1', 0.7), ('E2', 0.3)]}
TOP_K = len(ROUTE[0])
assert all(len(ROUTE[tok]) == TOP_K for tok in range(R))


def pass_tokens(e):
    if e == 'S':
        return [(tok, SHARED_W) for tok in range(R)]
    return [(tok, w) for tok in range(R) for (ee, w) in ROUTE[tok] if ee == e]


def silu(v):
    return v / (1.0 + math.exp(-v))


def dot_cols(vec, m, cols):
    return [sum(vec[i] * m[i][c] for i in range(len(vec))) for c in cols]


def tile_cols(t, width):
    return range(t * width, (t + 1) * width)


def col_label(t, width):
    """Column span of tile t as text, e.g. '0–1' (or '0' for one column)."""
    lo = t * width
    hi = lo + width - 1
    return f"{lo}–{hi}" if hi > lo else f"{lo}"


def run():
    """Tiled FFN phase. Returns per-pass trace and final per-token y."""
    bank = {(t, tok): [0.0] * C_H for t in range(T) for tok in range(R)}
    trace = []
    for e in PASS_ORDER:
        toks = pass_tokens(e)
        rec = {'expert': e, 'toks': toks, 'gu': {}, 'h_slice': {}, 'h_full': {},
               'y': {}, 'bank_after': None}
        # GU + ACT: tile t owns intermediate columns t*C_I .. ; WPLACE = h
        for t in range(T):
            for tok, w in toks:
                g = dot_cols(X[tok], W[e]['g'], tile_cols(t, C_I))
                u = dot_cols(X[tok], W[e]['u'], tile_cols(t, C_I))
                rec['gu'][(t, tok)] = (g, u)
                rec['h_slice'][(t, tok)] = [w * silu(gv) * uv for gv, uv in zip(g, u)]
        # h all-gather: every tile receives all slices in tile order
        for tok, _ in toks:
            rec['h_full'][tok] = [v for t in range(T) for v in rec['h_slice'][(t, tok)]]
        # down: tile t owns output columns t*C_H .. ; accumulate FP32 into its bank
        for t in range(T):
            for tok, _ in toks:
                yp = dot_cols(rec['h_full'][tok], W[e]['d'], tile_cols(t, C_H))
                rec['y'][(t, tok)] = yp
                bank[(t, tok)] = [a + b for a, b in zip(bank[(t, tok)], yp)]
        rec['bank_after'] = {k: list(v) for k, v in bank.items()}
        trace.append(rec)
    final = {tok: [v for t in range(T) for v in bank[(t, tok)]] for tok in range(R)}
    return trace, final


def unsplit():
    """Same FFN with no tiles: the reference for the checks."""
    ref = {tok: [0.0] * H for tok in range(R)}
    for e in PASS_ORDER:
        for tok, w in pass_tokens(e):
            g = dot_cols(X[tok], W[e]['g'], range(I))
            u = dot_cols(X[tok], W[e]['u'], range(I))
            h = [w * silu(gv) * uv for gv, uv in zip(g, u)]
            y = dot_cols(h, W[e]['d'], range(H))
            ref[tok] = [a + b for a, b in zip(ref[tok], y)]
    return ref


def check(trace, final, ref):
    diff = max(abs(final[tok][c] - ref[tok][c]) for tok in range(R) for c in range(H))
    assert diff < 1e-12, diff
    for rec in trace:
        for tok, w in rec['toks']:
            g = dot_cols(X[tok], W[rec['expert']]['g'], range(I))
            u = dot_cols(X[tok], W[rec['expert']]['u'], range(I))
            h = [w * silu(gv) * uv for gv, uv in zip(g, u)]
            assert all(abs(a - b) < 1e-12 for a, b in zip(h, rec['h_full'][tok]))
    return diff


# ---------- formatting ----------

def fmt(v):
    s = f"{v:.3f}"
    return "0.000" if s == "-0.000" else s


def clean(v):
    """Round for printing; maps -0.0 to 0.0."""
    r = round(v, 3)
    return 0.0 if r == 0 else r


def vec(v):
    return '<span class="mono">[' + ", ".join(fmt(x) for x in v) + "]</span>"


def mtx(m):
    return "\n".join(" ".join(f"{v:>6.2f}" for v in row) for row in m)


def table(headers, rows, num_cols=()):
    out = ['<div class="tblwrap"><table class="tbl compact">']
    out.append("  <tr>" + "".join(
        f'<th class="num">{h}</th>' if i in num_cols else f"<th>{h}</th>"
        for i, h in enumerate(headers)) + "</tr>")
    for row in rows:
        out.append("  <tr>" + "".join(
            f'<td class="num">{c}</td>' if i in num_cols else f"<td>{c}</td>"
            for i, c in enumerate(row)) + "</tr>")
    out.append("</table></div>")
    return "\n".join(out)


def plabel(i, e):
    return f"P{i + 1} · {NAMES[e]}"


def build_html(trace, final, ref, diff):
    rows_pass = []
    for i, e in enumerate(PASS_ORDER):
        toks = ", ".join(f"tok {tok} (w {w:.2f})" for tok, w in pass_tokens(e))
        rows_pass.append([plabel(i, e), toks])

    # Per-tile weight blocks for E1 (used in pass P2, which serves both tokens)
    def tile_blocks(t):
        cols_gu = list(tile_cols(t, C_I))
        cols_d = list(tile_cols(t, C_H))
        gu = [a + b for a, b in zip([[row[c] for c in cols_gu] for row in W['E1']['g']],
                                    [[row[c] for c in cols_gu] for row in W['E1']['u']])]
        d = [[row[c] for c in cols_d] for row in W['E1']['d']]
        return mtx(gu), mtx(d)

    gu_rows, act_rows, down_rows = [], [], []
    for i, rec in enumerate(trace):
        e = rec['expert']
        for tok, w in rec['toks']:
            for t in range(T):
                g, u = rec['gu'][(t, tok)]
                gu_rows.append([plabel(i, e), f"tile {t}", f"tok {tok}", vec(g), vec(u)])
                act_rows.append([plabel(i, e), f"tile {t}", f"tok {tok}", f"{w:.2f}",
                                 vec(rec['h_slice'][(t, tok)])])
        for tok, _ in rec['toks']:
            for t in range(T):
                down_rows.append([plabel(i, e), f"tile {t}", f"tok {tok}",
                                  vec(rec['y'][(t, tok)])])
    gather_rows = []
    for i, rec in enumerate(trace):
        for tok, _ in rec['toks']:
            gather_rows.append([plabel(i, rec['expert']), f"tok {tok}"] +
                               [vec(rec['h_slice'][(t, tok)]) for t in range(T)] +
                               [vec(rec['h_full'][tok])])
    gather_head = ["Pass", "Token"] + [f"Tile {t} slice" for t in range(T)] + ["Full h (all tiles)"]
    bank_rows = []
    for tok in range(R):
        for t in range(T):
            bank_rows.append([f"tok {tok}", f"tile {t}"] +
                             [vec(rec['bank_after'][(t, tok)]) for rec in trace])
    egress_rows = []
    for tok in range(R):
        egress_rows.append([f"tok {tok}", vec(final[tok]), vec(ref[tok]),
                            f"{max(abs(a - b) for a, b in zip(final[tok], ref[tok])):.1e}"])

    x_rows = [[f"tok {tok}", vec(X[tok])] for tok in range(R)]
    route_rows = [[f"tok {tok}", ", ".join(f"{e} (w {w:.2f})" for e, w in ROUTE[tok]),
                   f"{SHARED_W:.1f}"] for tok in range(R)]
    blocks = [tile_blocks(t) for t in range(T)]
    gu_html = "\n".join(
        f"<div>\n<b>Tile {t} GU block</b> (gate cols {col_label(t, C_I)} | up cols {col_label(t, C_I)})\n"
        f"<pre><code>{blocks[t][0]}</code></pre>\n</div>" for t in range(T))
    d_html = "\n".join(
        f"<div>\n<b>Tile {t} D block</b> (output cols {col_label(t, C_H)})\n"
        f"<pre><code>{blocks[t][1]}</code></pre>\n</div>" for t in range(T))
    pass_bank_head = ["Token", "Tile"] + [plabel(i, e) for i, e in enumerate(PASS_ORDER)]
    bank_names = " | ".join(f"tile {t} bank" for t in range(T))
    egress_head = ["Token", f"Tiled y ({bank_names})", "Unsplit reference", "max |tiled − ref|"]
    x_head = f"x (H = {H})"
    multi = [e for e in PASS_ORDER if e != 'S' and len(pass_tokens(e)) > 1]
    n_multi = max((len(pass_tokens(e)) for e in multi), default=1)
    step2_sub = (f"Each expert is one pass. {', '.join(multi)} is chosen by {n_multi} tokens, so its pass "
                 f"holds {n_multi} tokens (R = {R}). The shared expert runs as its own pass on all {T} tiles here.")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>6 · FFN tile mapping — RRAM FFN Accelerator</title>
<link rel="stylesheet" href="style.css">
</head>
<body>

<header class="topbar">
  <div class="wrap">
    <span class="brand">RRAM FFN Accelerator — Product Introduction</span>
    <nav>
      <a href="index.html">Overview</a>
      <a href="01-architecture.html">1 · Inside the chip</a>
      <a href="02-how-it-works.html">2 · How it works</a>
      <a href="03-worked-examples.html">3 · Worked examples</a>
      <a href="04-model-support.html">4 · Model support</a>
      <a href="05-deployment.html">5 · Deployment</a>
      <a href="06-ffn-tile-mapping.html" class="active">6 · FFN tile mapping</a>
    </nav>
  </div>
</header>

<main class="wrap">

<h1>6 · FFN tile mapping</h1>
<p class="lede">
  This page follows one whole FFN phase (gate/up, SwiGLU, all-gather of h, down, and the FP32 sum across experts)
  through a reduced configuration: <b>{T} tiles, H = {H}, I = {I}, {R} tokens per pass</b>, top-{TOP_K} routed experts per token
  plus the shared expert. Every number is a <b>toy value</b> from that configuration, not a spec number. The
  mapping rule is the spec's: each tile owns a column slice of gate/up and a column slice of down, h is
  all-gathered to every tile, and each tile keeps its own FP32 y bank.
</p>

<h2>Reduced configuration and the spec it stands for</h2>
<p class="sub">Shapes are from <span class="mono">docs/architecture.md</span> §4.1 (V4.1, 64 tiles). The toy keeps the same split rule, with fewer columns per tile.</p>
{table(["Quantity", "Toy (this page)", "V4.1 (spec)"], [
    ["Tiles", f"{T}", "64"],
    ["Hidden H", f"{H}", "5120"],
    ["Intermediate I per expert", f"{I}", "2304"],
    ["Gate/up columns per tile", f"{C_I}", "36 (over all H rows)"],
    ["Down output columns per tile", f"{C_H}", "80 (over all I rows)"],
    ["Tokens per pass R", f"{R}", "4"],
    ["Routed experts per token (top-k)", str(TOP_K), "6 (weights normalized, routed_scale 1.5)"],
    ["Activation / weight formats", "identity (none)", "per-32 UE8M0 + FP8 E4M3; FP4 routed, FP8 shared"],
], num_cols=(1, 2))}

<h2>The eight steps, one tile at a time</h2>
<div class="flow">
  <div class="step io"><span class="n">1 · Input</span><b>x broadcast</b>The hub broadcasts the full x for every token to every tile.</div>
  <div class="arrow">→</div>
  <div class="step io"><span class="n">2 · Schedule</span><b>Passes</b>Tokens are grouped by expert; each pass is one expert with up to R tokens.</div>
  <div class="arrow">→</div>
  <div class="step gu"><span class="n">3 · Gate/up</span><b>Column split</b>Tile t makes its own intermediate columns from full x.</div>
  <div class="arrow">→</div>
  <div class="step gu"><span class="n">4 · ACT</span><b>SwiGLU, local</b>h = w · silu(g) · u on the tile's own columns.</div>
  <div class="arrow">→</div>
  <div class="step h"><span class="n">5 · All-gather h</span><b>Every tile gets full h</b>Slices concatenate in tile order.</div>
  <div class="arrow">→</div>
  <div class="step d"><span class="n">6 · Down</span><b>Output column split</b>Tile t makes its own output columns from full h.</div>
  <div class="arrow">→</div>
  <div class="step d"><span class="n">7 · Accumulate</span><b>FP32 y bank</b>Each tile sums its columns over passes.</div>
  <div class="arrow">→</div>
  <div class="step io"><span class="n">8 · Egress</span><b>Concatenate</b>Tile banks form y per token.</div>
</div>

<h2>Step 1 · Input and routing</h2>
<p class="sub">The GPU sends x and the ranked (id, weight) pairs. The hub broadcasts x once per token to every tile, so a pass needs no tile-to-tile traffic to start.</p>
{table(["Token", x_head], x_rows, num_cols=(1,))}
{table(["Token", "Routed (expert, weight)", "Shared weight"], route_rows, num_cols=(2,))}

<h2>Step 2 · Schedule the passes</h2>
<p class="sub">{step2_sub}</p>
{table(["Pass", "Tokens in pass"], rows_pass)}

<h2>Step 3 · Gate/up: column split, local to each tile</h2>
<p class="sub">Tile t holds the gate and up columns <span class="mono">t·{C_I} … t·{C_I} + {C_I - 1}</span>. Every tile reads all H rows for its own columns. Example weights for expert E1 (<span class="mono">W_gate | W_up</span>, rows = H):</p>
<div class="two">
{gu_html}
</div>
{table(["Pass", "Tile", "Token", "g (tile's cols)", "u (tile's cols)"], gu_rows, num_cols=())}

<h2>Step 4 · Activation with the routing weight, local to each tile</h2>
<p class="sub">Each tile applies <span class="mono">h = w · silu(g) · u</span> to its own columns. The routing weight enters here, before the down projection, as the spec's WPLACE = h rule.</p>
{table(["Pass", "Tile", "Token", "w", "h slice (tile's cols)"], act_rows)}

<h2>Step 5 · All-gather h: the only tile-produced data other tiles need</h2>
<p class="sub">Each tile sends its h slice up the tree; the finished slices are then sent back down so every tile holds all H values for each token. Concatenation is in tile order: h index = t·{C_I} + j.</p>
{table(gather_head, gather_rows)}

<h2>Step 6 · Down: output column split</h2>
<p class="sub">Tile t makes its output columns <span class="mono">t·{C_H} … t·{C_H} + {C_H - 1}</span>. Each tile needs the full h, which step 5 provided. Example down weights for E1 (rows = I):</p>
<div class="two">
{d_html}
</div>
{table(["Pass", "Tile", "Token", "y partial (tile's output cols)"], down_rows)}

<h2>Step 7 · FP32 y bank: sum across experts, per tile</h2>
<p class="sub">Each tile adds its columns into its own FP32 bank for each token. No tile sends y to another tile. The bank value after each pass is shown.</p>
{table(pass_bank_head, bank_rows)}

<h2>Step 8 · Egress and check against the unsplit FFN</h2>
<p class="sub">The egress concatenates the tile banks in tile order. The values below are FP32; the BF16 cast after the sum (<span class="mono">docs/architecture.md</span> §4.4) is left out. The same FFN computed with no tiles gives the reference.</p>
{table(egress_head, egress_rows, num_cols=(3,))}

<div class="callout key">
  <h4>What the check shows</h4>
  The tiled path and the unsplit path agree: the largest difference is <span class="mono">{diff:.1e}</span>
  (script asserts &lt; 1e-12). Both paths use the same weights and summation order, so the zero difference is
  exact by construction. The check tests the column indexing and the bank accumulation, not the numeric
  contract. The only tile-produced data that other tiles need is the h all-gather in step 5; x arrives by hub
  broadcast and y is never shared.
</div>

<div class="callout warn">
  <h4>Left out on purpose</h4>
  Activation and weight quantizers (per-32 UE8M0 and FP8 E4M3 activations; FP4 routed and FP8 shared weights),
  RRAM word packing (32 k rows × 8 columns, one scale per 16 weights), biases and clamps, the BF16 cast, and
  the overlap of GU(p+1) with D(p). Shared-expert placement depends on the chip count per layer. A V4.1 layer
  uses one chip, so the shared expert runs on every tile, as here. Only layers split over several chips
  (M14, <span class="mono">docs/architecture.md</span> §2.3.1) run shared work only on the chip owning each token's
  first-ranked routed expert. The toy has no chip boundary and does not model that rule.
</div>

</main>

<footer class="foot">
  Sources: <span class="mono">model/ffn_tile_toy.py</span> (every value on this page; regenerate with
  <span class="mono">python3 model/ffn_tile_toy.py --html docs/product_intro/06-ffn-tile-mapping.html</span>),
  <span class="mono">docs/architecture.md</span> §4.1 (V4.1 tile shapes and split rule) and §4.4 (numeric contract),
  <span class="mono">docs/data_bus.md</span> §1.1 (no partial-sum reduction) and §4 (pass schedule).
</footer>

</body>
</html>
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--html', metavar='PATH', help='write the product_intro page to PATH')
    args = ap.parse_args()
    trace, final = run()
    ref = unsplit()
    diff = check(trace, final, ref)
    if args.html:
        with open(args.html, 'w', encoding='utf-8') as fh:
            fh.write(build_html(trace, final, ref, diff))
        print(f"wrote {args.html}  (max |tiled - unsplit| = {diff:.1e})")
        return
    for i, rec in enumerate(trace):
        print(f"{plabel(i, rec['expert'])}: tokens {rec['toks']}")
        for tok, _ in rec['toks']:
            print(f"  h full tok {tok}: {[clean(v) for v in rec['h_full'][tok]]}")
    for tok in range(R):
        print(f"final y tok {tok}: {[clean(v) for v in final[tok]]}")
    print(f"max |tiled - unsplit| = {diff:.1e}")


if __name__ == '__main__':
    main()
