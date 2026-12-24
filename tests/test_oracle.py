import json
import math
import unittest
from pathlib import Path

from ksmt_ml.evaluator import EvaluatorError
from ksmt_ml.oracle import summarize_selection

ROOT = Path(__file__).resolve().parents[1]


def _observations(rows):
    return [
        {
            "workloadId": workload,
            "candidateId": candidate,
            "eligible": eligible,
            "reward": reward,
        }
        for workload, candidate, eligible, reward in rows
    ]


def _candidates(*ids):
    return [{"candidateId": candidate_id} for candidate_id in ids]


class OracleSummaryTest(unittest.TestCase):
    def test_distinct_winners_produce_headroom_over_best_fixed(self) -> None:
        summary = summarize_selection(
            workload_ids=["w1", "w2"],
            candidates=_candidates("default", "left", "right"),
            observations=_observations(
                [
                    ("w1", "default", True, 0.0),
                    ("w1", "left", True, 0.7),
                    ("w1", "right", True, 0.1),
                    ("w2", "default", True, 0.0),
                    ("w2", "left", True, 0.1),
                    ("w2", "right", True, 0.6),
                ]
            ),
            default_candidate_id="default",
        )

        self.assertEqual(summary["selectors"]["default"]["geometricSpeedup"], 1.0)
        self.assertEqual(summary["selectors"]["bestFixed"]["candidateId"], "left")
        self.assertAlmostEqual(
            summary["selectors"]["bestFixed"]["geometricSpeedup"],
            math.exp(0.5 * (0.7 + 0.1)),
        )
        self.assertAlmostEqual(
            summary["selectors"]["oracle"]["geometricSpeedup"],
            math.exp(0.5 * (0.7 + 0.6)),
        )
        self.assertEqual(summary["heterogeneity"]["distinctWinnerCount"], 2)
        self.assertEqual(
            summary["heterogeneity"]["workloadsWhereWinnerIsNotBestFixed"], 1
        )
        self.assertTrue(summary["gate"]["selectionHasHeadroom"])

    def test_single_dominant_candidate_leaves_no_headroom(self) -> None:
        summary = summarize_selection(
            workload_ids=["w1", "w2"],
            candidates=_candidates("default", "best"),
            observations=_observations(
                [
                    ("w1", "default", True, 0.0),
                    ("w1", "best", True, 0.5),
                    ("w2", "default", True, 0.0),
                    ("w2", "best", True, 0.4),
                ]
            ),
            default_candidate_id="default",
        )

        self.assertEqual(summary["selectors"]["bestFixed"]["candidateId"], "best")
        self.assertAlmostEqual(summary["ceiling"]["geometricSpeedup"], 1.0)
        self.assertEqual(summary["heterogeneity"]["distinctWinnerCount"], 1)
        self.assertFalse(summary["gate"]["selectionHasHeadroom"])

    def test_ineligible_candidate_can_never_win_a_workload(self) -> None:
        summary = summarize_selection(
            workload_ids=["w1"],
            candidates=_candidates("default", "broken"),
            observations=_observations(
                [
                    ("w1", "default", True, 0.0),
                    ("w1", "broken", False, None),
                ]
            ),
            default_candidate_id="default",
        )

        self.assertEqual(
            summary["selectors"]["oracle"]["perWorkloadWinner"][0]["winnerId"],
            "default",
        )
        broken = next(
            entry for entry in summary["perCandidate"]
            if entry["candidateId"] == "broken"
        )
        self.assertFalse(broken["eligibleOnEveryWorkload"])
        self.assertEqual(broken["eligibleWorkloadCount"], 0)
        self.assertIsNone(broken["geometricSpeedup"])

    def test_ineligible_candidate_is_excluded_from_best_fixed(self) -> None:
        summary = summarize_selection(
            workload_ids=["w1", "w2"],
            candidates=_candidates("default", "fast-but-wrong", "safe"),
            observations=_observations(
                [
                    ("w1", "default", True, 0.0),
                    ("w2", "default", True, 0.0),
                    ("w1", "fast-but-wrong", False, None),
                    ("w2", "fast-but-wrong", True, 5.0),
                    ("w1", "safe", True, 0.2),
                    ("w2", "safe", True, 0.2),
                ]
            ),
            default_candidate_id="default",
        )

        self.assertEqual(summary["selectors"]["bestFixed"]["candidateId"], "safe")

    def test_duplicate_candidate_is_rejected(self) -> None:
        with self.assertRaises(EvaluatorError):
            summarize_selection(
                workload_ids=["w1"],
                candidates=_candidates("default", "default"),
                observations=_observations([("w1", "default", True, 0.0)]),
                default_candidate_id="default",
            )

    def test_missing_default_candidate_is_rejected(self) -> None:
        with self.assertRaises(EvaluatorError):
            summarize_selection(
                workload_ids=["w1"],
                candidates=_candidates("a"),
                observations=_observations([("w1", "a", True, 0.0)]),
                default_candidate_id="default",
            )

    def test_incomplete_matrix_is_rejected(self) -> None:
        with self.assertRaises(EvaluatorError):
            summarize_selection(
                workload_ids=["w1", "w2"],
                candidates=_candidates("default", "extra"),
                observations=_observations(
                    [
                        ("w1", "default", True, 0.0),
                        ("w1", "extra", True, 0.1),
                        ("w2", "default", True, 0.0),
                    ]
                ),
                default_candidate_id="default",
            )

    def test_ineligible_observation_must_not_carry_a_reward(self) -> None:
        with self.assertRaises(EvaluatorError):
            summarize_selection(
                workload_ids=["w1"],
                candidates=_candidates("default", "extra"),
                observations=_observations(
                    [
                        ("w1", "default", True, 0.0),
                        ("w1", "extra", False, 0.9),
                    ]
                ),
                default_candidate_id="default",
            )


class OracleSchemaTest(unittest.TestCase):
    def test_report_schema_is_versioned_and_publishes_the_gate(self) -> None:
        with (ROOT / "schemas" / "cvc5-oracle-analysis-v0.schema.json").open(
            encoding="utf-8"
        ) as source:
            schema = json.load(source)

        self.assertEqual(
            schema["properties"]["schemaVersion"]["const"], "cvc5-oracle-analysis-v0"
        )
        for field in ("workloads", "candidates", "observations", "summary"):
            self.assertIn(field, schema["required"])
        gate = schema["$defs"]["summary"]["properties"]["gate"]
        self.assertIn("selectionHasHeadroom", gate["required"])
        self.assertIn("minimumHeadroom", gate["required"])


if __name__ == "__main__":
    unittest.main()