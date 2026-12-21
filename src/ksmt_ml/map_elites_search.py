from __future__ import annotations

import copy
import math
from typing import Any, Mapping, Sequence

from ksmt_ml.evaluator import (
    EvaluatorError,
    active_option_names,
    normalize_candidate,
    sha256_json,
)
from ksmt_ml.provider_common import (
    candidate_from_values,
    effective_values,
)
from ksmt_ml.search import (
    SearchError,
    TrialRequest,
    TrialResult,
    _proposal_generator,
    _sample_non_default_domain,
    _sample_value_different_from,
    _validate_mutation_probability,
    _validate_search_parameter_space,
    _validate_trial_coordinates,
    _validate_trial_request,
    _validate_trial_result,
    _trial_request_id,
)


MAP_ELITES_STATE_SCHEMA_VERSION = "cvc5-map-elites-state-v0"
MAP_ELITES_SAMPLING_POLICY = "configuration-quality-diversity-v0"
_INITIAL_MUTATION_PROBABILITY = 0.05


class MapElitesSearchStrategy:
    """Quality-diversity archive over `(sparsity, descriptor)` cells.

    The cell of a candidate is `(min(activeNondefaultCount, sparsityCap),
    sorted effective descriptor values)`.  Each cell keeps the eligible
    candidate with the lowest cost, using the candidate ID as deterministic
    tie-breaker.  The first `initial_population` proposals are
    default-centred; afterwards a cell is selected uniformly, its incumbent
    is mutated in native domains, and failed observations never replace an
    incumbent.  An empty archive keeps the default-centred exploration going.
    """

    def __init__(
        self,
        parameter_space: Mapping[str, Any],
        seed: int,
        *,
        initial_population: int = 8,
        mutation_probability: float = 0.10,
        descriptor_options: Sequence[str] = (
            "decision",
            "solve-bv-as-int",
            "sat-solver",
        ),
        sparsity_cap: int = 4,
        instance_id: str = "whole-workload-v0",
        evaluation_seed: int = 0,
        repetition: int = 0,
        budget: float | None = None,
    ):
        _validate_search_parameter_space(parameter_space)
        _validate_trial_coordinates(instance_id, evaluation_seed, repetition, budget)
        _validate_map_elites_parameters(
            initial_population, mutation_probability, sparsity_cap
        )
        descriptor_names = _validate_descriptor_options(descriptor_options)
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise SearchError("MAP-Elites seed must be an integer")
        self._parameter_space = dict(parameter_space)
        self._parameter_space_hash = sha256_json(parameter_space)
        self._seed = seed
        self._initial_population = initial_population
        self._mutation_probability = float(mutation_probability)
        self._descriptor_options = descriptor_names
        self._sparsity_cap = sparsity_cap
        self._instance_id = instance_id
        self._evaluation_seed = evaluation_seed
        self._repetition = repetition
        self._budget = budget
        self._default_candidate = candidate_from_values(
            parameter_space, {}, "map-elites-v0"
        )
        self._next_proposal_index = 0
        self._observation_count = 0
        self._archive: dict[tuple[Any, ...], dict[str, Any]] = {}
        self._pending: dict[str, dict[str, Any]] = {}

    def ask(self) -> TrialRequest:
        proposal_index = self._next_proposal_index
        self._next_proposal_index += 1
        generator = _proposal_generator(
            "map-elites-v0",
            self._seed,
            self._parameter_space_hash,
            proposal_index,
        )
        if proposal_index < self._initial_population or not self._archive:
            candidate = self._default_centred_candidate(generator)
        else:
            candidate = None
            for _ in range(1_000):
                try:
                    candidate = self._offspring_candidate(generator)
                    break
                except EvaluatorError:
                    continue
            if candidate is None:
                candidate = copy.deepcopy(self._default_candidate)
        request_id = _trial_request_id(
            candidate["candidateId"],
            self._instance_id,
            self._evaluation_seed,
            self._repetition,
            self._budget,
        )
        request = TrialRequest(
            request_id=request_id,
            proposal_index=proposal_index,
            candidate=candidate,
            instance_id=self._instance_id,
            seed=self._evaluation_seed,
            repetition=self._repetition,
            budget=self._budget,
        )
        self._pending[request_id] = {
            "requestId": request_id,
            "proposalIndex": proposal_index,
            "candidate": copy.deepcopy(candidate),
        }
        return request

    def tell(self, result: TrialResult, *, penalty: float | None = None) -> None:
        _validate_trial_result(result)
        pending = self._pending.get(result.request_id)
        if pending is None or pending["candidate"]["candidateId"] != result.candidate_id:
            raise SearchError("MAP-Elites result has no matching pending proposal")
        del self._pending[result.request_id]
        self._observation_count += 1
        if not result.eligible:
            return
        cost = float(result.cost)
        cell = self.descriptor(pending["candidate"])
        incumbent = self._archive.get(cell)
        candidate_id = pending["candidate"]["candidateId"]
        if incumbent is None or (cost, candidate_id) < (
            incumbent["cost"],
            incumbent["candidate"]["candidateId"],
        ):
            self._archive[cell] = {
                "candidate": copy.deepcopy(pending["candidate"]),
                "cost": cost,
            }

    def reject(self, request: TrialRequest) -> None:
        _validate_trial_request(request)
        self._pending.pop(request.request_id, None)

    def snapshot(self) -> dict[str, Any]:
        return {
            "schemaVersion": MAP_ELITES_STATE_SCHEMA_VERSION,
            "strategy": "map-elites-v0",
            "seed": self._seed,
            "samplingPolicy": MAP_ELITES_SAMPLING_POLICY,
            "initialPopulation": self._initial_population,
            "mutationProbability": self._mutation_probability,
            "descriptorOptions": list(self._descriptor_options),
            "sparsityCap": self._sparsity_cap,
            "parameterSpaceSha256": self._parameter_space_hash,
            "instanceId": self._instance_id,
            "evaluationSeed": self._evaluation_seed,
            "repetition": self._repetition,
            "budget": self._budget,
            "nextProposalIndex": self._next_proposal_index,
            "observationCount": self._observation_count,
            "archive": [
                self._archive_entry(cell, self._archive[cell])
                for cell in sorted(self._archive)
            ],
            "pendingProposals": copy.deepcopy(
                sorted(
                    self._pending.values(),
                    key=lambda proposal: proposal["proposalIndex"],
                )
            ),
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        if not isinstance(state, dict):
            raise SearchError("MAP-Elites strategy state must be an object")
        expected = {
            "schemaVersion": MAP_ELITES_STATE_SCHEMA_VERSION,
            "strategy": "map-elites-v0",
            "seed": self._seed,
            "samplingPolicy": MAP_ELITES_SAMPLING_POLICY,
            "initialPopulation": self._initial_population,
            "mutationProbability": self._mutation_probability,
            "descriptorOptions": list(self._descriptor_options),
            "sparsityCap": self._sparsity_cap,
            "parameterSpaceSha256": self._parameter_space_hash,
            "instanceId": self._instance_id,
            "evaluationSeed": self._evaluation_seed,
            "repetition": self._repetition,
            "budget": self._budget,
        }
        for key, value in expected.items():
            if state.get(key) != value:
                raise SearchError(f"incompatible MAP-Elites checkpoint field: {key}")
        _validate_map_elites_strategy_state(state)
        try:
            archive = {}
            for entry in state["archive"]:
                cell, incumbent = self._restore_entry(entry)
                if cell in archive:
                    raise SearchError("MAP-Elites checkpoint has a duplicate archive cell")
                archive[cell] = incumbent
            for pending in state["pendingProposals"]:
                normalize_candidate(pending["candidate"], self._parameter_space)
        except (EvaluatorError, KeyError, TypeError) as failure:
            raise SearchError("MAP-Elites checkpoint archive is invalid") from failure
        self._next_proposal_index = state["nextProposalIndex"]
        self._observation_count = state["observationCount"]
        self._archive = archive
        self._pending = {
            pending["requestId"]: copy.deepcopy(pending)
            for pending in state["pendingProposals"]
        }

    def descriptor(
        self, candidate: Mapping[str, Any]
    ) -> tuple[int, tuple[tuple[str, str], ...]]:
        values = effective_values(self._parameter_space, candidate["options"])
        active = active_option_names(self._parameter_space, values)
        nondefault = sum(
            1
            for name in active
            if values[name] != self._parameter_space["options"][name]["default"]
        )
        descriptors = tuple(
            (name, str(values[name]))
            for name in self._descriptor_options
            if name in self._parameter_space["options"]
        )
        return (min(nondefault, self._sparsity_cap), descriptors)

    def _default_centred_candidate(self, generator) -> dict[str, Any]:
        domains = self._parameter_space["options"]
        for _ in range(1_000):
            values = {name: domain["default"] for name, domain in domains.items()}
            for name in sorted(domains):
                if generator.random() < _INITIAL_MUTATION_PROBABILITY:
                    values[name] = _sample_non_default_domain(
                        generator, name, domains[name]
                    )
            try:
                return candidate_from_values(
                    self._parameter_space, values, "map-elites-v0"
                )
            except EvaluatorError:
                continue
        return copy.deepcopy(self._default_candidate)

    def _offspring_candidate(self, generator) -> dict[str, Any]:
        cells = sorted(self._archive)
        cell = cells[generator.randrange(len(cells))]
        incumbent = self._archive[cell]["candidate"]
        values = effective_values(self._parameter_space, incumbent["options"])
        for name, domain in sorted(self._parameter_space["options"].items()):
            if generator.random() < self._mutation_probability:
                values[name] = _sample_value_different_from(
                    generator, name, domain, values[name]
                )
        return candidate_from_values(self._parameter_space, values, "map-elites-v0")

    def _archive_entry(self, cell, incumbent) -> dict[str, Any]:
        sparsity, descriptors = cell
        return {
            "sparsity": sparsity,
            "descriptorValues": [list(pair) for pair in descriptors],
            "candidate": copy.deepcopy(incumbent["candidate"]),
            "cost": incumbent["cost"],
        }

    def _restore_entry(self, entry) -> tuple[tuple[Any, ...], dict[str, Any]]:
        candidate = normalize_candidate(entry["candidate"], self._parameter_space)
        cell = self.descriptor(candidate)
        if (
            entry["sparsity"] != cell[0]
            or tuple(tuple(pair) for pair in entry["descriptorValues"]) != cell[1]
        ):
            raise SearchError("MAP-Elites checkpoint cell does not match its candidate")
        return cell, {"candidate": copy.deepcopy(candidate), "cost": float(entry["cost"])}


def _validate_map_elites_parameters(
    initial_population: Any, mutation_probability: Any, sparsity_cap: Any
) -> None:
    if (
        isinstance(initial_population, bool)
        or not isinstance(initial_population, int)
        or initial_population < 1
    ):
        raise SearchError("MAP-Elites initial population must be a positive integer")
    _validate_mutation_probability(mutation_probability)
    if (
        isinstance(sparsity_cap, bool)
        or not isinstance(sparsity_cap, int)
        or sparsity_cap < 1
    ):
        raise SearchError("MAP-Elites sparsity cap must be a positive integer")


def _validate_descriptor_options(value: Any) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise SearchError("MAP-Elites descriptor options must be a sequence of names")
    options = []
    for name in value:
        if not isinstance(name, str) or not name:
            raise SearchError("MAP-Elites descriptor option names must be non-empty")
        options.append(name)
    if len(set(options)) != len(options):
        raise SearchError("MAP-Elites descriptor options must not contain duplicates")
    return tuple(sorted(options))


def _validate_map_elites_strategy_state(value: Any) -> None:
    required = {
        "schemaVersion",
        "strategy",
        "seed",
        "samplingPolicy",
        "initialPopulation",
        "mutationProbability",
        "descriptorOptions",
        "sparsityCap",
        "parameterSpaceSha256",
        "instanceId",
        "evaluationSeed",
        "repetition",
        "budget",
        "nextProposalIndex",
        "observationCount",
        "archive",
        "pendingProposals",
    }
    if not isinstance(value, dict) or set(value) != required:
        raise SearchError("MAP-Elites strategy state fields do not match the v0 contract")
    if value.get("schemaVersion") != MAP_ELITES_STATE_SCHEMA_VERSION:
        raise SearchError("MAP-Elites strategy state has unsupported schemaVersion")
    if value.get("strategy") != "map-elites-v0":
        raise SearchError("MAP-Elites strategy state has unsupported strategy")
    if value.get("samplingPolicy") != MAP_ELITES_SAMPLING_POLICY:
        raise SearchError("MAP-Elites strategy state has unsupported sampling policy")
    _validate_map_elites_parameters(
        value.get("initialPopulation"),
        value.get("mutationProbability"),
        value.get("sparsityCap"),
    )
    descriptor_options = value.get("descriptorOptions")
    if not isinstance(descriptor_options, list):
        raise SearchError("MAP-Elites descriptorOptions must be an array")
    _validate_descriptor_options(descriptor_options)
    if isinstance(value.get("seed"), bool) or not isinstance(value.get("seed"), int):
        raise SearchError("MAP-Elites strategy state has invalid seed")
    parameter_space_hash = value.get("parameterSpaceSha256")
    if (
        not isinstance(parameter_space_hash, str)
        or len(parameter_space_hash) != 64
        or any(character not in "0123456789abcdef" for character in parameter_space_hash)
    ):
        raise SearchError("MAP-Elites strategy state has invalid parameterSpaceSha256")
    _validate_trial_coordinates(
        value.get("instanceId"),
        value.get("evaluationSeed"),
        value.get("repetition"),
        value.get("budget"),
    )
    for field in ("nextProposalIndex", "observationCount"):
        field_value = value.get(field)
        if (
            isinstance(field_value, bool)
            or not isinstance(field_value, int)
            or field_value < 0
        ):
            raise SearchError(f"MAP-Elites strategy state has invalid {field}")
    archive = value.get("archive")
    if not isinstance(archive, list):
        raise SearchError("MAP-Elites archive must be an array")
    for entry in archive:
        if not isinstance(entry, dict) or set(entry) != {
            "sparsity",
            "descriptorValues",
            "candidate",
            "cost",
        }:
            raise SearchError("MAP-Elites archive entry fields do not match v0")
        sparsity = entry["sparsity"]
        if (
            isinstance(sparsity, bool)
            or not isinstance(sparsity, int)
            or sparsity < 0
            or sparsity > value["sparsityCap"]
        ):
            raise SearchError("MAP-Elites archive entry has invalid sparsity")
        descriptors = entry["descriptorValues"]
        if (
            not isinstance(descriptors, list)
            or any(
                not isinstance(pair, list)
                or len(pair) != 2
                or not isinstance(pair[0], str)
                or not pair[0]
                or not isinstance(pair[1], str)
                for pair in descriptors
            )
            or [pair[0] for pair in descriptors] != sorted(pair[0] for pair in descriptors)
            or len({pair[0] for pair in descriptors}) != len(descriptors)
        ):
            raise SearchError("MAP-Elites archive entry has invalid descriptor values")
        unknown = [pair[0] for pair in descriptors if pair[0] not in descriptor_options]
        if unknown:
            raise SearchError("MAP-Elites archive entry has undeclared descriptor option")
        cost = entry["cost"]
        if (
            isinstance(cost, bool)
            or not isinstance(cost, (int, float))
            or not math.isfinite(float(cost))
            or cost < 0
        ):
            raise SearchError("MAP-Elites archive entry has invalid cost")
        try:
            normalize_candidate(entry["candidate"])
        except (EvaluatorError, KeyError, TypeError) as failure:
            raise SearchError("MAP-Elites checkpoint has an invalid archive candidate") from failure
    pending_proposals = value.get("pendingProposals")
    if not isinstance(pending_proposals, list):
        raise SearchError("MAP-Elites pendingProposals must be an array")
    request_ids = set()
    proposal_indices = set()
    for pending in pending_proposals:
        if not isinstance(pending, dict) or set(pending) != {
            "requestId",
            "proposalIndex",
            "candidate",
        }:
            raise SearchError("MAP-Elites pending proposal fields do not match v0")
        request_id = pending["requestId"]
        proposal_index = pending["proposalIndex"]
        if not isinstance(request_id, str) or not request_id or request_id in request_ids:
            raise SearchError("MAP-Elites checkpoint has a duplicate pending request")
        if (
            isinstance(proposal_index, bool)
            or not isinstance(proposal_index, int)
            or proposal_index < 0
            or proposal_index >= value["nextProposalIndex"]
            or proposal_index in proposal_indices
        ):
            raise SearchError("MAP-Elites checkpoint has an invalid pending proposal index")
        try:
            candidate = normalize_candidate(pending["candidate"])
        except (EvaluatorError, KeyError, TypeError) as failure:
            raise SearchError("MAP-Elites checkpoint has an invalid pending candidate") from failure
        expected = _trial_request_id(
            candidate["candidateId"],
            value["instanceId"],
            value["evaluationSeed"],
            value["repetition"],
            value["budget"],
        )
        if request_id != expected:
            raise SearchError("MAP-Elites pending request id mismatch")
        request_ids.add(request_id)
        proposal_indices.add(proposal_index)
    if value["observationCount"] + len(request_ids) > value["nextProposalIndex"]:
        raise SearchError("MAP-Elites checkpoint counts exceed proposed candidates")
