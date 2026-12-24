"""Deterministic per-workload feature projection for a config selector.

A workload in this repository is one captured contract analysis. Its KSMT
profiles already carry a ``ksmt-query-features-v0`` summary for every solver
check (operator, sort and bit-vector-width histograms plus structural counts).
This module projects the whole workload into one fixed-order numeric vector so a
supervised selector can compare *contracts*, not individual checks.

The projection is observation-only and versioned (``cvc5-selector-features-v0``):
the same captured profiles always produce the same vector, and the key order is
frozen by ``FEATURE_KEYS``. Histograms are normalized into fractions so that a
contract with thousands of checks is comparable to a tiny one.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


SELECTOR_FEATURE_SCHEMA_VERSION = "cvc5-selector-features-v0"
BACKEND_ROLE = "regular-bv"

# Canonical KSMT node vocabulary observed in the regular-bv corpus. Options that
# never appear collapse to zero, which keeps the vector length stable.
OPERATOR_VOCABULARY: tuple[str, ...] = (
    "KEqExpr",
    "KIteExpr",
    "KNotExpr",
    "KTrue",
    "KFalse",
    "KConst",
    "KUninterpretedSortValue",
    "KAndBinaryExpr",
    "KAndNaryExpr",
    "KOrBinaryExpr",
    "KOrNaryExpr",
    "KArraySelect",
    "KArrayStore",
    "KFunctionAppExpr",
    "KBvAddExpr",
    "KBvSubExpr",
    "KBvMulExpr",
    "KBvNegationExpr",
    "KBvExtractExpr",
    "KBvConcatExpr",
    "KBvZeroExtensionExpr",
    "KBvSignExtensionExpr",
    "KBvUnsignedLessOrEqualExpr",
    "KBvSignedLessOrEqualExpr",
    "KBvUnsignedLessExpr",
    "KBvSignedLessExpr",
    "KBvSubNoOverflowExpr",
    "KBvSubNoUnderflowExpr",
    "KBvMulNoOverflowExpr",
    "KBvMulNoUnderflowExpr",
    "KBitVecCustomValue",
    "KBitVec1Value",
    "KBitVec32Value",
    "KBitVec64Value",
)

SORT_VOCABULARY: tuple[str, ...] = (
    "bool",
    "bit-vector",
    "array",
    "KUninterpretedSort",
)

# name -> inclusive [low, high] bit-width bucket.
WIDTH_BUCKETS: tuple[tuple[str, int, int], ...] = (
    ("le_8", 1, 8),
    ("9_32", 9, 32),
    ("33_64", 33, 64),
    ("65_256", 65, 256),
    ("257_1024", 257, 1024),
    ("gt_1024", 1025, 1 << 30),
)

_SCALAR_KEYS: tuple[str, ...] = (
    "profileCount",
    "profileEventCount",
    "checkCount",
    "satCount",
    "unsatCount",
    "unknownCount",
    "assertionTotal",
    "assertionMeanPerCheck",
    "treeNodeMean",
    "treeNodeMax",
    "uniqueNodeMean",
    "functionApplicationTotal",
    "uninterpretedConstantTotal",
    "quantifierTotal",
    "distinctOperators",
    "distinctSorts",
)
_OPERATOR_KEYS: tuple[str, ...] = tuple(
    f"operatorFraction_{name}" for name in OPERATOR_VOCABULARY
) + ("operatorFraction_other",)
_SORT_KEYS: tuple[str, ...] = tuple(
    f"sortFraction_{name}" for name in SORT_VOCABULARY
) + ("sortFraction_other",)
_WIDTH_KEYS: tuple[str, ...] = tuple(
    f"widthFraction_{name}" for name, _, _ in WIDTH_BUCKETS
) + ("widthFraction_other",)

FEATURE_KEYS: tuple[str, ...] = _SCALAR_KEYS + _OPERATOR_KEYS + _SORT_KEYS + _WIDTH_KEYS


def feature_keys() -> list[str]:
    """Return the frozen feature order used by :func:`feature_vector`."""

    return list(FEATURE_KEYS)


def _width_bucket(width: int) -> str:
    for name, low, high in WIDTH_BUCKETS:
        if low <= width <= high:
            return name
    return "other"


def _fraction_table(
    counts: Mapping[str, float], vocabulary: Sequence[str]
) -> dict[str, float]:
    total = float(sum(counts.values()))
    table: dict[str, float] = {}
    if total <= 0.0:
        for name in vocabulary:
            table[name] = 0.0
        table["other"] = 0.0
        return table
    known_total = 0.0
    for name in vocabulary:
        value = float(counts.get(name, 0.0))
        known_total += value
        table[name] = value / total
    table["other"] = max(0.0, (total - known_total) / total)
    return table


def extract_workload_features(profile_paths: Iterable[Path]) -> dict[str, Any]:
    """Project every regular-bv profile of one workload into a feature record."""

    paths = [Path(path) for path in profile_paths]
    operator_counts: dict[str, float] = {}
    sort_counts: dict[str, float] = {}
    width_counts: dict[str, float] = {}

    profile_count = 0
    event_count = 0
    check_count = 0
    sat_count = 0
    unsat_count = 0
    unknown_count = 0
    assertion_total = 0
    tree_node_sum = 0
    tree_node_max = 0
    unique_node_sum = 0
    function_application_total = 0
    uninterpreted_constant_total = 0
    quantifier_total = 0

    for path in sorted(paths):
        with path.open(encoding="utf-8") as source:
            data = json.load(source)
        if _solver_role(data) != BACKEND_ROLE:
            continue
        profile_count += 1
        for event in data.get("events", []):
            event_count += 1
            if event.get("type") != "check":
                continue
            check_count += 1
            status = event.get("status")
            if status == "SAT":
                sat_count += 1
            elif status == "UNSAT":
                unsat_count += 1
            else:
                unknown_count += 1
            query = event.get("query") or {}
            assertion_total += int(query.get("assertionCount", 0))
            tree_nodes = int(query.get("treeNodeCount", 0))
            tree_node_sum += tree_nodes
            tree_node_max = max(tree_node_max, tree_nodes)
            unique_node_sum += int(query.get("uniqueNodeCount", 0))
            function_application_total += int(query.get("functionApplicationCount", 0))
            uninterpreted_constant_total += int(
                query.get("uninterpretedConstantCount", 0)
            )
            quantifier_total += int(query.get("quantifierCount", 0))
            for name, value in (query.get("operatorHistogram") or {}).items():
                operator_counts[name] = operator_counts.get(name, 0.0) + float(value)
            for name, value in (query.get("sortHistogram") or {}).items():
                sort_counts[name] = sort_counts.get(name, 0.0) + float(value)
            for name, value in (query.get("bitVectorWidthHistogram") or {}).items():
                try:
                    width = int(name)
                except (TypeError, ValueError):
                    continue
                bucket = _width_bucket(width)
                width_counts[bucket] = width_counts.get(bucket, 0.0) + float(value)

    denominator = check_count if check_count else 1
    features: dict[str, Any] = {
        "profileCount": profile_count,
        "profileEventCount": event_count,
        "checkCount": check_count,
        "satCount": sat_count,
        "unsatCount": unsat_count,
        "unknownCount": unknown_count,
        "assertionTotal": assertion_total,
        "assertionMeanPerCheck": assertion_total / denominator,
        "treeNodeMean": tree_node_sum / denominator,
        "treeNodeMax": tree_node_max,
        "uniqueNodeMean": unique_node_sum / denominator,
        "functionApplicationTotal": function_application_total,
        "uninterpretedConstantTotal": uninterpreted_constant_total,
        "quantifierTotal": quantifier_total,
        "distinctOperators": sum(1 for value in operator_counts.values() if value > 0),
        "distinctSorts": sum(1 for value in sort_counts.values() if value > 0),
    }

    operator_table = _fraction_table(operator_counts, OPERATOR_VOCABULARY)
    for name in OPERATOR_VOCABULARY:
        features[f"operatorFraction_{name}"] = operator_table[name]
    features["operatorFraction_other"] = operator_table["other"]

    sort_table = _fraction_table(sort_counts, SORT_VOCABULARY)
    for name in SORT_VOCABULARY:
        features[f"sortFraction_{name}"] = sort_table[name]
    features["sortFraction_other"] = sort_table["other"]

    width_total = sum(width_counts.values())
    for name, _, _ in WIDTH_BUCKETS:
        features[f"widthFraction_{name}"] = (
            width_counts.get(name, 0.0) / width_total if width_total else 0.0
        )
    features["widthFraction_other"] = 0.0

    return features


def feature_vector(features: Mapping[str, Any]) -> list[float]:
    """Return the fixed-order numeric vector for a feature record."""

    return [float(features[key]) for key in FEATURE_KEYS]


def _solver_role(data: Mapping[str, Any]) -> str | None:
    solver = data.get("solver")
    attributes = solver.get("attributes") if isinstance(solver, dict) else None
    return attributes.get("backend-role") if isinstance(attributes, dict) else None
