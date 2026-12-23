"""Compare preset transpilation with OptimizeToffoliPairs off and on."""

import runpy
from collections import Counter
from itertools import product

from qiskit import QuantumCircuit
from qiskit.circuit import Parameter
from qiskit.circuit.library import C4XGate, CCXGate, RCCXGate
from qiskit.converters import circuit_to_dag, dag_to_circuit
from qiskit.providers.fake_provider import GenericBackendV2
from qiskit.quantum_info import Operator
from qiskit.synthesis import adder_ripple_c04, adder_ripple_v95, synth_integer_comparator_2s
from qiskit.transpiler import CouplingMap, PassManager, generate_preset_pass_manager
from qiskit.transpiler.exceptions import TranspilerError
from qiskit.transpiler.passes import CheckGateDirection, GatesInBasis, OptimizeToffoliPairs

from validation import (
    CHECKOUT,
    ValidationCase,
    design_examples,
    expand_adder,
    measurement_error,
    surround,
    unitary_error,
)


LEVELS = (2, 3)
SEEDS = (0, 1, 42, 2, 7, 123)
BASES = (["cx", "rz", "sx", "x"], ["u", "cz"], ["rz", "sx", "x", "ecr"])
CLIFFORD_T = ["cx", "h", "t", "tdg"]
NONUNITARY = {"measure", "reset", "if_else"}


def c4x():
    """Compute two partial ANDs, flip the output, then restore both helpers."""
    circuit = QuantumCircuit(7, name="C4X chain")
    circuit.ccx(0, 1, 4)
    circuit.ccx(2, 4, 5)
    circuit.ccx(3, 5, 6)
    circuit.ccx(2, 4, 5)
    circuit.ccx(0, 1, 4)
    return circuit


def examples():
    """Yield input, expected pre-init result and final native two-qubit counts."""
    for circuit, expected, costs in design_examples():
        gap_cost = circuit.count_ops().get("cx", 0)
        yield circuit, expected, tuple(cost + gap_cost for cost in costs)

    gap = QuantumCircuit(4, name="controlled phase")
    gap.cp(Parameter("theta"), 0, 2)
    yield surround(gap), surround(gap, RCCXGate()), (14, 8)

    gap = QuantumCircuit(4, 1, name="helper measurement")
    gap.cx(2, 3)
    gap.measure(3, 0)
    gap.cx(2, 3)
    yield surround(gap), surround(gap, RCCXGate()), (14, 8)

    for name in ("barrier", "delay", "measure", "reset", "if_else", "changed control"):
        gap = QuantumCircuit(4, int(name in {"measure", "if_else"}), name=name, global_phase=0.19)
        if name == "barrier":
            gap.barrier(2)
        elif name == "delay":
            gap.delay(10, 2)
        elif name == "measure":
            gap.measure(2, 0)
        elif name == "reset":
            gap.reset(0)
        elif name == "if_else":
            with gap.if_test((gap.clbits[0], True)):
                gap.x(2)
        else:
            gap.cx(3, 0)
        circuit = surround(gap)
        cost = 13 if name == "changed control" else 12
        yield circuit, circuit, (cost, cost)


def workloads():
    """Each expected count is the number of CCX gates replaced by RCCX before routing."""
    yield "C4X chain", c4x(), 4
    benchmark = runpy.run_path(str(CHECKOUT / "test/benchmarks/utils.py"))
    ripple = benchmark["build_ripple_adder_circuit"](2)
    yield "ripple adder", ripple.remove_final_measurements(inplace=False), 4
    cdkm = adder_ripple_c04(3, kind="full")
    vbe = adder_ripple_v95(2, kind="full")
    yield "CDKM adder", expand_adder(cdkm), 6
    yield "VBE adder", expand_adder(vbe), 4
    yield "comparator", synth_integer_comparator_2s(4, 15), 4

    # Controls with no visible Toffolis. The pass must leave definitions alone.
    yield "wrapped CDKM", cdkm, 0
    yield "wrapped VBE", vbe, 0
    gate = QuantumCircuit(5)
    gate.append(C4XGate(), range(5))
    yield "C4X gate", gate, 0


def expected_workload(circuit):
    """In these fixtures each repeated CCX computes and uncomputes a helper."""
    expected = circuit.copy()
    pairs = Counter(inst.qubits for inst in circuit if isinstance(inst.operation, CCXGate))
    for index, inst in enumerate(circuit):
        if isinstance(inst.operation, CCXGate) and pairs[inst.qubits] == 2:
            # Both control orders work for these pairs. The pass tries the lower index first.
            a, b, target = inst.qubits
            if circuit.find_bit(a).index > circuit.find_bit(b).index:
                a, b = b, a
            expected.data[index] = inst.replace(operation=RCCXGate(), qubits=(a, b, target))
    return expected


def line_targets(width):
    """Bidirectional CX and CZ lines and a backend with directed ECR gates."""
    line = CouplingMap.from_line(width)
    for gate in ("cx", "cz"):
        yield gate, dict(basis_gates=["u", gate], coupling_map=line)
    backend = GenericBackendV2(
        width,
        basis_gates=["rz", "sx", "x", "ecr"],
        coupling_map=CouplingMap.from_line(width, bidirectional=False),
        seed=11,
    )
    yield "ecr", dict(backend=backend)


def enable_pass(manager, options):
    """Append after existing checks. Clifford+T presets start without pre_init."""
    if manager.pre_init is None:
        manager.pre_init = PassManager()
    backend = options.get("backend")
    manager.pre_init.append(
        OptimizeToffoliPairs(
            basis_gates=options.get("basis_gates"), target=backend and backend.target
        )
    )


class TestPresets(ValidationCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.comparisons = 0

    @classmethod
    def tearDownClass(cls):
        print(f"\n{cls.comparisons} preset comparisons passed")

    def assert_native(self, circuit, output, options):
        self.assertEqual(output.num_qubits, circuit.num_qubits)
        dag = circuit_to_dag(output)
        if "backend" in options:
            check = GatesInBasis(target=options["backend"].target)
            check.run(dag)
            self.assertTrue(check.property_set["all_gates_in_basis"], "Unsupported physical gate")
        else:
            kept = (NONUNITARY | {"barrier", "delay"}) & set(circuit.count_ops())
            self.assertLessEqual(
                set(dag.count_ops(recurse=True)), set(options["basis_gates"]) | kept
            )
            if "coupling_map" in options:
                check = CheckGateDirection(options["coupling_map"])
                check.run(dag)
                self.assertTrue(check.property_set["is_direction_mapped"], "Gate off the line")

    def compile(self, circuit, expected, *, enabled, level, seed=11, missing_gate=None, **target):
        manager = generate_preset_pass_manager(
            **target,
            optimization_level=level,
            seed_transpiler=seed,
            approximation_degree=1.0,
            qubits_initially_zero=False,
        )
        if enabled:
            enable_pass(manager, target)
        seen = 0

        def trace(pass_, dag, **kwargs):
            nonlocal seen
            if isinstance(pass_, OptimizeToffoliPairs):
                seen += 1
                # Check pre_init even if a later translation is expected to fail.
                self.assert_unchanged(expected, dag_to_circuit(dag))

        if missing_gate:
            with self.assertRaisesRegex(
                TranspilerError, rf"Unable to translate.*\b{missing_gate}\b"
            ):
                manager.run(circuit.copy(), callback=trace)
            self.assertEqual(seen, 1, "Translation failed before the rewrite ran")
            return

        output = manager.run(circuit.copy(), callback=trace)
        self.assertEqual(seen, int(enabled), "Unexpected number of OptimizeToffoliPairs runs")
        self.assert_native(circuit, output, target)
        return output

    def compare(self, circuit, expected, reference, **options):
        off = self.compile(circuit, expected, enabled=False, **options)
        on = self.compile(circuit, expected, enabled=True, **options)
        before, after = off.num_nonlocal_gates(), on.num_nonlocal_gates()
        if expected == circuit:
            self.assertEqual(before, after)
            self.assert_unchanged(off, on)
        else:
            self.assertLess(after, before, "Expected fewer native two-qubit gates")
        if circuit.parameters:
            self.assertEqual(circuit.parameters, off.parameters)
            self.assertEqual(circuit.parameters, on.parameters)
            error = max(
                unitary_error(
                    Operator(circuit.assign_parameters([theta])).data,
                    off=off.assign_parameters([theta]),
                    on=on.assign_parameters([theta]),
                )
                for theta in (-1.27, 0.43)
            )
        elif "measure" in circuit.count_ops():
            error = measurement_error(circuit, off=off, on=on)
        elif reference is None:
            self.assertTrue(NONUNITARY.intersection(circuit.count_ops()))
            self.assertEqual(expected, circuit)
            error = None
        else:
            error = unitary_error(reference, off=off, on=on)
        return before, after, error

    def test_examples(self):
        print("\nUnrouted examples. Counts per compilation at levels 2 and 3.")
        print(f"{'example':<20} {'off':>5} {'on':>5} {'passed':>7} {'max error':>11}")
        for circuit, expected, counts in examples():
            numeric = not circuit.parameters and not NONUNITARY.intersection(circuit.count_ops())
            reference = Operator(circuit).data if numeric else None
            errors = []
            for level, basis in product(LEVELS, BASES):
                with self.subTest(example=circuit.name, level=level, basis=basis):
                    off, on, error = self.compare(
                        circuit, expected, reference, level=level, basis_gates=basis
                    )
                    self.assertEqual((off, on), counts)
                    errors.append(error)
                    type(self).comparisons += 1
            worst = f"{max(errors):.2e}" if errors and errors[0] is not None else "-"
            passed = f"{len(errors)}/{len(LEVELS) * len(BASES)}"
            print(f"{circuit.name:<20} {counts[0]:5} {counts[1]:5} {passed:>7} {worst:>11}")

    def test_three_bit_full_adders(self):
        """Compare unrouted CX counts with the CDKM and VBE synthesis benchmarks."""
        for name, adder, seed, ccx, rccx, costs in (
            ("CDKM", adder_ripple_c04, 0, 0, 6, (49, 31)),
            ("VBE", adder_ripple_v95, 12345, 2, 8, (58, 42)),
        ):
            with self.subTest(adder=name):
                circuit = expand_adder(adder(3, kind="full"))
                expected = expected_workload(circuit)
                counts = self.check_rewrite(circuit, expected).count_ops()
                self.assertEqual((counts.get("ccx", 0), counts["rccx"]), (ccx, rccx))
                reference = Operator(circuit).data
                off, on, error = self.compare(
                    circuit, expected, reference, level=2, seed=seed, basis_gates=["u", "cx"]
                )
                self.assertEqual((off, on), costs)
                type(self).comparisons += 1
                print(
                    f"\nThree-bit {name} full adder, {ccx} CCX and {rccx} RCCX after the pass, "
                    f"{off} to {on} CX after compilation, max error {error:.2e}"
                )

    def test_c4x_presets(self):
        """Cover both forms of pre_init and ensure the pass stays opt-in at every level."""
        circuit = c4x()
        expected = expected_workload(circuit)
        self.assertEqual(expected.count_ops(), {"ccx": 1, "rccx": 4})
        reference = Operator(circuit).data
        errors = []
        for level, basis in product(range(4), (BASES[0], CLIFFORD_T)):
            with self.subTest(level=level, basis=basis):
                off, on, error = self.compare(
                    circuit, expected, reference, level=level, basis_gates=basis
                )
                self.assertEqual((off, on), (30, 18))
                errors.append(error)
                type(self).comparisons += 1
        if errors:
            print(
                f"\nC4X chain, levels 0 to 3, CX and Clifford+T bases. "
                f"30 to 18 CX, {len(errors)}/8 passed, max error {max(errors):.2e}"
            )

    def test_restricted_basis(self):
        """Both replacement gates need a translation in the selected basis."""
        gap = QuantumCircuit(4)
        gap.cx(2, 3)
        circuit = surround(gap)
        expected = surround(gap, RCCXGate())
        basis = ["cx", "csx", "z", "sdg"]
        reference = Operator(circuit).data
        errors = []
        _, (flip, corrected, _), _ = design_examples()
        for level in LEVELS:
            for gate, original, rewritten, restricted, count in (
                ("rccx", circuit, expected, basis, 11),
                ("cx", flip, corrected, ["ccx", "x"], 2),
            ):
                with self.subTest(level=level, missing=gate):
                    options = dict(level=level, basis_gates=restricted)
                    off = self.compile(original, original, enabled=False, **options)
                    self.assertEqual(off.num_nonlocal_gates(), count)
                    unitary_error(Operator(original).data, off=off)
                    self.compile(original, rewritten, enabled=True, missing_gate=gate, **options)

            # Adding H and T makes the same rewrite translatable.
            supported = [*basis, "h", "t"]
            with self.subTest(level=level, basis=supported):
                off, on, error = self.compare(
                    circuit, expected, reference, level=level, basis_gates=supported
                )
                self.assertEqual((off, on), (11, 7))
                errors.append(error)
                type(self).comparisons += 1
        if errors:
            print(
                f"\nRestricted basis with H and T, levels 2 and 3. 11 to 7 gates, "
                f"{len(errors)}/2 passed, max error {max(errors):.2e}"
            )

    def test_pre_init_keeps_control_flow_check(self):
        backend = GenericBackendV2(4, control_flow=False, seed=11)
        options = dict(optimization_level=2, backend=backend)
        manager = generate_preset_pass_manager(**options)
        enable_pass(manager, options)
        circuit = QuantumCircuit(4, 1)
        with circuit.if_test((circuit.clbits[0], True)):
            circuit.x(2)
        seen = []
        with self.assertRaisesRegex(TranspilerError, "if_else"):
            manager.run(circuit, callback=lambda pass_, **kwargs: seen.append(type(pass_)))
        self.assertNotIn(OptimizeToffoliPairs, seen)

    def test_invalid_outputs_are_detected(self):
        circuit = c4x()
        shifted = circuit.copy()
        shifted.global_phase += 1e-9
        with self.assertRaisesRegex(AssertionError, "input vs on"):
            unitary_error(Operator(circuit).data, off=circuit, on=shifted)

        for gate, target in line_targets(3):
            with self.subTest(gate=gate):
                wrong = QuantumCircuit(3)
                if gate == "ecr":
                    wrong.ecr(1, 0)  # Only 0 to 1 is available.
                else:
                    getattr(wrong, gate)(0, 2)
                with self.assertRaises(AssertionError):
                    self.assert_native(QuantumCircuit(3), wrong, target)

    def test_routed_workloads(self):
        cases = list(product(LEVELS, SEEDS))
        total_off = total_on = reduced = 0
        print(f"\nLines of 5 to 8 qubits. Totals over levels {LEVELS} and seeds {SEEDS}.")
        row = "{:<16} {:>6} {:>7} {:>7} {:>7} {:>11}"
        print(row.format("workload", "gate", "off", "on", "passed", "max error"))
        for name, circuit, replacements in workloads():
            reference = Operator(circuit).data
            expected = expected_workload(circuit)
            ccx = circuit.count_ops().get("ccx", 0)
            self.assertEqual(expected.count_ops().get("ccx", 0), ccx - replacements, name)
            self.assertEqual(expected.count_ops().get("rccx", 0), replacements, name)
            standalone = OptimizeToffoliPairs()(circuit.copy())
            self.assert_unchanged(expected, standalone)
            unitary_error(reference, standalone=standalone)
            for gate, target in line_targets(circuit.num_qubits):
                results = []
                for level, seed in cases:
                    with self.subTest(workload=name, gate=gate, level=level, seed=seed):
                        results.append(
                            self.compare(
                                circuit, expected, reference, level=level, seed=seed, **target
                            )
                        )
                        type(self).comparisons += 1
                passed = f"{len(results)}/{len(cases)}"
                before = after = worst = "-"
                if len(results) == len(cases):
                    off, on, errors = zip(*results)
                    before, after, worst = sum(off), sum(on), f"{max(errors):.2e}"
                    if replacements:
                        reduced += len(results)
                        total_off += before
                        total_on += after
                print(row.format(name, gate, before, after, passed, worst), flush=True)
        if total_off:
            saved = total_off - total_on
            print(
                f"{reduced} routed cases used fewer two-qubit gates. "
                f"{total_off:,} to {total_on:,} gates, saved {saved:,} ({saved / total_off:.2%})."
            )
