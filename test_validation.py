"""Regression checks for the validation helpers."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from qiskit import QuantumCircuit

from validation import check_build, measurement_error


class TestBuildChecks(unittest.TestCase):
    def test_foreign_extension_and_stale_dependency(self):
        with TemporaryDirectory() as directory:
            checkout = Path(directory).resolve()
            package = checkout / "qiskit"
            package.mkdir()
            wrapper = package / "optimize_toffoli_pairs.py"
            matcher = checkout / "crates/transpiler/src/passes/optimize_toffoli_pairs.rs"
            dependency = checkout / "crates/circuit/src/dag_circuit.rs"
            extension = package / "_accelerate.so"
            foreign = checkout / "other/_accelerate.so"
            for path in (matcher, dependency, extension, foreign):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            arguments = (checkout, package / "__init__.py", wrapper)
            self.assertEqual(check_build(*arguments, extension), matcher)
            with self.assertRaisesRegex(RuntimeError, "outside"):
                check_build(*arguments, foreign)
            # The matcher is unchanged, but the DAG implementation needs a rebuild.
            newer = extension.stat().st_mtime + 10
            os.utime(dependency, (newer, newer))
            with self.assertRaisesRegex(RuntimeError, "dag_circuit.rs is newer"):
                check_build(*arguments, extension)


class TestMeasurementChecks(unittest.TestCase):
    def test_only_outcome_phases_are_ignored(self):
        reference = QuantumCircuit(2, 1)
        reference.measure(0, 0)
        for name, wire in (("measured wire", 0), ("other wire", 1)):
            with self.subTest(phase_on=name):
                shifted = QuantumCircuit(2, 1)
                shifted.rz(0.3, wire)
                shifted.measure(0, 0)
                if wire == 0:
                    measurement_error(reference, shifted=shifted)
                else:
                    with self.assertRaisesRegex(AssertionError, "outcome"):
                        measurement_error(reference, shifted=shifted)

        wrong_wire = QuantumCircuit(2, 1)
        wrong_wire.measure(1, 0)
        with self.assertRaisesRegex(AssertionError, "outcome"):
            measurement_error(reference, measured=wrong_wire)
