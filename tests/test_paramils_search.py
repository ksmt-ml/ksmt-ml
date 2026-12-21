import copy
import math
import unittest
from dataclasses import replace
from unittest.mock import patch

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


def singleton_space():
    space = parameter_space()
    space["options"] = {
        "mode": {
            "kind": "categorical",
            "values": ["only"],
            "default": "only",
        }
    }
    return space


def fully_constrained_space():
    space = boolean_space()
    space["constraints"] = [
        {
            "kind": "forbid",
            "when": {"option": "flag", "equals": True},
            "reason": "only the default is valid",
        }
    ]
    return space


def later_edit_space():
    space = parameter_space()
    space["options"] = {
        "fixed": {
            "kind": "categorical",
            "values": ["only"],
            "default": "only",
        },
        "switch": {"kind": "boolean", "default": False},
    }
    return space


class FixedGenerator:
    def __init__(self, option_indices=(), *, random_value=0.0):
        self._option_indices = iter(option_indices)
        self._random_value = random_value

    def random(self):
        return self._random_value

    def randrange(self, count):
        return next(self._option_indices)

    def choice(self, values):
        return values[0]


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
        tell_result(strategy, strategy.ask(), cost=1.0)
        for _ in range(31):
            strategy.reject(strategy.ask())

        self.assertEqual(strategy.snapshot()["localSampleCount"], 32)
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

    def test_rejected_perturbation_completes_phase(self):
        strategy = ParamIlsSearchStrategy(
            boolean_space(),
            seed=17,
            neighborhood_samples=1,
            restart_probability=0.0,
        )
        tell_result(strategy, strategy.ask(), cost=1.0)
        tell_result(strategy, strategy.ask(), cost=1.0)
        duplicate = strategy.ask()
        self.assertEqual(strategy.snapshot()["phaseKind"], "perturbation")

        strategy.reject(duplicate)

        state = strategy.snapshot()
        self.assertEqual(state["phaseKind"], "local")
        self.assertEqual(state["localSampleCount"], 0)
        self.assertEqual(state["observationCount"], 2)
        self.assertEqual(strategy.ask().candidate["options"], {"flag": True})

    def test_rejected_restart_completes_phase(self):
        strategy = ParamIlsSearchStrategy(
            boolean_space(),
            seed=17,
            neighborhood_samples=1,
            restart_probability=1.0,
        )
        tell_result(strategy, strategy.ask(), cost=1.0)
        tell_result(strategy, strategy.ask(), cost=1.0)
        duplicate = strategy.ask()
        self.assertEqual(strategy.snapshot()["phaseKind"], "restart")

        strategy.reject(duplicate)

        self.assertEqual(strategy.snapshot()["phaseKind"], "local")
        self.assertEqual(strategy.snapshot()["observationCount"], 2)

    def test_perturbation_randomly_restarts_when_first_edit_is_impossible(self):
        strategy = ParamIlsSearchStrategy(
            singleton_space(),
            seed=17,
            neighborhood_samples=1,
            perturbation_size=2,
            restart_probability=0.0,
        )
        tell_result(strategy, strategy.ask(), cost=1.0)
        strategy.reject(strategy.ask())

        fallback = strategy.ask()

        self.assertEqual(strategy.snapshot()["phaseKind"], "restart")
        self.assertEqual(fallback.candidate["options"], {})
        normalize_candidate(fallback.candidate, singleton_space())

    def test_perturbation_keeps_maximally_perturbed_candidate_when_later_edit_is_impossible(self):
        generators = [
            FixedGenerator(random_value=1.0),
            FixedGenerator([1], random_value=1.0),
            FixedGenerator([1] + [0] * 100, random_value=1.0),
        ]
        strategy = ParamIlsSearchStrategy(
            later_edit_space(),
            seed=17,
            neighborhood_samples=1,
            perturbation_size=2,
            restart_probability=0.0,
        )
        with patch(
            "ksmt_ml.paramils_search._proposal_generator",
            side_effect=generators,
        ):
            tell_result(strategy, strategy.ask(), cost=1.0)
            tell_result(strategy, strategy.ask(), cost=1.0)
            perturbed = strategy.ask()

        self.assertEqual(strategy.snapshot()["phaseKind"], "perturbation")
        self.assertEqual(perturbed.candidate["options"], {"switch": True})
        normalize_candidate(perturbed.candidate, later_edit_space())

    def test_random_fallback_returns_default_after_sampling_is_exhausted(self):
        generators = [FixedGenerator(), FixedGenerator([0] * 100)]
        strategy = ParamIlsSearchStrategy(
            fully_constrained_space(), seed=17, restart_probability=0.0
        )
        with patch(
            "ksmt_ml.paramils_search._proposal_generator",
            side_effect=generators,
        ):
            tell_result(strategy, strategy.ask(), cost=1.0)
            fallback = strategy.ask()

        self.assertEqual(fallback.candidate["options"], {})
        normalize_candidate(fallback.candidate, fully_constrained_space())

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

    def test_mismatched_result_preserves_pending_for_corrected_retry(self):
        strategy = ParamIlsSearchStrategy(parameter_space(), seed=7)
        request = strategy.ask()
        mismatched = replace(trial_result(request), candidate_id="mismatched-candidate")

        with self.assertRaisesRegex(SearchError, "no matching pending"):
            strategy.tell(mismatched)

        self.assertEqual(len(strategy.snapshot()["pendingProposals"]), 1)
        tell_result(strategy, request, cost=1.0)
        self.assertEqual(strategy.snapshot()["pendingProposals"], [])

    def test_invalid_penalty_preserves_pending_for_corrected_retry(self):
        strategy = ParamIlsSearchStrategy(parameter_space(), seed=7)
        request = strategy.ask()
        failed = trial_result(request, status="TIMEOUT")

        with self.assertRaisesRegex(SearchError, "failure cost"):
            strategy.tell(failed, penalty=0.0)

        self.assertEqual(len(strategy.snapshot()["pendingProposals"]), 1)
        strategy.tell(failed, penalty=7.0)
        self.assertEqual(strategy.snapshot()["bestCost"], 7.0)
        self.assertEqual(strategy.snapshot()["pendingProposals"], [])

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
