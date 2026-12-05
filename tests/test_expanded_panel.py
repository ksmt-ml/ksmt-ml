import gzip
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

PIPE = Path(__file__).resolve().parents[1] / "research" / "solver-defaults"
sys.path.insert(0, str(PIPE))
from expansion.consolidate import Panel
from dataset import sha


class ExpandedPanelTests(unittest.TestCase):
    def test_identical_stream_keeps_both_sources_and_moves_whole_group_to_holdout(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            panel = Panel()
            default = b"(check-sat)\n(check-sat)\n"
            paths = {}
            for arm, raw in [
                ("default", default),
                ("shipped", b"(set-option :smt.mbqi false)\n" + default),
            ]:
                paths[arm] = folder / (sha(raw) + ".smt2.gz")
                paths[arm].write_bytes(gzip.compress(raw))
            for wave, source in [("v1", "train/a.bpl"), ("v2", "holdout/b.bpl")]:
                rows = [
                    dict(
                        id=wave,
                        arm=arm,
                        repeat=i,
                        cpu=8,
                        order=(i + j) % 2,
                        wall_s=1 + j,
                        rc=0,
                        diagnostic=False,
                        answers=["sat", "sat"],
                    )
                    for i in range(4)
                    for j, arm in enumerate(("default", "shipped"))
                ]
                panel.add(
                    "Boogie",
                    "z3",
                    "build",
                    "version",
                    [dict(app="Boogie", sha256=sha(source.encode()), source=source)],
                    paths,
                    {a: ["-in"] for a in paths},
                    ["sat", "sat"],
                    rows,
                    wave,
                )
            row = panel.summary()["Boogie"]
            self.assertEqual(
                (row["sessions"], row["sources"], row["new_sessions"]), (1, 2, 0)
            )
            self.assertEqual(
                len(next(iter(panel.sessions.values()))["observations"]), 2
            )
            panel.export_blind(folder, {}, {"Boogie": ["/holdout/"]})
            for split, expected in [("train", 0), ("holdout", 1)]:
                with tarfile.open(
                    folder / f"solver-settings-v2-{split}.tar.gz"
                ) as bundle:
                    records = json.load(bundle.extractfile("manifest.json"))
                    self.assertEqual(len(records), expected)
                    self.assertTrue(
                        all("expected" not in r and "shipped" not in r for r in records)
                    )
