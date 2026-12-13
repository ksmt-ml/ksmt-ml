from __future__ import annotations

import math
from typing import Any, Mapping

from ksmt_ml.evaluator import (
    CANDIDATE_SCHEMA_VERSION,
    active_option_names,
    normalize_candidate,
    sha256_json,
)
from ksmt_ml.search import SearchError, TrialResult


def effective_values(
    parameter_space: Mapping[str, Any], options: Mapping[str, Any]
) -> dict[str, Any]:
    values = {
        name: domain["default"]
        for name, domain in parameter_space["options"].items()
    }
    values.update(options)
    return values


def dependency_ordered_options(
    parameter_space: Mapping[str, Any],
) -> tuple[str, ...]:
    domains = parameter_space["options"]
    dependencies = {
        name: _predicate_dependencies(domain.get("activeWhen"))
        for name, domain in domains.items()
    }
    for name, parents in dependencies.items():
        unknown = parents.difference(domains)
        if unknown:
            raise SearchError(
                f"option {name} has unknown dependencies: {', '.join(sorted(unknown))}"
            )

    remaining = set(domains)
    ordered: list[str] = []
    while remaining:
        ready = sorted(
            name for name in remaining if dependencies[name].isdisjoint(remaining)
        )
        if not ready:
            raise SearchError("parameter-space dependency cycle detected")
        ordered.extend(ready)
        remaining.difference_update(ready)
    return tuple(ordered)


def _predicate_dependencies(predicate: Any) -> set[str]:
    if predicate is None:
        return set()
    if "option" in predicate:
        return {predicate["option"]}
    if "all" in predicate or "any" in predicate:
        children = predicate.get("all", predicate.get("any"))
        return set().union(*(_predicate_dependencies(child) for child in children))
    return _predicate_dependencies(predicate["not"])


def candidate_from_values(
    parameter_space: Mapping[str, Any],
    values: Mapping[str, Any],
    strategy: str,
) -> dict[str, Any]:
    proposed = effective_values(parameter_space, values)
    active = active_option_names(parameter_space, proposed)
    options = {
        name: value
        for name, value in proposed.items()
        if name in active and value != parameter_space["options"][name]["default"]
    }
    identity = {
        "parameterSpaceId": parameter_space["parameterSpaceId"],
        "targetSolver": "cvc5",
        "options": options,
    }
    candidate = {
        "schemaVersion": CANDIDATE_SCHEMA_VERSION,
        "candidateId": f"cvc5-{strategy}-{sha256_json(identity)[:20]}",
        **identity,
    }
    normalize_candidate(candidate, parameter_space)
    return candidate


def result_cost(
    result: TrialResult, failure_cost: float, penalty: float | None = None
) -> float:
    if result.eligible:
        return float(result.cost)
    cost = failure_cost if penalty is None else penalty
    if (
        isinstance(cost, bool)
        or not isinstance(cost, (int, float))
        or not math.isfinite(float(cost))
        or cost <= 0
    ):
        raise SearchError("trial failure cost must be positive and finite")
    return float(cost)
