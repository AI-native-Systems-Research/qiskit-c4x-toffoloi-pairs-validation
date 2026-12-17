# Qiskit Toffoli-pair validation

A Toffoli gate (CCX) costs six CX gates. Many circuits apply one, use the result, then
apply the same Toffoli again to undo it. Qiskit's opt-in `OptimizeToffoliPairs` pass
[on the Rust branch](https://github.com/masterFoad/qiskit/tree/optimize-toffoli-pair-rust)
finds these pairs and removes them or swaps in cheaper gates.

This repo checks whether the pass preserves circuit behavior and measures how many
two-qubit gates it saves.

## What the pass does

The Rust pass follows dependencies in the circuit's directed acyclic graph (DAG).
It first looks for matching `CCX(a, b, t)` gates it can remove or reduce to one CX.
It then tries the relative-phase rewrite on the remaining pairs. The controls can
appear in either order.

| Example gate in between | Rewrite | Total CX |
| --- | --- | ---: |
| `CX(x, t)` | Remove both CCXs | 13 → 1 |
| `RZ(θ, a)` | Remove both CCXs | 12 → 0 |
| `X(a)` | Replace the pair with one `CX(b, t)` | 12 → 1 |
| `RZ(θ, t)` | Replace each CCX with an RCCX | 12 → 6 |

The CCX changes only its target, so a phase gate on a control alone allows removal.
If a control or helper temporarily depends on the target, the pass also checks
whether a phase on that wire can distinguish the two circuits.

An RCCX costs three CX gates and adds phases. For the two sets of phases to cancel,
the gap must preserve `a AND b` and either `a AND t` or `b AND t` for every input,
with the same control order throughout. Unsupported operations on the pair, such as
a Hadamard, measurement or barrier, block the rewrite. To cancel adjacent inverse
gates first, run `InverseCancellation` explicitly.

The search defaults to two earlier candidates (`max_candidates`). Each candidate
and rule can visit up to 1,024 operations (`max_gap`) and track up to 12 qubits
including the pair's three wires (`max_qubits`). Independent operations can fall
outside the search even if they appear between the CCXs in the circuit listing.

A `target` takes precedence over `basis_gates`. Native CCX support disables the
RCCX rule. The rest of the pipeline must be able to translate any new CX or RCCX.
For example, Qiskit can translate CCX into `cx, csx, z, sdg`, but it rejects RCCX
in that basis. Adding `h` and `t` lets both versions compile.

## How it is checked

![Two kinds of test. First, the pass runs alone and the new circuit must match the expected one and behave like the input. Second, the circuit is compiled without and with the pass, and the two results are compared.](docs/validation-flow.svg)

The unitary check compares every matrix entry to within `1e-10`, including global
phase. For preset examples with one measurement, the suite checks the probability
and output state of each outcome for all inputs. Each outcome can have its own
unobservable global phase. The large search-limit circuits and cases with reset
or classical feedback are checked structurally.

The preset tests build the expected circuit for each routed workload directly
from its input. In these six examples, every repeated CCX computes and later
uncomputes a helper. The tests compare both the standalone result and the
compiler's intermediate circuit against that expectation.

The 200 random circuits must exercise all three rules. With default settings,
70 circuits changed. The pass removed 33 pairs, reduced 7 to CX and replaced 44
with RCCX. A circuit can contain more than one pair.

The gap tests cover every placement on four wires touching at least one wire of
the pair for the following standard gates and operations.

| Group | Operations |
| --- | --- |
| Identity and diagonal gates | `id`, `z`, `s`, `sdg`, `t`, `tdg`, `p`, `u1`, `rz`, `cz`, `cp`, `cu1`, `crz`, `cs`, `csdg`, `rzz`, `ccz` |
| Bit flips | `x`, `cx`, `ccx`, `rccx` |
| Unsupported operations | `h`, `rx`, `ry`, `swap`, `measure`, `reset`, `barrier` |

| File | What it covers |
| --- | --- |
| [test_toffoli_pairs.py](test_toffoli_pairs.py) | Each rewrite, overlapping pairs, unsafe and unsupported gaps, and 200 random circuits |
| [test_rccx_gaps.py](test_rccx_gaps.py) | 302 gap cases covering removal, CX correction, RCCX and unchanged pairs |
| [test_search_limits.py](test_search_limits.py) | Default and custom limits, DAG visits, and both rewrite rules across batches of 64 inputs |
| [test_presets.py](test_presets.py) | 292 successful off/on comparisons and four expected translation failures for CX and RCCX |
| [test_validation.py](test_validation.py) | Regression checks for build identification and measurement comparisons |
| [validation.py](validation.py) | Shared circuit comparisons and build checks |

## Results

All 39 tests passed with Qiskit `2.7.0.dev0` at commit
[`eb1e3f608`](https://github.com/masterFoad/qiskit/commit/eb1e3f6083819d87f23091d82dc946982dfa6ad4)
on 17 December 2026. The pass saved **31.24% of two-qubit gates** across the four
routed workloads with visible Toffoli pairs and reduced the count in all 144 comparisons.

| Circuit | Pass off | Pass on | Saved |
| --- | ---: | ---: | ---: |
| C4X built from Toffolis | 1,500 | 996 | 34% |
| Two-bit ripple adder | 1,656 | 1,152 | 30% |
| Three-bit Cuccaro adder | 2,520 | 1,656 | 34% |
| Four-bit comparator | 1,584 | 1,188 | 25% |
| **Total** | **7,260** | **4,992** | **31.24%** |

Each row sums 36 comparisons across optimization levels 2 and 3, six random seeds,
and three targets (CX, CZ and ECR gates) with qubits connected in a line.

The pass does not look inside larger gates. When the same Cuccaro adder and a C4X were left
as larger gates, all 72 comparisons gave identical circuits with the pass off and on.

The tested `optimize_toffoli_pairs.rs` has SHA-256
`3dee92b09bb4c16bec0a51d1d4152b7a278308082286eac069245a520d64fd5b`.

The [original Claude review](docs/claude-review.md) covers the earlier 34-test
suite. The [follow-up](docs/review-follow-up.md) records the fixes, independent
checks and remaining limits.

## Run it

If the sibling Qiskit checkout already has an editable build, run the tests from
this directory with its Python interpreter.

```sh
../qiskit_c4x-toffoloi-pairs/.venv/bin/python -m unittest -q
```

To reproduce the results in a fresh checkout, use Python 3.12 and Rust.

```sh
git clone --branch optimize-toffoli-pair-rust https://github.com/masterFoad/qiskit.git ../qiskit_c4x-toffoloi-pairs
git -C ../qiskit_c4x-toffoloi-pairs checkout --detach eb1e3f6083819d87f23091d82dc946982dfa6ad4
python3.12 -m venv .venv
.venv/bin/python -m pip install -e ../qiskit_c4x-toffoloi-pairs
.venv/bin/python -m unittest -q
```

If Qiskit is elsewhere, install it in editable mode from its checkout root and set
`QISKIT_CHECKOUT` to that root or its `qiskit/` package directory. Repeat the install
after Rust edits or if importing `_accelerate.optimize_toffoli_pairs` fails.

The suite checks that the Python package, pass wrapper and native extension load
from the selected checkout. It flags Rust sources in the circuit, transpiler and
Python extension crates newer than the binary. It prints the Git revision, relevant
local changes and hashes of the matcher and binary. Timestamps can miss a copied
binary or an edit during a build. Rebuild from a clean checkout if in doubt.

To skip the slower compilation tests, run the standalone and helper tests.

```sh
.venv/bin/python -m unittest -q test_toffoli_pairs test_rccx_gaps test_search_limits test_validation
```

<details>
<summary>macOS fix for <code>mis-aligned LINKEDIT string pool</code></summary>

On Apple Silicon, the default linker can produce a Qiskit build that fails to load with
this error. The following install command uses Rust's own linker and the macOS 26 SDK.

```sh
linker="$(rustc +1.91 --print target-libdir)/../bin/gcc-ld/ld64.lld"
SDKROOT=/Library/Developer/CommandLineTools/SDKs/MacOSX26.sdk \
CARGO_TARGET_DIR="$PWD/.venv/cargo-target" \
  .venv/bin/python -m pip install \
  --config-settings "maturin.build-args=-- -C link-arg=-fuse-ld=$linker" \
  -e ../qiskit_c4x-toffoloi-pairs
```

</details>
