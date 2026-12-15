# Qiskit Toffoli-pair validation

A Toffoli gate (CCX) costs six CX gates. Many circuits apply one, use the result, then
apply the same Toffoli again to undo it. Qiskit's opt-in `OptimizeToffoliPairs` pass, on
[this development branch](https://github.com/masterFoad/qiskit/tree/optimize-toffoli-pairs),
finds these pairs and removes them or swaps in cheaper gates.

This repo checks that the pass never changes what a circuit does, and measures how many
two-qubit gates it saves.

## What the pass does

It looks at the gates between two matching `CCX(a, b, t)` gates and uses the cheapest
rewrite it can prove is exact.

| Example gate in between | Rewrite | Total CX |
| --- | --- | ---: |
| `CX(x, t)` | Remove both CCXs | 13 → 1 |
| `X(a)` | Replace the pair with one `CX(b, t)` | 12 → 1 |
| `RZ(θ, t)` | Replace each CCX with an RCCX | 12 → 6 |

An RCCX is a Toffoli that costs three CX gates but adds extra phases, so the last rewrite
is safe only when the two sets of phases cancel. That depends on what is in between:

- **Gates that only change phases** always allow it. These are `id`, `z`, `s`, `sdg`, `t`,
  `tdg`, `p`, `u1`, `rz`, `cz`, `cp`, `cu1`, `crz`, `cs`, `csdg`, `rzz` and `ccz`.
- **Gates that flip bits** (`x`, `cx`, `ccx`, `rccx`) allow it if, for every input, they
  preserve both `a AND b` and either `a AND t` or `b AND t`.
- **Anything else on `a`, `b` or `t`**, such as `h`, `rx`, `swap`, a measurement, a reset
  or a barrier, leaves the pair unchanged.

The pass does not introduce RCCX if the target supports CCX directly or cannot implement
RCCX.

## How it is checked

![Two kinds of test. First, the pass runs alone and the new circuit must match the expected one and behave like the input. Second, the circuit is compiled without and with the pass, and the two results are compared.](docs/validation-flow.svg)

"Behaves like" means the two circuits have the same matrix: every entry agrees to within
`1e-10`, including global phase. Circuits with no matrix, such as those with measurements,
and the very large ones are compared gate by gate instead. The 200 random circuits have no
expected result written out, so they rely on the matrix check.

| File | What it covers |
| --- | --- |
| [test_toffoli_pairs.py](test_toffoli_pairs.py) | Each rewrite, overlapping pairs, cases that must stay unchanged, and 200 random circuits |
| [test_rccx_gaps.py](test_rccx_gaps.py) | 301 cases of which gates in between allow RCCX |
| [test_search_limits.py](test_search_limits.py) | Circuits at and just past the pass's search limits |
| [test_presets.py](test_presets.py) | 286 full compilations with the pass off and on |
| [validation.py](validation.py) | Shared checks, including that the installed pass matches its source |

## Results

All 27 tests pass with Qiskit `2.7.0.dev0` at commit `6245bb736` (15 December 2026). On
circuits with visible Toffoli pairs, the pass saved **31% of two-qubit gates** and reduced
the count in all 144 comparisons.

| Circuit | Pass off | Pass on | Saved |
| --- | ---: | ---: | ---: |
| C4X built from Toffolis | 1,500 | 996 | 34% |
| Two-bit ripple adder | 1,656 | 1,152 | 30% |
| Three-bit Cuccaro adder | 2,520 | 1,656 | 34% |
| Four-bit comparator | 1,584 | 1,188 | 25% |
| **Total** | **7,260** | **4,992** | **31%** |

Each row adds up 36 comparisons: optimization levels 2 and 3, six random seeds, and three
targets (CX, CZ and ECR gates) with qubits connected in a line.

The pass does not look inside larger gates. When the same Cuccaro adder and a C4X were left
as larger gates, all 72 comparisons gave identical circuits with the pass off and on.

## Run it

You need Python 3.12 and Rust. From this directory, get the Qiskit branch, build it and
run the tests, which take about 35 seconds:

```sh
git clone --branch optimize-toffoli-pairs https://github.com/masterFoad/qiskit.git ../qiskit_c4x-toffoloi-pairs
python3.12 -m venv .venv
.venv/bin/python -m pip install ../qiskit_c4x-toffoloi-pairs
.venv/bin/python -m unittest -q
```

If Qiskit is checked out somewhere else, install from that path and set `QISKIT_CHECKOUT`
to it. To skip the slower compilation tests, run:

```sh
.venv/bin/python -m unittest -q test_toffoli_pairs test_rccx_gaps test_search_limits
```

<details>
<summary>macOS: fix for <code>mis-aligned LINKEDIT string pool</code></summary>

On Apple Silicon, the default linker can produce a Qiskit build that fails to load with
this error. Replace the `pip install` step with this one, which uses Rust's own linker and
the macOS 26 SDK:

```sh
linker="$(rustc +1.91 --print target-libdir)/../bin/gcc-ld/ld64.lld"
SDKROOT=/Library/Developer/CommandLineTools/SDKs/MacOSX26.sdk \
CARGO_TARGET_DIR="$PWD/.venv/cargo-target" \
  .venv/bin/python -m pip install \
  --config-settings "maturin.build-args=-- -C link-arg=-fuse-ld=$linker" \
  ../qiskit_c4x-toffoloi-pairs
```

</details>
