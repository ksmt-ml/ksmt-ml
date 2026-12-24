import unittest

from ksmt_ml.selector import (
    SelectorError,
    best_fixed,
    default_candidate_id,
    evaluate_fixed_holdout,
    evaluate_leave_one_out,
    feasible_candidates,
    load_matrix,
)

try:
    import sklearn  # noqa: F401

    HAS_SKLEARN = True
except ModuleNotFoundError:
    HAS_SKLEARN = False


def _report():
    return {
        "workloads": [{"workloadId": w} for w in ("w1", "w2", "w3", "w4")],
        "candidates": [
            {"candidateId": "default", "options": {}},
            {"candidateId": "A", "options": {"static-learning": False}},
            {"candidateId": "B", "options": {"sat-solver": "cadical"}},
        ],
        "observations": [
            {"workloadId": w, "candidateId": c, "eligible": e, "reward": r}
            for (w, c, e, r) in [
                ("w1", "default", True, 0.0), ("w1", "A", True, 0.5), ("w1", "B", True, 0.1),
                ("w2", "default", True, 0.0), ("w2", "A", True, 0.4), ("w2", "B", True, 0.1),
                ("w3", "default", True, 0.0), ("w3", "A", True, 0.1), ("w3", "B", True, 0.6),
                ("w4", "default", True, 0.0), ("w4", "A", True, 0.1), ("w4", "B", True, 0.5),
            ]
        ],
    }


# Two-dimensional features cluster w1/w2 (A wins) and w3/w4 (B wins).
X = {
    "w1": [0.0, 0.0],
    "w2": [0.0, 0.1],
    "w3": [1.0, 1.0],
    "w4": [1.0, 1.1],
}


class MatrixTest(unittest.TestCase):
    def test_load_and_default(self) -> None:
        workloads, candidates, eligibility, reward = load_matrix(_report())
        self.assertEqual(workloads, ["w1", "w2", "w3", "w4"])
        self.assertEqual(candidates, ["default", "A", "B"])
        self.assertEqual(default_candidate_id(_report()), "default")
        self.assertEqual(reward[("w1", "A")], 0.5)

    def test_best_fixed_uses_dev_mean(self) -> None:
        workloads, candidates, eligibility, reward = load_matrix(_report())
        self.assertEqual(best_fixed(workloads, candidates, eligibility, reward), "B")
        self.assertEqual(feasible_candidates(workloads, candidates, eligibility),
                         ["default", "A", "B"])


class LeaveOneOutTest(unittest.TestCase):
    @unittest.skipUnless(HAS_SKLEARN, "scikit-learn is an optional analysis dependency")
    def test_nearest_neighbor_beats_best_fixed(self) -> None:
        workloads, candidates, eligibility, reward = load_matrix(_report())
        result = evaluate_leave_one_out(
            "nearest_neighbor", workloads, candidates, eligibility, reward,
            X, "default", minimum_gain=0.0, seed=0,
        )
        metrics = result["metrics"]
        self.assertTrue(metrics["beatsBestFixed"])
        self.assertGreater(metrics["selectedGeometricSpeedup"],
                           metrics["bestFixedGeometricSpeedup"])
        self.assertGreater(metrics["bootstrap95LogGain"]["low"], 0.0)
        self.assertTrue(metrics["beatsDefault"])
        self.assertTrue(metrics["useful"])
        self.assertEqual(result["evaluation"], "leave-one-contract-out")

    def test_dummy_never_beats_best_fixed(self) -> None:
        workloads, candidates, eligibility, reward = load_matrix(_report())
        result = evaluate_leave_one_out(
            "dummy", workloads, candidates, eligibility, reward,
            X, "default", minimum_gain=0.0, seed=0,
        )
        self.assertFalse(result["metrics"]["beatsBestFixed"])

    @unittest.skipUnless(HAS_SKLEARN, "scikit-learn is an optional analysis dependency")
    def test_ineligible_prediction_falls_back_to_default(self) -> None:
        report = _report()
        # make A ineligible on w1; the label space still contains A from other folds
        for observation in report["observations"]:
            if observation["workloadId"] == "w1" and observation["candidateId"] == "A":
                observation["eligible"] = False
                observation["reward"] = None
        workloads, candidates, eligibility, reward = load_matrix(report)
        result = evaluate_leave_one_out(
            "nearest_neighbor", workloads, candidates, eligibility, reward,
            X, "default", minimum_gain=0.0, seed=0,
        )
        w1 = next(p for p in result["predictions"] if p["workloadId"] == "w1")
        if w1["predictedCandidateId"] == "A":
            self.assertTrue(w1["usedFallback"])
            self.assertEqual(w1["effectiveCandidateId"], "default")


class GateTest(unittest.TestCase):
    def _rows(self, selected: float):
        return [
            {
                "workloadId": "w1",
                "predictedCandidateId": "X",
                "usedFallback": False,
                "selectedReward": selected,
                "defaultReward": 0.0,
                "bestFixedReward": -0.5,
                "oracleReward": 0.2,
            }
        ]

    def test_beating_a_negative_best_fixed_is_not_useful_without_beating_default(
        self,
    ) -> None:
        from ksmt_ml.selector import _summarize

        metrics = _summarize(self._rows(-0.1), {"w1": "Y"}, 0.0, seed=0)
        self.assertTrue(metrics["beatsBestFixed"])
        self.assertFalse(metrics["beatsDefault"])
        self.assertFalse(metrics["useful"])

    def test_useful_requires_beating_default(self) -> None:
        from ksmt_ml.selector import _summarize

        metrics = _summarize(self._rows(0.1), {"w1": "X"}, 0.0, seed=0)
        self.assertTrue(metrics["useful"])
        self.assertEqual(metrics["top1Recall"], 1.0)


class FixedHoldoutTest(unittest.TestCase):
    @unittest.skipUnless(HAS_SKLEARN, "scikit-learn is an optional analysis dependency")
    def test_fixed_holdout_trains_on_dev_only(self) -> None:
        workloads, candidates, eligibility, reward = load_matrix(_report())
        result = evaluate_fixed_holdout(
            "nearest_neighbor", ["w1", "w3"], ["w2", "w4"],
            candidates, eligibility, reward, X, "default",
            minimum_gain=0.0, seed=0,
        )
        self.assertEqual(result["evaluation"], "fixed-holdout")
        self.assertEqual(result["holdoutWorkloadIds"], ["w2", "w4"])
        self.assertTrue(result["metrics"]["beatsBestFixed"])


if __name__ == "__main__":
    unittest.main()
