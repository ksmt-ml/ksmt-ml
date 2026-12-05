import importlib.util
from pathlib import Path
import unittest

PIPELINE = Path(__file__).resolve().parents[1] / 'research' / 'solver-defaults'
spec = importlib.util.spec_from_file_location('paired_dataset', PIPELINE / 'dataset.py')
dataset = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dataset)


class DefaultSettingsTests(unittest.TestCase):
    def test_strip_only_real_search_commands_including_after_reset(self):
        source = (b'; (set-option :smt.mbqi true)\n(echo "(set-option :smt.mbqi false)")\n'
                  b'(set-option :timeout 1000)\n(set-option :smt.mbqi false)\n(reset)\n'
                  b'(set-option :smt.mbqi false)\n(check-sat)\n')
        cleaned, options = dataset.strip_search(source)
        self.assertEqual(cleaned, source.replace(b'\n(set-option :smt.mbqi false)\n', b'\n\n'))
        self.assertEqual([o['role'] for o in options], ['retained', 'search', 'search'])

    def test_selection_distinguishes_restatement_from_nondefault(self):
        self.assertEqual(dataset.treatment([]), 'identical input')
        requested = [dict(role='search', matches_engine_default=True)]
        self.assertEqual(dataset.treatment(requested), dataset.DEFAULT_RESTATEMENT)
        requested.append(dict(role='search', matches_engine_default=False))
        self.assertEqual(dataset.treatment(requested), 'explicit nondefault')
