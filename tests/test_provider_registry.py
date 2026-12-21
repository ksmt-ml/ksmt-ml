import json
import math
import tempfile
import unittest
from pathlib import Path

from ksmt_ml.evaluator import sha256_json
from ksmt_ml.map_elites_search import MapElitesSearchStrategy
from ksmt_ml.mcts_search import MctsSearchStrategy
from ksmt_ml.paramils_search import ParamIlsSearchStrategy
from ksmt_ml.provider_registry import (
    construct_offline_strategy,
    make_strategy_contract,
    validate_strategy_checkpoint,
)
from ksmt_ml.tpe_search import TpeSearchStrategy
from ksmt_ml.search import (
    EvolutionSearchStrategy,
    FileSearchStore,
    RandomSearchStrategy,
    SearchError,
    TrialResult,
    _build_parser,
)
from tests.test_search import experiment_contract, parameter_space


def search_arguments(strategy="random"):
    argv = [
        "run",
        "--run-dir",
        "run",
        "--parameter-space",
        "space.json",
        "--baseline",
        "baseline.json",
        "--baseline-manifest",
        "baseline-manifest.json",
        "--tsa-cli-jar",
        "tsa.jar",
        "--max-evaluations",
        "1",
        "--strategy",
        strategy,
    ]
    return _build_parser().parse_args(argv)


def paramils_arguments():
    arguments = search_arguments()
    arguments.strategy = "paramils"
    arguments.neighborhood_samples = 32
    arguments.perturbation_size = 2
    arguments.restart_probability = 0.01
    return arguments


def tpe_arguments():
    arguments = search_arguments()
    arguments.strategy = "tpe"
    arguments.initial_trials = 8
    arguments.gamma = 0.25
    arguments.candidate_samples = 64
    return arguments


def mcts_arguments():
    arguments = search_arguments()
    arguments.strategy = "mcts"
    arguments.exploration_weight = math.sqrt(2.0)
    arguments.rollout_mutation_probability = 0.05
    return arguments


def map_elites_arguments():
    arguments = search_arguments()
    arguments.strategy = "map-elites"
    arguments.map_elites_initial_population = 8
    arguments.map_elites_mutation_probability = 0.10
    arguments.map_elites_descriptor_options = [
        "decision",
        "solve-bv-as-int",
        "sat-solver",
    ]
    arguments.map_elites_sparsity_cap = 4
    return arguments


def successful_result(request):
    return TrialResult(
        request_id=request.request_id,
        candidate_id=request.candidate["candidateId"],
        instance_id=request.instance_id,
        seed=request.seed,
        repetition=request.repetition,
        budget=request.budget,
        status="SUCCESS",
        cost=1.0,
        duration_nanos=1,
        censored=False,
        correctness="CORRECT",
        cache_hit=False,
    )


class ProviderRegistryTest(unittest.TestCase):
    def test_random_contract_preserves_existing_fields_and_defaults(self):
        arguments = search_arguments()

        contract = make_strategy_contract(arguments, math.exp(arguments.reward_clip) * 10.0)

        self.assertEqual(
            contract,
            {
                "name": "random-search-v0",
                "seed": 0,
                "samplingPolicy": "independent-default-mutation-v0",
                "mutationProbability": 0.05,
            },
        )

    def test_evolution_contract_preserves_existing_fields_and_defaults(self):
        arguments = search_arguments("evolution")

        contract = make_strategy_contract(arguments, math.exp(arguments.reward_clip) * 10.0)

        self.assertEqual(
            contract,
            {
                "name": "evolution-search-v0",
                "seed": 0,
                "samplingPolicy": "domain-aware-elitist-mutation-v0",
                "populationSize": 8,
                "eliteFraction": 0.25,
                "initialMutationProbability": 0.05,
                "mutationProbability": 0.10,
                "failureCost": math.exp(5.0) * 10.0,
            },
        )

    def test_paramils_contract_preserves_fields_and_defaults(self):
        contract = make_strategy_contract(
            paramils_arguments(), math.exp(5.0) * 10.0
        )

        self.assertEqual(
            contract,
            {
                "name": "paramils-v0",
                "seed": 0,
                "samplingPolicy": "iterated-local-search-v0",
                "neighborhoodSamples": 32,
                "perturbationSize": 2,
                "restartProbability": 0.01,
                "failureCost": math.exp(5.0) * 10.0,
            },
        )

    def test_registry_constructs_and_validates_paramils(self):
        contract = make_strategy_contract(
            paramils_arguments(), math.exp(5.0) * 10.0
        )

        strategy = construct_offline_strategy(
            contract, parameter_space(), instance_id="whole-workload-v0"
        )
        validate_strategy_checkpoint(strategy.snapshot())

        self.assertIsInstance(strategy, ParamIlsSearchStrategy)
        self.assertEqual(
            strategy.ask().candidate,
            ParamIlsSearchStrategy(parameter_space(), seed=0).ask().candidate,
        )

    def test_registered_paramils_rejected_duplicate_completes_perturbation(self):
        arguments = paramils_arguments()
        arguments.neighborhood_samples = 1
        arguments.restart_probability = 0.0
        contract = make_strategy_contract(arguments, math.exp(5.0) * 10.0)
        strategy = construct_offline_strategy(
            contract, parameter_space(), instance_id="whole-workload-v0"
        )
        initial = strategy.ask()
        strategy.tell(successful_result(initial))
        neighbor = strategy.ask()
        strategy.tell(successful_result(neighbor))
        duplicate = strategy.ask()
        self.assertEqual(strategy.snapshot()["phaseKind"], "perturbation")

        strategy.reject(duplicate)
        state = strategy.snapshot()
        validate_strategy_checkpoint(state)

        self.assertEqual(state["phaseKind"], "local")
        self.assertEqual(state["observationCount"], 2)

    def test_tpe_contract_preserves_fields_and_defaults(self):
        contract = make_strategy_contract(tpe_arguments(), math.exp(5.0) * 10.0)

        self.assertEqual(
            contract,
            {
                "name": "tpe-v0",
                "seed": 0,
                "samplingPolicy": "conditional-factorized-tpe-v0",
                "initialTrials": 8,
                "gamma": 0.25,
                "candidateSamples": 64,
                "failureCost": math.exp(5.0) * 10.0,
            },
        )

    def test_registry_constructs_and_validates_tpe(self):
        contract = make_strategy_contract(tpe_arguments(), math.exp(5.0) * 10.0)

        strategy = construct_offline_strategy(
            contract, parameter_space(), instance_id="whole-workload-v0"
        )
        validate_strategy_checkpoint(strategy.snapshot())

        self.assertIsInstance(strategy, TpeSearchStrategy)
        self.assertEqual(
            strategy.ask().candidate,
            TpeSearchStrategy(parameter_space(), seed=0).ask().candidate,
        )

    def test_mcts_contract_preserves_fields_and_defaults(self):
        contract = make_strategy_contract(mcts_arguments(), math.exp(5.0) * 10.0)

        self.assertEqual(
            contract,
            {
                "name": "mcts-v0",
                "seed": 0,
                "samplingPolicy": "progressive-widening-mcts-v0",
                "explorationWeight": math.sqrt(2.0),
                "rolloutMutationProbability": 0.05,
                "failureCost": math.exp(5.0) * 10.0,
            },
        )

    def test_registry_constructs_and_validates_mcts(self):
        contract = make_strategy_contract(mcts_arguments(), math.exp(5.0) * 10.0)
        strategy = construct_offline_strategy(
            contract, parameter_space(), instance_id="whole-workload-v0"
        )
        validate_strategy_checkpoint(strategy.snapshot())

        self.assertIsInstance(strategy, MctsSearchStrategy)
        self.assertEqual(
            strategy.ask().candidate,
            MctsSearchStrategy(parameter_space(), seed=0).ask().candidate,
        )

    def test_map_elites_contract_preserves_fields_and_defaults(self):
        contract = make_strategy_contract(
            map_elites_arguments(), math.exp(5.0) * 10.0
        )

        self.assertEqual(
            contract,
            {
                "name": "map-elites-v0",
                "seed": 0,
                "samplingPolicy": "configuration-quality-diversity-v0",
                "initialPopulation": 8,
                "mutationProbability": 0.10,
                "descriptorOptions": ["decision", "solve-bv-as-int", "sat-solver"],
                "sparsityCap": 4,
            },
        )

    def test_registry_constructs_and_validates_map_elites(self):
        contract = make_strategy_contract(
            map_elites_arguments(), math.exp(5.0) * 10.0
        )
        strategy = construct_offline_strategy(
            contract, parameter_space(), instance_id="whole-workload-v0"
        )
        validate_strategy_checkpoint(strategy.snapshot())

        self.assertIsInstance(strategy, MapElitesSearchStrategy)
        self.assertEqual(
            strategy.ask().candidate,
            MapElitesSearchStrategy(parameter_space(), seed=0).ask().candidate,
        )

    def test_registry_constructs_existing_strategy_classes_and_sequences(self):
        random_contract = make_strategy_contract(search_arguments(), math.exp(5.0) * 10.0)
        evolution_arguments = search_arguments("evolution")
        evolution_contract = make_strategy_contract(
            evolution_arguments, math.exp(5.0) * 10.0
        )

        random_strategy = construct_offline_strategy(
            random_contract, parameter_space(), instance_id="whole-workload-v0"
        )
        evolution_strategy = construct_offline_strategy(
            evolution_contract, parameter_space(), instance_id="whole-workload-v0"
        )

        self.assertIsInstance(random_strategy, RandomSearchStrategy)
        self.assertIsInstance(evolution_strategy, EvolutionSearchStrategy)
        self.assertEqual(
            random_strategy.ask().candidate,
            RandomSearchStrategy(parameter_space(), seed=0).ask().candidate,
        )
        self.assertEqual(
            evolution_strategy.ask().candidate,
            EvolutionSearchStrategy(parameter_space(), seed=0).ask().candidate,
        )

    def test_checkpoint_validation_accepts_existing_strategies(self):
        validate_strategy_checkpoint(RandomSearchStrategy(parameter_space(), seed=0).snapshot())
        validate_strategy_checkpoint(
            EvolutionSearchStrategy(parameter_space(), seed=0).snapshot()
        )

        with self.assertRaisesRegex(SearchError, "unsupported strategy"):
            validate_strategy_checkpoint({"strategy": "unknown-v0"})

    def test_synthetic_v0_store_resumes_original_candidate_sequence(self):
        space = parameter_space()
        uninterrupted = RandomSearchStrategy(space, seed=17, mutation_probability=0.5)
        expected = [uninterrupted.ask().candidate for _ in range(3)]
        interrupted = RandomSearchStrategy(space, seed=17, mutation_probability=0.5)
        interrupted.ask()
        checkpoint = interrupted.snapshot()
        experiment = experiment_contract(seed=17)
        experiment["strategy"]["mutationProbability"] = 0.5

        with tempfile.TemporaryDirectory() as temporary:
            run_directory = Path(temporary) / "run"
            run_directory.mkdir()
            manifest = {
                "schemaVersion": "cvc5-search-manifest-v0",
                "runId": "cvc5-search-v0-synthetic",
                "createdAtEpochMillis": 1,
                "experimentSha256": sha256_json(experiment),
                "experiment": experiment,
            }
            state = {
                "schemaVersion": "cvc5-search-state-v0",
                "runId": manifest["runId"],
                "status": "INTERRUPTED",
                "activeWallTimeNanos": 0,
                "actualEvaluationCount": 0,
                "completedTrialCount": 0,
                "cacheHitCount": 0,
                "duplicateCount": 0,
                "seenCandidateIds": [],
                "pendingTrial": None,
                "incumbent": None,
                "stopReason": "SIGINT",
                "strategyState": checkpoint,
                "updatedAtEpochMillis": 1,
            }
            (run_directory / "manifest.json").write_text(json.dumps(manifest))
            (run_directory / "state.json").write_text(json.dumps(state))

            reopened_manifest, reopened_state, created = FileSearchStore(
                run_directory
            ).open_or_create(experiment)
            resumed = construct_offline_strategy(
                reopened_manifest["experiment"]["strategy"],
                space,
                instance_id="whole-workload-v0",
            )
            resumed.restore(reopened_state["strategyState"])

            self.assertFalse(created)
            self.assertEqual(reopened_manifest["schemaVersion"], "cvc5-search-manifest-v0")
            self.assertEqual(reopened_state["schemaVersion"], "cvc5-search-state-v0")
            self.assertEqual(resumed.ask().candidate, expected[1])


if __name__ == "__main__":
    unittest.main()
