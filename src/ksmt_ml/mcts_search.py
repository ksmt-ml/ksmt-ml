from __future__ import annotations

import copy
import math
from typing import Any, Mapping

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
    _sample_domain,
    _sample_non_default_domain,
    _trial_request_id,
    _validate_search_parameter_space,
    _validate_trial_coordinates,
    _validate_trial_request,
    _validate_trial_result,
)


MCTS_STATE_SCHEMA_VERSION = "cvc5-mcts-state-v0"
MCTS_SAMPLING_POLICY = "progressive-widening-mcts-v0"


class MctsSearchStrategy:
    def __init__(
        self,
        parameter_space: Mapping[str, Any],
        seed: int,
        *,
        exploration_weight: float = math.sqrt(2.0),
        rollout_mutation_probability: float = 0.05,
        failure_cost: float = math.exp(5.0) * 10.0,
        instance_id: str = "whole-workload-v0",
        evaluation_seed: int = 0,
        repetition: int = 0,
        budget: float | None = None,
    ):
        _validate_search_parameter_space(parameter_space)
        _validate_trial_coordinates(instance_id, evaluation_seed, repetition, budget)
        _validate_mcts_parameters(
            exploration_weight, rollout_mutation_probability, failure_cost
        )
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise SearchError("MCTS seed must be an integer")
        self._parameter_space = dict(parameter_space)
        self._parameter_space_hash = sha256_json(parameter_space)
        self._ordered_options = dependency_ordered_options(parameter_space)
        self._seed = seed
        self._exploration_weight = float(exploration_weight)
        self._rollout_mutation_probability = float(rollout_mutation_probability)
        self._failure_cost = float(failure_cost)
        self._instance_id = instance_id
        self._evaluation_seed = evaluation_seed
        self._repetition = repetition
        self._budget = budget
        self._default_candidate = candidate_from_values(parameter_space, {}, "mcts-v0")
        self._tree = _tree_node(None, None)
        self._next_proposal_index = 0
        self._observation_count = 0
        self._rollout_counter = 0
        self._pending: dict[str, dict[str, Any]] = {}

    def ask(self) -> TrialRequest:
        proposal_index = self._next_proposal_index
        self._next_proposal_index += 1
        if proposal_index == 0:
            candidate = copy.deepcopy(self._default_candidate)
            path = []
            expanded_index = None
        else:
            generator = _proposal_generator(
                "mcts-v0",
                self._seed,
                self._parameter_space_hash,
                self._rollout_counter,
            )
            self._rollout_counter += 1
            candidate, path, expanded_index = self._iteration_candidate(generator)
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
            "path": path,
            "expandedIndex": expanded_index,
        }
        return request

    def tell(self, result: TrialResult, *, penalty: float | None = None) -> None:
        _validate_trial_result(result)
        pending = self._pending.get(result.request_id)
        if pending is None or pending["candidate"]["candidateId"] != result.candidate_id:
            raise SearchError("MCTS result has no matching pending proposal")
        cost = result_cost(result, self._failure_cost, penalty)
        reward = -math.log(max(cost, 1e-12))
        self._backpropagate(pending["path"], pending["expandedIndex"], reward)
        del self._pending[result.request_id]
        self._observation_count += 1

    def reject(self, request: TrialRequest) -> None:
        _validate_trial_request(request)
        self._pending.pop(request.request_id, None)

    def snapshot(self) -> dict[str, Any]:
        return {
            "schemaVersion": MCTS_STATE_SCHEMA_VERSION,
            "strategy": "mcts-v0",
            "seed": self._seed,
            "samplingPolicy": MCTS_SAMPLING_POLICY,
            "explorationWeight": self._exploration_weight,
            "rolloutMutationProbability": self._rollout_mutation_probability,
            "failureCost": self._failure_cost,
            "parameterSpaceSha256": self._parameter_space_hash,
            "instanceId": self._instance_id,
            "evaluationSeed": self._evaluation_seed,
            "repetition": self._repetition,
            "budget": self._budget,
            "tree": copy.deepcopy(self._tree),
            "nextProposalIndex": self._next_proposal_index,
            "observationCount": self._observation_count,
            "rolloutCounter": self._rollout_counter,
            "pendingProposals": copy.deepcopy(
                sorted(
                    self._pending.values(),
                    key=lambda proposal: proposal["proposalIndex"],
                )
            ),
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        if not isinstance(state, dict):
            raise SearchError("MCTS strategy state must be an object")
        expected = {
            "schemaVersion": MCTS_STATE_SCHEMA_VERSION,
            "strategy": "mcts-v0",
            "seed": self._seed,
            "samplingPolicy": MCTS_SAMPLING_POLICY,
            "explorationWeight": self._exploration_weight,
            "rolloutMutationProbability": self._rollout_mutation_probability,
            "failureCost": self._failure_cost,
            "parameterSpaceSha256": self._parameter_space_hash,
            "instanceId": self._instance_id,
            "evaluationSeed": self._evaluation_seed,
            "repetition": self._repetition,
            "budget": self._budget,
        }
        for key, value in expected.items():
            if state.get(key) != value:
                raise SearchError(f"incompatible MCTS checkpoint field: {key}")
        _validate_mcts_strategy_state(state)
        try:
            self._validate_tree_for_space(state["tree"])
            for pending in state["pendingProposals"]:
                candidate = normalize_candidate(
                    pending["candidate"], self._parameter_space
                )
                self._validate_pending_path(pending, candidate)
        except (EvaluatorError, KeyError, TypeError) as failure:
            raise SearchError("MCTS checkpoint candidate or tree is invalid") from failure
        self._tree = copy.deepcopy(state["tree"])
        self._next_proposal_index = state["nextProposalIndex"]
        self._observation_count = state["observationCount"]
        self._rollout_counter = state["rolloutCounter"]
        self._pending = {
            pending["requestId"]: copy.deepcopy(pending)
            for pending in state["pendingProposals"]
        }

    def should_expand(self, node: Mapping[str, Any]) -> bool:
        widening_limit = max(1, math.ceil(math.sqrt(node["visitCount"])))
        return len(node["children"]) < widening_limit

    def ucb_score(
        self,
        parent: Mapping[str, Any],
        child: Mapping[str, Any],
        exploration_weight: float,
    ) -> float:
        if child["visitCount"] == 0:
            return math.inf
        mean_reward = child["totalReward"] / child["visitCount"]
        exploration = exploration_weight * math.sqrt(
            math.log(parent["visitCount"]) / child["visitCount"]
        )
        return mean_reward + exploration

    def _iteration_candidate(self, generator):
        for _ in range(1_000):
            values, path, expanded_index = self._select_and_expand(generator)
            candidate = self._rollout(values, path, generator)
            if candidate is not None:
                return candidate, path, expanded_index
        return copy.deepcopy(self._default_candidate), [], None

    def _select_and_expand(self, generator):
        tree = copy.deepcopy(self._tree)
        node = tree
        values = {
            name: domain["default"]
            for name, domain in self._parameter_space["options"].items()
        }
        assigned = set()
        path = []
        expanded_index = None
        while True:
            name = self._next_option(values, assigned)
            if name is None:
                break
            domain = self._parameter_space["options"][name]
            if "untriedValues" not in node:
                node["untriedValues"] = _initial_untried_values(domain)
            can_expand = _has_expansion(node, domain)
            if can_expand and self.should_expand(node):
                value = _expansion_value(generator, name, domain, node)
                if value is not None:
                    child = _tree_node(name, value)
                    node["children"].append(child)
                    path.append({"option": name, "value": value})
                    expanded_index = len(path) - 1
                    values[name] = value
                    break
            if not node["children"]:
                break
            child = max(
                node["children"],
                key=lambda candidate: self.ucb_score(
                    node, candidate, self._exploration_weight
                ),
            )
            values[child["option"]] = child["value"]
            assigned.add(child["option"])
            path.append({"option": child["option"], "value": child["value"]})
            node = child
        return values, path, expanded_index

    def _rollout(self, selected_values, path, generator):
        assigned = {step["option"] for step in path}
        domains = self._parameter_space["options"]
        for _ in range(1_000):
            values = dict(selected_values)
            for name in self._ordered_options:
                if name in assigned:
                    continue
                if name not in active_option_names(self._parameter_space, values):
                    continue
                if generator.random() < self._rollout_mutation_probability:
                    values[name] = _sample_non_default_domain(
                        generator, name, domains[name]
                    )
            try:
                return candidate_from_values(self._parameter_space, values, "mcts-v0")
            except EvaluatorError:
                continue
        return None

    def _backpropagate(self, path, expanded_index, reward) -> None:
        tree = copy.deepcopy(self._tree)
        node = tree
        _update_node(node, reward)
        values = {
            name: domain["default"]
            for name, domain in self._parameter_space["options"].items()
        }
        assigned = set()
        for index, step in enumerate(path):
            name = step["option"]
            value = step["value"]
            expected_name = self._next_option(values, assigned)
            if name != expected_name:
                raise SearchError("MCTS pending path does not match option ordering")
            domain = self._parameter_space["options"][name]
            if "untriedValues" not in node:
                node["untriedValues"] = _initial_untried_values(domain)
            child = _child_with_value(node, name, value)
            if child is None:
                if index != expanded_index:
                    raise SearchError("MCTS pending path has a missing selected child")
                if node["untriedValues"] is not None:
                    try:
                        node["untriedValues"].remove(value)
                    except ValueError as failure:
                        raise SearchError("MCTS expansion value is not untried") from failure
                child = _tree_node(name, value)
                node["children"].append(child)
            values[name] = value
            assigned.add(name)
            node = child
            _update_node(node, reward)
        self._tree = tree

    def _next_option(self, values, assigned) -> str | None:
        active = active_option_names(self._parameter_space, values)
        for name in self._ordered_options:
            if name not in assigned and name in active:
                return name
        return None

    def _validate_tree_for_space(self, tree) -> None:
        if tree["option"] is not None or tree["value"] is not None:
            raise SearchError("MCTS tree root must not contain an assignment")
        values = {
            name: domain["default"]
            for name, domain in self._parameter_space["options"].items()
        }
        self._validate_tree_subtree(tree, values, set())

    def _validate_tree_subtree(self, node, values, assigned) -> None:
        name = self._next_option(values, assigned)
        domain = self._parameter_space["options"][name] if name is not None else None
        if node["children"] and name is None:
            raise SearchError("MCTS terminal node has children")
        if "untriedValues" in node:
            untried = node["untriedValues"]
            if domain is None:
                if untried != []:
                    raise SearchError("MCTS terminal node has invalid untried values")
            elif domain["kind"] in {"boolean", "categorical"}:
                remaining = _initial_untried_values(domain)
                for child in node["children"]:
                    if child["value"] in remaining:
                        remaining.remove(child["value"])
                if untried != remaining:
                    raise SearchError("MCTS node has inconsistent lazy untried values")
            elif untried is not None:
                raise SearchError("MCTS numeric node has finite untried values")
        for child in node["children"]:
            if child["option"] != name:
                raise SearchError("MCTS child does not follow dependency ordering")
            if not _value_in_domain(child["value"], domain):
                raise SearchError("MCTS child value is outside its declared domain")
            child_values = dict(values)
            child_values[name] = child["value"]
            child_assigned = set(assigned)
            child_assigned.add(name)
            self._validate_tree_subtree(child, child_values, child_assigned)

    def _validate_pending_path(self, pending, candidate) -> None:
        values = effective_values(self._parameter_space, candidate["options"])
        assigned = set()
        path = pending["path"]
        expanded_index = pending["expandedIndex"]
        if expanded_index is not None and expanded_index >= len(path):
            raise SearchError("MCTS pending expansion index is outside its path")
        for step in path:
            name = self._next_option(values, assigned)
            if step["option"] != name or step["value"] != values.get(name):
                raise SearchError("MCTS pending path does not match its candidate")
            assigned.add(name)


def _tree_node(option, value) -> dict[str, Any]:
    return {
        "option": option,
        "value": value,
        "visitCount": 0,
        "totalReward": 0.0,
        "children": [],
    }


def _update_node(node, reward) -> None:
    node["visitCount"] += 1
    node["totalReward"] += reward


def _initial_untried_values(domain):
    if domain["kind"] == "boolean":
        return [False, True]
    if domain["kind"] == "categorical":
        return list(domain["values"])
    return None


def _has_expansion(node, domain) -> bool:
    if domain["kind"] in {"boolean", "categorical"}:
        return bool(node["untriedValues"])
    if domain["kind"] == "integer":
        step = domain.get("step", 1)
        count = (domain["maximum"] - domain["minimum"]) // step + 1
        return len(node["children"]) < count
    if domain["minimum"] == domain["maximum"]:
        return not node["children"]
    return True


def _expansion_value(generator, name, domain, node):
    if domain["kind"] in {"boolean", "categorical"}:
        index = generator.randrange(len(node["untriedValues"]))
        return node["untriedValues"].pop(index)
    for _ in range(100):
        value = _sample_domain(generator, name, domain)
        if _child_with_value(node, name, value) is None:
            return value
    if domain["kind"] == "integer":
        step = domain.get("step", 1)
        for value in range(domain["minimum"], domain["maximum"] + 1, step):
            if _child_with_value(node, name, value) is None:
                return value
    return None


def _child_with_value(node, name, value):
    for child in node["children"]:
        if child["option"] == name and child["value"] == value:
            return child
    return None


def _value_in_domain(value, domain) -> bool:
    kind = domain["kind"]
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "categorical":
        return value in domain["values"]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if not math.isfinite(float(value)) or not domain["minimum"] <= value <= domain["maximum"]:
        return False
    if kind == "integer":
        step = domain.get("step", 1)
        return isinstance(value, int) and (value - domain["minimum"]) % step == 0
    return True


def _validate_mcts_parameters(
    exploration_weight: Any,
    rollout_mutation_probability: Any,
    failure_cost: Any,
) -> None:
    if (
        isinstance(exploration_weight, bool)
        or not isinstance(exploration_weight, (int, float))
        or not math.isfinite(float(exploration_weight))
        or exploration_weight < 0
    ):
        raise SearchError("MCTS exploration weight must be finite and non-negative")
    if (
        isinstance(rollout_mutation_probability, bool)
        or not isinstance(rollout_mutation_probability, (int, float))
        or not math.isfinite(float(rollout_mutation_probability))
        or rollout_mutation_probability < 0
        or rollout_mutation_probability > 1
    ):
        raise SearchError("MCTS rollout mutation probability must be in [0, 1]")
    if (
        isinstance(failure_cost, bool)
        or not isinstance(failure_cost, (int, float))
        or not math.isfinite(float(failure_cost))
        or failure_cost <= 0
    ):
        raise SearchError("MCTS failure cost must be finite and positive")


def _validate_mcts_strategy_state(value: Any) -> None:
    required = {
        "schemaVersion",
        "strategy",
        "seed",
        "samplingPolicy",
        "explorationWeight",
        "rolloutMutationProbability",
        "failureCost",
        "parameterSpaceSha256",
        "instanceId",
        "evaluationSeed",
        "repetition",
        "budget",
        "tree",
        "nextProposalIndex",
        "observationCount",
        "rolloutCounter",
        "pendingProposals",
    }
    if not isinstance(value, dict) or set(value) != required:
        raise SearchError("MCTS strategy state fields do not match the v0 contract")
    if value.get("schemaVersion") != MCTS_STATE_SCHEMA_VERSION:
        raise SearchError("MCTS strategy state has unsupported schemaVersion")
    if value.get("strategy") != "mcts-v0":
        raise SearchError("MCTS strategy state has unsupported strategy")
    if value.get("samplingPolicy") != MCTS_SAMPLING_POLICY:
        raise SearchError("MCTS strategy state has unsupported sampling policy")
    _validate_mcts_parameters(
        value.get("explorationWeight"),
        value.get("rolloutMutationProbability"),
        value.get("failureCost"),
    )
    if isinstance(value.get("seed"), bool) or not isinstance(value.get("seed"), int):
        raise SearchError("MCTS strategy state has invalid seed")
    parameter_space_hash = value.get("parameterSpaceSha256")
    if (
        not isinstance(parameter_space_hash, str)
        or len(parameter_space_hash) != 64
        or any(character not in "0123456789abcdef" for character in parameter_space_hash)
    ):
        raise SearchError("MCTS strategy state has invalid parameterSpaceSha256")
    _validate_trial_coordinates(
        value.get("instanceId"),
        value.get("evaluationSeed"),
        value.get("repetition"),
        value.get("budget"),
    )
    for field in ("nextProposalIndex", "observationCount", "rolloutCounter"):
        field_value = value.get(field)
        if (
            isinstance(field_value, bool)
            or not isinstance(field_value, int)
            or field_value < 0
        ):
            raise SearchError(f"MCTS strategy state has invalid {field}")
    _validate_tree_node(value.get("tree"))
    if value["tree"]["visitCount"] != value["observationCount"]:
        raise SearchError("MCTS observationCount does not match root visits")
    pending_proposals = value.get("pendingProposals")
    if not isinstance(pending_proposals, list):
        raise SearchError("MCTS pendingProposals must be an array")
    request_ids = set()
    proposal_indices = set()
    for pending in pending_proposals:
        if not isinstance(pending, dict) or set(pending) != {
            "requestId",
            "proposalIndex",
            "candidate",
            "path",
            "expandedIndex",
        }:
            raise SearchError("MCTS pending proposal fields do not match v0")
        request_id = pending["requestId"]
        proposal_index = pending["proposalIndex"]
        if not isinstance(request_id, str) or not request_id or request_id in request_ids:
            raise SearchError("MCTS checkpoint has a duplicate pending request")
        if (
            isinstance(proposal_index, bool)
            or not isinstance(proposal_index, int)
            or proposal_index < 0
            or proposal_index >= value["nextProposalIndex"]
            or proposal_index in proposal_indices
        ):
            raise SearchError("MCTS checkpoint has an invalid pending proposal index")
        try:
            candidate = normalize_candidate(pending["candidate"])
        except (EvaluatorError, KeyError, TypeError) as failure:
            raise SearchError("MCTS checkpoint has an invalid pending candidate") from failure
        expected = _trial_request_id(
            candidate["candidateId"],
            value["instanceId"],
            value["evaluationSeed"],
            value["repetition"],
            value["budget"],
        )
        if request_id != expected:
            raise SearchError("MCTS pending request id mismatch")
        _validate_pending_path_fields(pending)
        request_ids.add(request_id)
        proposal_indices.add(proposal_index)
    if value["observationCount"] + len(request_ids) > value["nextProposalIndex"]:
        raise SearchError("MCTS checkpoint counts exceed proposed candidates")
    if value["rolloutCounter"] > value["nextProposalIndex"]:
        raise SearchError("MCTS rollout counter exceeds proposed candidates")


def _validate_tree_node(value: Any) -> None:
    required = {"option", "value", "visitCount", "totalReward", "children"}
    if not isinstance(value, dict) or not set(value) in (
        required,
        required | {"untriedValues"},
    ):
        raise SearchError("MCTS tree node fields do not match v0")
    if value["option"] is not None and (
        not isinstance(value["option"], str) or not value["option"]
    ):
        raise SearchError("MCTS tree node has an invalid option")
    _validate_json_scalar(value["value"], "tree node value")
    visits = value["visitCount"]
    if isinstance(visits, bool) or not isinstance(visits, int) or visits < 0:
        raise SearchError("MCTS tree node has invalid visitCount")
    reward = value["totalReward"]
    if (
        isinstance(reward, bool)
        or not isinstance(reward, (int, float))
        or not math.isfinite(float(reward))
    ):
        raise SearchError("MCTS tree node has invalid totalReward")
    if not isinstance(value["children"], list):
        raise SearchError("MCTS tree children must be an array")
    if "untriedValues" in value:
        untried = value["untriedValues"]
        if untried is not None and not isinstance(untried, list):
            raise SearchError("MCTS untriedValues must be an array or null")
        if isinstance(untried, list):
            identities = set()
            for item in untried:
                _validate_json_scalar(item, "untried value")
                identity = sha256_json(item)
                if identity in identities:
                    raise SearchError("MCTS untriedValues contains a duplicate")
                identities.add(identity)
    child_identities = set()
    for child in value["children"]:
        _validate_tree_node(child)
        if child["visitCount"] > visits:
            raise SearchError("MCTS child visits exceed parent visits")
        identity = sha256_json([child["option"], child["value"]])
        if identity in child_identities:
            raise SearchError("MCTS tree contains duplicate child assignments")
        child_identities.add(identity)


def _validate_pending_path_fields(pending) -> None:
    path = pending["path"]
    if not isinstance(path, list):
        raise SearchError("MCTS pending path must be an array")
    for step in path:
        if not isinstance(step, dict) or set(step) != {"option", "value"}:
            raise SearchError("MCTS pending path fields do not match v0")
        if not isinstance(step["option"], str) or not step["option"]:
            raise SearchError("MCTS pending path has an invalid option")
        _validate_json_scalar(step["value"], "pending path value")
    expanded = pending["expandedIndex"]
    if expanded is not None and (
        isinstance(expanded, bool)
        or not isinstance(expanded, int)
        or expanded < 0
        or expanded >= len(path)
    ):
        raise SearchError("MCTS pending expansion index is invalid")


def _validate_json_scalar(value: Any, label: str) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float) and math.isfinite(value):
        return
    raise SearchError(f"MCTS {label} must be a finite JSON scalar")
