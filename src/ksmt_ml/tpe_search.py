from __future__ import annotations

import copy
import math
import statistics
import sys
from typing import Any, Mapping, Sequence

from ksmt_ml.evaluator import (
    EvaluatorError,
    active_option_names,
    normalize_candidate,
    sha256_json,
)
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
    _trial_request_id,
    _validate_search_parameter_space,
    _validate_trial_coordinates,
    _validate_trial_request,
    _validate_trial_result,
)


TPE_STATE_SCHEMA_VERSION = "cvc5-tpe-state-v0"
TPE_SAMPLING_POLICY = "conditional-factorized-tpe-v0"
_ZERO_WIDTH_EPSILON = 1e-12


def good_count(observation_count: int, gamma: float) -> int:
    return max(1, math.ceil(gamma * observation_count))


class TpeSearchStrategy:
    def __init__(
        self,
        parameter_space: Mapping[str, Any],
        seed: int,
        *,
        initial_trials: int = 8,
        gamma: float = 0.25,
        candidate_samples: int = 64,
        failure_cost: float = math.exp(5.0) * 10.0,
        instance_id: str = "whole-workload-v0",
        evaluation_seed: int = 0,
        repetition: int = 0,
        budget: float | None = None,
    ):
        _validate_search_parameter_space(parameter_space)
        _validate_trial_coordinates(instance_id, evaluation_seed, repetition, budget)
        _validate_tpe_parameters(initial_trials, gamma, candidate_samples, failure_cost)
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise SearchError("TPE seed must be an integer")
        self._parameter_space = dict(parameter_space)
        self._parameter_space_hash = sha256_json(parameter_space)
        self._ordered_options = dependency_ordered_options(parameter_space)
        self._seed = seed
        self._initial_trials = initial_trials
        self._gamma = float(gamma)
        self._candidate_samples = candidate_samples
        self._failure_cost = float(failure_cost)
        self._instance_id = instance_id
        self._evaluation_seed = evaluation_seed
        self._repetition = repetition
        self._budget = budget
        self._default_candidate = candidate_from_values(parameter_space, {}, "tpe-v0")
        self._next_proposal_index = 0
        self._observations: list[dict[str, Any]] = []
        self._pending: dict[str, dict[str, Any]] = {}

    def ask(self) -> TrialRequest:
        proposal_index = self._next_proposal_index
        self._next_proposal_index += 1
        generator = _proposal_generator(
            "tpe-v0", self._seed, self._parameter_space_hash, proposal_index
        )
        good, bad = self._split_observations(self._observations)
        if len(self._observations) < self._initial_trials or not good or not bad:
            candidate = self._default_centred_candidate(generator)
        else:
            best_candidate = None
            best_score = -math.inf
            for _ in range(self._candidate_samples):
                sampled = self._model_candidate(good, generator)
                values = effective_values(self._parameter_space, sampled["options"])
                score = self.log_density_ratio(values, good, bad)
                if best_candidate is None or score > best_score:
                    best_candidate = sampled
                    best_score = score
            candidate = best_candidate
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
            raise SearchError("TPE result has no matching pending proposal")
        cost = result_cost(result, self._failure_cost, penalty)
        observation = {
            "candidate": copy.deepcopy(pending["candidate"]),
            "cost": cost,
            "status": result.status,
            "correctness": result.correctness,
        }
        del self._pending[result.request_id]
        self._observations.append(observation)

    def reject(self, request: TrialRequest) -> None:
        _validate_trial_request(request)
        self._pending.pop(request.request_id, None)

    def snapshot(self) -> dict[str, Any]:
        return {
            "schemaVersion": TPE_STATE_SCHEMA_VERSION,
            "strategy": "tpe-v0",
            "seed": self._seed,
            "samplingPolicy": TPE_SAMPLING_POLICY,
            "initialTrials": self._initial_trials,
            "gamma": self._gamma,
            "candidateSamples": self._candidate_samples,
            "failureCost": self._failure_cost,
            "parameterSpaceSha256": self._parameter_space_hash,
            "instanceId": self._instance_id,
            "evaluationSeed": self._evaluation_seed,
            "repetition": self._repetition,
            "budget": self._budget,
            "nextProposalIndex": self._next_proposal_index,
            "observationCount": len(self._observations),
            "observations": copy.deepcopy(self._observations),
            "pendingProposals": copy.deepcopy(
                sorted(
                    self._pending.values(),
                    key=lambda proposal: proposal["proposalIndex"],
                )
            ),
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        if not isinstance(state, dict):
            raise SearchError("TPE strategy state must be an object")
        expected = {
            "schemaVersion": TPE_STATE_SCHEMA_VERSION,
            "strategy": "tpe-v0",
            "seed": self._seed,
            "samplingPolicy": TPE_SAMPLING_POLICY,
            "initialTrials": self._initial_trials,
            "gamma": self._gamma,
            "candidateSamples": self._candidate_samples,
            "failureCost": self._failure_cost,
            "parameterSpaceSha256": self._parameter_space_hash,
            "instanceId": self._instance_id,
            "evaluationSeed": self._evaluation_seed,
            "repetition": self._repetition,
            "budget": self._budget,
        }
        for key, value in expected.items():
            if state.get(key) != value:
                raise SearchError(f"incompatible TPE checkpoint field: {key}")
        _validate_tpe_strategy_state(state)
        try:
            for observation in state["observations"]:
                normalize_candidate(observation["candidate"], self._parameter_space)
            for pending in state["pendingProposals"]:
                normalize_candidate(pending["candidate"], self._parameter_space)
        except EvaluatorError as failure:
            raise SearchError("TPE checkpoint candidate is invalid") from failure
        self._next_proposal_index = state["nextProposalIndex"]
        self._observations = copy.deepcopy(state["observations"])
        self._pending = {
            pending["requestId"]: copy.deepcopy(pending)
            for pending in state["pendingProposals"]
        }

    def _split_observations(
        self, observations: Sequence[Mapping[str, Any]]
    ) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
        if not observations:
            return [], []
        ranked = sorted(
            observations,
            key=lambda observation: (
                observation["cost"],
                observation["candidate"]["candidateId"],
            ),
        )
        count = good_count(len(ranked), self._gamma)
        return list(ranked[:count]), list(ranked[count:])

    def log_density_ratio(
        self,
        values: Mapping[str, Any],
        good: Sequence[Mapping[str, Any]],
        bad: Sequence[Mapping[str, Any]],
    ) -> float:
        proposed = effective_values(self._parameter_space, values)
        active = active_option_names(self._parameter_space, proposed)
        ratio = 0.0
        for name in self._ordered_options:
            if name not in active:
                continue
            domain = self._parameter_space["options"][name]
            good_values = self._active_values(good, name)
            bad_values = self._active_values(bad, name)
            ratio += _log_density(domain, proposed[name], good_values)
            ratio -= _log_density(domain, proposed[name], bad_values)
        return ratio

    def _active_values(
        self, observations: Sequence[Mapping[str, Any]], name: str
    ) -> list[Any]:
        values = []
        for observation in observations:
            effective = effective_values(
                self._parameter_space, observation["candidate"]["options"]
            )
            if name in active_option_names(self._parameter_space, effective):
                values.append(effective[name])
        return values

    def _sample_values(
        self, good: Sequence[Mapping[str, Any]], generator
    ) -> dict[str, Any]:
        values = {
            name: domain["default"]
            for name, domain in self._parameter_space["options"].items()
        }
        for name in self._ordered_options:
            domain = self._parameter_space["options"][name]
            values[name] = _sample_option(
                domain, self._active_values(good, name), generator
            )
        return values

    def _model_candidate(self, good, generator) -> dict[str, Any]:
        for _ in range(1_000):
            values = self._sample_values(good, generator)
            try:
                return candidate_from_values(self._parameter_space, values, "tpe-v0")
            except EvaluatorError:
                continue
        return self._default_centred_candidate(generator)

    def _default_centred_candidate(self, generator) -> dict[str, Any]:
        domains = self._parameter_space["options"]
        for _ in range(1_000):
            values = {name: domain["default"] for name, domain in domains.items()}
            for name in self._ordered_options:
                if generator.random() < 0.05:
                    values[name] = _sample_non_default_domain(
                        generator, name, domains[name]
                    )
            try:
                return candidate_from_values(self._parameter_space, values, "tpe-v0")
            except EvaluatorError:
                continue
        return copy.deepcopy(self._default_candidate)


def _categories(domain: Mapping[str, Any]) -> list[Any]:
    if domain["kind"] == "boolean":
        return [False, True]
    return list(domain["values"])


def _sample_option(domain, observations: list[Any], generator) -> Any:
    kind = domain["kind"]
    if kind in {"boolean", "categorical"}:
        categories = _categories(domain)
        threshold = generator.random() * (len(observations) + len(categories))
        cumulative = 0
        for category in categories:
            cumulative += 1 + sum(value == category for value in observations)
            if threshold < cumulative:
                return category
        return categories[-1]
    if domain.get("sampling") == "log-uniform-or-zero":
        zero_count = sum(value == 0 for value in observations)
        zero_probability = (zero_count + 1) / (len(observations) + 2)
        if generator.random() < zero_probability:
            return 0.0
        positive = [math.log(value) for value in observations if value != 0]
        transformed = _sample_numeric_kernels(
            positive,
            math.log(domain["positiveMinimum"]),
            math.log(domain["maximum"]),
            generator,
        )
        return math.exp(transformed)
    transformed = [_transform_value(domain, value) for value in observations]
    sampled = _sample_numeric_kernels(
        transformed, *_transformed_bounds(domain), generator
    )
    return _from_transformed(domain, sampled)


def _sample_numeric_kernels(
    observations: list[float], minimum: float, maximum: float, generator
) -> float:
    if minimum == maximum:
        return minimum
    if not observations:
        return _sample_uniform(minimum, maximum, generator)
    bandwidth = _bandwidth(observations, minimum, maximum)
    for _ in range(1_000):
        centre = observations[generator.randrange(len(observations))]
        sampled = generator.gauss(centre, bandwidth)
        if minimum <= sampled <= maximum:
            return sampled
    return _sample_uniform(minimum, maximum, generator)


def _sample_uniform(minimum: float, maximum: float, generator) -> float:
    if math.isfinite(maximum - minimum):
        return generator.uniform(minimum, maximum)
    fraction = generator.random()
    return (1.0 - fraction) * minimum + fraction * maximum


def _log_density(domain, value: Any, observations: list[Any]) -> float:
    kind = domain["kind"]
    if kind in {"boolean", "categorical"}:
        categories = _categories(domain)
        count = sum(observation == value for observation in observations)
        return math.log((count + 1) / (len(observations) + len(categories)))
    if domain.get("sampling") == "log-uniform-or-zero":
        zero_count = sum(observation == 0 for observation in observations)
        zero_probability = (zero_count + 1) / (len(observations) + 2)
        if value == 0:
            return math.log(zero_probability)
        positive = [math.log(observation) for observation in observations if observation != 0]
        return math.log1p(-zero_probability) + _log_numeric_density(
            math.log(value),
            positive,
            math.log(domain["positiveMinimum"]),
            math.log(domain["maximum"]),
        )
    return _log_numeric_density(
        _transform_value(domain, value),
        [_transform_value(domain, observation) for observation in observations],
        *_transformed_bounds(domain),
    )


def _log_numeric_density(
    value: float, observations: list[float], minimum: float, maximum: float
) -> float:
    if not observations:
        return -_log_domain_width(minimum, maximum)
    bandwidth = _bandwidth(observations, minimum, maximum)
    log_densities = [
        _log_gaussian_quadratic(value, observation, bandwidth)
        - math.log(bandwidth)
        - 0.5 * math.log(2.0 * math.pi)
        for observation in observations
    ]
    largest = max(log_densities)
    return largest + math.log(
        sum(math.exp(density - largest) for density in log_densities)
    ) - math.log(len(observations))


def _log_domain_width(minimum: float, maximum: float) -> float:
    width = maximum - minimum
    if math.isfinite(width):
        return math.log(width if width > 0 else _ZERO_WIDTH_EPSILON)
    scale = max(abs(minimum), abs(maximum))
    scaled_width = maximum / scale - minimum / scale
    return math.log(scale) + math.log(scaled_width)


def _log_gaussian_quadratic(value: float, observation: float, bandwidth: float) -> float:
    standardized = abs(value - observation) / bandwidth
    if standardized > math.sqrt(sys.float_info.max):
        return -sys.float_info.max
    return -0.5 * standardized * standardized


def _bandwidth(observations: list[float], minimum: float, maximum: float) -> float:
    if len(observations) >= 2:
        deviation = statistics.stdev(observations)
        if deviation > 0:
            return 1.06 * deviation * len(observations) ** (-1 / 5)
    width = maximum - minimum
    if math.isfinite(width):
        return 0.1 * width if width > 0 else _ZERO_WIDTH_EPSILON
    scale = max(abs(minimum), abs(maximum))
    scaled_width = maximum / scale - minimum / scale
    return 0.1 * scale * scaled_width


def _transformed_bounds(domain) -> tuple[float, float]:
    if domain.get("sampling", "uniform") == "log-uniform":
        return math.log(domain["minimum"]), math.log(domain["maximum"])
    return float(domain["minimum"]), float(domain["maximum"])


def _transform_value(domain, value: Any) -> float:
    if domain.get("sampling", "uniform") == "log-uniform":
        return math.log(value)
    return float(value)


def _from_transformed(domain, value: float) -> Any:
    raw = math.exp(value) if domain.get("sampling", "uniform") == "log-uniform" else value
    if domain["kind"] == "integer":
        step = domain.get("step", 1)
        count = (domain["maximum"] - domain["minimum"]) // step + 1
        index = round((raw - domain["minimum"]) / step)
        index = min(max(index, 0), count - 1)
        return domain["minimum"] + step * index
    return float(raw)


def _validate_tpe_parameters(
    initial_trials: Any, gamma: Any, candidate_samples: Any, failure_cost: Any
) -> None:
    if (
        isinstance(initial_trials, bool)
        or not isinstance(initial_trials, int)
        or initial_trials < 1
    ):
        raise SearchError("TPE initial trials must be a positive integer")
    if (
        isinstance(gamma, bool)
        or not isinstance(gamma, (int, float))
        or not math.isfinite(float(gamma))
        or gamma <= 0
        or gamma > 1
    ):
        raise SearchError("TPE gamma must be in (0, 1]")
    if (
        isinstance(candidate_samples, bool)
        or not isinstance(candidate_samples, int)
        or candidate_samples < 1
    ):
        raise SearchError("TPE candidate samples must be a positive integer")
    if (
        isinstance(failure_cost, bool)
        or not isinstance(failure_cost, (int, float))
        or not math.isfinite(float(failure_cost))
        or failure_cost <= 0
    ):
        raise SearchError("TPE failure cost must be finite and positive")


def _validate_tpe_strategy_state(value: Any) -> None:
    required = {
        "schemaVersion",
        "strategy",
        "seed",
        "samplingPolicy",
        "initialTrials",
        "gamma",
        "candidateSamples",
        "failureCost",
        "parameterSpaceSha256",
        "instanceId",
        "evaluationSeed",
        "repetition",
        "budget",
        "nextProposalIndex",
        "observationCount",
        "observations",
        "pendingProposals",
    }
    if not isinstance(value, dict) or set(value) != required:
        raise SearchError("TPE strategy state fields do not match the v0 contract")
    if value.get("schemaVersion") != TPE_STATE_SCHEMA_VERSION:
        raise SearchError("TPE strategy state has unsupported schemaVersion")
    if value.get("strategy") != "tpe-v0":
        raise SearchError("TPE strategy state has unsupported strategy")
    if value.get("samplingPolicy") != TPE_SAMPLING_POLICY:
        raise SearchError("TPE strategy state has unsupported sampling policy")
    _validate_tpe_parameters(
        value.get("initialTrials"),
        value.get("gamma"),
        value.get("candidateSamples"),
        value.get("failureCost"),
    )
    if isinstance(value.get("seed"), bool) or not isinstance(value.get("seed"), int):
        raise SearchError("TPE strategy state has invalid seed")
    parameter_space_hash = value.get("parameterSpaceSha256")
    if (
        not isinstance(parameter_space_hash, str)
        or len(parameter_space_hash) != 64
        or any(character not in "0123456789abcdef" for character in parameter_space_hash)
    ):
        raise SearchError("TPE strategy state has invalid parameterSpaceSha256")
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
            raise SearchError(f"TPE strategy state has invalid {field}")
    observations = value.get("observations")
    if not isinstance(observations, list):
        raise SearchError("TPE observations must be an array")
    if value["observationCount"] != len(observations):
        raise SearchError("TPE observationCount does not match observations")
    for observation in observations:
        if not isinstance(observation, dict) or set(observation) != {
            "candidate",
            "cost",
            "status",
            "correctness",
        }:
            raise SearchError("TPE observation fields do not match v0")
        cost = observation["cost"]
        if (
            isinstance(cost, bool)
            or not isinstance(cost, (int, float))
            or not math.isfinite(float(cost))
            or cost < 0
        ):
            raise SearchError("TPE observation has invalid cost")
        if not isinstance(observation["status"], str) or not observation["status"]:
            raise SearchError("TPE observation has invalid status")
        if observation["correctness"] not in {
            "CORRECT",
            "INCORRECT",
            "NOT_ESTABLISHED",
        }:
            raise SearchError("TPE observation has invalid correctness")
        try:
            normalize_candidate(observation["candidate"])
        except (EvaluatorError, KeyError, TypeError) as failure:
            raise SearchError("TPE checkpoint has an invalid observation") from failure
    pending_proposals = value.get("pendingProposals")
    if not isinstance(pending_proposals, list):
        raise SearchError("TPE pendingProposals must be an array")
    request_ids = set()
    proposal_indices = set()
    for pending in pending_proposals:
        if not isinstance(pending, dict) or set(pending) != {
            "requestId",
            "proposalIndex",
            "candidate",
        }:
            raise SearchError("TPE pending proposal fields do not match v0")
        request_id = pending["requestId"]
        proposal_index = pending["proposalIndex"]
        if not isinstance(request_id, str) or not request_id or request_id in request_ids:
            raise SearchError("TPE checkpoint has a duplicate pending request")
        if (
            isinstance(proposal_index, bool)
            or not isinstance(proposal_index, int)
            or proposal_index < 0
            or proposal_index >= value["nextProposalIndex"]
            or proposal_index in proposal_indices
        ):
            raise SearchError("TPE checkpoint has an invalid pending proposal index")
        try:
            candidate = normalize_candidate(pending["candidate"])
        except (EvaluatorError, KeyError, TypeError) as failure:
            raise SearchError("TPE checkpoint has an invalid pending candidate") from failure
        expected = _trial_request_id(
            candidate["candidateId"],
            value["instanceId"],
            value["evaluationSeed"],
            value["repetition"],
            value["budget"],
        )
        if request_id != expected:
            raise SearchError("TPE pending request id mismatch")
        request_ids.add(request_id)
        proposal_indices.add(proposal_index)
    if len(observations) + len(request_ids) > value["nextProposalIndex"]:
        raise SearchError("TPE checkpoint counts exceed proposed candidates")
