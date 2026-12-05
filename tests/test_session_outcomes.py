from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'research' / 'solver-defaults'))
from outcomes import session_outcome


class SessionOutcomesTests(unittest.TestCase):
    def test_unknown_reference_and_opposite_definite_answers_across_repeats(self):
        rows = [dict(arm=arm, repeat=i, answers=[answer], rc=0, diagnostic=False)
                for arm, answers in [('default', ['sat', 'unknown']), ('shipped', ['sat', 'unsat'])]
                for i, answer in enumerate(answers)]
        self.assertEqual(session_outcome(['unknown'], rows, 2), dict(default=0, shipped=1, conflicts=1))

    def test_incomplete_or_failed_runs_do_not_count(self):
        rows = [dict(arm='default', repeat=0, answers=['sat'], rc=0, diagnostic=False),
                dict(arm='shipped', repeat=0, answers=['sat', 'unsat'], rc=124, diagnostic=False)]
        self.assertEqual(session_outcome(['sat', 'unsat'], rows, 1), dict(default=0, shipped=0, conflicts=0))
