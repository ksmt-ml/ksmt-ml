import copy
import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from ksmt_ml.evaluator import normalize_candidate
from ksmt_ml.map_elites_search import MapElitesSearchStrategy
from ksmt_ml.provider_common import candidate_from_values, effective_values
from ksmt_ml.search import SearchError, TrialResult


def parameter_space():
    return {
        "schemaVersion": "cvc5-parameter-space-v0",
        "parameterSpaceId": "map-elites-test-v0",
        "targetSolver": "cvc5",
        "compatibleSolverVersions": ["1.3.4"],
        "applicationLifecycle": "fresh-solver",
        "backendRole": "regular-bv",
        "inventoryId": "test-inventory-v0",
        "options": {
            "cat-opt": {
                "kind": "categorical",
                "values": ["a", "b", "c"],
                "default": "a",
            },
            "flag-1": {"kind": "boolean", "default": False},
            "flag-2": {"kind": "boolean", "default": False},
            "flag-3": {"kind": "boolean", "default": False},
            "flag-4": {"kind": "boolean", "default": False},
            "flag-5": {"kind": "boolean", "default": False},
        },
    }


def boolean_space():
    space = parameter_space()
    space["options"] = {
        "flag-1": {"kind": "boolean", "default": False},
        "flag-2": {"kind": "boolean", "default": False},
        "flag-3": {"kind": "boolean", "default": False},
        "flag-4": {"kind": "boolean", "default": False},
        "flag-5": {"kind": "boolean", "default": False},
    }
    return space


class FixedGenerator:
    def __init__(self, option_indices=(), *, random_value=1.0, random_values=None):
        self._option_indices = iter(option_indices)
        self._random_value = random_value
        self._random_values = iter(random_values) if random_values is not None else None

    def random(self):
        if self._random_values is not None:
            return next(self._random_values)
        return self._random_value

    def randrange(self, count):
        return next(self._option_indices) % count

    def choice(self, values):
        return values[0]

    def uniform(self, minimum, maximum):
        return minimum

    def gauss(self, mean, sigma):
        return mean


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


def tell_result(strategy, request, *, cost=1.0, status="SUCCESS"):
    strategy.tell(trial_result(request, cost=cost, status=status))


def archive_entries(strategy):
    return {
        (entry["sparsity"], tuple(tuple(pair) for pair in entry["descriptorValues"])): entry
        for entry in strategy.snapshot()["archive"]
    }


class MapElitesArchiveTest(unittest.TestCase):
    def test_five_nondefault_options_with_sparsity_cap_four_use_bin_four(self):
        strategy = MapElitesSearchStrategy(
            parameter_space(),
            seed=17,
            descriptor_options=("cat-opt",),
            sparsity_cap=4,
        )
        candidate = candidate_from_values(
            parameter_space(),
            {
                "cat-opt": "b",
                "flag-1": True,
                "flag-2": True,
                "flag-3": True,
                "flag-4": True,
                "flag-5": True,
            },
            "map-elites-v0",
        )

        sparsity, descriptors = strategy.descriptor(candidate)

        self.assertEqual(sparsity, 4)
        self.assertEqual(descriptors, (("cat-opt", "b"),))

    def test_sparsity_bin_counts_active_nondefault_options_below_cap(self):
        strategy = MapElitesSearchStrategy(
            parameter_space(),
            seed=17,
            descriptor_options=("cat-opt",),
            sparsity_cap=4,
        )
        candidate = candidate_from_values(
            parameter_space(),
            {"cat-opt": "b", "flag-1": True, "flag-2": True},
            "map-elites-v0",
        )

        self.assertEqual(strategy.descriptor(candidate), (3, (("cat-opt", "b"),)))

    def test_missing_descriptor_option_is_ignored(self):
        strategy = MapElitesSearchStrategy(
            parameter_space(),
            seed=17,
            descriptor_options=("missing-opt", "cat-opt"),
            sparsity_cap=4,
        )
        candidate = candidate_from_values(
            parameter_space(), {"cat-opt": "c"}, "map-elites-v0"
        )

        self.assertEqual(strategy.descriptor(candidate), (1, (("cat-opt", "c"),)))

    def test_lower_eligible_cost_replaces_incumbent_only_in_same_cell(self):
        strategy = MapElitesSearchStrategy(
            parameter_space(), seed=17, descriptor_options=("cat-opt",)
        )
        dense_options = {"cat-opt": "b", "flag-1": True, "flag-2": True,
                         "flag-3": True, "flag-4": True, "flag-5": True}
        same_cell_options = {"cat-opt": "b", "flag-1": True, "flag-2": True,
                             "flag-3": True, "flag-4": True}
        generators = [
            FixedGenerator(random_value=0.0),
            FixedGenerator(
                random_values=[0.0, 0.0, 0.0, 0.0, 0.0, 1.0]
            ),
            FixedGenerator([0], random_value=1.0),
        ]
        with patch(
            "ksmt_ml.map_elites_search._proposal_generator",
            side_effect=generators,
        ):
            dense = strategy.ask()
            tell_result(strategy, dense, cost=2.0)
            same_cell = strategy.ask()
            tell_result(strategy, same_cell, cost=1.0)
            other_cell = strategy.ask()
            tell_result(strategy, other_cell, cost=0.25)

        self.assertEqual(dense.candidate["options"], dense_options)
        self.assertEqual(same_cell.candidate["options"], same_cell_options)
        self.assertEqual(other_cell.candidate["options"], {})
        entries = archive_entries(strategy)
        self.assertEqual(
            entries[(4, (("cat-opt", "b"),))]["candidate"], same_cell.candidate
        )
        self.assertEqual(entries[(4, (("cat-opt", "b"),))]["cost"], 1.0)
        self.assertEqual(
            entries[(0, (("cat-opt", "a"),))]["candidate"], other_cell.candidate
        )

    def test_higher_cost_does_not_replace_incumbent(self):
        strategy = MapElitesSearchStrategy(
            parameter_space(), seed=17, descriptor_options=("cat-opt",)
        )
        with patch(
            "ksmt_ml.map_elites_search._proposal_generator",
            side_effect=[FixedGenerator(random_value=0.0), FixedGenerator(random_value=0.0)],
        ):
            first = strategy.ask()
            tell_result(strategy, first, cost=1.0)
            duplicate = strategy.ask()
            tell_result(strategy, duplicate, cost=3.0)

        entries = strategy.snapshot()["archive"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["candidate"], first.candidate)
        self.assertEqual(entries[0]["cost"], 1.0)

    def test_equal_cost_uses_candidate_id_as_tie_breaker(self):
        strategy = MapElitesSearchStrategy(
            parameter_space(), seed=17, descriptor_options=("cat-opt",)
        )
        generators = [
            FixedGenerator(random_value=0.0),
            FixedGenerator(random_values=[0.0, 0.0, 0.0, 0.0, 0.0, 1.0]),
        ]
        with patch(
            "ksmt_ml.map_elites_search._proposal_generator",
            side_effect=generators,
        ):
            first = strategy.ask()
            tell_result(strategy, first, cost=1.0)
            challenger = strategy.ask()
            tell_result(strategy, challenger, cost=1.0)

        self.assertNotEqual(
            first.candidate["candidateId"], challenger.candidate["candidateId"]
        )
        expected = min(
            first.candidate, challenger.candidate, key=lambda c: c["candidateId"]
        )
        entries = strategy.snapshot()["archive"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["candidate"], expected)
        self.assertEqual(entries[0]["cost"], 1.0)

    def test_failed_observation_does_not_replace_incumbent(self):
        strategy = MapElitesSearchStrategy(
            parameter_space(), seed=17, descriptor_options=("cat-opt",)
        )
        with patch(
            "ksmt_ml.map_elites_search._proposal_generator",
            side_effect=[FixedGenerator(random_value=0.0), FixedGenerator(random_value=0.0)],
        ):
            first = strategy.ask()
            tell_result(strategy, first, cost=1.0)
            duplicate = strategy.ask()
            tell_result(strategy, duplicate, status="TIMEOUT")

        state = strategy.snapshot()
        self.assertEqual(len(state["archive"]), 1)
        self.assertEqual(state["archive"][0]["candidate"], first.candidate)
        self.assertEqual(state["observationCount"], 2)

    def test_snapshot_archive_is_sorted_and_json_serializable(self):
        strategy = MapElitesSearchStrategy(
            parameter_space(), seed=17, descriptor_options=("cat-opt",)
        )
        with patch(
            "ksmt_ml.map_elites_search._proposal_generator",
            side_effect=[
                FixedGenerator(random_value=0.0),
                FixedGenerator([0], random_value=1.0),
            ],
        ):
            tell_result(strategy, strategy.ask(), cost=2.0)
            tell_result(strategy, strategy.ask(), cost=0.5)

        state = strategy.snapshot()
        json.dumps(state)
        cells = [
            (entry["sparsity"], entry["descriptorValues"]) for entry in state["archive"]
        ]
        self.assertEqual(cells, sorted(cells))


class MapElitesIlluminationTest(unittest.TestCase):
    def test_empty_archive_continues_default_centred_exploration(self):
        strategy = MapElitesSearchStrategy(
            parameter_space(), seed=17, descriptor_options=("cat-opt",)
        )
        generators = [FixedGenerator(random_value=1.0) for _ in range(9)]
        with patch(
            "ksmt_ml.map_elites_search._proposal_generator",
            side_effect=generators,
        ):
            for _ in range(8):
                tell_result(strategy, strategy.ask(), status="TIMEOUT")
            self.assertEqual(strategy.snapshot()["archive"], [])
            request = strategy.ask()

        self.assertEqual(request.candidate["options"], {})
        normalize_candidate(request.candidate, parameter_space())

    def test_offspring_comes_from_cell_incumbent_with_typed_mutation(self):
        space = boolean_space()
        strategy = MapElitesSearchStrategy(
            space,
            seed=3,
            mutation_probability=1.0,
            descriptor_options=("flag-1",),
        )
        tell_result(strategy, strategy.ask(), cost=1.0)
        for index in range(1, 8):
            request = strategy.ask()
            tell_result(strategy, request, cost=float(index))
        archive = strategy.snapshot()["archive"]
        initial_ids = {entry["candidate"]["candidateId"] for entry in archive}
        initial_values = [
            effective_values(space, entry["candidate"]["options"]) for entry in archive
        ]

        offspring = strategy.ask().candidate
        normalize_candidate(offspring, space)

        self.assertNotIn(offspring["candidateId"], initial_ids)
        offspring_values = effective_values(space, offspring["options"])
        parents = [
            values
            for values in initial_values
            if all(
                offspring_values[name] != values[name] for name in space["options"]
            )
        ]
        self.assertEqual(len(parents), 1)

    def test_uniform_cell_selection_is_deterministic_for_fixed_seed(self):
        first = MapElitesSearchStrategy(
            parameter_space(), seed=11, descriptor_options=("cat-opt",)
        )
        second = MapElitesSearchStrategy(
            parameter_space(), seed=11, descriptor_options=("cat-opt",)
        )
        for index in range(10):
            request = first.ask()
            tell_result(first, request, cost=float(index + 1))
            other = second.ask()
            tell_result(second, other, cost=float(index + 1))
            self.assertEqual(request.candidate, other.candidate)

        self.assertEqual(first.snapshot()["archive"], second.snapshot()["archive"])

    def test_conditional_space_candidates_are_valid(self):
        space = parameter_space()
        space["options"] = {
            "cat-opt": {
                "kind": "categorical",
                "values": ["a", "b", "c"],
                "default": "a",
            },
            "child": {
                "kind": "boolean",
                "default": False,
                "activeWhen": {"option": "flag", "equals": True},
            },
            "flag": {"kind": "boolean", "default": False},
        }
        strategy = MapElitesSearchStrategy(
            space, seed=5, descriptor_options=("cat-opt",)
        )
        for index in range(12):
            request = strategy.ask()
            candidate = request.candidate
            normalize_candidate(candidate, space)
            if "child" in candidate["options"]:
                self.assertTrue(candidate["options"]["flag"])
            tell_result(strategy, request, cost=float(index + 1))


class MapElitesLifecycleTest(unittest.TestCase):
    def test_restore_with_pending_matches_uninterrupted_sequence(self):
        uninterrupted = MapElitesSearchStrategy(
            parameter_space(), seed=5, descriptor_options=("cat-opt",)
        )
        expected = []
        for index in range(8):
            request = uninterrupted.ask()
            expected.append(request.candidate)
            tell_result(uninterrupted, request, cost=float(index % 4))

        interrupted = MapElitesSearchStrategy(
            parameter_space(), seed=5, descriptor_options=("cat-opt",)
        )
        for index in range(2):
            request = interrupted.ask()
            tell_result(interrupted, request, cost=float(index % 4))
        pending = interrupted.ask()
        checkpoint = interrupted.snapshot()
        json.dumps(checkpoint)
        resumed = MapElitesSearchStrategy(
            parameter_space(), seed=5, descriptor_options=("cat-opt",)
        )
        resumed.restore(checkpoint)
        tell_result(resumed, pending, cost=2.0)
        actual = [pending.candidate]
        for index in range(3, 8):
            request = resumed.ask()
            actual.append(request.candidate)
            tell_result(resumed, request, cost=float(index % 4))

        self.assertEqual(len(checkpoint["pendingProposals"]), 1)
        self.assertEqual(actual, expected[2:])
        self.assertEqual(resumed.snapshot(), uninterrupted.snapshot())

    def test_rejected_duplicate_leaves_archive_unchanged(self):
        strategy = MapElitesSearchStrategy(
            parameter_space(), seed=7, descriptor_options=("cat-opt",)
        )
        tell_result(strategy, strategy.ask(), cost=1.0)
        duplicate = strategy.ask()
        before = copy.deepcopy(strategy.snapshot()["archive"])

        strategy.reject(duplicate)

        state = strategy.snapshot()
        self.assertEqual(state["pendingProposals"], [])
        self.assertEqual(state["observationCount"], 1)
        self.assertEqual(state["archive"], before)

    def test_mismatched_result_preserves_pending_for_corrected_retry(self):
        strategy = MapElitesSearchStrategy(
            parameter_space(), seed=7, descriptor_options=("cat-opt",)
        )
        request = strategy.ask()
        mismatched = replace(trial_result(request), candidate_id="mismatched-candidate")

        with self.assertRaisesRegex(SearchError, "no matching pending"):
            strategy.tell(mismatched)

        self.assertEqual(len(strategy.snapshot()["pendingProposals"]), 1)
        tell_result(strategy, request, cost=1.0)
        self.assertEqual(strategy.snapshot()["pendingProposals"], [])

    def test_restore_rejects_changed_immutable_fields(self):
        strategy = MapElitesSearchStrategy(
            parameter_space(), seed=7, descriptor_options=("cat-opt",)
        )
        strategy.ask()
        checkpoint = strategy.snapshot()
        replacements = {
            "schemaVersion": "other-v0",
            "strategy": "other-v0",
            "seed": 8,
            "samplingPolicy": "other-v0",
            "initialPopulation": 4,
            "mutationProbability": 0.5,
            "descriptorOptions": ["other-opt"],
            "sparsityCap": 2,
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
                restored = MapElitesSearchStrategy(
                    parameter_space(), seed=7, descriptor_options=("cat-opt",)
                )
                with self.assertRaisesRegex(ValueError, "incompatible"):
                    restored.restore(changed)


if __name__ == "__main__":
    unittest.main()
