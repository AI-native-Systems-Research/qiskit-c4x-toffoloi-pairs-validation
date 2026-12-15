"""Check the rewrites before any other transpiler pass can hide a mistake."""

import random

from qiskit import QuantumCircuit
from qiskit.circuit import Parameter
from qiskit.circuit.library import RCCXGate
from qiskit.quantum_info import Operator
from qiskit.transpiler import Target
from qiskit.transpiler.passes import OptimizeToffoliPairs

from validation import ValidationCase, design_examples, surround, unitary_error


class TestToffoliPairs(ValidationCase):
    def test_design_examples(self):
        for circuit, expected, costs in design_examples():
            with self.subTest(circuit=circuit.name):
                result = self.check_rewrite(circuit, expected)
                # The shared-target example also has a CX in the gap.
                gap_cx = circuit.count_ops().get("cx", 0)
                actual = []
                for item in (circuit, result):
                    decomposed = item.decompose(gates_to_decompose=["ccx", "rccx"])
                    actual.append(decomposed.count_ops().get("cx", 0) - gap_cx)
                self.assertEqual(tuple(actual), costs)

    def test_swapped_controls_and_inverse_cleanup(self):
        gap = QuantumCircuit(4)
        gap.h(2)
        gap.h(2)
        gap.x(1)
        expected = QuantumCircuit(4)
        expected.x(1)
        expected.cx(0, 2)
        self.check_rewrite(surround(gap, last=(1, 0)), expected)

    def test_rccx_control_order(self):
        # The gap can change control 0 when control 1 is zero. Only the
        # ordering with control 1 first makes the extra phases cancel.
        gap = QuantumCircuit(4)
        gap.t(2)
        gap.x(1)
        gap.ccx(1, 3, 0)
        gap.x(1)
        circuit = surround(gap)
        expected = surround(gap, RCCXGate(), first=(1, 0), last=(1, 0))
        self.check_rewrite(circuit, expected)
        wrong = surround(gap, RCCXGate())
        with self.assertRaisesRegex(AssertionError, "input vs wrong"):
            unitary_error(Operator(circuit).data, wrong=wrong)

    def test_overlapping_pairs(self):
        # Rewriting the CCX(0, 1, 2) pair puts a CX inside the CCX(0, 2, 1) pair.
        # A proof using the original gates would wrongly rewrite that pair too.
        circuit = QuantumCircuit(3)
        circuit.ccx(0, 1, 2)
        circuit.ccx(0, 2, 1)
        circuit.x(0)
        circuit.cx(2, 1)
        circuit.ccx(0, 1, 2)
        circuit.ccx(0, 2, 1)
        expected = QuantumCircuit(3)
        expected.ccx(0, 2, 1)
        expected.x(0)
        expected.cx(2, 1)
        expected.cx(1, 2)
        expected.ccx(0, 2, 1)
        self.check_rewrite(circuit, expected)

    def test_symbolic_phase(self):
        theta = Parameter("theta")
        gap = QuantumCircuit(4, global_phase=theta / 3)
        gap.cp(theta, 2, 3)
        gap.rz(-2 * theta, 0)
        circuit = surround(gap, first=(1, 0))
        result = OptimizeToffoliPairs()(circuit)
        self.assert_unchanged(surround(gap, RCCXGate()), result)
        for angle in (-2.73, 0.0, 1.09):
            with self.subTest(angle=angle):
                reference = Operator(circuit.assign_parameters({theta: angle})).data
                unitary_error(reference, result=result.assign_parameters({theta: angle}))

    def test_gate_compatibility(self):
        (remove, removed, _), (flip, corrected, _), (phase, relative, _) = design_examples()
        use = QuantumCircuit(4)
        use.cx(2, 3)
        compute = surround(use)
        # This basis can synthesize CCX using controlled SX, but cannot synthesize RCCX.
        restricted = ["cx", "csx", "z", "sdg"]
        for circuit, expected, basis in (
            (remove, removed, ["ccx", "cx"]),
            (flip, flip, ["ccx", "x"]),
            (flip, corrected, ["ccx", "x", "h", "cz"]),
            (phase, phase, ["ccx", "rz", "cx", "sx", "x"]),
            (phase, relative, ["rz", "sx", "x", "cx"]),
            (compute, compute, restricted),
        ):
            target = Target.from_configuration(basis_gates=basis, num_qubits=circuit.num_qubits)
            # Supply a conflicting basis to make target precedence observable in both directions.
            opposite = ["u", "cx"] if expected == circuit else ["ccx", "x"]
            for options in (dict(basis_gates=basis), dict(target=target, basis_gates=opposite)):
                with self.subTest(basis=basis, target="target" in options):
                    self.check_rewrite(circuit, expected, **options)

    def test_standard_top_level_gates_only(self):
        # Neither a gate named ccx nor CCXs in a definition count toward the
        # threshold for running inverse cancellation.
        custom = QuantumCircuit(3, name="ccx")
        custom.h(2)
        hidden, _, _ = next(design_examples())
        for extra in (None, custom, hidden):
            with self.subTest(extra=extra.name if extra is not None else None):
                circuit = QuantumCircuit(4)
                circuit.ccx(0, 1, 2)
                if extra is not None:
                    circuit.append(extra.to_gate(), range(extra.num_qubits))
                circuit.h(3)
                circuit.h(3)
                self.check_rewrite(circuit, circuit)

    def test_unsafe_gaps(self):
        custom = QuantumCircuit(1, name="z")
        custom.h(0)
        for name, operation in (
            ("custom z", lambda q: q.append(custom.to_gate(), [2])),
            ("open control", lambda q: q.cx(3, 2, ctrl_state=0)),
            ("open CCX", lambda q: q.ccx(0, 1, 2, ctrl_state=1)),
            ("other control", lambda q: q.cx(3, 0)),
            ("unsupported rotation", lambda q: q.rx(1e-4, 2)),
        ):
            with self.subTest(gap=name):
                gap = QuantumCircuit(4)
                operation(gap)
                circuit = surround(gap)
                self.check_rewrite(circuit, circuit)

        # The H gate is on a fourth qubit, but that qubit feeds back into the pair.
        gap = QuantumCircuit(4)
        gap.cx(3, 2)
        gap.h(3)
        gap.cx(3, 2)
        circuit = surround(gap)
        self.check_rewrite(circuit, circuit)

    def test_control_flow_and_unrelated_measurement(self):
        gap = QuantumCircuit(4, 1, metadata={"example": "compute"}, global_phase=0.7)
        gap.cx(2, 3)
        gap.measure(3, 0)
        gap.cx(2, 3)
        circuit, expected = surround(gap), surround(gap, RCCXGate())
        for item in (circuit, expected):
            with item.if_test((item.clbits[0], True)):
                item.ccx(0, 1, 2)
                item.cx(3, 2)
                item.ccx(0, 1, 2)
        self.assert_unchanged(expected, OptimizeToffoliPairs()(circuit))

    def test_random_gaps(self):
        """Exercise overlapping pairs with both supported and unsupported intervening gates."""
        gates = (("x", 1), ("h", 1), ("t", 1), ("cx", 2), ("cz", 2), ("ccx", 3), ("rccx", 3))
        for seed in range(200):
            rng = random.Random(seed)
            circuit = QuantumCircuit(5, global_phase=rng.random())
            a, b, c, d, t = rng.sample(range(5), 5)
            circuit.ccx(a, b, c)
            circuit.ccx(c, d, t)
            for _ in range(rng.randint(1, 10)):
                name, arity = rng.choice(gates)
                getattr(circuit, name)(*rng.sample(range(5), arity))
            circuit.ccx(d, c, t)
            circuit.ccx(b, a, c)
            reference = Operator(circuit).data
            for basis in (None, [name for name, _ in gates]):
                with self.subTest(seed=seed, basis=basis):
                    result = OptimizeToffoliPairs(basis_gates=basis)(circuit)
                    if basis is not None:
                        self.assertLessEqual(
                            result.count_ops().get("rccx", 0), circuit.count_ops().get("rccx", 0)
                        )
                    unitary_error(reference, result=result)
