import sqlite3
import unittest

import fulltext
import kb_network


class LocalAnchorTests(unittest.TestCase):
    """2026-11-24: 자기 나라 이름을 안 쓰는 현지 기사가 GLOBAL로 빠지던 사례."""

    def test_local_stories_without_country_name(self):
        for cc, title in [
            ("JP", "Over 15,000 register interest in class action after Rakuten Securities breach"),
            ("IN", "IndusInd Bank terminates Sumant Kathpalia's services, invokes clawback provisions"),
            ("IN", "HDFC Bank shares recover 22% in Nov, adds ₹2.38 lakh crore in market value"),
            ("VN", "Dollar hits 4-week peak against dong"),
            ("SG", "DBS opens flagship investment strategy to retail investors"),
            ("ID", "Transaksi UMKM BISA Ekspor Tembus Rp6,6 Triliun"),
        ]:
            self.assertTrue(kb_network.mentions_country(cc, title), (cc, title))

    def test_no_false_anchors(self):
        self.assertFalse(kb_network.mentions_country("VN", "Kim Dong-hyun named KB Securities CEO"))
        self.assertFalse(kb_network.mentions_country("ID", "China's BRI lending to Africa slows"))
        self.assertFalse(kb_network.mentions_country("SG", "Tanker attacked in Strait of Hormuz"))

    def test_global_story_with_local_currency_stays_global(self):
        text = "Dollar hits 4-week peak against dong as US Treasury yields climb"
        self.assertEqual(kb_network.route_country("GLOBAL", text), "GLOBAL")


class DeadHostTests(unittest.TestCase):
    def _conn(self, rows):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE articles_raw (link TEXT, fulltext_status TEXT, "
                     "fulltext_failure_reason TEXT, fulltext_attempted_at TEXT)")
        conn.executemany("INSERT INTO articles_raw VALUES (?, ?, ?, datetime('now', '-1 day'))", rows)
        return conn

    def test_host_with_only_failures_is_dead(self):
        rows = [("https://www.ft.com/a%d" % i, "extract_failed", "http_403") for i in range(8)]
        rows += [("https://www.ft.com/x", "extract_failed", "http_403")]
        rows += [("https://news.example/a%d" % i, "extract_failed", "http_403") for i in range(8)]
        rows += [("https://news.example/ok", "ok", None)]
        rows += [("https://rare.example/a%d" % i, "extract_failed", "http_403") for i in range(3)]
        self.assertEqual(fulltext._dead_hosts(self._conn(rows)), {"www.ft.com"})

    def test_skip_records_do_not_count_as_tries(self):
        rows = [("https://www.ft.com/a%d" % i, "extract_failed", "dead_host") for i in range(20)]
        self.assertEqual(fulltext._dead_hosts(self._conn(rows)), set())


if __name__ == "__main__":
    unittest.main()
