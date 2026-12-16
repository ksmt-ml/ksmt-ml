import unittest

from ksmt_ml.tuning import _build_parser, _translated_run_argv


def parse(strategy):
    return _build_parser().parse_args(
        [
            "run",
            "--strategy",
            strategy,
            "--run-dir",
            "/tmp/run",
            "--parameter-space",
            "/tmp/space.json",
            "--baseline",
            "/tmp/baseline.json",
            "--baseline-manifest",
            "/tmp/manifest.json",
            "--tsa-cli-jar",
            "/tmp/tsa.jar",
            "--profile-dir",
            "/tmp/profiles",
            "--max-wall-time-seconds",
            "60",
            "--per-trial-timeout-seconds",
            "10",
        ]
    )


class UnifiedTuningInterfaceTest(unittest.TestCase):
    def test_all_strategies_share_common_experiment_flags(self):
        translated = {}
        for strategy in (
            "random",
            "evolution",
            "smac",
            "paramils",
            "tpe",
            "mcts",
            "map-elites",
        ):
            backend, argv = _translated_run_argv(parse(strategy))
            translated[strategy] = (backend, argv)
            for flag in (
                "--run-dir",
                "--cache-dir",
                "--parameter-space",
                "--baseline",
                "--baseline-manifest",
                "--tsa-cli-jar",
                "--profile-dir",
                "--seed",
                "--max-wall-time-seconds",
                "--per-trial-timeout-seconds",
            ):
                self.assertIn(flag, argv)

        for strategy in ("random", "evolution", "paramils", "tpe", "mcts", "map-elites"):
            self.assertEqual(translated[strategy][0], "search")
            self.assertIn("--max-evaluations", translated[strategy][1])
        self.assertEqual(translated["smac"][0], "smac")
        self.assertIn("--max-trials", translated["smac"][1])

    def test_new_strategy_flags_forward_exact_parameters(self):
        _, paramils = _translated_run_argv(
            parse("paramils")
        )
        for flag, value in (
            ("--neighborhood-samples", "32"),
            ("--perturbation-size", "2"),
            ("--restart-probability", "0.01"),
        ):
            self.assertIn(flag, paramils)
            self.assertEqual(paramils[paramils.index(flag) + 1], value)
        self.assertIn("--strategy", paramils)
        self.assertEqual(
            paramils[paramils.index("--strategy") + 1], "paramils"
        )

        _, tpe = _translated_run_argv(parse("tpe"))
        for flag, value in (
            ("--initial-trials", "8"),
            ("--gamma", "0.25"),
            ("--candidate-samples", "64"),
        ):
            self.assertIn(flag, tpe)
            self.assertEqual(tpe[tpe.index(flag) + 1], value)

        _, mcts = _translated_run_argv(parse("mcts"))
        self.assertIn("--exploration-weight", mcts)
        self.assertAlmostEqual(
            float(mcts[mcts.index("--exploration-weight") + 1]), 2 ** 0.5
        )
        self.assertIn("--rollout-mutation-probability", mcts)
        self.assertEqual(
            mcts[mcts.index("--rollout-mutation-probability") + 1], "0.05"
        )

        _, map_elites = _translated_run_argv(parse("map-elites"))
        for flag, value in (
            ("--map-elites-initial-population", "8"),
            ("--map-elites-mutation-probability", "0.1"),
            ("--map-elites-sparsity-cap", "4"),
        ):
            self.assertIn(flag, map_elites)
            self.assertEqual(map_elites[map_elites.index(flag) + 1], value)
        self.assertEqual(map_elites.count("--map-elites-descriptor-option"), 3)
        self.assertEqual(
            [
                map_elites[
                    map_elites.index("--map-elites-descriptor-option") + 1
                ]
            ],
            ["decision"],
        )

    def test_map_elites_descriptor_options_are_repeatable(self):
        arguments = _build_parser().parse_args(
            [
                "run",
                "--strategy",
                "map-elites",
                "--run-dir",
                "/tmp/run",
                "--parameter-space",
                "/tmp/space.json",
                "--baseline",
                "/tmp/baseline.json",
                "--baseline-manifest",
                "/tmp/manifest.json",
                "--tsa-cli-jar",
                "/tmp/tsa.jar",
                "--max-wall-time-seconds",
                "60",
                "--per-trial-timeout-seconds",
                "10",
                "--map-elites-descriptor-option",
                "sat-solver",
                "--map-elites-descriptor-option",
                "decision",
            ]
        )
        self.assertEqual(
            arguments.map_elites_descriptor_options, ["sat-solver", "decision"]
        )


if __name__ == "__main__":
    unittest.main()
