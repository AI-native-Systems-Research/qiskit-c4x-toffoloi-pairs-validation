"""Shared checks for the standalone pass and preset comparisons."""

import hashlib
import os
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


ATOL = 1e-10
SIBLING = Path(__file__).resolve().parent.parent / "qiskit_c4x-toffoloi-pairs"
CHECKOUT = Path(os.environ.get("QISKIT_CHECKOUT", SIBLING)).expanduser().resolve()


def surround(gap, gate=CCXGate(), *, first=(0, 1), last=(0, 1)):
    """Place a gate on either side of the gap, with qubit 2 as its target."""
    circuit = gap.copy_empty_like()
    circuit.global_phase = 0  # compose brings the gap's phase back exactly once.
    circuit.append(gate, [*first, 2])
    circuit.compose(gap, inplace=True)
    circuit.append(gate, [*last, 2])
    return circuit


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


@cache
def verify_checkout():
    """Catch a stale installation even if the two builds have the same version."""
    source = CHECKOUT / "qiskit/transpiler"
    installed = Path(qiskit.__file__).resolve().parent / "transpiler"
    implementation = "passes/optimization/optimize_toffoli_pairs.py"
    for path in (
        implementation,
        "passes/optimization/__init__.py",
        "passes/__init__.py",
        "preset_passmanagers/builtin_plugins.py",
        "preset_passmanagers/common.py",
        "preset_passmanagers/generate_preset_pass_manager.py",
        "preset_passmanagers/level0.py",
        "preset_passmanagers/level1.py",
        "preset_passmanagers/level2.py",
        "preset_passmanagers/level3.py",
        "preset_passmanagers/clifford_t.py",
    ):
        if not (source / path).is_file():
            raise RuntimeError(f"Missing {source / path}. Set QISKIT_CHECKOUT to the source tree.")
        if (installed / path).read_bytes() != (source / path).read_bytes():
            raise RuntimeError(f"Installed {path} differs from {source / path}. Reinstall Qiskit.")
    digest = hashlib.sha256((installed / implementation).read_bytes()).hexdigest()
    print(f"Qiskit {qiskit.__version__} from {CHECKOUT}\nOptimizeToffoliPairs SHA-256 {digest}")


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
        left, right = (circuit_to_dag(c).topological_op_nodes() for c in (first, second))
        for a, b in zip(left, right, strict=True):
            if isinstance(a.op, ControlFlowOp):
                for x, y in zip(a.op.blocks, b.op.blocks, strict=True):
                    self.assert_unchanged(x, y)
            else:
                self.assertEqual(a.op.params, b.op.params)
