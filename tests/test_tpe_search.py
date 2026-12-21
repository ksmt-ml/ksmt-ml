import json
import math
import random
import statistics
import unittest

from ksmt_ml.evaluator import normalize_candidate
from ksmt_ml.provider_common import candidate_from_values
from ksmt_ml.search import TrialResult
from ksmt_ml.tpe_search import TpeSearchStrategy, good_count


def parameter_space():
    return {
        "schemaVersion": "cvc5-parameter-space-v0",
        "parameterSpaceId": "tpe-test-v0",
        "targetSolver": "cvc5",
        "compatibleSolverVersions": ["1.3.4"],
        "applicationLifecycle": "fresh-solver",
        "backendRole": "regular-bv",
        "inventoryId": "test-inventory-v0",
        "options": {
            "flag": {"kind": "boolean", "default": False},
            "mode": {
                "kind": "categorical",
                "values": ["off", "on"],
                "default": "off",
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
            "log-integer": {
                "kind": "integer",
                "minimum": 1,
                "maximum": 100,
                "default": 1,
                "sampling": "log-uniform",
            },
            "zero-union": {
                "kind": "number",
                "minimum": 0.0,
                "maximum": 100.0,
                "positiveMinimum": 0.01,
                "default": 0.0,
                "sampling": "log-uniform-or-zero",
            },
        },
    }


def single_option_space(domain):
    space = parameter_space()
    space["options"] = {"option": domain}
    return space


def categorical_space():
    return single_option_space(
        {"kind": "categorical", "values": ["off", "on"], "default": "off"}
    )


def conditional_space():
    space = parameter_space()
    space["options"] = {
        "parent": {"kind": "boolean", "default": False},
        "child": {
            "kind": "categorical",
            "values": ["off", "on"],
            "default": "off",
            "activeWhen": {"option": "parent", "equals": True},
        },
    }
    return space


def observation(space, values, cost, candidate_id=None):
    candidate = candidate_from_values(space, values, "tpe-v0")
    if candidate_id is not None:
        candidate["candidateId"] = candidate_id
    return {
        "candidate": candidate,
        "cost": float(cost),
        "status": "SUCCESS",
        "correctness": "CORRECT",
    }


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


def log_kde(value, samples, bandwidth):
    log_densities = [
        -0.5 * ((value - sample) / bandwidth) ** 2
        - math.log(bandwidth)
        - 0.5 * math.log(2.0 * math.pi)
        for sample in samples
    ]
    largest = max(log_densities)
    return largest + math.log(
        sum(math.exp(density - largest) for density in log_densities)
    ) - math.log(len(samples))


class TpeDistributionTest(unittest.TestCase):
    def test_good_count_uses_ceiling_with_at_least_one(self):
        self.assertEqual(good_count(observation_count=8, gamma=0.25), 2)
        self.assertEqual(good_count(observation_count=1, gamma=0.25), 1)

    def test_split_ranks_by_cost_then_candidate_id(self):
        space = categorical_space()
        observations = [
            observation(space, {"option": "on"}, 1.0, "candidate-b"),
            observation(space, {"option": "off"}, 1.0, "candidate-a"),
            observation(space, {"option": "on"}, 2.0, "candidate-c"),
            observation(space, {"option": "off"}, 0.0, "candidate-d"),
        ]
        strategy = TpeSearchStrategy(space, seed=0, gamma=0.5)

        good, bad = strategy._split_observations(observations)

        self.assertEqual(
            [item["candidate"]["candidateId"] for item in good],
            ["candidate-d", "candidate-a"],
        )
        self.assertEqual(
            [item["candidate"]["candidateId"] for item in bad],
            ["candidate-b", "candidate-c"],
        )

    def test_categorical_add_one_smoothing_and_good_sampling(self):
        space = categorical_space()
        strategy = TpeSearchStrategy(space, seed=0)
        good = [observation(space, {"option": "on"}, cost) for cost in (1, 2, 3)]
        bad = [observation(space, {"option": "off"}, cost) for cost in (4, 5, 6)]

        self.assertAlmostEqual(
            strategy.log_density_ratio({"option": "on"}, good, bad), math.log(4.0)
        )
        self.assertAlmostEqual(
            strategy.log_density_ratio({"option": "off"}, good, bad), math.log(0.25)
        )
        generator = random.Random(17)
        sampled = [strategy._sample_values(good, generator)["option"] for _ in range(64)]
        self.assertGreater(sum(value == "on" for value in sampled), 32)

    def test_uniform_kde_uses_sample_deviation_bandwidth(self):
        space = single_option_space(
            {"kind": "number", "minimum": 0.0, "maximum": 10.0, "default": 5.0}
        )
        strategy = TpeSearchStrategy(space, seed=0)
        good = [observation(space, {"option": value}, 1) for value in (0.0, 10.0)]
        bad = [observation(space, {"option": 5.0}, 2)]
        good_bandwidth = 1.06 * statistics.stdev([0.0, 10.0]) * 2 ** (-1 / 5)
        expected = log_kde(0.0, [0.0, 10.0], good_bandwidth) - log_kde(
            0.0, [5.0], 1.0
        )

        self.assertAlmostEqual(
            strategy.log_density_ratio({"option": 0.0}, good, bad), expected
        )

    def test_tightly_clustered_kde_scores_far_edge_without_overflow(self):
        space = single_option_space(
            {"kind": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.0}
        )
        strategy = TpeSearchStrategy(space, seed=0)
        good = [observation(space, {"option": value}, 1) for value in (0.0, 1e-200)]
        bad = [observation(space, {"option": 1.0}, 2)]

        score = strategy.log_density_ratio({"option": 1.0}, good, bad)

        self.assertTrue(math.isfinite(score))
        self.assertLess(score, -1e300)

    def test_log_uniform_kde_uses_natural_log_space(self):
        space = single_option_space(
            {
                "kind": "number",
                "minimum": 1.0,
                "maximum": 100.0,
                "default": 10.0,
                "sampling": "log-uniform",
            }
        )
        strategy = TpeSearchStrategy(space, seed=0)
        good = [observation(space, {"option": value}, 1) for value in (1.0, 100.0)]
        bad = [observation(space, {"option": 10.0}, 2)]
        samples = [0.0, math.log(100.0)]
        good_bandwidth = 1.06 * statistics.stdev(samples) * 2 ** (-1 / 5)
        bad_bandwidth = 0.1 * math.log(100.0)
        expected = log_kde(0.0, samples, good_bandwidth) - log_kde(
            0.0, [math.log(10.0)], bad_bandwidth
        )

        self.assertAlmostEqual(
            strategy.log_density_ratio({"option": 1.0}, good, bad), expected
        )

    def test_log_uniform_or_zero_has_smoothed_zero_model(self):
        space = single_option_space(
            {
                "kind": "number",
                "minimum": 0.0,
                "maximum": 100.0,
                "positiveMinimum": 0.01,
                "default": 0.0,
                "sampling": "log-uniform-or-zero",
            }
        )
        strategy = TpeSearchStrategy(space, seed=0)
        good = [
            observation(space, {"option": value}, 1) for value in (0.0, 0.0, 1.0)
        ]
        bad = [observation(space, {"option": 100.0}, 2)]

        self.assertAlmostEqual(
            strategy.log_density_ratio({"option": 0.0}, good, bad), math.log(1.8)
        )
        for value in (0.01, 100.0):
            self.assertTrue(
                math.isfinite(
                    strategy.log_density_ratio({"option": value}, good, bad)
                )
            )

    def test_integer_sampling_rounds_to_step_and_edges_have_finite_scores(self):
        space = single_option_space(
            {
                "kind": "integer",
                "minimum": 2,
                "maximum": 10,
                "step": 2,
                "default": 2,
            }
        )
        strategy = TpeSearchStrategy(space, seed=0)
        good = [observation(space, {"option": 4}, 1)]
        bad = [observation(space, {"option": 10}, 2)]
        generator = random.Random(5)

        sampled = [strategy._sample_values(good, generator)["option"] for _ in range(64)]

        self.assertTrue(all(2 <= value <= 10 for value in sampled))
        self.assertTrue(all((value - 2) % 2 == 0 for value in sampled))
        for value in (2, 10):
            self.assertTrue(
                math.isfinite(
                    strategy.log_density_ratio({"option": value}, good, bad)
                )
            )

    def test_zero_width_numeric_domain_has_finite_scores(self):
        space = single_option_space(
            {"kind": "number", "minimum": 2.0, "maximum": 2.0, "default": 2.0}
        )
        strategy = TpeSearchStrategy(space, seed=0)
        good = [observation(space, {"option": 2.0}, 1)]
        bad = [observation(space, {"option": 2.0}, 2)]

        self.assertTrue(
            math.isfinite(strategy.log_density_ratio({"option": 2.0}, good, bad))
        )
        self.assertEqual(strategy._sample_values(good, random.Random(0))["option"], 2.0)

    def test_large_domain_two_missing_groups_have_exact_zero_ratio(self):
        space = single_option_space(
            {
                "kind": "number",
                "minimum": -1e308,
                "maximum": 1e308,
                "default": 0.0,
            }
        )
        strategy = TpeSearchStrategy(space, seed=0)

        self.assertEqual(strategy.log_density_ratio({"option": 0.0}, [], []), 0.0)

    def test_large_domain_one_missing_group_has_finite_density(self):
        space = single_option_space(
            {
                "kind": "number",
                "minimum": -1e308,
                "maximum": 1e308,
                "default": 0.0,
            }
        )
        strategy = TpeSearchStrategy(space, seed=0)
        bad = [observation(space, {"option": 1e308}, 1)]

        score = strategy.log_density_ratio({"option": 0.0}, [], bad)

        self.assertTrue(math.isfinite(score))

    def test_large_domain_missing_group_sampling_stays_finite(self):
        space = single_option_space(
            {
                "kind": "number",
                "minimum": -1e308,
                "maximum": 1e308,
                "default": 0.0,
            }
        )
        strategy = TpeSearchStrategy(space, seed=0)

        sampled = [
            strategy._sample_values([], random.Random(seed))["option"]
            for seed in range(16)
        ]

        self.assertTrue(all(math.isfinite(value) for value in sampled))
        self.assertTrue(all(-1e308 <= value <= 1e308 for value in sampled))
        self.assertGreater(len(set(sampled)), 1)

    def test_missing_conditional_groups_use_domain_prior(self):
        space = conditional_space()
        strategy = TpeSearchStrategy(space, seed=0)
        good = [observation(space, {"parent": False}, cost) for cost in (1, 2, 3)]
        bad = [observation(space, {"parent": False}, cost) for cost in (4, 5, 6)]

        self.assertEqual(
            strategy.log_density_ratio(
                {"parent": True, "child": "on"}, good, bad
            ),
            0.0,
        )

        bad = [
            observation(space, {"parent": True, "child": "on"}, cost)
            for cost in (4, 5, 6)
        ]
        on_ratio = strategy.log_density_ratio(
            {"parent": True, "child": "on"}, good, bad
        )
        off_ratio = strategy.log_density_ratio(
            {"parent": True, "child": "off"}, good, bad
        )
        self.assertAlmostEqual(on_ratio - off_ratio, math.log(0.25))

        generator = random.Random(11)
        sampled = [strategy._sample_values(good, generator)["child"] for _ in range(256)]
        on_count = sum(value == "on" for value in sampled)
        self.assertGreater(on_count, 80)
        self.assertLess(on_count, 176)

    def test_model_based_acquisition_selects_higher_density_ratio(self):
        space = categorical_space()
        strategy = TpeSearchStrategy(space, seed=0, initial_trials=2)
        state = strategy.snapshot()
        state["observations"] = [
            *[observation(space, {"option": "on"}, cost) for cost in (1, 2, 3)],
            *[observation(space, {"option": "off"}, cost) for cost in (4, 5, 6)],
        ]
        state["observationCount"] = 6
        state["nextProposalIndex"] = 6
        strategy.restore(state)

        self.assertEqual(strategy.ask().candidate["options"], {"option": "on"})


class TpeLifecycleTest(unittest.TestCase):
    def test_same_seed_produces_same_candidate_sequence(self):
        first = TpeSearchStrategy(parameter_space(), seed=17, initial_trials=2)
        second = TpeSearchStrategy(parameter_space(), seed=17, initial_trials=2)

        first_candidates = []
        second_candidates = []
        for index in range(12):
            first_request = first.ask()
            second_request = second.ask()
            first_candidates.append(first_request.candidate)
            second_candidates.append(second_request.candidate)
            first.tell(trial_result(first_request, cost=float(index % 5)))
            second.tell(trial_result(second_request, cost=float(index % 5)))

        self.assertEqual(first_candidates, second_candidates)
        for candidate in first_candidates:
            normalize_candidate(candidate, parameter_space())

    def test_restore_with_pending_matches_uninterrupted_sequence(self):
        uninterrupted = TpeSearchStrategy(parameter_space(), seed=5, initial_trials=2)
        expected = []
        for index in range(8):
            request = uninterrupted.ask()
            expected.append(request.candidate)
            uninterrupted.tell(trial_result(request, cost=float(index % 4)))

        interrupted = TpeSearchStrategy(parameter_space(), seed=5, initial_trials=2)
        for index in range(2):
            request = interrupted.ask()
            interrupted.tell(trial_result(request, cost=float(index % 4)))
        pending = interrupted.ask()
        checkpoint = interrupted.snapshot()
        json.dumps(checkpoint)
        resumed = TpeSearchStrategy(parameter_space(), seed=5, initial_trials=2)
        resumed.restore(checkpoint)
        resumed.tell(trial_result(pending, cost=2.0))
        actual = [pending.candidate]
        for index in range(3, 8):
            request = resumed.ask()
            actual.append(request.candidate)
            resumed.tell(trial_result(request, cost=float(index % 4)))

        self.assertEqual(len(checkpoint["pendingProposals"]), 1)
        self.assertEqual(len(checkpoint["observations"]), 2)
        self.assertEqual(actual, expected[2:])

    def test_failed_observation_uses_penalty_and_is_checkpointed(self):
        strategy = TpeSearchStrategy(parameter_space(), seed=7)
        request = strategy.ask()

        strategy.tell(trial_result(request, status="TIMEOUT"), penalty=7.0)

        self.assertEqual(strategy.snapshot()["observations"][0]["cost"], 7.0)
        self.assertEqual(strategy.snapshot()["observations"][0]["status"], "TIMEOUT")

    def test_reject_removes_pending_without_adding_observation(self):
        strategy = TpeSearchStrategy(parameter_space(), seed=7)
        request = strategy.ask()

        strategy.reject(request)

        self.assertEqual(strategy.snapshot()["pendingProposals"], [])
        self.assertEqual(strategy.snapshot()["observations"], [])


if __name__ == "__main__":
    unittest.main()
