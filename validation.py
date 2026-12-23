"""Shared checks for the standalone pass and preset comparisons."""

import hashlib
import inspect
import os
import subprocess
import unittest
from functools import cache
from itertools import combinations
from pathlib import Path

import numpy as np
import qiskit
from qiskit import QuantumCircuit
from qiskit.circuit import ControlFlowOp
from qiskit.circuit.library import CCXGate, RCCXGate
from qiskit.converters import circuit_to_dag
from qiskit.quantum_info import Operator
from qiskit.transpiler.passes import OptimizeToffoliPairs
from qiskit.transpiler.passes.optimization import optimize_toffoli_pairs as wrapper


ATOL = 1e-10
SIBLING = Path(__file__).resolve().parent.parent / "qiskit_c4x-toffoloi-pairs"
CHECKOUT = Path(os.environ.get("QISKIT_CHECKOUT", SIBLING)).expanduser().resolve()
if CHECKOUT.name == "qiskit" and (CHECKOUT / "__init__.py").is_file():
    CHECKOUT = CHECKOUT.parent


def surround(gap, gate=CCXGate(), *, first=(0, 1), last=(0, 1)):
    """Place a gate on either side of the gap, with qubit 2 as its target."""
    circuit = gap.copy_empty_like()
    circuit.global_phase = 0  # compose brings the gap's phase back exactly once.
    circuit.append(gate, [*first, 2])
    circuit.compose(gap, inplace=True)
    circuit.append(gate, [*last, 2])
    return circuit


def expand_adder(circuit):
    """Expand CDKM and VBE blocks while keeping existing CCX gates intact."""
    return circuit.decompose(gates_to_decompose=["MAJ", "UMA", "Carry", "Carry_dg", "Sum"])


def coherent_measurement(circuit):
    """Record one measurement on a fresh wire so both outcomes can be checked together."""
    if (
        circuit.layout is not None
        or circuit.num_clbits != 1
        or circuit.count_ops().get("measure") != 1
    ):
        raise ValueError("Expected an unrouted circuit with one measurement and one classical bit.")
    record = circuit.num_qubits
    result = QuantumCircuit(record + 1, global_phase=circuit.global_phase)
    for inst in circuit:
        wires = [circuit.find_bit(q).index for q in inst.qubits]
        if inst.operation.name == "measure":
            result.cx(wires[0], record)
        elif inst.clbits or isinstance(inst.operation, ControlFlowOp):
            raise ValueError("The measurement outcome must not be used in the circuit.")
        else:
            result.append(inst.operation, wires)
    return result


def measurement_error(reference, **outputs):
    """Compare the probability and post-measurement state of each outcome for all inputs."""
    branches = {}
    for name, circuit in {"input": reference, **outputs}.items():
        # The fresh record qubit starts in |0>. Each half of the output rows
        # is the unnormalized operation for one value of the classical bit.
        matrix = Operator(coherent_measurement(circuit)).data
        branches[name] = np.vsplit(matrix[:, : matrix.shape[1] // 2], 2)
    worst = 0.0
    for (left, a), (right, b) in combinations(branches.items(), 2):
        for bit, (x, y) in enumerate(zip(a, b, strict=True)):
            # The compiler can drop a diagonal gate immediately before measurement.
            # Each classical outcome has its own unobservable global phase.
            aligned = y * np.exp(-1j * np.angle(np.vdot(x, y)))
            np.testing.assert_allclose(
                x,
                aligned,
                rtol=0,
                atol=ATOL,
                equal_nan=False,
                err_msg=f"{left} vs {right}, outcome {bit}",
            )
            worst = max(worst, np.max(np.abs(x - aligned)))
    return worst


def design_examples():
    """Input, expected output, and CX costs of the pair alone after decomposition."""
    gap = QuantumCircuit(4, name="shared target", global_phase=0.11)
    gap.cx(3, 2)
    yield surround(gap), gap, (12, 0)

    gap = QuantumCircuit(3, name="flipped control", global_phase=0.23)
    gap.x(0)
    expected = gap.copy()
    expected.cx(1, 2)
    yield surround(gap), expected, (12, 1)

    gap = QuantumCircuit(3, name="target rotation", global_phase=-0.37)
    gap.rz(0.27, 2)
    yield surround(gap), surround(gap, RCCXGate()), (12, 6)


def check_build(checkout, package_file, wrapper_file, extension):
    """Reject another checkout even when its wrapper and version are identical."""
    package = checkout / "qiskit"
    for path in (package_file, wrapper_file, extension):
        if not path.resolve().is_relative_to(package):
            raise RuntimeError(
                f"Loaded {path} outside {package}. Install Qiskit from {checkout} with -e."
            )

    matcher = checkout / "crates/transpiler/src/passes/optimize_toffoli_pairs.rs"
    if not matcher.is_file():
        raise RuntimeError(f"Missing {matcher}. Set QISKIT_CHECKOUT to the Rust source tree.")
    built = extension.stat().st_mtime_ns
    for crate in ("circuit", "transpiler", "pyext"):
        for path in (checkout / "crates" / crate / "src").rglob("*.rs"):
            if path.stat().st_mtime_ns > built:
                raise RuntimeError(f"{path} is newer than {extension}. Rebuild Qiskit.")
    return matcher


def checkout_revision():
    """Identify the sources relevant to the run, ignoring unrelated local files."""
    git = ["git", "-C", CHECKOUT]
    try:
        revision = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
        changes = subprocess.check_output(
            [
                *git,
                "status",
                "--porcelain",
                "--",
                "crates",
                "qiskit",
                "Cargo.toml",
                "Cargo.lock",
                "test/benchmarks/utils.py",
            ],
            text=True,
        )
    except (FileNotFoundError, subprocess.CalledProcessError):
        return "Git revision unavailable"
    return revision + (" (local changes)" if changes else "")


@cache
def verify_checkout():
    """Identify the actual Python wrapper, Rust sources and loaded binary."""
    extension = Path(qiskit._accelerate.__file__).resolve()
    rust = check_build(CHECKOUT, Path(qiskit.__file__), Path(wrapper.__file__), extension)
    if not inspect.isbuiltin(getattr(wrapper, "optimize_toffoli_pairs", None)):
        raise RuntimeError(
            f"{wrapper.__file__} does not bind the native OptimizeToffoliPairs function."
        )
    with extension.open("rb") as binary:
        digest = hashlib.file_digest(binary, "sha256").hexdigest()
    print(
        f"Qiskit {qiskit.__version__} from {CHECKOUT}\n"
        f"Revision {checkout_revision()}\n"
        f"{rust.name} SHA-256 {hashlib.sha256(rust.read_bytes()).hexdigest()}\n"
        f"{extension} SHA-256 {digest}"
    )


def unitary_error(reference, **outputs):
    """Check every matrix pair in logical order, including phases and all ancilla inputs."""
    matrices = {"input": reference}
    for name, circuit in outputs.items():
        matrices[name] = Operator.from_circuit(circuit).data
    worst = 0.0
    for (left, a), (right, b) in combinations(matrices.items(), 2):
        np.testing.assert_allclose(
            a, b, rtol=0, atol=ATOL, equal_nan=False, err_msg=f"{left} vs {right}"
        )
        worst = max(worst, np.max(np.abs(a - b)))
    return worst


class ValidationCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        verify_checkout()

    def check_rewrite(self, circuit, expected, *, unitary=True, **options):
        """Check the exact standalone rewrite and, where defined, its full operator."""
        result = OptimizeToffoliPairs(**options)(circuit.copy())
        self.assertEqual(result.name, circuit.name)
        self.assert_unchanged(expected, result)
        if unitary:
            unitary_error(Operator(circuit).data, result=result)
        return result

    def assert_unchanged(self, first, second):
        """Circuit equality alone permits small changes to angles and global phase."""
        self.assertEqual(first, second)
        self.assertEqual(first.layout, second.layout)
        self.assertEqual(first.global_phase, second.global_phase)
        self.assertEqual(first.metadata, second.metadata)
        self.assertEqual(first.qregs, second.qregs)
        self.assertEqual(first.cregs, second.cregs)
        left, right = (circuit_to_dag(c).topological_op_nodes() for c in (first, second))
        for a, b in zip(left, right, strict=True):
            self.assertEqual(a.op.label, b.op.label)
            if isinstance(a.op, ControlFlowOp):
                for x, y in zip(a.op.blocks, b.op.blocks, strict=True):
                    self.assert_unchanged(x, y)
            else:
                self.assertEqual(a.op.params, b.op.params)
