from __future__ import annotations

import copy
import math
from typing import Any, Mapping

from ksmt_ml.evaluator import EvaluatorError, normalize_candidate, sha256_json
from ksmt_ml.provider_common import (
    candidate_from_values,
    dependency_ordered_options,
    effective_values,
    result_cost,
)
from ksmt_ml.search import (
    SearchError,
    TrialRequest,
    TrialResult,
    _proposal_generator,
    _sample_non_default_domain,
    _sample_value_different_from,
    _trial_request_id,
    _validate_search_parameter_space,
    _validate_trial_coordinates,
    _validate_trial_request,
    _validate_trial_result,
)


PARAMILS_STATE_SCHEMA_VERSION = "cvc5-paramils-state-v0"
PARAMILS_SAMPLING_POLICY = "iterated-local-search-v0"
PARAMILS_PHASE_KINDS = frozenset({"initial", "local", "perturbation", "restart"})


class ParamIlsSearchStrategy:
    def __init__(
        self,
        parameter_space: Mapping[str, Any],
        seed: int,
        *,
        neighborhood_samples: int = 32,
        perturbation_size: int = 2,
        restart_probability: float = 0.01,
        failure_cost: float = math.exp(5.0) * 10.0,
        instance_id: str = "whole-workload-v0",
        evaluation_seed: int = 0,
        repetition: int = 0,
        budget: float | None = None,
    ):
        _validate_search_parameter_space(parameter_space)
        _validate_trial_coordinates(instance_id, evaluation_seed, repetition, budget)
        _validate_paramils_parameters(
            neighborhood_samples,
            perturbation_size,
            restart_probability,
            failure_cost,
        )
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise SearchError("ParamILS seed must be an integer")
        self._parameter_space = dict(parameter_space)
        self._parameter_space_hash = sha256_json(parameter_space)
        self._ordered_options = dependency_ordered_options(parameter_space)
        self._seed = seed
        self._neighborhood_samples = neighborhood_samples
        self._perturbation_size = perturbation_size
        self._restart_probability = float(restart_probability)
        self._failure_cost = float(failure_cost)
        self._instance_id = instance_id
        self._evaluation_seed = evaluation_seed
        self._repetition = repetition
        self._budget = budget
        self._default_candidate = candidate_from_values(
            parameter_space, {}, "paramils-v0"
        )
        self._centre = copy.deepcopy(self._default_candidate)
        self._best_cost: float | None = None
        self._phase = 0
        self._phase_kind = "initial"
        self._local_sample_count = 0
        self._next_proposal_index = 0
        self._observation_count = 0
        self._pending: dict[str, dict[str, Any]] = {}

    def ask(self) -> TrialRequest:
        proposal_index = self._next_proposal_index
        self._next_proposal_index += 1
        generator = _proposal_generator(
            "paramils-v0",
            self._seed,
            self._parameter_space_hash,
            proposal_index,
            self._phase,
        )
        if self._phase_kind == "initial":
            candidate = copy.deepcopy(self._centre)
        elif self._phase_kind == "local":
            if self._local_sample_count >= self._neighborhood_samples:
                self._phase += 1
                if generator.random() < self._restart_probability:
                    self._phase_kind = "restart"
                    candidate = self._random_candidate(generator)
                else:
                    self._phase_kind = "perturbation"
                    candidate = self._perturbation_candidate(generator)
            else:
                candidate = self._local_candidate(generator)
        elif self._phase_kind == "perturbation":
            candidate = self._perturbation_candidate(generator)
        else:
            candidate = self._random_candidate(generator)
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
            "phaseKind": self._phase_kind,
        }
        return request

    def tell(self, result: TrialResult, *, penalty: float | None = None) -> None:
        _validate_trial_result(result)
        pending = self._pending.get(result.request_id)
        if pending is None or pending["candidate"]["candidateId"] != result.candidate_id:
            raise SearchError("ParamILS result has no matching pending proposal")
        cost = result_cost(result, self._failure_cost, penalty)
        del self._pending[result.request_id]
        self._observation_count += 1
        phase_kind = pending["phaseKind"]
        if phase_kind == "initial":
            self._best_cost = cost
            self._phase += 1
            self._phase_kind = "local"
            self._local_sample_count = 0
            return
        improved = result.eligible and (
            self._best_cost is None or cost < self._best_cost
        )
        if improved:
            self._centre = copy.deepcopy(pending["candidate"])
            self._best_cost = cost
        if phase_kind == "local":
            if improved:
                self._phase += 1
                self._local_sample_count = 0
            else:
                self._local_sample_count += 1
            return
        self._phase += 1
        self._phase_kind = "local"
        self._local_sample_count = 0

    def reject(self, request: TrialRequest) -> None:
        _validate_trial_request(request)
        pending = self._pending.pop(request.request_id, None)
        if pending is None:
            return
        phase_kind = pending["phaseKind"]
        if phase_kind == "local":
            self._local_sample_count += 1
        elif phase_kind in {"perturbation", "restart"}:
            self._phase += 1
            self._phase_kind = "local"
            self._local_sample_count = 0

    def snapshot(self) -> dict[str, Any]:
        return {
            "schemaVersion": PARAMILS_STATE_SCHEMA_VERSION,
            "strategy": "paramils-v0",
            "seed": self._seed,
            "samplingPolicy": PARAMILS_SAMPLING_POLICY,
            "neighborhoodSamples": self._neighborhood_samples,
            "perturbationSize": self._perturbation_size,
            "restartProbability": self._restart_probability,
            "failureCost": self._failure_cost,
            "parameterSpaceSha256": self._parameter_space_hash,
            "instanceId": self._instance_id,
            "evaluationSeed": self._evaluation_seed,
            "repetition": self._repetition,
            "budget": self._budget,
            "centre": copy.deepcopy(self._centre),
            "bestCost": self._best_cost,
            "phase": self._phase,
            "phaseKind": self._phase_kind,
            "localSampleCount": self._local_sample_count,
            "nextProposalIndex": self._next_proposal_index,
            "observationCount": self._observation_count,
            "pendingProposals": copy.deepcopy(
                sorted(
                    self._pending.values(),
                    key=lambda proposal: proposal["proposalIndex"],
                )
            ),
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        if not isinstance(state, dict):
            raise SearchError("ParamILS strategy state must be an object")
        expected = {
            "schemaVersion": PARAMILS_STATE_SCHEMA_VERSION,
            "strategy": "paramils-v0",
            "seed": self._seed,
            "samplingPolicy": PARAMILS_SAMPLING_POLICY,
            "neighborhoodSamples": self._neighborhood_samples,
            "perturbationSize": self._perturbation_size,
            "restartProbability": self._restart_probability,
            "failureCost": self._failure_cost,
            "parameterSpaceSha256": self._parameter_space_hash,
            "instanceId": self._instance_id,
            "evaluationSeed": self._evaluation_seed,
            "repetition": self._repetition,
            "budget": self._budget,
        }
        for key, value in expected.items():
            if state.get(key) != value:
                raise SearchError(f"incompatible ParamILS checkpoint field: {key}")
        _validate_paramils_strategy_state(state)
        try:
            normalize_candidate(state["centre"], self._parameter_space)
            for pending in state["pendingProposals"]:
                normalize_candidate(pending["candidate"], self._parameter_space)
        except EvaluatorError as failure:
            raise SearchError("ParamILS checkpoint candidate is invalid") from failure
        self._centre = copy.deepcopy(state["centre"])
        self._best_cost = state["bestCost"]
        self._phase = state["phase"]
        self._phase_kind = state["phaseKind"]
        self._local_sample_count = state["localSampleCount"]
        self._next_proposal_index = state["nextProposalIndex"]
        self._observation_count = state["observationCount"]
        self._pending = {
            pending["requestId"]: copy.deepcopy(pending)
            for pending in state["pendingProposals"]
        }

    def _local_candidate(self, generator) -> dict[str, Any]:
        values = effective_values(self._parameter_space, self._centre["options"])
        edited = self._one_edit_candidate(values, generator)
        if edited is None:
            return self._random_candidate(generator)
        return edited[1]

    def _perturbation_candidate(self, generator) -> dict[str, Any]:
        values = effective_values(self._parameter_space, self._centre["options"])
        candidate = None
        for _ in range(self._perturbation_size):
            edited = self._one_edit_candidate(values, generator)
            if edited is None:
                if candidate is None:
                    self._phase_kind = "restart"
                    return self._random_candidate(generator)
                break
            values, candidate = edited
        return candidate

    def _one_edit_candidate(self, values, generator):
        domains = self._parameter_space["options"]
        for _ in range(100):
            name = self._ordered_options[generator.randrange(len(self._ordered_options))]
            value = _sample_value_different_from(
                generator, name, domains[name], values[name]
            )
            if value == values[name]:
                continue
            proposed = dict(values)
            proposed[name] = value
            try:
                candidate = candidate_from_values(
                    self._parameter_space, proposed, "paramils-v0"
                )
            except EvaluatorError:
                continue
            return proposed, candidate
        return None

    def _random_candidate(self, generator) -> dict[str, Any]:
        domains = self._parameter_space["options"]
        for _ in range(1_000):
            values = {name: domain["default"] for name, domain in domains.items()}
            for name in self._ordered_options:
                if generator.random() < 0.05:
                    values[name] = _sample_non_default_domain(
                        generator, name, domains[name]
                    )
            try:
                return candidate_from_values(
                    self._parameter_space, values, "paramils-v0"
                )
            except EvaluatorError:
                continue
        return copy.deepcopy(self._default_candidate)


def _validate_paramils_parameters(
    neighborhood_samples: Any,
    perturbation_size: Any,
    restart_probability: Any,
    failure_cost: Any,
) -> None:
    if (
        isinstance(neighborhood_samples, bool)
        or not isinstance(neighborhood_samples, int)
        or neighborhood_samples < 1
    ):
        raise SearchError("ParamILS neighborhood samples must be a positive integer")
    if (
        isinstance(perturbation_size, bool)
        or not isinstance(perturbation_size, int)
        or perturbation_size < 1
    ):
        raise SearchError("ParamILS perturbation size must be a positive integer")
    if (
        isinstance(restart_probability, bool)
        or not isinstance(restart_probability, (int, float))
        or not math.isfinite(float(restart_probability))
        or restart_probability < 0
        or restart_probability > 1
    ):
        raise SearchError("ParamILS restart probability must be in [0, 1]")
    if (
        isinstance(failure_cost, bool)
        or not isinstance(failure_cost, (int, float))
        or not math.isfinite(float(failure_cost))
        or failure_cost <= 0
    ):
        raise SearchError("ParamILS failure cost must be finite and positive")


def _validate_paramils_strategy_state(value: Any) -> None:
    required = {
        "schemaVersion",
        "strategy",
        "seed",
        "samplingPolicy",
        "neighborhoodSamples",
        "perturbationSize",
        "restartProbability",
        "failureCost",
        "parameterSpaceSha256",
        "instanceId",
        "evaluationSeed",
        "repetition",
        "budget",
        "centre",
        "bestCost",
        "phase",
        "phaseKind",
        "localSampleCount",
        "nextProposalIndex",
        "observationCount",
        "pendingProposals",
    }
    if not isinstance(value, dict) or set(value) != required:
        raise SearchError("ParamILS strategy state fields do not match the v0 contract")
    if value.get("schemaVersion") != PARAMILS_STATE_SCHEMA_VERSION:
        raise SearchError("ParamILS strategy state has unsupported schemaVersion")
    if value.get("strategy") != "paramils-v0":
        raise SearchError("ParamILS strategy state has unsupported strategy")
    if value.get("samplingPolicy") != PARAMILS_SAMPLING_POLICY:
        raise SearchError("ParamILS strategy state has unsupported sampling policy")
    _validate_paramils_parameters(
        value.get("neighborhoodSamples"),
        value.get("perturbationSize"),
        value.get("restartProbability"),
        value.get("failureCost"),
    )
    if isinstance(value.get("seed"), bool) or not isinstance(value.get("seed"), int):
        raise SearchError("ParamILS strategy state has invalid seed")
    parameter_space_hash = value.get("parameterSpaceSha256")
    if (
        not isinstance(parameter_space_hash, str)
        or len(parameter_space_hash) != 64
        or any(character not in "0123456789abcdef" for character in parameter_space_hash)
    ):
        raise SearchError("ParamILS strategy state has invalid parameterSpaceSha256")
    _validate_trial_coordinates(
        value.get("instanceId"),
        value.get("evaluationSeed"),
        value.get("repetition"),
        value.get("budget"),
    )
    for field in (
        "phase",
        "localSampleCount",
        "nextProposalIndex",
        "observationCount",
    ):
        field_value = value.get(field)
        if (
            isinstance(field_value, bool)
            or not isinstance(field_value, int)
            or field_value < 0
        ):
            raise SearchError(f"ParamILS strategy state has invalid {field}")
    if value["localSampleCount"] > value["neighborhoodSamples"]:
        raise SearchError("ParamILS local sample count exceeds the neighborhood")
    if value.get("phaseKind") not in PARAMILS_PHASE_KINDS:
        raise SearchError("ParamILS strategy state has invalid phaseKind")
    best_cost = value.get("bestCost")
    if best_cost is not None and (
        isinstance(best_cost, bool)
        or not isinstance(best_cost, (int, float))
        or not math.isfinite(float(best_cost))
        or best_cost < 0
    ):
        raise SearchError("ParamILS strategy state has invalid bestCost")
    try:
        normalize_candidate(value["centre"])
    except (EvaluatorError, KeyError, TypeError) as failure:
        raise SearchError("ParamILS checkpoint has an invalid centre") from failure
    pending_proposals = value.get("pendingProposals")
    if not isinstance(pending_proposals, list):
        raise SearchError("ParamILS pendingProposals must be an array")
    request_ids = set()
    proposal_indices = set()
    for pending in pending_proposals:
        if not isinstance(pending, dict) or set(pending) != {
            "requestId",
            "proposalIndex",
            "candidate",
            "phaseKind",
        }:
            raise SearchError("ParamILS pending proposal fields do not match v0")
        request_id = pending["requestId"]
        proposal_index = pending["proposalIndex"]
        if not isinstance(request_id, str) or not request_id or request_id in request_ids:
            raise SearchError("ParamILS checkpoint has a duplicate pending request")
        if (
            isinstance(proposal_index, bool)
            or not isinstance(proposal_index, int)
            or proposal_index < 0
            or proposal_index >= value["nextProposalIndex"]
            or proposal_index in proposal_indices
        ):
            raise SearchError("ParamILS checkpoint has an invalid pending proposal index")
        if pending["phaseKind"] not in PARAMILS_PHASE_KINDS:
            raise SearchError("ParamILS checkpoint has an invalid pending phaseKind")
        try:
            candidate = normalize_candidate(pending["candidate"])
        except (EvaluatorError, KeyError, TypeError) as failure:
            raise SearchError("ParamILS checkpoint has an invalid pending candidate") from failure
        expected = _trial_request_id(
            candidate["candidateId"],
            value["instanceId"],
            value["evaluationSeed"],
            value["repetition"],
            value["budget"],
        )
        if request_id != expected:
            raise SearchError("ParamILS pending request id mismatch")
        request_ids.add(request_id)
        proposal_indices.add(proposal_index)
    if value["observationCount"] + len(request_ids) > value["nextProposalIndex"]:
        raise SearchError("ParamILS checkpoint counts exceed proposed candidates")
