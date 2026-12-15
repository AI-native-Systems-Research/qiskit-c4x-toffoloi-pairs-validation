"""Exercise the public pass at and just beyond each documented search limit."""

from qiskit import QuantumCircuit
from qiskit.transpiler.passes import OptimizeToffoliPairs

from validation import ValidationCase, surround


class TestSearchLimits(ValidationCase):
    def check_pair(self, gap, *, removed):
        """The outer CCXs commute with these gaps, even when a limit hides that fact."""
        circuit = surround(gap)
        self.assertEqual(OptimizeToffoliPairs()(circuit), gap if removed else circuit)

    def test_gap_size(self):
        for size in (1024, 1025):
            with self.subTest(size=size):
                gap = QuantumCircuit(5)
                for i in range(size):
                    gap.cx(3 + i % 2, 2)  # Alternate controls to avoid adjacent inverses.
                self.check_pair(gap, removed=size == 1024)

    def test_proof_width(self):
        for width in (12, 13):
            with self.subTest(width=width):
                gap = QuantumCircuit(13)
                for control in range(3, width):
                    gap.cx(control, 2)
                self.check_pair(gap, removed=width == 12)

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

    def test_work_budget(self):
        # All gates share wire 0, fixing the order. Distinct targets let each
        # pair become RCCXs even though the whole circuit is very wide.
        def layers(middle, replaced):
            circuit = QuantumCircuit(130)
            for layer in range(2):
                if layer:
                    for _ in range(middle):
                        circuit.t(0)
                for i in range(128):
                    gate = circuit.rccx if i < replaced else circuit.ccx
                    gate(0, 1, i + 2)
            return circuit

        # With two T gates, 128 gaps of 129 gates use exactly 64 * 258 visits.
        # A third T costs 128 more visits but adds only 64 to the budget.
        for middle, replaced in ((2, 128), (3, 127)):
            with self.subTest(middle=middle):
                result = OptimizeToffoliPairs()(layers(middle, 0))
                self.assertEqual(result, layers(middle, replaced))
