import json
import tempfile
import unittest
from pathlib import Path

from ksmt_ml.selector_features import (
    FEATURE_KEYS,
    extract_workload_features,
    feature_keys,
    feature_vector,
)


def _profile(*checks):
    events = [{"type": "push", "metadata": {"sequenceNumber": 0}}]
    for check in checks:
        events.append(
            {
                "type": "check",
                "checkId": check["checkId"],
                "query": check["query"],
                "status": check["status"],
                "metadata": {"sequenceNumber": 1},
            }
        )
    return {
        "schemaVersion": "ksmt-solver-profile-v0",
        "profileId": "p",
        "runId": "r",
        "state": "CLOSED",
        "producer": {"captureComplete": True},
        "solver": {"name": "cvc5", "version": "1.3.4",
                   "attributes": {"backend-role": "regular-bv"}},
        "events": events,
    }


class FeatureExtractionTest(unittest.TestCase):
    def test_vector_length_is_frozen(self) -> None:
        self.assertEqual(len(feature_keys()), len(FEATURE_KEYS))
        record = extract_workload_features([])
        self.assertEqual(len(feature_vector(record)), len(FEATURE_KEYS))

    def test_histograms_are_normalized_into_fractions(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "p.json"
            data = _profile(
                {
                    "checkId": 0,
                    "status": "SAT",
                    "query": {
                        "assertionCount": 4,
                        "treeNodeCount": 10,
                        "uniqueNodeCount": 7,
                        "functionApplicationCount": 2,
                        "uninterpretedConstantCount": 1,
                        "quantifierCount": 0,
                        "operatorHistogram": {"KEqExpr": 3, "KBvAddExpr": 1},
                        "sortHistogram": {"bool": 3, "bit-vector": 1},
                        "bitVectorWidthHistogram": {"32": 3, "257": 1},
                    },
                }
            )
            path.write_text(json.dumps(data), encoding="utf-8")
            record = extract_workload_features([path])

        self.assertEqual(record["checkCount"], 1)
        self.assertEqual(record["satCount"], 1)
        self.assertAlmostEqual(record["operatorFraction_KEqExpr"], 0.75)
        self.assertAlmostEqual(record["operatorFraction_KBvAddExpr"], 0.25)
        self.assertAlmostEqual(record["sortFraction_bool"], 0.75)
        self.assertAlmostEqual(record["widthFraction_9_32"], 0.75)
        self.assertAlmostEqual(record["widthFraction_257_1024"], 0.25)
        # fractions of a single histogram sum to one (including the "other" slot)
        operator_sum = sum(
            record[key] for key in FEATURE_KEYS if key.startswith("operatorFraction_")
        )
        self.assertAlmostEqual(operator_sum, 1.0)

    def test_non_regular_profiles_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "p.json"
            data = _profile({"checkId": 0, "status": "SAT", "query": {}})
            data["solver"]["attributes"]["backend-role"] = "integer-blasted"
            path.write_text(json.dumps(data), encoding="utf-8")
            record = extract_workload_features([path])

        self.assertEqual(record["profileCount"], 0)
        self.assertEqual(record["checkCount"], 0)


if __name__ == "__main__":
    unittest.main()
