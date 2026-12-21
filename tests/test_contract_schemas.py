import hashlib
import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class ContractSchemaTest(unittest.TestCase):
    def load_schema(self, name: str) -> dict:
        with (ROOT / "schemas" / name).open(encoding="utf-8") as source:
            return json.load(source)

    def test_bundle_schema_targets_pretrained_cvc5_model(self) -> None:
        schema = self.load_schema("cvc5-tuner-bundle-v0.schema.json")

        self.assertEqual(schema["properties"]["targetSolver"]["const"], "cvc5")
        self.assertIn("parameterSpaceId", schema["required"])
        self.assertEqual(
            schema["properties"]["applicationLifecycle"]["const"],
            "fresh-solver",
        )

    def test_parameter_space_is_versioned(self) -> None:
        schema = self.load_schema("cvc5-parameter-space-v0.schema.json")

        self.assertEqual(
            schema["properties"]["schemaVersion"]["const"],
            "cvc5-parameter-space-v0",
        )
        self.assertEqual(schema["properties"]["targetSolver"]["const"], "cvc5")
        self.assertIn("parameterSpaceId", schema["required"])
        self.assertEqual(
            schema["properties"]["applicationLifecycle"]["const"],
            "fresh-solver",
        )
        self.assertIn("backendRole", schema["required"])
        self.assertIn("inventoryId", schema["required"])
        self.assertEqual(
            schema["$defs"]["constraint"]["properties"]["kind"]["const"],
            "forbid",
        )

    def test_offline_search_contracts_have_v0_and_v1_schemas(self) -> None:
        expected = {
            "cvc5-search-manifest-v0.schema.json": "cvc5-search-manifest-v0",
            "cvc5-search-state-v0.schema.json": "cvc5-search-state-v0",
            "cvc5-search-manifest-v1.schema.json": "cvc5-search-manifest-v1",
            "cvc5-search-state-v1.schema.json": "cvc5-search-state-v1",
        }

        for name, version in expected.items():
            with self.subTest(name=name):
                schema = self.load_schema(name)
                self.assertEqual(schema["$id"], f"https://ksmt.io/schemas/{name}")
                self.assertEqual(schema["properties"]["schemaVersion"]["const"], version)

    def test_offline_search_v1_manifest_adds_paramils_tpe_mcts_and_map_elites(self) -> None:
        v0 = self.load_schema("cvc5-search-manifest-v0.schema.json")
        v1 = self.load_schema("cvc5-search-manifest-v1.schema.json")
        v0["$id"] = v0["$id"].replace("-v0.schema.json", "-v1.schema.json")
        v0["properties"]["schemaVersion"]["const"] = "cvc5-search-manifest-v1"
        v0_variants = v0["properties"]["experiment"]["properties"].pop("strategy")[
            "oneOf"
        ]
        v1_variants = v1["properties"]["experiment"]["properties"].pop("strategy")[
            "oneOf"
        ]

        self.assertEqual(v1_variants[:2], v0_variants)
        self.assertEqual(len(v1_variants), 6)
        paramils = v1_variants[2]
        self.assertEqual(paramils["properties"]["name"]["const"], "paramils-v0")
        self.assertEqual(
            paramils["properties"]["samplingPolicy"]["const"],
            "iterated-local-search-v0",
        )
        self.assertEqual(
            paramils["required"],
            [
                "name",
                "seed",
                "samplingPolicy",
                "neighborhoodSamples",
                "perturbationSize",
                "restartProbability",
                "failureCost",
            ],
        )
        tpe = v1_variants[3]
        self.assertEqual(tpe["properties"]["name"]["const"], "tpe-v0")
        self.assertEqual(
            tpe["properties"]["samplingPolicy"]["const"],
            "conditional-factorized-tpe-v0",
        )
        self.assertEqual(
            tpe["required"],
            [
                "name",
                "seed",
                "samplingPolicy",
                "initialTrials",
                "gamma",
                "candidateSamples",
                "failureCost",
            ],
        )
        mcts = v1_variants[4]
        self.assertEqual(mcts["properties"]["name"]["const"], "mcts-v0")
        self.assertEqual(
            mcts["properties"]["samplingPolicy"]["const"],
            "progressive-widening-mcts-v0",
        )
        self.assertEqual(
            mcts["required"],
            [
                "name",
                "seed",
                "samplingPolicy",
                "explorationWeight",
                "rolloutMutationProbability",
                "failureCost",
            ],
        )
        map_elites = v1_variants[5]
        self.assertEqual(map_elites["properties"]["name"]["const"], "map-elites-v0")
        self.assertEqual(
            map_elites["properties"]["samplingPolicy"]["const"],
            "configuration-quality-diversity-v0",
        )
        self.assertEqual(
            map_elites["required"],
            [
                "name",
                "seed",
                "samplingPolicy",
                "initialPopulation",
                "mutationProbability",
                "descriptorOptions",
                "sparsityCap",
            ],
        )
        self.assertEqual(v1, v0)

    def test_offline_search_v1_state_adds_paramils_tpe_mcts_and_map_elites(self) -> None:
        v0 = self.load_schema("cvc5-search-state-v0.schema.json")
        v1 = self.load_schema("cvc5-search-state-v1.schema.json")
        v0["$id"] = v0["$id"].replace("-v0.schema.json", "-v1.schema.json")
        v0["properties"]["schemaVersion"]["const"] = "cvc5-search-state-v1"
        v0_variants = v0["properties"].pop("strategyState")["oneOf"]
        v1_variants = v1["properties"].pop("strategyState")["oneOf"]
        paramils = v1["$defs"].pop("paramilsStrategyState")
        tpe = v1["$defs"].pop("tpeStrategyState")
        mcts = v1["$defs"].pop("mctsStrategyState")
        mcts_tree_node = v1["$defs"].pop("mctsTreeNode")
        mcts_path_step = v1["$defs"].pop("mctsPathStep")
        map_elites = v1["$defs"].pop("mapElitesStrategyState")

        self.assertEqual(v1_variants[:2], v0_variants[:2])
        self.assertEqual(v1_variants[2], {"$ref": "#/$defs/paramilsStrategyState"})
        self.assertEqual(v1_variants[3], {"$ref": "#/$defs/tpeStrategyState"})
        self.assertEqual(v1_variants[4], {"$ref": "#/$defs/mctsStrategyState"})
        self.assertEqual(v1_variants[5], {"$ref": "#/$defs/mapElitesStrategyState"})
        self.assertEqual(v1_variants[6], v0_variants[2])
        self.assertEqual(paramils["properties"]["schemaVersion"]["const"], "cvc5-paramils-state-v0")
        pending = paramils["properties"]["pendingProposals"]["items"]
        self.assertEqual(
            pending["required"], ["requestId", "proposalIndex", "candidate", "phaseKind"]
        )
        self.assertEqual(tpe["properties"]["schemaVersion"]["const"], "cvc5-tpe-state-v0")
        self.assertEqual(
            tpe["properties"]["pendingProposals"]["items"]["required"],
            ["requestId", "proposalIndex", "candidate"],
        )
        self.assertEqual(
            tpe["properties"]["observations"]["items"]["required"],
            ["candidate", "cost", "status", "correctness"],
        )
        self.assertEqual(
            mcts["properties"]["schemaVersion"]["const"], "cvc5-mcts-state-v0"
        )
        self.assertEqual(
            mcts["properties"]["tree"]["$ref"], "#/$defs/mctsTreeNode"
        )
        self.assertEqual(
            mcts_tree_node["properties"]["children"]["items"]["$ref"],
            "#/$defs/mctsTreeNode",
        )
        pending = mcts["properties"]["pendingProposals"]["items"]
        self.assertEqual(
            pending["required"],
            ["requestId", "proposalIndex", "candidate", "path", "expandedIndex"],
        )
        self.assertEqual(
            pending["properties"]["path"]["items"]["$ref"],
            "#/$defs/mctsPathStep",
        )
        self.assertEqual(
            map_elites["properties"]["schemaVersion"]["const"],
            "cvc5-map-elites-state-v0",
        )
        self.assertEqual(
            map_elites["properties"]["samplingPolicy"]["const"],
            "configuration-quality-diversity-v0",
        )
        archive_entry = map_elites["properties"]["archive"]["items"]
        self.assertEqual(
            archive_entry["required"],
            ["sparsity", "descriptorValues", "candidate", "cost"],
        )
        self.assertEqual(
            map_elites["properties"]["pendingProposals"]["items"]["required"],
            ["requestId", "proposalIndex", "candidate"],
        )
        self.assertEqual(v1, v0)

    def test_offline_search_v0_schema_fixtures_are_unchanged(self) -> None:
        expected = {
            "cvc5-search-manifest-v0.schema.json": "95bc665ce3bced16399e3c2b441e3d6974c19b0918599d76b7bd75e267632f1e",
            "cvc5-search-state-v0.schema.json": "17cbe369fbb3d334af266d519f0f5248a7a2189240fba51f6a0668673c7f9eac",
        }

        for name, digest in expected.items():
            with self.subTest(name=name):
                content = (ROOT / "schemas" / name).read_bytes()
                self.assertEqual(hashlib.sha256(content).hexdigest(), digest)

    def test_smac_persistence_contracts_remain_v0(self) -> None:
        expected = {
            "cvc5-smac-search-manifest-v0.schema.json": "cvc5-smac-search-manifest-v0",
            "cvc5-smac-search-state-v0.schema.json": "cvc5-smac-search-state-v0",
            "cvc5-smac-search-event-v0.schema.json": "cvc5-smac-search-event-v0",
            "cvc5-smac-native-checkpoint-v0.schema.json": "cvc5-smac-native-checkpoint-v0",
            "cvc5-tuning-campaign-summary-v0.schema.json": "cvc5-tuning-campaign-summary-v0",
        }

        for name, version in expected.items():
            with self.subTest(name=name):
                schema = self.load_schema(name)
                self.assertEqual(schema["properties"]["schemaVersion"]["const"], version)

    def test_multi_workload_experiment_contracts_start_at_v0(self) -> None:
        expected = {
            "cvc5-workload-corpus-v0.schema.json": "cvc5-workload-corpus-v0",
            "cvc5-configurator-campaign-v0.schema.json": "cvc5-configurator-campaign-v0",
            "cvc5-confirmation-schedule-v0.schema.json": "cvc5-confirmation-schedule-v0",
            "cvc5-confirmation-observations-v0.schema.json": "cvc5-confirmation-observations-v0",
            "cvc5-grouped-confirmation-summary-v0.schema.json": "cvc5-grouped-confirmation-summary-v0",
            "cvc5-default-noise-calibration-summary-v0.schema.json": "cvc5-default-noise-calibration-summary-v0",
            "cvc5-campaign-workspace-v0.schema.json": "cvc5-campaign-workspace-v0",
            "cvc5-finalist-index-v0.schema.json": "cvc5-finalist-index-v0",
            "cvc5-confirmation-candidate-index-v0.schema.json": "cvc5-confirmation-candidate-index-v0",
            "cvc5-multi-seed-anytime-summary-v0.schema.json": "cvc5-multi-seed-anytime-summary-v0",
            "cvc5-option-subset-ablation-v0.schema.json": "cvc5-option-subset-ablation-v0",
            "cvc5-option-subset-ablation-results-v0.schema.json": "cvc5-option-subset-ablation-results-v0",
        }

        for name, version in expected.items():
            with self.subTest(name=name):
                schema = self.load_schema(name)
                self.assertEqual(schema["properties"]["schemaVersion"]["const"], version)


if __name__ == "__main__":
    unittest.main()
