"""Serial external search worker for one whole-workload instance."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

from ksmt_ml.evaluator import normalize_candidate, validate_parameter_space
from ksmt_ml.map_elites_search import MapElitesSearchStrategy
from ksmt_ml.mcts_search import MctsSearchStrategy
from ksmt_ml.paramils_search import ParamIlsSearchStrategy
from ksmt_ml.search import EvolutionSearchStrategy, RandomSearchStrategy, TrialResult
from ksmt_ml.smac_adapter import SmacAskTellStrategy
from ksmt_ml.tpe_search import TpeSearchStrategy

VERSION = "cvc5-search-worker-v1"
ALGORITHMS = {
    "random-search-v0": {"mutationProbability"},
    "evolution-search-v0": {
        "populationSize", "eliteFraction", "initialMutationProbability", "mutationProbability",
    },
    "smac3-v0": {"additionalInitialConfigurations"},
    "paramils-v0": {"neighborhoodSamples", "perturbationSize", "restartProbability"},
    "tpe-v0": {"initialTrials", "gamma", "candidateSamples"},
    "mcts-v0": {"explorationWeight", "rolloutMutationProbability"},
    "map-elites-v0": {
        "initialPopulation", "mutationProbability", "descriptorOptions", "sparsityCap",
    },
}
NON_RANKABLE = {
    "TIMEOUT", "CRASHED", "INVALID_CONFIGURATION", "WRONG_ANSWER",
    "CANCELLED", "INFRASTRUCTURE_FAILURE",
}


def fields(obj: Any, names: set[str]) -> dict[str, Any]:
    if not isinstance(obj, dict) or obj.keys() != names:
        raise ValueError(f"Expected object with fields {sorted(names)}")
    return obj


def make_strategy(initial: dict[str, Any]) -> Any:
    fields(initial, {
        "searchId", "solverVersion", "parameterSpace", "instances", "evaluationPolicy",
        "algorithm", "budget", "seed", "stateDirectory", "resumeGeneration",
    })
    policy = fields(initial["evaluationPolicy"], {
        "repetitionsPerInstance", "aggregation", "timeoutCost", "failureCost",
    })
    if (
        initial["resumeGeneration"] is not None
        or len(initial["instances"]) != 1
        or policy["repetitionsPerInstance"] != 1
        or policy["aggregation"] != "ARITHMETIC_MEAN"
    ):
        raise ValueError("This worker supports fresh searches with one workload instance and one repetition")
    budget = fields(initial["budget"], {
        "maxWallTimeNanos", "perTrialTimeoutNanos", "maxTrials", "targetCost",
    })
    seed = initial["seed"]
    if type(seed) is not int or not 0 <= seed < 2**31:
        raise ValueError("Search seed must be a non-negative 31-bit integer")
    limit = budget["maxTrials"]
    if type(limit) is not int or limit < 1:
        raise ValueError("A positive trial limit is required")
    for key in ("timeoutCost", "failureCost"):
        if not math.isfinite(policy[key]) or policy[key] <= 0:
            raise ValueError(f"Invalid {key}")
    space = initial["parameterSpace"]
    validate_parameter_space(space, space["parameterSpaceId"])
    if initial["solverVersion"] not in space["compatibleSolverVersions"]:
        raise ValueError("Incompatible solver version")
    instance = fields(initial["instances"][0], {"id", "featureSchemaId", "features", "attributes"})
    instance_id = instance["id"]
    algorithm = initial["algorithm"]
    kind = algorithm["algorithmId"]
    fields(algorithm, ALGORITHMS[kind] | {"algorithmId"})
    if kind == "random-search-v0":
        return RandomSearchStrategy(
            space, seed, instance_id=instance_id, mutation_probability=algorithm["mutationProbability"],
        )
    if kind == "evolution-search-v0":
        return EvolutionSearchStrategy(
            space, seed, instance_id=instance_id,
            population_size=algorithm["populationSize"], elite_fraction=algorithm["eliteFraction"],
            initial_mutation_probability=algorithm["initialMutationProbability"],
            mutation_probability=algorithm["mutationProbability"], failure_cost=policy["failureCost"],
        )
    if kind == "paramils-v0":
        return ParamIlsSearchStrategy(
            space, seed, instance_id=instance_id,
            neighborhood_samples=algorithm["neighborhoodSamples"],
            perturbation_size=algorithm["perturbationSize"],
            restart_probability=algorithm["restartProbability"],
            failure_cost=policy["failureCost"],
        )
    if kind == "tpe-v0":
        return TpeSearchStrategy(
            space, seed, instance_id=instance_id,
            initial_trials=algorithm["initialTrials"], gamma=algorithm["gamma"],
            candidate_samples=algorithm["candidateSamples"], failure_cost=policy["failureCost"],
        )
    if kind == "mcts-v0":
        return MctsSearchStrategy(
            space, seed, instance_id=instance_id,
            exploration_weight=algorithm["explorationWeight"],
            rollout_mutation_probability=algorithm["rolloutMutationProbability"],
            failure_cost=policy["failureCost"],
        )
    if kind == "map-elites-v0":
        return MapElitesSearchStrategy(
            space, seed, instance_id=instance_id,
            initial_population=algorithm["initialPopulation"],
            mutation_probability=algorithm["mutationProbability"],
            descriptor_options=algorithm["descriptorOptions"],
            sparsity_cap=algorithm["sparsityCap"],
        )
    return SmacAskTellStrategy.build(
        space, instance_ids=[instance_id], seed=seed, n_trials=limit, repetitions=1,
        output_directory=Path(initial["stateDirectory"]), crash_cost=policy["failureCost"],
        additional_initial_configurations=algorithm["additionalInitialConfigurations"],
    )


def run(session: str) -> None:
    # Optimizer diagnostics must never corrupt the JSON Lines framing.
    wire = sys.stdout
    sys.stdout = sys.stderr
    outgoing = 0

    def send(kind: str, payload: dict[str, Any]) -> None:
        nonlocal outgoing
        print(json.dumps({
            "protocolVersion": VERSION, "sessionId": session, "sequence": outgoing,
            "type": kind, "payload": payload,
        }, allow_nan=False), file=wire, flush=True)
        outgoing += 1

    send("HELLO", {
        "backendId": "ksmt-ml-python", "supportedProtocolVersions": [VERSION],
        "supportedAlgorithms": list(ALGORITHMS),
    })
    strategy = None
    pending = None
    rejected: set[tuple[tuple[str, str], ...]] = set()
    observations: dict[tuple[tuple[str, str], ...], tuple[float, dict[str, str]]] = {}
    completed = 0
    try:
        for sequence, line in enumerate(sys.stdin):
            message = fields(json.loads(line), {"protocolVersion", "sessionId", "sequence", "type", "payload"})
            if (message["protocolVersion"], message["sessionId"], message["sequence"]) != (VERSION, session, sequence):
                raise ValueError("Invalid worker protocol envelope or sequence")
            kind, payload = message["type"], message["payload"]
            if kind == "INITIALIZE" and sequence == 0:
                initial = payload
                strategy = make_strategy(initial)
                send("READY", {})
            elif kind == "ASK" and strategy is not None and pending is None:
                fields(payload, set())
                if completed >= initial["budget"]["maxTrials"]:
                    raise ValueError("Trial limit reached")
                pending = strategy.ask()
                normalized = normalize_candidate(pending.candidate, initial["parameterSpace"])
                options = normalized["options"]
                send("PROPOSAL", {
                    "requestId": f"trial-{completed}", "proposalIndex": completed,
                    "configuration": {"parameterSpaceId": normalized["parameterSpaceId"], "options": options},
                    "instanceId": pending.instance_id, "seed": pending.seed, "repetition": 0, "fidelity": None,
                })
            elif kind == "TELL" and pending is not None:
                fields(payload, {
                    "requestId", "status", "cost", "durationNanos", "censored",
                    "correctness", "artifactReferences", "attributes",
                })
                if payload["requestId"] != f"trial-{completed}":
                    raise ValueError("Observation does not match pending request")
                status, cost, correctness = payload["status"], payload["cost"], payload["correctness"]
                key = tuple(sorted(options.items()))
                if status == "SUCCESS":
                    if correctness != "CORRECT" or not math.isfinite(cost) or cost < 0 or payload["censored"]:
                        raise ValueError("Invalid successful observation")
                    if options and key not in rejected and cost < observations.get(key, (math.inf, {}))[0]:
                        observations[key] = (cost, options)
                elif status in NON_RANKABLE and cost is None:
                    if status == "TIMEOUT" and not payload["censored"]:
                        raise ValueError("Timeout observation must be censored")
                    if status == "WRONG_ANSWER" and correctness != "INCORRECT":
                        raise ValueError("Wrong answer must be marked incorrect")
                    rejected.add(key)
                    observations.pop(key, None)
                else:
                    raise ValueError("Invalid failed observation")
                observation = TrialResult(
                    pending.request_id, pending.candidate["candidateId"], pending.instance_id,
                    pending.seed, pending.repetition, pending.budget,
                    "CANDIDATE_TIMEOUT" if status == "TIMEOUT" else status, cost, payload["durationNanos"],
                    payload["censored"], correctness, False,
                )
                timeout_cost = initial["evaluationPolicy"]["timeoutCost"]
                if isinstance(strategy, SmacAskTellStrategy):
                    strategy.tell(observation, timeout_cost=timeout_cost)
                elif isinstance(
                    strategy,
                    (
                        EvolutionSearchStrategy,
                        ParamIlsSearchStrategy,
                        TpeSearchStrategy,
                        MctsSearchStrategy,
                        MapElitesSearchStrategy,
                    ),
                ):
                    strategy.tell(observation, penalty=timeout_cost if status == "TIMEOUT" else None)
                else:
                    strategy.tell(observation)
                pending = None
                completed += 1
            elif kind == "FINISH" and strategy is not None and pending is None:
                fields(payload, set())
                best_cost, best = min(observations.values(), key=lambda entry: entry[0], default=(math.inf, None))
                target = initial["budget"]["targetCost"]
                reason = "NO_ELIGIBLE_CONFIGURATION"
                if best is not None:
                    if target is not None and best_cost <= target:
                        reason = "TARGET_REACHED"
                    elif completed >= initial["budget"]["maxTrials"]:
                        reason = "TRIAL_LIMIT_REACHED"
                    else:
                        reason = "WALL_TIME_EXHAUSTED"
                send("RESULT", {
                    "configuration": {"parameterSpaceId": initial["parameterSpace"]["parameterSpaceId"], "options": best}
                    if best is not None else None,
                    "stopReason": reason, "attributes": {},
                })
                return
            elif kind == "CANCEL" and strategy is not None:
                fields(payload, set())
                send("CANCELLED", {})
                return
            else:
                raise ValueError(f"Unexpected {kind} in worker lifecycle")
        raise ValueError("Worker input closed before FINISH or CANCEL")
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
        send("ERROR", {"code": "SEARCH_WORKER_FAILED", "message": str(exc) or type(exc).__name__, "retryable": False})
        raise SystemExit(1) from exc


if __name__ == "__main__":
    run(sys.argv[1])
