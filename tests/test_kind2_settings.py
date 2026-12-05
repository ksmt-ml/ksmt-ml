import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest

PIPELINE = Path(__file__).resolve().parents[1] / "research" / "solver-defaults"
sys.path.insert(0, str(PIPELINE))
from kind2.bench import inspect_stream, sha
from kind2.summarize import summarize


class Kind2ComparisonTests(unittest.TestCase):
    def test_only_top_level_real_checks_count(self):
        raw = b';(check-sat)\n(echo "(check-sat)")\n(set-option :produce-models true)\n(check-sat)\n(check-sat-assuming ())'
        self.assertEqual(inspect_stream(raw), (2, [":produce-models"]))
        with self.assertRaises(ValueError):
            inspect_stream(raw + b"(")

    def test_answer_loss_is_counted_once_and_excluded_from_timing(self):
        raw = b"(check-sat)\n(check-sat)\n"
        digest = sha(raw)
        expected = ["sat", "unsat"]
        default_answers = ["unknown", "unsat"]
        session = dict(
            id="session",
            models=["model"],
            input=digest,
            shipped=["--mbqi"],
            default=[],
            expected=expected,
        )
        rows = [
            dict(
                id="session",
                repeat=i,
                arm=arm,
                cpu=8,
                position=(i + j) % 2,
                wall_s=0.1,
                rc=0,
                diagnostic=False,
                answers=answers,
            )
            for i in range(6)
            for j, (arm, answers) in enumerate(
                [("default", default_answers), ("shipped", expected)]
            )
        ]
        ablation = [
            dict(
                id="session",
                repeat=i,
                flags=flags,
                rc=0,
                diagnostic=False,
                answers=answers,
            )
            for i in range(3)
            for flags, answers in [([], default_answers), (["--mbqi"], expected)]
        ]
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            (folder / "inputs").mkdir()
            (folder / "inputs" / (digest + ".smt2.gz")).write_bytes(gzip.compress(raw))
            for filename, obj in [
                ("manifest", dict(captures=[{}], sessions=[session])),
                ("observations", rows),
                ("ablation", ablation),
            ]:
                (folder / (filename + ".json")).write_text(json.dumps(obj))
            result = summarize(folder)
            self.assertEqual(result["differences"][0]["positions"], 1)
            self.assertEqual(result["comparable"], 0)
            self.assertIsNone(result["ratio"])
            self.assertEqual(result["ablation"][1]["recovered"], 1)
            rows[1]["position"] = rows[0]["position"]
            (folder / "observations.json").write_text(json.dumps(rows))
            with self.assertRaisesRegex(ValueError, "paired order"):
                summarize(folder)
