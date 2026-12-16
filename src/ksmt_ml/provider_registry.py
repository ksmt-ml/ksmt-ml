from __future__ import annotations

import argparse
from typing import Any, Mapping

from ksmt_ml.map_elites_search import (
    MAP_ELITES_SAMPLING_POLICY,
    MapElitesSearchStrategy,
    _validate_descriptor_options,
    _validate_map_elites_parameters,
    _validate_map_elites_strategy_state,
)
from ksmt_ml.mcts_search import (
    MCTS_SAMPLING_POLICY,
    MctsSearchStrategy,
    _validate_mcts_parameters,
    _validate_mcts_strategy_state,
)
from ksmt_ml.paramils_search import (
    PARAMILS_SAMPLING_POLICY,
    ParamIlsSearchStrategy,
    _validate_paramils_parameters,
    _validate_paramils_strategy_state,
)
from ksmt_ml.search import (
    EVOLUTION_SAMPLING_POLICY,
    RANDOM_SAMPLING_POLICY,
    EvolutionSearchStrategy,
    RandomSearchStrategy,
    SearchError,
    SearchStrategy,
    _validate_evolution_parameters,
    _validate_evolution_strategy_state,
    _validate_mutation_probability,
    _validate_random_strategy_state,
)
from ksmt_ml.tpe_search import (
    TPE_SAMPLING_POLICY,
    TpeSearchStrategy,
    _validate_tpe_parameters,
    _validate_tpe_strategy_state,
)


def make_strategy_contract(
    arguments: argparse.Namespace, failure_cost: float
) -> dict[str, Any]:
    if arguments.strategy == "random":
        return {
            "name": "random-search-v0",
            "seed": arguments.seed,
            "samplingPolicy": RANDOM_SAMPLING_POLICY,
            "mutationProbability": arguments.random_mutation_probability,
        }
    if arguments.strategy == "evolution":
        return {
            "name": "evolution-search-v0",
            "seed": arguments.seed,
            "samplingPolicy": EVOLUTION_SAMPLING_POLICY,
            "populationSize": arguments.population_size,
            "eliteFraction": arguments.elite_fraction,
            "initialMutationProbability": arguments.evolution_initial_mutation_probability,
            "mutationProbability": arguments.evolution_mutation_probability,
            "failureCost": failure_cost,
        }
    if arguments.strategy == "paramils":
        return {
            "name": "paramils-v0",
            "seed": arguments.seed,
            "samplingPolicy": PARAMILS_SAMPLING_POLICY,
            "neighborhoodSamples": arguments.neighborhood_samples,
            "perturbationSize": arguments.perturbation_size,
            "restartProbability": arguments.restart_probability,
            "failureCost": failure_cost,
        }
    if arguments.strategy == "tpe":
        return {
            "name": "tpe-v0",
            "seed": arguments.seed,
            "samplingPolicy": TPE_SAMPLING_POLICY,
            "initialTrials": arguments.initial_trials,
            "gamma": arguments.gamma,
            "candidateSamples": arguments.candidate_samples,
            "failureCost": failure_cost,
        }
    if arguments.strategy == "mcts":
        return {
            "name": "mcts-v0",
            "seed": arguments.seed,
            "samplingPolicy": MCTS_SAMPLING_POLICY,
            "explorationWeight": arguments.exploration_weight,
            "rolloutMutationProbability": arguments.rollout_mutation_probability,
            "failureCost": failure_cost,
        }
    if arguments.strategy == "map-elites":
        return {
            "name": "map-elites-v0",
            "seed": arguments.seed,
            "samplingPolicy": MAP_ELITES_SAMPLING_POLICY,
            "initialPopulation": arguments.map_elites_initial_population,
            "mutationProbability": arguments.map_elites_mutation_probability,
            "descriptorOptions": arguments.map_elites_descriptor_options,
            "sparsityCap": arguments.map_elites_sparsity_cap,
        }
    raise SearchError(f"unsupported offline strategy: {arguments.strategy}")


def construct_offline_strategy(
    contract: Mapping[str, Any],
    parameter_space: Mapping[str, Any],
    *,
    instance_id: str,
    evaluation_seed: int = 0,
    repetition: int = 0,
    budget: float | None = None,
) -> SearchStrategy:
    validate_strategy_contract(contract)
    coordinates = {
        "instance_id": instance_id,
        "evaluation_seed": evaluation_seed,
        "repetition": repetition,
        "budget": budget,
    }
    if contract["name"] == "random-search-v0":
        return RandomSearchStrategy(
            parameter_space,
            contract["seed"],
            mutation_probability=contract["mutationProbability"],
            **coordinates,
        )
    if contract["name"] == "evolution-search-v0":
        return EvolutionSearchStrategy(
            parameter_space,
            contract["seed"],
            population_size=contract["populationSize"],
            elite_fraction=contract["eliteFraction"],
            initial_mutation_probability=contract["initialMutationProbability"],
            mutation_probability=contract["mutationProbability"],
            failure_cost=contract["failureCost"],
            **coordinates,
        )
    if contract["name"] == "paramils-v0":
        return ParamIlsSearchStrategy(
            parameter_space,
            contract["seed"],
            neighborhood_samples=contract["neighborhoodSamples"],
            perturbation_size=contract["perturbationSize"],
            restart_probability=contract["restartProbability"],
            failure_cost=contract["failureCost"],
            **coordinates,
        )
    if contract["name"] == "tpe-v0":
        return TpeSearchStrategy(
            parameter_space,
            contract["seed"],
            initial_trials=contract["initialTrials"],
            gamma=contract["gamma"],
            candidate_samples=contract["candidateSamples"],
            failure_cost=contract["failureCost"],
            **coordinates,
        )
    if contract["name"] == "mcts-v0":
        return MctsSearchStrategy(
            parameter_space,
            contract["seed"],
            exploration_weight=contract["explorationWeight"],
            rollout_mutation_probability=contract["rolloutMutationProbability"],
            failure_cost=contract["failureCost"],
            **coordinates,
        )
    if contract["name"] == "map-elites-v0":
        return MapElitesSearchStrategy(
            parameter_space,
            contract["seed"],
            initial_population=contract["initialPopulation"],
            mutation_probability=contract["mutationProbability"],
            descriptor_options=contract["descriptorOptions"],
            sparsity_cap=contract["sparsityCap"],
            **coordinates,
        )
    raise SearchError(f"unsupported offline strategy: {contract.get('name')}")


def validate_strategy_contract(contract: Mapping[str, Any]) -> None:
    if not isinstance(contract, dict):
        raise SearchError("search experiment has invalid strategy")
    if contract.get("name") == "random-search-v0":
        if set(contract) != {
            "name",
            "seed",
            "samplingPolicy",
            "mutationProbability",
        }:
            raise SearchError("random search experiment has invalid strategy")
        if (
            contract.get("samplingPolicy") != RANDOM_SAMPLING_POLICY
            or isinstance(contract.get("seed"), bool)
            or not isinstance(contract.get("seed"), int)
        ):
            raise SearchError("search experiment has unsupported random strategy")
        _validate_mutation_probability(contract.get("mutationProbability"))
        return
    if contract.get("name") == "evolution-search-v0":
        if set(contract) != {
            "name",
            "seed",
            "samplingPolicy",
            "populationSize",
            "eliteFraction",
            "initialMutationProbability",
            "mutationProbability",
            "failureCost",
        }:
            raise SearchError("evolution search experiment has invalid strategy")
        if (
            contract.get("samplingPolicy") != EVOLUTION_SAMPLING_POLICY
            or isinstance(contract.get("seed"), bool)
            or not isinstance(contract.get("seed"), int)
        ):
            raise SearchError("search experiment has unsupported evolution strategy")
        _validate_evolution_parameters(
            contract.get("populationSize"),
            contract.get("eliteFraction"),
            contract.get("initialMutationProbability"),
            contract.get("mutationProbability"),
            contract.get("failureCost"),
        )
        return
    if contract.get("name") == "paramils-v0":
        if set(contract) != {
            "name",
            "seed",
            "samplingPolicy",
            "neighborhoodSamples",
            "perturbationSize",
            "restartProbability",
            "failureCost",
        }:
            raise SearchError("ParamILS experiment has invalid strategy")
        if (
            contract.get("samplingPolicy") != PARAMILS_SAMPLING_POLICY
            or isinstance(contract.get("seed"), bool)
            or not isinstance(contract.get("seed"), int)
        ):
            raise SearchError("search experiment has unsupported ParamILS strategy")
        _validate_paramils_parameters(
            contract.get("neighborhoodSamples"),
            contract.get("perturbationSize"),
            contract.get("restartProbability"),
            contract.get("failureCost"),
        )
        return
    if contract.get("name") == "tpe-v0":
        if set(contract) != {
            "name",
            "seed",
            "samplingPolicy",
            "initialTrials",
            "gamma",
            "candidateSamples",
            "failureCost",
        }:
            raise SearchError("TPE experiment has invalid strategy")
        if (
            contract.get("samplingPolicy") != TPE_SAMPLING_POLICY
            or isinstance(contract.get("seed"), bool)
            or not isinstance(contract.get("seed"), int)
        ):
            raise SearchError("search experiment has unsupported TPE strategy")
        _validate_tpe_parameters(
            contract.get("initialTrials"),
            contract.get("gamma"),
            contract.get("candidateSamples"),
            contract.get("failureCost"),
        )
        return
    if contract.get("name") == "mcts-v0":
        if set(contract) != {
            "name",
            "seed",
            "samplingPolicy",
            "explorationWeight",
            "rolloutMutationProbability",
            "failureCost",
        }:
            raise SearchError("MCTS experiment has invalid strategy")
        if (
            contract.get("samplingPolicy") != MCTS_SAMPLING_POLICY
            or isinstance(contract.get("seed"), bool)
            or not isinstance(contract.get("seed"), int)
        ):
            raise SearchError("search experiment has unsupported MCTS strategy")
        _validate_mcts_parameters(
            contract.get("explorationWeight"),
            contract.get("rolloutMutationProbability"),
            contract.get("failureCost"),
        )
        return
    if contract.get("name") == "map-elites-v0":
        if set(contract) != {
            "name",
            "seed",
            "samplingPolicy",
            "initialPopulation",
            "mutationProbability",
            "descriptorOptions",
            "sparsityCap",
        }:
            raise SearchError("MAP-Elites experiment has invalid strategy")
        if (
            contract.get("samplingPolicy") != MAP_ELITES_SAMPLING_POLICY
            or isinstance(contract.get("seed"), bool)
            or not isinstance(contract.get("seed"), int)
        ):
            raise SearchError("search experiment has unsupported MAP-Elites strategy")
        _validate_map_elites_parameters(
            contract.get("initialPopulation"),
            contract.get("mutationProbability"),
            contract.get("sparsityCap"),
        )
        _validate_descriptor_options(contract.get("descriptorOptions"))
        return
    raise SearchError("search experiment has unsupported strategy")


def validate_strategy_checkpoint(state: Mapping[str, Any]) -> None:
    if isinstance(state, dict) and state.get("strategy") == "random-search-v0":
        _validate_random_strategy_state(state)
        return
    if isinstance(state, dict) and state.get("strategy") == "evolution-search-v0":
        _validate_evolution_strategy_state(state)
        return
    if isinstance(state, dict) and state.get("strategy") == "paramils-v0":
        _validate_paramils_strategy_state(state)
        return
    if isinstance(state, dict) and state.get("strategy") == "tpe-v0":
        _validate_tpe_strategy_state(state)
        return
    if isinstance(state, dict) and state.get("strategy") == "mcts-v0":
        _validate_mcts_strategy_state(state)
        return
    if isinstance(state, dict) and state.get("strategy") == "map-elites-v0":
        _validate_map_elites_strategy_state(state)
        return
    raise SearchError("strategy state has unsupported strategy")
