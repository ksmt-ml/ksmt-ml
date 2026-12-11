import tempfile
import unittest
from pathlib import Path

from ksmt_ml.demo2_rescore import load_bound_report, profile_metrics


class Demo2RescoreTest(unittest.TestCase):
    def test_par2_penalizes_unresolved_profiles(self):
        defaults = {
            "profileId": "p",
            "wallDurationNanos": 10,
            "outcome": "SUCCESS",
            "wrongAnswerCount": 0,
            "knownStatusTimeoutCount": 0,
        }
        rows = [
            defaults,
            {**defaults, "knownStatusTimeoutCount": 1},
            {**defaults, "wrongAnswerCount": 1},
            {**defaults, "wallDurationNanos": 51},
            {**defaults, "outcome": "FAILED"},
            {**defaults, "profileId": "excluded", "wallDurationNanos": 1},
        ]

        self.assertEqual(profile_metrics(rows, {"p"}, cutoff_nanos=50), (410, 1))

    def test_rejects_a_modified_confirmation_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "trial.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "differs from the frozen matrix"):
                load_bound_report(root, {"path": "trial.json", "sha256": "0" * 64})
