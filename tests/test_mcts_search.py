import copy
import json
import math
import unittest

from ksmt_ml.evaluator import normalize_candidate
from ksmt_ml.mcts_search import MctsSearchStrategy
from ksmt_ml.search import TrialResult


def parameter_space():
    return {
        "schemaVersion": "cvc5-parameter-space-v0",
        "parameterSpaceId": "mcts-test-v0",
        "targetSolver": "cvc5",
        "compatibleSolverVersions": ["1.3.4"],
        "applicationLifecycle": "fresh-solver",
        "backendRole": "regular-bv",
        "inventoryId": "test-inventory-v0",
        "options": {
            "flag": {"kind": "boolean", "default": False},
            "mode": {
                "kind": "categorical",
                "values": ["a", "b", "c"],
                "default": "a",
            },
            "level": {
                "kind": "integer",
                "minimum": 1,
                "maximum": 5,
                "default": 1,
            },
            "numeric": {
                "kind": "number",
                "minimum": 0.0,
                "maximum": 1.0,
                "default": 0.5,
            },
        },
    }


def single_option_space(domain):
    space = parameter_space()
    space["options"] = {"option": domain}
    return space


def boolean_space():
    return single_option_space({"kind": "boolean", "default": False})


def numeric_parent_space():
    space = parameter_space()
    space["options"] = {
        "numeric": {
            "kind": "number",
            "minimum": 0.0,
            "maximum": 1.0,
            "default": 0.5,
        },
        "child": {"kind": "boolean", "default": False},
    }
    return space


def conditional_space():
    space = parameter_space()
    space["options"] = {
        "child": {
            "kind": "categorical",
            "values": ["off", "on"],
            "default": "off",
            "activeWhen": {"option": "parent", "equals": True},
        },
        "parent": {"kind": "boolean", "default": False},
    }
    return space


def trial_result(request, *, cost=1.0, status="SUCCESS"):
    eligible = status == "SUCCESS"
    return TrialResult(
        request_id=request.request_id,
        candidate_id=request.candidate["candidateId"],
        instance_id=request.instance_id,
        seed=request.seed,
        repetition=request.repetition,
        budget=request.budget,
        status=status,
        cost=cost if eligible else None,
        duration_nanos=1,
        censored=status == "TIMEOUT",
        correctness="CORRECT" if eligible else "NOT_ESTABLISHED",
        cache_hit=False,
    )


def tell_result(strategy, request, *, cost=1.0, status="SUCCESS", penalty=None):
    strategy.tell(
        trial_result(request, cost=cost, status=status),
        penalty=penalty,
    )


class MctsTreePolicyTest(unittest.TestCase):
    def test_first_proposal_is_default(self):
        strategy = MctsSearchStrategy(parameter_space(), seed=17)

        self.assertEqual(strategy.ask().candidate["options"], {})

    def test_progressive_widening_uses_ceiling_of_square_root(self):
        strategy = MctsSearchStrategy(boolean_space(), seed=0)

        self.assertTrue(
            strategy.should_expand({"visitCount": 1, "children": []})
        )
        self.assertTrue(
            strategy.should_expand(
                {"visitCount": 4, "children": [{"visitCount": 1}]}
            )
        )
        self.assertFalse(
            strategy.should_expand(
                {
                    "visitCount": 4,
                    "children": [{"visitCount": 1}, {"visitCount": 1}],
                }
            )
        )

    def test_ucb_prioritizes_unvisited_children_and_uses_logged_parent_visits(self):
        strategy = MctsSearchStrategy(boolean_space(), seed=0)
        parent = {"visitCount": 16}
        unvisited = {"visitCount": 0, "totalReward": 0.0}
        visited = {"visitCount": 4, "totalReward": 8.0}

        self.assertEqual(
            strategy.ucb_score(parent, unvisited, math.sqrt(2.0)), math.inf
        )
        self.assertAlmostEqual(
            strategy.ucb_score(parent, visited, math.sqrt(2.0)),
            2.0 + math.sqrt(2.0 * math.log(16.0) / 4.0),
        )

    def test_reward_uses_negative_log_cost_with_zero_cost_clamp(self):
        for cost, expected in (
            (math.exp(-2.0), 2.0),
            (0.0, -math.log(1e-12)),
        ):
            with self.subTest(cost=cost):
                strategy = MctsSearchStrategy(boolean_space(), seed=0)
                tell_result(strategy, strategy.ask(), cost=cost)

                self.assertAlmostEqual(
                    strategy.snapshot()["tree"]["totalReward"], expected
                )

    def test_finite_untried_values_are_initialized_lazily_and_consumed(self):
        strategy = MctsSearchStrategy(boolean_space(), seed=3)
        tell_result(strategy, strategy.ask())
        self.assertNotIn("untriedValues", strategy.snapshot()["tree"])

        pending = strategy.ask()
        before_tell = strategy.snapshot()
        self.assertNotIn("untriedValues", before_tell["tree"])
        self.assertEqual(before_tell["tree"]["children"], [])
        self.assertEqual(before_tell["pendingProposals"][0]["expandedIndex"], 0)

        tell_result(strategy, pending, cost=0.5)
        state = strategy.snapshot()
        root = state["tree"]
        self.assertEqual(root["visitCount"], 2)
        self.assertEqual(len(root["children"]), 1)
        expanded = root["children"][0]["value"]
        self.assertEqual(root["untriedValues"], [not expanded])
        self.assertEqual(root["children"][0]["visitCount"], 1)

    def test_numeric_node_progressive_widening_allows_descent_and_later_expansion(self):
        strategy = MctsSearchStrategy(
            numeric_parent_space(), seed=11, rollout_mutation_probability=0.0
        )
        tell_result(strategy, strategy.ask())
        for _ in range(3):
            request = strategy.ask()
            tell_result(strategy, request, cost=1.0)

        root = strategy.snapshot()["tree"]
        self.assertTrue(any(node["children"] for node in root["children"]))
        first_values = [
            node["value"]
            for parent in root["children"]
            for node in parent["children"]
            if node["option"] == "numeric"
        ]

        for _ in range(2):
            request = strategy.ask()
            tell_result(strategy, request, cost=1.0)

        root = strategy.snapshot()["tree"]
        later_values = [
            node["value"]
            for parent in root["children"]
            for node in parent["children"]
            if node["option"] == "numeric"
        ]
        self.assertGreater(len(later_values), len(first_values))
        self.assertEqual(len(later_values), len(set(later_values)))


class MctsLifecycleTest(unittest.TestCase):
    def test_dependency_order_and_conditional_candidates_are_valid(self):
        space = conditional_space()
        strategy = MctsSearchStrategy(
            space, seed=5, rollout_mutation_probability=1.0
        )
        self.assertEqual(strategy._ordered_options, ("parent", "child"))

        for index in range(12):
            request = strategy.ask()
            candidate = request.candidate
            normalize_candidate(candidate, space)
            if "child" in candidate["options"]:
                self.assertTrue(candidate["options"]["parent"])
            tell_result(strategy, request, cost=float(index + 1))

    def test_restore_with_pending_matches_uninterrupted_sequence(self):
        uninterrupted = MctsSearchStrategy(parameter_space(), seed=5)
        expected = []
        for index in range(8):
            request = uninterrupted.ask()
            expected.append(request.candidate)
            tell_result(uninterrupted, request, cost=float(index % 4))

        interrupted = MctsSearchStrategy(parameter_space(), seed=5)
        for index in range(2):
            request = interrupted.ask()
            tell_result(interrupted, request, cost=float(index % 4))
        pending = interrupted.ask()
        checkpoint = interrupted.snapshot()
        json.dumps(checkpoint)
        resumed = MctsSearchStrategy(parameter_space(), seed=5)
        resumed.restore(checkpoint)
        tell_result(resumed, pending, cost=2.0)
        actual = [pending.candidate]
        for index in range(3, 8):
            request = resumed.ask()
            actual.append(request.candidate)
            tell_result(resumed, request, cost=float(index % 4))

        self.assertEqual(len(checkpoint["pendingProposals"]), 1)
        self.assertIn("path", checkpoint["pendingProposals"][0])
        self.assertEqual(actual, expected[2:])
        self.assertEqual(resumed.snapshot(), uninterrupted.snapshot())

    def test_two_pending_expansions_restore_and_reconcile_without_double_consumption(self):
        strategy = MctsSearchStrategy(parameter_space(), seed=15)
        tell_result(strategy, strategy.ask(), cost=1.0)
        first = strategy.ask()
        second = strategy.ask()
        self.assertNotEqual(first.request_id, second.request_id)
        checkpoint = strategy.snapshot()
        first_pending, second_pending = checkpoint["pendingProposals"]
        self.assertEqual(first_pending["path"], second_pending["path"])
        self.assertEqual(first_pending["expandedIndex"], 0)
        self.assertEqual(second_pending["expandedIndex"], 0)

        resumed = MctsSearchStrategy(parameter_space(), seed=15)
        resumed.restore(checkpoint)
        tell_result(resumed, first, cost=0.5)
        tell_result(resumed, second, cost=0.25)

        state = resumed.snapshot()
        root = state["tree"]
        self.assertEqual(state["observationCount"], 3)
        self.assertEqual(root["visitCount"], 3)
        self.assertEqual(state["pendingProposals"], [])
        self.assertEqual(root["untriedValues"], [True])
        self.assertEqual(len(root["children"]), 1)
        self.assertEqual(root["children"][0]["visitCount"], 2)
        self.assertAlmostEqual(
            root["totalReward"], -math.log(0.5) - math.log(0.25)
        )
        self.assertAlmostEqual(
            root["children"][0]["totalReward"],
            -math.log(0.5) - math.log(0.25),
        )

    def test_rejected_duplicate_does_not_backpropagate_or_expand_tree(self):
        strategy = MctsSearchStrategy(parameter_space(), seed=7)
        tell_result(strategy, strategy.ask())
        duplicate = strategy.ask()
        before = copy.deepcopy(strategy.snapshot()["tree"])

        strategy.reject(duplicate)

        state = strategy.snapshot()
        self.assertEqual(state["pendingProposals"], [])
        self.assertEqual(state["observationCount"], 1)
        self.assertEqual(state["tree"], before)
        self.assertEqual(state["tree"]["visitCount"], 1)

    def test_failed_observation_uses_penalty_in_reward(self):
        strategy = MctsSearchStrategy(boolean_space(), seed=7)
        request = strategy.ask()

        strategy.tell(trial_result(request, status="TIMEOUT"), penalty=7.0)

        state = strategy.snapshot()
        self.assertEqual(state["observationCount"], 1)
        self.assertAlmostEqual(state["tree"]["totalReward"], -math.log(7.0))
        self.assertEqual(state["pendingProposals"], [])

    def test_restore_rejects_changed_immutable_fields(self):
        strategy = MctsSearchStrategy(parameter_space(), seed=7)
        strategy.ask()
        checkpoint = strategy.snapshot()
        replacements = {
            "schemaVersion": "other-v0",
            "strategy": "other-v0",
            "seed": 8,
            "samplingPolicy": "other-v0",
            "explorationWeight": 1.0,
            "rolloutMutationProbability": 0.5,
            "failureCost": 10.0,
            "parameterSpaceSha256": "0" * 64,
            "instanceId": "other-instance",
            "evaluationSeed": 1,
            "repetition": 1,
            "budget": 1.0,
        }
        for field, value in replacements.items():
            with self.subTest(field=field):
                changed = copy.deepcopy(checkpoint)
                changed[field] = value
                restored = MctsSearchStrategy(parameter_space(), seed=7)
                with self.assertRaisesRegex(ValueError, "incompatible"):
                    restored.restore(changed)


if __name__ == "__main__":
    unittest.main()
