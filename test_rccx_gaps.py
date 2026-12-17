"""Check which gaps let two relative-phase Toffolis replace CCX(a, b, t) gates."""

from itertools import permutations

from qiskit import QuantumCircuit
from qiskit.circuit import Barrier, Measure, Reset
from qiskit.circuit import library as gates

from validation import ValidationCase, surround


A, B, T, AUX = range(4)
ANGLE = 0.719
DIAGONAL = (
    gates.IGate(),
    gates.ZGate(),
    gates.SGate(),
    gates.SdgGate(),
    gates.TGate(),
    gates.TdgGate(),
    gates.PhaseGate(ANGLE),
    gates.U1Gate(ANGLE),
    gates.RZGate(ANGLE),
    gates.CZGate(),
    gates.CPhaseGate(ANGLE),
    gates.CU1Gate(ANGLE),
    gates.CRZGate(ANGLE),
    gates.CSGate(),
    gates.CSdgGate(),
    gates.RZZGate(ANGLE),
    gates.CCZGate(),
)
BIT_FLIPS = (gates.XGate(), gates.CXGate(), gates.CCXGate(), gates.RCCXGate())
UNSUPPORTED = (
    gates.HGate(),
    gates.RXGate(ANGLE),
    gates.RYGate(ANGLE),
    gates.SwapGate(),
    Measure(),
    Reset(),
    Barrier(1),
)


def placements(operations):
    """Place each operation on every ordered set of wires touching a, b or t."""
    for op in operations:
        for wires in permutations(range(4), op.num_qubits):
            if wires == (AUX,):
                continue
            gap = QuantumCircuit(4, op.num_clbits)
            gap.append(op, wires, range(op.num_clbits))
            yield op, wires, gap


def single_flip_expected(gap, op, wires):
    """Account for removal and CX correction taking priority over RCCX."""
    *controls, target = wires
    if op.name != "rccx":
        # Flips of t commute with CCX, as do flips of the helper independent of t.
        if target == T or (target == AUX and T not in controls):
            return gap
        if target in (A, B):
            other = B if target == A else A
            # X(a) and CX(b, a) both change ab by exactly b, and vice versa.
            if not controls or controls == [other]:
                expected = gap.copy()
                expected.cx(other, T)
                return expected
    return surround(gap, gates.RCCXGate()) if target == AUX else surround(gap)


class TestRCCXGaps(ValidationCase):
    def test_diagonal(self):
        for op, wires, gap in placements(DIAGONAL):
            with self.subTest(gate=op.name, wires=wires):
                # CCX only changes T. A diagonal that cannot see that change
                # commutes with CCX, so the cheaper removal rule wins.
                expected = (
                    gap if T not in wires or op.name == "id" else surround(gap, gates.RCCXGate())
                )
                self.check_rewrite(surround(gap), expected)

    def test_phase_on_control_depending_on_target(self):
        # The control is restored, but its value at the T gate depends on the target.
        gap = QuantumCircuit(3)
        gap.cx(T, A)
        gap.t(A)
        gap.cx(T, A)
        self.check_rewrite(surround(gap), surround(gap, gates.RCCXGate()))

    def test_bit_flips(self):
        for op, wires, gap in placements(BIT_FLIPS):
            # A third matching CCX can pair with either neighbor. See test_overlapping_ccx.
            if op.name == "ccx" and wires in ((A, B, T), (B, A, T)):
                continue
            with self.subTest(gate=op.name, wires=wires, rotation=False):
                self.check_rewrite(surround(gap), single_flip_expected(gap, op, wires))

            # RZ rules out the two cheaper rewrites. On the all-ones input any
            # single flip of a, b or t breaks ab or both possible target tests.
            with self.subTest(gate=op.name, wires=wires, rotation=True):
                mixed = QuantumCircuit(4)
                mixed.rz(ANGLE, T)
                mixed.compose(gap, inplace=True)
                expected = (
                    surround(mixed, gates.RCCXGate()) if wires[-1] == AUX else surround(mixed)
                )
                self.check_rewrite(surround(mixed), expected)

    def test_overlapping_ccx(self):
        for controls in ((A, B), (B, A)):
            with self.subTest(controls=controls, rotation=False):
                gap = QuantumCircuit(4)
                gap.ccx(*controls, T)
                expected = QuantumCircuit(4)
                expected.ccx(A, B, T)
                self.check_rewrite(surround(gap), expected)

            with self.subTest(controls=controls, rotation=True):
                gap = QuantumCircuit(4)
                gap.rz(ANGLE, T)
                gap.ccx(*controls, T)
                # In either order the last pair cancels before the RCCX search.
                expected = QuantumCircuit(4)
                expected.ccx(A, B, T)
                expected.rz(ANGLE, T)
                self.check_rewrite(surround(gap), expected)

    def test_only_one_control_order_works(self):
        for first, other in ((A, B), (B, A)):
            for target in (other, T):
                for gate in (gates.CCXGate(), gates.RCCXGate()):
                    with self.subTest(first=first, target=target, gate=gate.name):
                        # Only flip the other control or t when the first control is 0.
                        gap = QuantumCircuit(4)
                        gap.rz(ANGLE, T)
                        gap.x(first)
                        gap.append(gate, [first, AUX, target])
                        gap.x(first)
                        order = (first, other)
                        expected = surround(gap, gates.RCCXGate(), first=order, last=order)
                        self.check_rewrite(surround(gap), expected)

    def test_changed_control_product(self):
        # Flip a only when t = 0. Both at and bt are preserved, but ab can change.
        gap = QuantumCircuit(4)
        gap.x(T)
        gap.cx(T, A)
        gap.x(T)
        circuit = surround(gap)
        self.check_rewrite(circuit, circuit)

    def test_no_fixed_control_order(self):
        # Flip t unless ab = 1. Inputs (a, b) = (0, 1) and (1, 0) need opposite orders.
        gap = QuantumCircuit(4)
        gap.rz(ANGLE, T)
        gap.x(T)
        gap.rccx(A, B, T)
        circuit = surround(gap)
        self.check_rewrite(circuit, circuit)

    def test_unsupported(self):
        for op, wires, gap in placements(UNSUPPORTED):
            with self.subTest(gate=op.name, wires=wires):
                circuit = surround(gap)
                self.check_rewrite(circuit, circuit, unitary=op.name not in {"measure", "reset"})
