"""12/22 — 국가 신호등이 경계값 근처에서 매일 바뀌던 문제."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import export_json


class SteadyBandTests(unittest.TestCase):
    def test_small_crossings_keep_previous_colour(self):
        self.assertEqual(export_json._steady_band(68, 'go'), 'go')
        self.assertEqual(export_json._steady_band(72, 'warn'), 'warn')
        self.assertEqual(export_json._steady_band(52, 'warn'), 'warn')

    def test_clear_crossings_change_colour(self):
        self.assertEqual(export_json._steady_band(64, 'go'), 'warn')
        self.assertEqual(export_json._steady_band(75, 'warn'), 'go')
        self.assertEqual(export_json._steady_band(49, 'warn'), 'stop')
        self.assertEqual(export_json._steady_band(40, 'go'), 'stop')

    def test_no_previous_colour_uses_plain_band(self):
        for prev in (None, 'unknown'):
            self.assertEqual(export_json._steady_band(68, prev), 'warn')


if __name__ == '__main__':
    unittest.main()
