"""정책금리 표 낡음 감지(indicators.stale_policy_rates) — 2026-12-18 파일럿 피드백(BI-Rate 미반영)."""
import sqlite3
import unittest
from unittest import mock

import indicators


class TitleRateTests(unittest.TestCase):
    def test_decisions(self):
        r = indicators._title_rate
        self.assertEqual(r("ID", "BI Rate Naik Jadi 6,25 Persen, Mengapa Rupiah Masih Tertekan?"), None)  # 물음표=해설
        self.assertEqual(r("ID", "Breaking! BI Naikkan BI Rate jadi 6,25% di Desember 2026"), 6.25)
        self.assertEqual(r("IN", "Bank Nifty jumps 600 points as RBI hikes repo rate 50 bps to 6%"), 6.0)
        self.assertEqual(r("US", "Fed raises rates to 4-4.25%, signals further hikes in 2027"), 4.25)
        self.assertEqual(r("HK", "HKMA raises base rate to 4.50% after Fed hike"), 4.5)

    def test_non_decisions(self):
        r = indicators._title_rate
        self.assertIsNone(r("US", "HKMA Lifts Base Rate to 4.50% in Lockstep With Fed"))          # 주어는 HKMA
        self.assertIsNone(r("GB", "UK Inflation Holds at 3.6% as Bank of England Weighs Next Move"))
        self.assertIsNone(r("GB", "BoE to hike rates to 4.25% on December 17, majority view flips"))
        self.assertIsNone(r("JP", "BOJ set for 3rd rate hike this year to 1.5% amid inflation concerns"))
        self.assertIsNone(r("IN", "RBI rate hike impact: Nifty Bank jumps 1%; Realty, Auto skid up to 2%"))
        self.assertIsNone(r("IN", "RBI hikes repo rate by 50 bps, raises FY27 growth projection to 5.3%"))
        self.assertIsNone(r("ID", "BIG Consensus Insight: Mayoritas Ekonom Proyeksi BI Rate Tetap 5,75%"))


class StaleTableTests(unittest.TestCase):
    def _conn(self, titles):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE articles_raw (title TEXT, title_en TEXT, published_at TEXT)")
        conn.executemany("INSERT INTO articles_raw VALUES (?, '', date('now', ?))", titles)
        return conn

    def test_flags_newer_decision_and_picks_latest_value(self):
        conn = self._conn([
            ("Breaking! Bank Indonesia Kerek BI Rate Jadi 6% pada November 2026", "-20 days"),
            ("BI Rate Naik 25 Bps Jadi 6%, Rupiah Jadi Fokus Stabilitas", "-20 days"),
            ("Breaking! BI Naikkan BI Rate jadi 6,25% di Desember 2026", "-1 days"),
            ("Bank Indonesia raises BI-Rate to 6.25% to defend rupiah", "-1 days"),
        ])
        table = {"ID": {"value": 5.75, "label": "BI-Rate", "as_of": "2026-01-01"}}
        with mock.patch.object(indicators.config, "POLICY_RATES", table):
            out = indicators.stale_policy_rates(conn)
        self.assertEqual([(o["cc"], o["found"]) for o in out], [("ID", 6.25)])

    def test_single_article_or_matching_table_is_quiet(self):
        conn = self._conn([("Breaking! BI Naikkan BI Rate jadi 6,25% di Desember 2026", "-1 days"),
                           ("Bank Indonesia raises BI-Rate to 6.25% to defend rupiah", "-1 days")])
        with mock.patch.object(indicators.config, "POLICY_RATES",
                               {"ID": {"value": 6.25, "label": "BI-Rate", "as_of": "2026-01-01"}}):
            self.assertEqual(indicators.stale_policy_rates(conn), [])
        conn = self._conn([("Breaking! BI Naikkan BI Rate jadi 6,25% di Desember 2026", "-1 days")])
        with mock.patch.object(indicators.config, "POLICY_RATES",
                               {"ID": {"value": 6.00, "label": "BI-Rate", "as_of": "2026-01-01"}}):
            self.assertEqual(indicators.stale_policy_rates(conn), [])


if __name__ == "__main__":
    unittest.main()
