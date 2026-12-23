# Qiskit Toffoli-pair validation

A Toffoli gate (CCX) costs six CX gates. Many circuits apply one, use the result, then
apply the same Toffoli again to undo it. Qiskit's opt-in `OptimizeToffoliPairs` pass
[in Qiskit PR #17835](https://github.com/Qiskit/qiskit/pull/17835)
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
from its input. In these examples, every repeated CCX computes and later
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
| [test_toffoli_pairs.py](test_toffoli_pairs.py) | Each rewrite, overlapping pairs, unsafe and unsupported gaps, half and fixed adders, and 200 random circuits |
| [test_rccx_gaps.py](test_rccx_gaps.py) | 302 gap cases covering removal, CX correction, RCCX and unchanged pairs |
| [test_search_limits.py](test_search_limits.py) | Default and custom limits, eight-bit CDKM, DAG visits, and both rewrite rules across batches of 64 inputs |
| [test_presets.py](test_presets.py) | 366 successful off/on comparisons, including CDKM and VBE full adders, and four expected translation failures for CX and RCCX |
| [test_validation.py](test_validation.py) | Regression checks for build identification and measurement comparisons |
| [validation.py](validation.py) | Shared circuit comparisons and build checks |

## Results

All 42 tests passed with Qiskit `2.7.0.dev0` at commit
[`592eea817`](https://github.com/masterFoad/qiskit/commit/592eea8175a1861b28e7ab2939f29f28ba6a2328)
on 23 December 2026.

### CDKM and VBE adders

The tests expand `MAJ` and `UMA` for CDKM (Cuccaro) and `Carry`, `Carry_dg`, and
`Sum` for VBE before running the pass. This keeps the CCX gates visible.
The three-bit full adders give the following results at optimization level 2
in the `u, cx` basis without routing. The seeds match the linked benchmarks.

| Full adder | Input | After the pass | Compiled CX, off → on | Seed |
| --- | --- | --- | ---: | ---: |
| [CDKM](https://github.com/Qiskit/qiskit/pull/16695) (`adder_ripple_c04`) | 6 CCX | 6 RCCX | 49 → 31 | 0 |
| [VBE](https://github.com/Qiskit/qiskit/pull/16700) (`adder_ripple_v95`) | 10 CCX | 8 RCCX + 2 CCX | 58 → 42 | 12345 |

The two remaining VBE gates write the carry-out and have no inverse partner.
For the eight-bit full CDKM adder, the default search rewrites five of eight
pairs. With `max_qubits=17`, it rewrites all eight.

The standalone tests also compare the full unitaries of three-bit half and
fixed adders before and after the pass. They check preservation of the input
circuit. The fixed-width VBE arithmetic correction in #16700 is a separate change.

### Routed workloads

The pass saved **28.66% of two-qubit gates** across the five routed workloads
with visible Toffoli pairs and reduced the count in all 180 comparisons.

| Circuit | Pass off | Pass on | Saved |
| --- | ---: | ---: | ---: |
| C4X built from Toffolis | 1,500 | 996 | 34% |
| Two-bit ripple adder | 1,656 | 1,152 | 30% |
| Three-bit CDKM full adder | 2,520 | 1,656 | 34% |
| Two-bit VBE full adder | 1,908 | 1,548 | 19% |
| Four-bit comparator | 1,584 | 1,188 | 25% |
| **Total** | **9,168** | **6,540** | **28.66%** |

Each row sums 36 comparisons across optimization levels 2 and 3, six random seeds,
and three targets (CX, CZ and ECR gates) with qubits connected in a line.

The routed VBE test uses two-bit inputs to keep the full unitary checks within
eight qubits. With the CDKM and VBE blocks and the C4X gate left intact, all
108 comparisons gave identical circuits with the pass off and on.

The tested `optimize_toffoli_pairs.rs` has SHA-256
`710a3f86d90c2898ea8a4f91a6537c7f155b4066a12e25757b40cdc67c16e51c`.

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
git clone --branch optimize-toffoli-pairs https://github.com/masterFoad/qiskit.git ../qiskit_c4x-toffoloi-pairs
git -C ../qiskit_c4x-toffoloi-pairs checkout --detach 592eea8175a1861b28e7ab2939f29f28ba6a2328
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
