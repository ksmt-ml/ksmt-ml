"""Unified command-line interface for all cvc5 search providers."""

from __future__ import annotations

import argparse
import math
from pathlib import Path
from typing import Sequence

from ksmt_ml import search, smac_search
from ksmt_ml.evaluator import (
    PROFILE_MACRO_AGGREGATION,
    SUPPORTED_SCORE_AGGREGATIONS,
    load_json,
)

DEFAULT_MAP_ELITES_DESCRIPTOR_OPTIONS = ("decision", "solve-bv-as-int", "sat-solver")


def _translated_run_argv(arguments: argparse.Namespace) -> tuple[str, list[str]]:
    common = [
        "run",
        "--run-dir",
        str(arguments.run_dir),
        "--cache-dir",
        str(arguments.cache_dir),
        "--parameter-space",
        str(arguments.parameter_space),
        "--baseline",
        str(arguments.baseline),
        "--baseline-manifest",
        str(arguments.baseline_manifest),
        "--tsa-cli-jar",
        str(arguments.tsa_cli_jar),
        "--backend-role",
        arguments.backend_role,
        "--repetitions",
        str(arguments.repetitions),
        "--warmups",
        str(arguments.warmups),
        "--seed",
        str(arguments.seed),
        "--max-wall-time-seconds",
        str(arguments.max_wall_time_seconds),
        "--per-trial-timeout-seconds",
        str(arguments.per_trial_timeout_seconds),
        "--timeout-penalty",
        str(arguments.timeout_penalty),
        "--reward-clip",
        str(arguments.reward_clip),
        "--score-aggregation",
        arguments.score_aggregation,
        "--progress-interval-seconds",
        str(arguments.progress_interval_seconds),
        "--java",
        arguments.java,
    ]
    if arguments.profile_dir is not None:
        common.extend(("--profile-dir", str(arguments.profile_dir)))
    for profile in arguments.profile:
        common.extend(("--profile", str(profile)))
    if arguments.include_recorded_failures:
        common.append("--include-recorded-failures")
    if arguments.quiet_child_output:
        common.append("--quiet-child-output")

    if arguments.strategy == "smac":
        common.extend(
            (
                "--max-trials",
                str(arguments.max_optimizer_trials),
                "--additional-initial-configurations",
                str(arguments.smac_initial_configurations),
            )
        )
        return "smac", common

    if arguments.strategy == "paramils":
        common.extend(
            (
                "--strategy",
                "paramils",
                "--max-evaluations",
                str(arguments.max_optimizer_trials),
                "--neighborhood-samples",
                str(arguments.neighborhood_samples),
                "--perturbation-size",
                str(arguments.perturbation_size),
                "--restart-probability",
                str(arguments.restart_probability),
            )
        )
        return "search", common

    if arguments.strategy == "tpe":
        common.extend(
            (
                "--strategy",
                "tpe",
                "--max-evaluations",
                str(arguments.max_optimizer_trials),
                "--initial-trials",
                str(arguments.initial_trials),
                "--gamma",
                str(arguments.gamma),
                "--candidate-samples",
                str(arguments.candidate_samples),
            )
        )
        return "search", common

    if arguments.strategy == "mcts":
        common.extend(
            (
                "--strategy",
                "mcts",
                "--max-evaluations",
                str(arguments.max_optimizer_trials),
                "--exploration-weight",
                str(arguments.exploration_weight),
                "--rollout-mutation-probability",
                str(arguments.rollout_mutation_probability),
            )
        )
        return "search", common

    if arguments.strategy == "map-elites":
        descriptor_options = arguments.map_elites_descriptor_options
        if descriptor_options is None:
            descriptor_options = list(DEFAULT_MAP_ELITES_DESCRIPTOR_OPTIONS)
        common.extend(
            (
                "--strategy",
                "map-elites",
                "--max-evaluations",
                str(arguments.max_optimizer_trials),
                "--map-elites-initial-population",
                str(arguments.map_elites_initial_population),
                "--map-elites-mutation-probability",
                str(arguments.map_elites_mutation_probability),
                "--map-elites-sparsity-cap",
                str(arguments.map_elites_sparsity_cap),
            )
        )
        for name in descriptor_options:
            common.extend(("--map-elites-descriptor-option", name))
        return "search", common

    common.extend(
        (
            "--strategy",
            arguments.strategy,
            "--max-evaluations",
            str(arguments.max_optimizer_trials),
            "--max-consecutive-duplicates",
            str(arguments.max_consecutive_duplicates),
            "--random-mutation-probability",
            str(arguments.random_mutation_probability),
            "--population-size",
            str(arguments.population_size),
            "--elite-fraction",
            str(arguments.elite_fraction),
            "--evolution-initial-mutation-probability",
            str(arguments.evolution_initial_mutation_probability),
            "--evolution-mutation-probability",
            str(arguments.evolution_mutation_probability),
        )
    )
    return "search", common


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument(
        "--strategy",
        choices=("random", "evolution", "smac", "paramils", "tpe", "mcts", "map-elites"),
        required=True,
    )
    run.add_argument("--run-dir", type=Path, required=True)
    run.add_argument("--cache-dir", type=Path, default=Path("experiments/cache-v0"))
    run.add_argument("--parameter-space", type=Path, required=True)
    run.add_argument("--baseline", type=Path, required=True)
    run.add_argument("--baseline-manifest", type=Path, required=True)
    run.add_argument("--tsa-cli-jar", type=Path, required=True)
    run.add_argument("--profile-dir", type=Path)
    run.add_argument("--profile", type=Path, action="append", default=[])
    run.add_argument("--backend-role", default="regular-bv")
    run.add_argument("--repetitions", type=int, default=1)
    run.add_argument("--warmups", type=int, default=0)
    run.add_argument("--seed", type=int, default=0)
    run.add_argument("--max-optimizer-trials", type=int, default=1_000_000)
    run.add_argument("--max-wall-time-seconds", type=float, required=True)
    run.add_argument("--per-trial-timeout-seconds", type=float, required=True)
    run.add_argument("--timeout-penalty", type=float, default=10.0)
    run.add_argument("--reward-clip", type=float, default=5.0)
    run.add_argument(
        "--score-aggregation",
        choices=sorted(SUPPORTED_SCORE_AGGREGATIONS),
        default=PROFILE_MACRO_AGGREGATION,
    )
    run.add_argument("--include-recorded-failures", action="store_true")
    run.add_argument("--progress-interval-seconds", type=int, default=15)
    run.add_argument("--quiet-child-output", action="store_true")
    run.add_argument("--java", default="java")
    run.add_argument("--max-consecutive-duplicates", type=int, default=1000)
    run.add_argument("--random-mutation-probability", type=float, default=0.05)
    run.add_argument("--population-size", type=int, default=8)
    run.add_argument("--elite-fraction", type=float, default=0.25)
    run.add_argument("--evolution-initial-mutation-probability", type=float, default=0.05)
    run.add_argument("--evolution-mutation-probability", type=float, default=0.10)
    run.add_argument("--smac-initial-configurations", type=int, default=8)
    run.add_argument("--neighborhood-samples", type=int, default=32)
    run.add_argument("--perturbation-size", type=int, default=2)
    run.add_argument("--restart-probability", type=float, default=0.01)
    run.add_argument("--initial-trials", type=int, default=8)
    run.add_argument("--gamma", type=float, default=0.25)
    run.add_argument("--candidate-samples", type=int, default=64)
    run.add_argument("--exploration-weight", type=float, default=math.sqrt(2.0))
    run.add_argument("--rollout-mutation-probability", type=float, default=0.05)
    run.add_argument("--map-elites-initial-population", type=int, default=8)
    run.add_argument("--map-elites-mutation-probability", type=float, default=0.10)
    run.add_argument(
        "--map-elites-descriptor-option",
        dest="map_elites_descriptor_options",
        action="append",
        default=None,
        help=(
            "behavioral descriptor option; repeatable; "
            f"default: {' '.join(DEFAULT_MAP_ELITES_DESCRIPTOR_OPTIONS)}"
        ),
    )
    run.add_argument("--map-elites-sparsity-cap", type=int, default=4)

    status = commands.add_parser("status")
    status.add_argument("--run-dir", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _build_parser().parse_args(argv)
    if arguments.command == "run":
        backend, translated = _translated_run_argv(arguments)
        return smac_search.main(translated) if backend == "smac" else search.main(translated)

    manifest = load_json(arguments.run_dir / "manifest.json")
    status_argv = ["status", "--run-dir", str(arguments.run_dir)]
    if manifest.get("schemaVersion") == "cvc5-smac-search-manifest-v0":
        return smac_search.main(status_argv)
    return search.main(status_argv)


if __name__ == "__main__":
    raise SystemExit(main())
