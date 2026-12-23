"""Check the rewrites before any other transpiler pass can hide a mistake."""

import random
from collections import Counter

from qiskit import ClassicalRegister, QuantumCircuit, QuantumRegister
from qiskit.circuit import Parameter
from qiskit.circuit.library import RCCXGate, RZGate
from qiskit.quantum_info import Operator
from qiskit.synthesis import adder_ripple_c04, adder_ripple_v95
from qiskit.transpiler import Target
from qiskit.transpiler.passes import InverseCancellation, OptimizeToffoliPairs

from validation import (
    ValidationCase,
    coherent_measurement,
    design_examples,
    expand_adder,
    surround,
    unitary_error,
)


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

    def test_half_and_fixed_adders(self):
        """Check the rewrite against each input circuit, including its helper qubits."""
        for adder in (adder_ripple_c04, adder_ripple_v95):
            for kind in ("half", "fixed"):
                with self.subTest(adder=adder.__name__, kind=kind):
                    circuit = expand_adder(adder(3, kind=kind))
                    result = OptimizeToffoliPairs()(circuit.copy())
                    # Only the VBE half adder has two unpaired CCXs writing the carry-out.
                    remaining = 2 if adder is adder_ripple_v95 and kind == "half" else 0
                    counts = result.count_ops()
                    self.assertEqual(counts.get("ccx", 0), remaining)
                    self.assertGreater(counts.get("rccx", 0), 0)
                    unitary_error(Operator(circuit).data, result=result)

    def test_swapped_controls_and_inverse_cleanup(self):
        gap = QuantumCircuit(4)
        gap.h(2)
        gap.h(2)
        gap.x(1)
        circuit = surround(gap, last=(1, 0))
        # The Rust pass leaves unrelated inverses to a separate pass.
        self.check_rewrite(circuit, circuit)
        expected = QuantumCircuit(4)
        expected.x(1)
        expected.cx(0, 2)
        result = self.check_rewrite(InverseCancellation()(circuit), expected)
        unitary_error(Operator(circuit).data, result=result)

    def test_rebuild_preserves_circuit_data(self):
        gap = QuantumCircuit(
            QuantumRegister(2, "controls"),
            QuantumRegister(1, "target"),
            ClassicalRegister(1, "unused"),
            name="labelled rotation",
            metadata={"example": "rotation"},
        )
        gap.append(RZGate(0.37, label="target phase"), [2])
        self.check_rewrite(surround(gap), surround(gap, RCCXGate()))

    def test_indirect_target_phase(self):
        # Both helpers are restored, but a phase on the second helper can
        # still distinguish the target before and after the first CCX.
        for phase in (False, True):
            with self.subTest(phase=phase):
                gap = QuantumCircuit(5)
                gap.cx(2, 3)
                gap.cx(3, 4)
                if phase:
                    gap.t(4)
                gap.cx(3, 4)
                gap.cx(2, 3)
                expected = surround(gap, RCCXGate()) if phase else gap
                self.check_rewrite(surround(gap), expected)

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

    def test_basis_and_target_precedence(self):
        (remove, removed, _), (flip, corrected, _), (phase, relative, _) = design_examples()
        use = QuantumCircuit(4)
        use.cx(2, 3)
        compute = surround(use)
        # Only native CCX disables the RCCX rule. Translating either replacement
        # gate is the responsibility of the rest of the pipeline.
        restricted = ["cx", "csx", "z", "sdg"]
        for circuit, expected, basis in (
            (remove, removed, ["ccx", "cx"]),
            (flip, corrected, ["ccx", "x"]),
            (flip, corrected, ["ccx", "x", "h", "cz"]),
            (phase, phase, ["ccx", "rz", "cx", "sx", "x"]),
            (phase, relative, ["rz", "sx", "x", "cx"]),
            (compute, surround(use, RCCXGate()), restricted),
        ):
            target = Target.from_configuration(basis_gates=basis, num_qubits=circuit.num_qubits)
            # Supply a conflicting basis to make target precedence observable in both directions.
            opposite = ["u", "cx"] if "ccx" in basis else ["ccx", "x"]
            for options in (dict(basis_gates=basis), dict(target=target, basis_gates=opposite)):
                with self.subTest(basis=basis, target="target" in options):
                    self.check_rewrite(circuit, expected, **options)

    def test_standard_top_level_gates_only(self):
        # Neither a gate named ccx nor CCXs in a definition can form a pair.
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
        disguised = QuantumCircuit(4, name="custom z")
        disguised.append(custom.to_gate(), [2])
        changed = QuantumCircuit(4, name="changed control")
        changed.cx(3, 0)
        feedback = QuantumCircuit(4, name="feedback to control")
        feedback.cx(3, 2)
        feedback.h(3)
        feedback.cx(3, 0)
        for gap in (disguised, changed, feedback):
            with self.subTest(gap=gap.name):
                circuit = surround(gap)
                self.assertFalse(Operator(circuit).equiv(gap), "Removal should change the circuit")
                self.check_rewrite(circuit, circuit)

    def test_unsupported_commuting_gaps(self):
        open_cx = QuantumCircuit(4, name="open CX")
        open_cx.cx(3, 2, ctrl_state=0)
        open_ccx = QuantumCircuit(4, name="open CCX")
        open_ccx.ccx(0, 1, 2, ctrl_state=1)
        rotation = QuantumCircuit(4, name="target rotation")
        rotation.rx(1e-4, 2)
        feedback = QuantumCircuit(4, name="feedback to target")
        feedback.cx(3, 2)
        feedback.h(3)
        feedback.cx(3, 2)
        for gap in (open_cx, open_ccx, rotation, feedback):
            with self.subTest(gap=gap.name):
                circuit = surround(gap)
                unitary_error(Operator(circuit).data, removed=gap)
                self.check_rewrite(circuit, circuit)

    def test_control_flow_and_unrelated_measurement(self):
        gap = QuantumCircuit(4, 1, metadata={"example": "compute"}, global_phase=0.7)
        gap.cx(2, 3)
        gap.measure(3, 0)
        gap.cx(2, 3)
        circuit, expected = surround(gap), surround(gap, RCCXGate())
        # Check both measurement outcomes before appending the identical conditional.
        result = self.check_rewrite(circuit, expected, unitary=False)
        unitary_error(
            Operator(coherent_measurement(circuit)).data, result=coherent_measurement(result)
        )
        for item in (circuit, expected):
            with item.if_test((item.clbits[0], True)):
                item.ccx(0, 1, 2)
                item.cx(3, 2)
                item.ccx(0, 1, 2)
        self.assert_unchanged(expected, OptimizeToffoliPairs()(circuit))

    def test_measurement_feeds_back_through_classical_wire(self):
        # Only a read of bit 0 connects the measurement to the final CX.
        # Reading bit 1 instead lets the matcher postpone the measurement.
        for bit in (0, 1):
            with self.subTest(condition_bit=bit):
                gap = QuantumCircuit(5, 2)
                gap.cx(3, 2)
                gap.measure(3, 0)
                with gap.if_test((gap.clbits[bit], True)):
                    gap.x(4)
                gap.cx(4, 2)
                circuit = surround(gap)
                self.check_rewrite(circuit, circuit if bit == 0 else gap, unitary=False)

    def test_random_gaps(self):
        """Exercise overlapping pairs with both supported and unsupported intervening gates."""
        gates = (("x", 1), ("h", 1), ("t", 1), ("cx", 2), ("cz", 2), ("ccx", 3), ("rccx", 3))
        bases = {"default": None, "native CCX": [name for name, _ in gates]}
        totals = {label: Counter() for label in bases}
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
            before = circuit.count_ops()
            for label, basis in bases.items():
                with self.subTest(seed=seed, basis=label):
                    result = OptimizeToffoliPairs(basis_gates=basis)(circuit)
                    unitary_error(reference, result=result)
                    # A single circuit can use several rules. Each consumes two CCXs.
                    delta = Counter(result.count_ops())
                    delta.subtract(before)
                    self.assertEqual(delta["ccx"] % 2, 0)
                    self.assertEqual(delta["rccx"] % 2, 0)
                    pairs = -delta["ccx"] // 2
                    cx, rccx = delta["cx"], delta["rccx"] // 2
                    removed = pairs - cx - rccx
                    self.assertGreaterEqual(min(removed, cx, rccx), 0)
                    if basis is not None:
                        self.assertEqual(rccx, 0)
                    totals[label].update(changed=pairs > 0, removed=removed, cx=cx, rccx=rccx)

        for label, counts in totals.items():
            print(
                f"With {label} gates, {counts['changed']}/200 random circuits changed. "
                f"{counts['removed']} pairs removed, {counts['cx']} replaced with CX, "
                f"{counts['rccx']} with RCCX."
            )
            self.assertGreater(counts["removed"], 0, label)
            self.assertGreater(counts["cx"], 0, label)
        self.assertGreater(totals["default"]["rccx"], 0)
