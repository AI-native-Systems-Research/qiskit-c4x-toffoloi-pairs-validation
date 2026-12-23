"""Exercise the public pass at and just beyond each documented search limit."""

from qiskit import QuantumCircuit
from qiskit.circuit.library import RCCXGate
from qiskit.synthesis import adder_ripple_c04
from qiskit.transpiler.passes import OptimizeToffoliPairs

from validation import ValidationCase, expand_adder, surround


class TestSearchLimits(ValidationCase):
    def check_pair(self, gap, *, removed, **limits):
        """The outer CCXs commute with these gaps, even when a limit hides that fact."""
        circuit = surround(gap)
        self.check_rewrite(
            circuit, gap if removed else circuit, unitary=gap.num_qubits <= 7, **limits
        )

    def test_negative_limits(self):
        for name in ("max_gap", "max_candidates", "max_qubits"):
            with self.subTest(limit=name), self.assertRaisesRegex(ValueError, name):
                OptimizeToffoliPairs(**{name: -1})

    def test_minimum_limits(self):
        gap = QuantumCircuit(3)
        self.check_pair(gap, removed=True, max_gap=0, max_candidates=1, max_qubits=3)
        self.check_pair(gap, removed=False, max_candidates=0)
        self.check_pair(gap, removed=False, max_qubits=2)

    def test_gap_size(self):
        for size in (1024, 1025):
            with self.subTest(size=size):
                gap = QuantumCircuit(5)
                for i in range(size):
                    gap.cx(3 + i % 2, 2)
                self.check_pair(gap, removed=size == 1024)
                self.check_pair(gap, removed=True, max_gap=size)
                self.check_pair(gap, removed=False, max_gap=size - 1)

    def test_dag_visits(self):
        # Preparing an independent input to the CX can happen before the pair.
        gap = QuantumCircuit(5)
        gap.h(3)
        gap.t(3)
        gap.cx(3, 2)
        self.check_pair(gap, removed=False, max_gap=0)
        self.check_pair(gap, removed=True, max_gap=1)

        # After the CX, wire 3 is tracked. Checking that H can be postponed
        # takes a visit, even though it shares a layer with the second CX.
        gap.h(3)
        gap.cx(4, 2)
        self.check_pair(gap, removed=False, max_gap=2)
        self.check_pair(gap, removed=True, max_gap=3)

    def test_proof_width(self):
        for width in (12, 13):
            with self.subTest(width=width):
                gap = QuantumCircuit(13)
                for control in range(3, width):
                    gap.cx(control, 2)
                self.check_pair(gap, removed=width == 12)
                self.check_pair(gap, removed=True, max_qubits=width)
                self.check_pair(gap, removed=False, max_qubits=width - 1)

    def test_cdkm_adder_width(self):
        """The outermost pair of an eight-bit full CDKM adder needs 17 tracked qubits."""
        circuit = expand_adder(adder_ripple_c04(8, kind="full"))
        a = next(register for register in circuit.qregs if register.name == "a")
        for limits, pairs in (({}, 5), ({"max_qubits": 16}, 7), ({"max_qubits": 17}, 8)):
            with self.subTest(limits=limits):
                expected = circuit.copy()
                for index, inst in enumerate(circuit):
                    if inst.operation.name == "ccx" and inst.qubits[-1] in a[-pairs:]:
                        expected.data[index] = inst.replace(operation=RCCXGate())
                result = self.check_rewrite(circuit, expected, unitary=False, **limits)
                self.assertEqual(result.count_ops().get("rccx", 0), 2 * pairs)

    def test_second_batch_of_inputs(self):
        # Rust compares 64 inputs at a time. Qubit 6 is tracked last, so the
        # control flip that prevents cancellation is invisible in the first batch.
        gap = QuantumCircuit(7)
        for control in (3, 4, 5):
            gap.cx(control, 2)
        gap.ccx(5, 6, 0)
        circuit = surround(gap)
        self.check_rewrite(circuit, circuit)

    def test_rccx_across_batches(self):
        # RZ rules out removal. The CX gates restore the target while bringing
        # the extra controls into the phase check in a known order.
        def restored_target(*controls):
            gap = QuantumCircuit(7)
            gap.rz(0.3, 2)
            for control in (*controls, *reversed(controls)):
                gap.cx(control, 2)
            return gap

        gap = restored_target(3, 4, 5, 6)
        self.check_rewrite(surround(gap), surround(gap, RCCXGate()))

        # The control product can change only in the second batch (q6 = 1).
        gap = restored_target(3, 4, 5)
        gap.ccx(5, 6, 0)
        circuit = surround(gap)
        self.check_rewrite(circuit, circuit)

        # The target flips if q0 = 0 in the first batch and if q1 = 0 in
        # the second. Neither RCCX control order works for both batches.
        gap = restored_target(3, 4, 5)
        gap.x(2)
        gap.cx(0, 2)
        gap.ccx(6, 0, 2)
        gap.ccx(6, 1, 2)
        circuit = surround(gap)
        self.check_rewrite(circuit, circuit)

    def test_candidate_depth(self):
        # Only the outer CCXs see the same value on control 0. The first is the
        # second or third most recent candidate when the last CCX is encountered.
        for depth, controls in ((2, (3,)), (3, (3, 4))):
            with self.subTest(depth=depth):
                gap = QuantumCircuit(5)
                for control in controls:
                    gap.cx(control, 0)
                    gap.ccx(0, 1, 2)
                for control in reversed(controls):
                    gap.cx(control, 0)
                self.check_pair(gap, removed=depth == 2)
                self.check_pair(gap, removed=True, max_candidates=depth)
                self.check_pair(gap, removed=False, max_candidates=depth - 1)

    def test_per_pair_budget(self):
        # All gates share wire 0, fixing the order. The relative-phase rule
        # only needs to track the three qubits of the pair under consideration.
        def layers(targets, middle, relative=False):
            circuit = QuantumCircuit(targets + 2)
            gate = circuit.rccx if relative else circuit.ccx
            for layer in range(2):
                if layer:
                    for _ in range(middle):
                        circuit.t(0)
                for i in range(targets):
                    gate(0, 1, i + 2)
            return circuit

        # Limit the permutation proof so the small circuit also uses RCCX.
        # With four targets we can compare the full matrices.
        self.check_rewrite(layers(4, 2), layers(4, 2, relative=True), max_gap=5, max_qubits=3)

        # Every gap spans 127 other Toffolis and all the T gates.
        # Each pair and each rule starts with a fresh visit budget.
        for middle in (2, 3):
            with self.subTest(middle=middle):
                circuit = layers(128, middle)
                expected = layers(128, middle, relative=True)
                self.check_rewrite(circuit, expected, unitary=False)
                self.check_rewrite(
                    circuit,
                    expected if middle == 2 else circuit,
                    unitary=False,
                    max_gap=129,
                    max_qubits=3,
                )
