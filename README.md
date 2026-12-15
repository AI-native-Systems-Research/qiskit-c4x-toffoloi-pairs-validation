# Qiskit Toffoli-pair validation

This suite checks Qiskit's opt-in `OptimizeToffoliPairs` pass before decomposition and
inside preset pass managers. It covers the pass introduced in `28c208fd1`, the gate
compatibility and custom-gate fixes in `a36534cf6`, and the preset example fixed in
`6245bb736`.

The three examples from the [design](../qiskit_c4x-toffoloi-pairs/design/optimize-toffoli-pairs.md)
place a gate between two `CCX(a, b, t)` gates. The tests check the resulting circuit and
count CX gates after expanding CCX and relative-phase Toffoli (RCCX) gates.

| Gate between the CCXs | Expected rewrite | CX cost of pair | CX count including middle gate |
| --- | --- | ---: | ---: |
| `CX(x, t)` | Remove both CCXs | 12 → 0 | 13 → 1 |
| `X(a)` | Replace the pair with `CX(b, t)` after the X | 12 → 1 | 12 → 1 |
| `RZ(θ, t)` | Replace both CCXs with RCCXs | 12 → 6 | 12 → 6 |

## Results

All **286 preset comparisons** passed on 15 December 2026 with Qiskit
`2.7.0.dev0` at `6245bb736`. The seven-qubit C4X chain dropped from **30 to 18 CX**
at levels 0 through 3 with both the `cx rz sx x` and Clifford+T (`cx h t tdg`) bases.
The other unrouted checks included 60 comparisons across ten examples and two
comparisons with a gate set that can implement CCX but cannot translate RCCX.

The 216 routed comparisons used lines of five to eight qubits. Each row sums 36
compilations per column across levels 2 and 3, six transpiler seeds (`0 1 42 2 7 123`)
and three targets. The `u cx` and `u cz` lines allow gates in both directions. The
`rz sx x ecr` backend allows ECR gates in one direction.

| Routed workload | Two-qubit gates with pass off | Two-qubit gates with pass on |
| --- | ---: | ---: |
| C4X chain with two helpers | 1,500 | 996 |
| Two-bit ripple adder from Qiskit's benchmarks | 1,656 | 1,152 |
| Three-bit Cuccaro adder with MAJ and UMA expanded | 2,520 | 1,656 |
| Four-bit integer comparator | 1,584 | 1,188 |
| **Total for 144 cases with exposed pairs** | **7,260** | **4,992** |
| Same Cuccaro adder with MAJ and UMA intact | 2,520 | 2,520 |
| Single C4X gate | 2,420 | 2,420 |

Every routed case with exposed pairs used fewer two-qubit gates, saving **2,268
(31.24%)** in total. The last two rows are controls. All 72 produced identical
compiled circuits because the pass sees no top-level CCX gates. The largest
absolute matrix-entry error across the preset comparisons was `6.70e-13`.

## What the tests check

- [Preset comparisons](test_presets.py) compile each input twice using the same
  target, optimization level and seed. The second run appends the pass to `pre_init`,
  creating that stage when absent. A callback checks the pass ran exactly once in
  the enabled run and never in the baseline. Both outputs must use supported gates
  on allowed connections.
- [Standalone checks](test_toffoli_pairs.py) cover swapped controls, phase cancellation,
  inverse cleanup, target precedence, custom gates, control flow and 200 seeded
  five-qubit circuits, each tested with and without native CCX support.
- [Search limits](test_search_limits.py) exercise both sides of the two-candidate,
  1,024-gate and 12-qubit limits. A 130-qubit circuit tests the budget of 64 gap
  visits per circuit operation. These tests compare the expected circuit structure.

For unitary inputs, the [matrix check](validation.py) compares input against both
compiled outputs and the two outputs against each other. It accounts for layout and
routing and checks every complex entry, including global phase, with absolute tolerance
`1e-10` and zero relative tolerance. This covers every initial state of the helper
qubits. Symbolic angles are bound after compilation. The measurement, reset and
conditional examples require matching circuits, gate parameters, phase and layout.

## Run

Run the full suite from this directory in the prepared environment.

```sh
.venv/bin/python -m unittest -q
```

For a fresh environment, use Python 3.12, the checkout's Rust toolchain and the Qiskit
source in the sibling directory. On this Mac, use the linker settings below for
the install step.

```sh
python3.12 -m venv .venv
CARGO_TARGET_DIR="$PWD/.venv/cargo-target" .venv/bin/python -m pip install ../qiskit_c4x-toffoloi-pairs
.venv/bin/python -m unittest -q
```

For another checkout location, set `QISKIT_CHECKOUT` and install from that path.
The suite compares the installed pass, exports and preset files against the checkout
and prints the pass's SHA-256 digest. For a quick run without the preset benchmarks,
use `.venv/bin/python -m unittest -q test_toffoli_pairs test_search_limits`.

### macOS build workaround

On this Apple Silicon machine, the default linker produced an extension that failed
to load with `mis-aligned LINKEDIT string pool`. The run above used Rust 1.91's
bundled LLVM linker and the installed macOS 26 SDK. After creating `.venv`, install
the checkout with these settings.

```sh
linker="$(rustc +1.91 --print target-libdir)/../bin/gcc-ld/ld64.lld"
SDKROOT=/Library/Developer/CommandLineTools/SDKs/MacOSX26.sdk \
CARGO_TARGET_DIR="$PWD/.venv/cargo-target" \
  .venv/bin/python -m pip install \
  --config-settings "maturin.build-args=-- -C link-arg=-fuse-ld=$linker" \
  ../qiskit_c4x-toffoloi-pairs
.venv/bin/python -m unittest -q
```
