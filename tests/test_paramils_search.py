import copy
import math
import unittest

from ksmt_ml.evaluator import normalize_candidate
from ksmt_ml.paramils_search import ParamIlsSearchStrategy
from ksmt_ml.search import SearchError, TrialResult


def parameter_space():
    return {
        "schemaVersion": "cvc5-parameter-space-v0",
        "parameterSpaceId": "paramils-test-v0",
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
        },
    }


def boolean_space():
    space = parameter_space()
    space["options"] = {"flag": {"kind": "boolean", "default": False}}
    return space


def conditional_space():
    space = parameter_space()
    space["options"] = {
        "parent": {"kind": "boolean", "default": False},
        "child": {
            "kind": "integer",
            "minimum": 0,
            "maximum": 4,
            "default": 1,
            "activeWhen": {"option": "parent", "equals": True},
        },
    }
    return space


def tell_result(strategy, request, *, cost=1.0, status="SUCCESS", penalty=None):
    eligible = status == "SUCCESS"
    strategy.tell(
        TrialResult(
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
        ),
        penalty=penalty,
    )


class ParamIlsSearchStrategyTest(unittest.TestCase):
    def test_first_proposal_is_default(self):
        strategy = ParamIlsSearchStrategy(parameter_space(), seed=17)

        self.assertEqual(strategy.ask().candidate["options"], {})

    def test_improving_neighbor_becomes_centre_immediately(self):
        strategy = ParamIlsSearchStrategy(boolean_space(), seed=17)
        initial = strategy.ask()
        tell_result(strategy, initial, cost=1.0)
        neighbor = strategy.ask()
        self.assertEqual(neighbor.candidate["options"], {"flag": True})

        tell_result(strategy, neighbor, cost=0.5)

        self.assertEqual(strategy.snapshot()["centre"], neighbor.candidate)
        self.assertEqual(strategy.ask().candidate["options"], {})

    def test_local_neighbor_changes_exactly_one_raw_assignment(self):
        space = parameter_space()
        strategy = ParamIlsSearchStrategy(space, seed=17)
        tell_result(strategy, strategy.ask(), cost=1.0)

        neighbor = strategy.ask().candidate
        values = {
            name: neighbor["options"].get(name, domain["default"])
            for name, domain in space["options"].items()
        }
        changed = [
            name
            for name, domain in space["options"].items()
            if values[name] != domain["default"]
        ]

        self.assertEqual(len(changed), 1)
        normalize_candidate(neighbor, space)

    def test_raw_inactive_child_edit_is_counted_before_normalization(self):
        space = conditional_space()
        for seed in range(20):
            strategy = ParamIlsSearchStrategy(space, seed=seed)
            tell_result(strategy, strategy.ask(), cost=1.0)
            neighbor = strategy.ask().candidate
            normalize_candidate(neighbor, space)
            if neighbor["options"] == {}:
                break
        else:
            self.fail("no inactive-child raw edit was proposed")

        self.assertEqual(neighbor["options"], {})

    def test_failed_result_uses_penalty_and_configured_failure_cost(self):
        for penalty, expected in ((7.0, 7.0), (None, math.exp(5.0) * 10.0)):
            with self.subTest(penalty=penalty):
                strategy = ParamIlsSearchStrategy(boolean_space(), seed=17)
                tell_result(
                    strategy,
                    strategy.ask(),
                    status="TIMEOUT",
                    penalty=penalty,
                )
                self.assertEqual(strategy.snapshot()["bestCost"], expected)

    def test_equal_cost_does_not_replace_centre(self):
        strategy = ParamIlsSearchStrategy(boolean_space(), seed=17)
        initial = strategy.ask()
        tell_result(strategy, initial, cost=0.5)
        tell_result(strategy, strategy.ask(), cost=0.5)

        state = strategy.snapshot()
        self.assertEqual(state["centre"], initial.candidate)
        self.assertEqual(state["bestCost"], 0.5)

    def test_perturbation_follows_32_non_improving_neighbors(self):
        strategy = ParamIlsSearchStrategy(
            boolean_space(), seed=17, restart_probability=0.0
        )
        tell_result(strategy, strategy.ask(), cost=1.0)
        for _ in range(32):
            tell_result(strategy, strategy.ask(), cost=1.0)

        request = strategy.ask()
        state = strategy.snapshot()

        self.assertEqual(state["phaseKind"], "perturbation")
        self.assertEqual(request.candidate["options"], {})

    def test_restart_probability_one_selects_restart_phase(self):
        strategy = ParamIlsSearchStrategy(
            boolean_space(),
            seed=17,
            neighborhood_samples=1,
            restart_probability=1.0,
        )
        tell_result(strategy, strategy.ask(), cost=1.0)
        tell_result(strategy, strategy.ask(), cost=1.0)

        strategy.ask()

        self.assertEqual(strategy.snapshot()["phaseKind"], "restart")

    def test_perturbation_falls_back_when_no_distinct_edit_exists(self):
        strategy = ParamIlsSearchStrategy(
            boolean_space(),
            seed=17,
            neighborhood_samples=1,
            perturbation_size=2,
            restart_probability=0.0,
        )
        tell_result(strategy, strategy.ask(), cost=1.0)

        for _ in range(3):
            request = strategy.ask()
            phase_kind = strategy.snapshot()["phaseKind"]
            tell_result(strategy, request, cost=2.0)
            if phase_kind == "perturbation":
                break
        else:
            self.fail("perturbation did not finish within a bounded number of asks")

        self.assertEqual(request.candidate["options"], {})
        normalize_candidate(request.candidate, boolean_space())

    def test_restore_with_pending_matches_uninterrupted_sequence(self):
        uninterrupted = ParamIlsSearchStrategy(parameter_space(), seed=5)
        tell_result(strategy=uninterrupted, request=uninterrupted.ask(), cost=1.0)
        second = uninterrupted.ask()
        tell_result(uninterrupted, second, cost=0.5)
        expected = uninterrupted.ask().candidate

        interrupted = ParamIlsSearchStrategy(parameter_space(), seed=5)
        tell_result(strategy=interrupted, request=interrupted.ask(), cost=1.0)
        pending = interrupted.ask()
        checkpoint = interrupted.snapshot()
        resumed = ParamIlsSearchStrategy(parameter_space(), seed=5)
        resumed.restore(checkpoint)
        tell_result(resumed, pending, cost=0.5)
        actual = resumed.ask().candidate

        self.assertEqual(len(checkpoint["pendingProposals"]), 1)
        self.assertEqual(actual, expected)

    def test_reject_removes_pending_proposal(self):
        strategy = ParamIlsSearchStrategy(parameter_space(), seed=7)
        request = strategy.ask()

        strategy.reject(request)

        self.assertEqual(strategy.snapshot()["pendingProposals"], [])

    def test_restore_rejects_every_changed_immutable_field(self):
        strategy = ParamIlsSearchStrategy(parameter_space(), seed=7)
        strategy.ask()
        checkpoint = strategy.snapshot()
        replacements = {
            "schemaVersion": "other-v0",
            "strategy": "other-v0",
            "seed": 8,
            "samplingPolicy": "other-v0",
            "neighborhoodSamples": 4,
            "perturbationSize": 3,
            "restartProbability": 0.5,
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
                restored = ParamIlsSearchStrategy(parameter_space(), seed=7)
                with self.assertRaisesRegex(SearchError, "incompatible"):
                    restored.restore(changed)


if __name__ == "__main__":
    unittest.main()
