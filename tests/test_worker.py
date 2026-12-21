import json
import math
import tempfile
import unittest
from pathlib import Path

from ksmt_ml import worker
from ksmt_ml.map_elites_search import MapElitesSearchStrategy
from ksmt_ml.mcts_search import MctsSearchStrategy
from ksmt_ml.paramils_search import ParamIlsSearchStrategy
from ksmt_ml.tpe_search import TpeSearchStrategy
from tests.test_search import parameter_space


ROOT = Path(__file__).resolve().parents[1]
WORKER_SCHEMA_V1 = (
    ROOT.parent
    / "ksmt-ml-tuner"
    / "schemas"
    / "cvc5-search-worker-message-v1.schema.json"
)
SEVEN_ALGORITHMS = {
    "random-search-v0",
    "evolution-search-v0",
    "smac3-v0",
    "paramils-v0",
    "tpe-v0",
    "mcts-v0",
    "map-elites-v0",
}
FAILURE_COST = math.exp(5.0) * 10.0


def initial(algorithm):
    return {
        "searchId": "search-worker-test-v0",
        "solverVersion": "1.3.4",
        "parameterSpace": parameter_space(),
        "instances": [
            {
                "id": "whole-workload-v0",
                "featureSchemaId": None,
                "features": None,
                "attributes": {},
            }
        ],
        "evaluationPolicy": {
            "repetitionsPerInstance": 1,
            "aggregation": "ARITHMETIC_MEAN",
            "timeoutCost": 25.0,
            "failureCost": FAILURE_COST,
        },
        "algorithm": algorithm,
        "budget": {
            "maxWallTimeNanos": 60_000_000_000,
            "perTrialTimeoutNanos": 1_000_000_000,
            "maxTrials": 8,
            "targetCost": None,
        },
        "seed": 11,
        "stateDirectory": "worker-state",
        "resumeGeneration": None,
    }


class WorkerProtocolTest(unittest.TestCase):
    def test_version_and_algorithms_expose_all_seven_providers(self):
        self.assertEqual(worker.VERSION, "cvc5-search-worker-v1")
        self.assertEqual(set(worker.ALGORITHMS), SEVEN_ALGORITHMS)

    def test_paramils_constructs_with_policy_failure_cost(self):
        strategy = worker.make_strategy(
            initial(
                {
                    "algorithmId": "paramils-v0",
                    "neighborhoodSamples": 16,
                    "perturbationSize": 3,
                    "restartProbability": 0.2,
                }
            )
        )
        self.assertIsInstance(strategy, ParamIlsSearchStrategy)
        state = strategy.snapshot()
        self.assertEqual(state["strategy"], "paramils-v0")
        self.assertEqual(state["seed"], 11)
        self.assertEqual(state["instanceId"], "whole-workload-v0")
        self.assertEqual(state["neighborhoodSamples"], 16)
        self.assertEqual(state["perturbationSize"], 3)
        self.assertEqual(state["restartProbability"], 0.2)
        self.assertEqual(state["failureCost"], FAILURE_COST)

    def test_tpe_constructs_with_policy_failure_cost(self):
        strategy = worker.make_strategy(
            initial(
                {
                    "algorithmId": "tpe-v0",
                    "initialTrials": 4,
                    "gamma": 0.5,
                    "candidateSamples": 32,
                }
            )
        )
        self.assertIsInstance(strategy, TpeSearchStrategy)
        state = strategy.snapshot()
        self.assertEqual(state["strategy"], "tpe-v0")
        self.assertEqual(state["seed"], 11)
        self.assertEqual(state["initialTrials"], 4)
        self.assertEqual(state["gamma"], 0.5)
        self.assertEqual(state["candidateSamples"], 32)
        self.assertEqual(state["failureCost"], FAILURE_COST)

    def test_mcts_constructs_with_policy_failure_cost(self):
        strategy = worker.make_strategy(
            initial(
                {
                    "algorithmId": "mcts-v0",
                    "explorationWeight": 0.75,
                    "rolloutMutationProbability": 0.3,
                }
            )
        )
        self.assertIsInstance(strategy, MctsSearchStrategy)
        state = strategy.snapshot()
        self.assertEqual(state["strategy"], "mcts-v0")
        self.assertEqual(state["seed"], 11)
        self.assertEqual(state["explorationWeight"], 0.75)
        self.assertEqual(state["rolloutMutationProbability"], 0.3)
        self.assertEqual(state["failureCost"], FAILURE_COST)

    def test_map_elites_constructs_without_failure_cost(self):
        strategy = worker.make_strategy(
            initial(
                {
                    "algorithmId": "map-elites-v0",
                    "initialPopulation": 5,
                    "mutationProbability": 0.4,
                    "descriptorOptions": ["solve-bv-as-int", "decision"],
                    "sparsityCap": 2,
                }
            )
        )
        self.assertIsInstance(strategy, MapElitesSearchStrategy)
        state = strategy.snapshot()
        self.assertEqual(state["strategy"], "map-elites-v0")
        self.assertEqual(state["seed"], 11)
        self.assertEqual(state["initialPopulation"], 5)
        self.assertEqual(state["mutationProbability"], 0.4)
        self.assertEqual(
            state["descriptorOptions"], ["decision", "solve-bv-as-int"]
        )
        self.assertEqual(state["sparsityCap"], 2)

    def test_existing_algorithms_still_construct(self):
        random_strategy = worker.make_strategy(
            initial({"algorithmId": "random-search-v0", "mutationProbability": 0.1})
        )
        self.assertEqual(random_strategy.snapshot()["strategy"], "random-search-v0")
        evolution_strategy = worker.make_strategy(
            initial(
                {
                    "algorithmId": "evolution-search-v0",
                    "populationSize": 4,
                    "eliteFraction": 0.5,
                    "initialMutationProbability": 0.2,
                    "mutationProbability": 0.3,
                }
            )
        )
        self.assertEqual(
            evolution_strategy.snapshot()["strategy"], "evolution-search-v0"
        )
        with tempfile.TemporaryDirectory() as directory:
            smac_initial = initial(
                {"algorithmId": "smac3-v0", "additionalInitialConfigurations": 2}
            )
            smac_initial["stateDirectory"] = directory
            smac_strategy = worker.make_strategy(smac_initial)
        self.assertEqual(
            smac_strategy.__class__.__name__, "SmacAskTellStrategy"
        )

    def test_v1_schema_matches_worker_algorithms(self):
        if not WORKER_SCHEMA_V1.is_file():
            self.skipTest(f"missing tuner schema: {WORKER_SCHEMA_V1}")
        with WORKER_SCHEMA_V1.open(encoding="utf-8") as source:
            schema = json.load(source)

        self.assertEqual(
            schema["$id"],
            "https://ksmt.io/schemas/cvc5-search-worker-message-v1.schema.json",
        )
        self.assertEqual(
            schema["properties"]["protocolVersion"]["const"], worker.VERSION
        )
        hello_algorithms = schema["$defs"]["hello"]["properties"][
            "supportedAlgorithms"
        ]["items"]["enum"]
        self.assertEqual(set(hello_algorithms), set(worker.ALGORITHMS))
        variants = {
            variant["properties"]["algorithmId"]["const"]: variant
            for variant in schema["$defs"]["algorithm"]["oneOf"]
        }
        self.assertEqual(set(variants), set(worker.ALGORITHMS))
        for algorithm_id, fields in worker.ALGORITHMS.items():
            variant = variants[algorithm_id]
            self.assertFalse(variant["additionalProperties"], algorithm_id)
            self.assertEqual(
                set(variant["required"]),
                fields | {"algorithmId"},
                algorithm_id,
            )


if __name__ == "__main__":
    unittest.main()
