import json
import tempfile
import unittest
from pathlib import Path

from ksmt_ml.ab_experiment import (
    _best_among,
    _candidate_library,
    _default_candidate_id,
    _evaluate_leave_one_out,
    _feasible,
    _per_candidate_stats,
    _write_summary,
)
from ksmt_ml.evaluator import load_json

try:
    import sklearn  # noqa: F401

    HAS_SKLEARN = True
except ModuleNotFoundError:
    HAS_SKLEARN = False

ROOT = Path(__file__).resolve().parents[1]
PARAMETER_SPACE = ROOT / "configs" / "cvc5-regular-bv-parameter-space-v0.json"


def _space_id() -> str:
    return load_json(PARAMETER_SPACE)["parameterSpaceId"]


def _write_candidate(path: Path, candidate_id: str, options: dict) -> None:
    path.write_text(
        json.dumps(
            {
                "schemaVersion": "cvc5-replay-candidate-v0",
                "candidateId": candidate_id,
                "parameterSpaceId": _space_id(),
                "targetSolver": "cvc5",
                "options": options,
            }
        ),
        encoding="utf-8",
    )


class CandidateLibraryTest(unittest.TestCase):
    def test_single_parameter_only_filters_combinations(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            default = root / "default.json"
            _write_candidate(default, "default", {})
            candidates = root / "candidates"
            candidates.mkdir()
            _write_candidate(candidates / "single.json", "single", {"static-learning": False})
            _write_candidate(
                candidates / "combo.json", "combo",
                {"static-learning": False, "sat-solver": "cadical"},
            )
            space = load_json(PARAMETER_SPACE)

            flips_only = _candidate_library(
                default, candidates, space, single_parameter_only=True, max_candidates=None
            )
            self.assertEqual([c["candidateId"] for c in flips_only], ["default", "single"])
            self.assertEqual(_default_candidate_id(flips_only), "default")

            both = _candidate_library(
                default, candidates, space, single_parameter_only=False, max_candidates=None
            )
            self.assertEqual(
                sorted(c["candidateId"] for c in both), ["combo", "default", "single"]
            )


class MatrixHelperTest(unittest.TestCase):
    def _matrix(self):
        candidates = ["default", "A", "B"]
        eligibility = {(w, c): True for w in ("w1", "w2", "w3") for c in candidates}
        reward = {
            ("w1", "default"): 0.0, ("w1", "A"): 0.5, ("w1", "B"): -0.2,
            ("w2", "default"): 0.0, ("w2", "A"): 0.4, ("w2", "B"): 0.1,
            ("w3", "default"): 0.0, ("w3", "A"): -0.3, ("w3", "B"): 0.6,
        }
        return candidates, eligibility, reward

    def test_feasible_best_and_stats(self) -> None:
        candidates, eligibility, reward = self._matrix()
        self.assertEqual(_feasible(["w1", "w2", "w3"], candidates, eligibility),
                         ["default", "A", "B"])
        self.assertEqual(_best_among("w3", candidates, eligibility, reward), "B")
        stats = {
            e["candidateId"]: e
            for e in _per_candidate_stats(
                [{"candidateId": c, "options": {}} for c in candidates],
                ["w1", "w2", "w3"], eligibility, reward, "default", seed=0,
            )
        }
        self.assertEqual(stats["A"]["helpCount"], 2)
        self.assertEqual(stats["A"]["hurtCount"], 1)
        self.assertEqual(stats["B"]["helpCount"], 2)
        self.assertEqual(stats["B"]["hurtCount"], 1)


class LeaveOneOutTest(unittest.TestCase):
    def _setup(self):
        workloads = ["w1", "w2", "w3", "w4"]
        candidates = ["default", "A", "B"]
        eligibility = {(w, c): True for w in workloads for c in candidates}
        reward = {
            ("w1", "default"): 0.0, ("w1", "A"): 0.5, ("w1", "B"): 0.1,
            ("w2", "default"): 0.0, ("w2", "A"): 0.4, ("w2", "B"): 0.1,
            ("w3", "default"): 0.0, ("w3", "A"): 0.1, ("w3", "B"): 0.6,
            ("w4", "default"): 0.0, ("w4", "A"): 0.1, ("w4", "B"): 0.5,
        }
        x = {"w1": [0.0, 0.0], "w2": [0.0, 0.1], "w3": [1.0, 1.0], "w4": [1.0, 1.1]}
        return workloads, candidates, eligibility, reward, x

    @unittest.skipUnless(HAS_SKLEARN, "scikit-learn is an optional analysis dependency")
    def test_nearest_neighbor_is_useful_and_reports_change_metrics(self) -> None:
        workloads, candidates, eligibility, reward, x = self._setup()
        result = _evaluate_leave_one_out(
            "nearest_neighbor", workloads, candidates, eligibility, reward, x,
            "default", seed=0,
        )
        metrics = result["metrics"]
        self.assertTrue(metrics["useful"])
        self.assertTrue(metrics["beatsDefault"])
        self.assertIn("changeRate", metrics)
        self.assertIn("changeDecisionAccuracy", metrics)


class SummaryTest(unittest.TestCase):
    def test_report_writes_markdown_summary(self) -> None:
        report = {
            "schemaVersion": "cvc5-ab-experiment-v0",
            "parameterSpaceId": "p",
            "backendRole": "regular-bv",
            "tsaCliJarSha256": "0" * 64,
            "config": {"repetitions": 1, "singleParameterOnly": True, "seed": 0},
            "workloadIds": ["w1"],
            "excludedWorkloads": [{"workloadId": "x", "reason": "r"}],
            "selectors": {
                "default": {"candidateId": "default", "geometricSpeedup": 1.0},
                "bestFixed": {"candidateId": "default", "geometricSpeedup": 1.0},
                "oracle": {"geometricSpeedup": 1.0},
                "ceiling": 1.0,
            },
            "perCandidate": [
                {"candidateId": "default", "options": {}, "isDefault": True,
                 "geometricSpeedup": 1.0, "helpCount": 0, "hurtCount": 0,
                 "bootstrap95LogSpeedup": {"low": 0.0, "high": 0.0, "mean": 0.0}},
            ],
            "models": {
                "decision_tree": {"metrics": {
                    "selectedGeometricSpeedup": 1.0, "bestFixedGeometricSpeedup": 1.0,
                    "oracleGeometricSpeedup": 1.0, "changeRate": 0.0,
                    "changeDecisionAccuracy": 1.0, "useful": False}},
            },
            "gate": {"usefulModels": [], "reason": "negative"},
        }
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "report.md"
            _write_summary(path, report)
            text = path.read_text(encoding="utf-8")
        self.assertIn("A/B эксперимент", text)
        self.assertIn("Вердикт", text)
        self.assertIn("negative", text)


if __name__ == "__main__":
    unittest.main()
