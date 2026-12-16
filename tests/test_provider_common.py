import unittest

from ksmt_ml.evaluator import normalize_candidate
from ksmt_ml.provider_common import (
    candidate_from_values,
    dependency_ordered_options,
    result_cost,
)
from ksmt_ml.search import SearchError, TrialResult


def parameter_space():
    return {
        "schemaVersion": "cvc5-parameter-space-v0",
        "parameterSpaceId": "provider-common-test-v0",
        "targetSolver": "cvc5",
        "compatibleSolverVersions": ["1.3.4"],
        "applicationLifecycle": "fresh-solver",
        "backendRole": "regular-bv",
        "inventoryId": "test-inventory-v0",
        "options": {
            "mode": {
                "kind": "categorical",
                "values": ["off", "on"],
                "default": "off",
            },
            "child": {
                "kind": "integer",
                "minimum": 0,
                "maximum": 10,
                "default": 1,
                "activeWhen": {"option": "mode", "equals": "on"},
            },
            "stepped": {
                "kind": "integer",
                "minimum": 2,
                "maximum": 10,
                "step": 2,
                "default": 2,
            },
            "numeric": {
                "kind": "number",
                "minimum": 0.0,
                "maximum": 1.0,
                "default": 0.5,
            },
        },
    }


def trial_result(status):
    return TrialResult(
        request_id="request-v0",
        candidate_id="candidate-v0",
        instance_id="instance-v0",
        seed=0,
        repetition=0,
        budget=None,
        status=status,
        cost=None,
        duration_nanos=1,
        censored=status == "TIMEOUT",
        correctness="NOT_ESTABLISHED",
        cache_hit=False,
    )


class ProviderCommonTest(unittest.TestCase):
    def test_dependency_order_puts_every_parent_before_child(self):
        ordered = dependency_ordered_options(parameter_space())

        self.assertLess(ordered.index("mode"), ordered.index("child"))

    def test_candidate_from_values_normalizes_conditional_patch(self):
        space = parameter_space()

        candidate = candidate_from_values(
            space,
            {"mode": "off", "child": 7, "stepped": 4},
            "test-v0",
        )

        self.assertEqual(candidate["options"], {"stepped": 4})
        self.assertTrue(candidate["candidateId"].startswith("cvc5-test-v0-"))
        normalize_candidate(candidate, space)

    def test_dependency_cycle_is_rejected_explicitly(self):
        cyclic_space = parameter_space()
        cyclic_space["options"]["mode"]["activeWhen"] = {
            "option": "child",
            "equals": 1,
        }

        with self.assertRaisesRegex(SearchError, "dependency cycle"):
            dependency_ordered_options(cyclic_space)

    def test_result_cost_preserves_timeout_penalty_and_failure_cost(self):
        self.assertEqual(result_cost(trial_result("TIMEOUT"), 1000.0, penalty=10.0), 10.0)
        self.assertEqual(result_cost(trial_result("CRASH"), 1000.0), 1000.0)


if __name__ == "__main__":
    unittest.main()
