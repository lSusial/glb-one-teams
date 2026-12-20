"""공개 전 빠른 수정(2026-12-21): 요약 메타 문장 제거·지수 직전 종가·회고 기사 제외."""
import sqlite3
import unittest

import export_json
import indicators
import text_quality as tq


class StripMetaTests(unittest.TestCase):
    def test_removes_korean_meta_keeps_facts(self):
        text = ("영란은행이 기준금리를 4%로 동결했다. 시장은 인하를 예상했다.\n\n"
                "이 자료는 제목과 짧은 요약문만 확인되므로, 동결 결정의 구체적 배경과 표결 내용은 확인하지 못했다.")
        self.assertEqual(tq.strip_meta_sentences(text), "영란은행이 기준금리를 4%로 동결했다. 시장은 인하를 예상했다.")

    def test_keeps_news_facts_with_unconfirmed_wording(self):
        text = "AJ Bell은 어떤 고객 정보가 접근됐는지 밝히지 않았으며, 다른 사건과의 연관성은 확인되지 않았다."
        self.assertEqual(tq.strip_meta_sentences(text), text)

    def test_removes_english_meta(self):
        text = ("Japanese firms issued a record $160.4 billion in foreign-currency bonds. "
                "The source material is limited to the headline, so further details are not available.")
        self.assertEqual(tq.strip_meta_sentences(text),
                         "Japanese firms issued a record $160.4 billion in foreign-currency bonds.")

    def test_abbreviation_not_split(self):
        text = "The U.S. Treasury sanctioned five firms. The full text is behind a paywall and details are not available."
        self.assertEqual(tq.strip_meta_sentences(text), "The U.S. Treasury sanctioned five firms.")

    def test_payload_clears_both_long_summaries_when_one_empties(self):
        node = {"articles": [{
            "q": "원문에는 하락 폭이 명시되어 있지 않아 낙폭 규모는 확인되지 않는다.",   # 전부 메타 → 카드는 원문 유지
            "q_en": "Stocks fell. The source provides no further details.",
            "expanded_summary": "원문은 헤드라인만 확인되며 세부 사항은 확인되지 않는다.",
            "expanded_summary_en": "Stocks fell sharply on Friday.",
        }]}
        tq.clean_meta_in_payload(node)
        a = node["articles"][0]
        self.assertEqual(a["q"], "원문에는 하락 폭이 명시되어 있지 않아 낙폭 규모는 확인되지 않는다.")
        self.assertEqual(a["q_en"], "Stocks fell.")
        self.assertEqual((a["expanded_summary"], a["expanded_summary_en"]), ("", ""))


class ClosePairTests(unittest.TestCase):
    def test_previous_trading_day(self):
        self.assertEqual(indicators._close_pair([100.0, 101.5, 103.0]), (103.0, 101.5))

    def test_single_row(self):
        self.assertEqual(indicators._close_pair([7.0]), (7.0, None))

    def test_empty_raises(self):
        with self.assertRaises(ValueError):
            indicators._close_pair([])

    def test_commercial_bank_rate_is_not_policy_rate(self):
        self.assertIsNone(indicators._title_rate(
            "JP", "BOJ rate hike lifts Japanese megabank deposit rates to 0.6%, highest since 1992"))
        self.assertEqual(indicators._title_rate("JP", "Bank of Japan raises policy rate to 1.5%, a 31-year high"), 1.5)


class HistoryTitleExclusionTests(unittest.TestCase):
    def test_today_in_history_excluded(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE articles_raw (title TEXT, link TEXT)")
        conn.executemany("INSERT INTO articles_raw VALUES (?, ?)", [
            ("Today in Canada's Political History: November 26, 2012, Mark Carney named Governor", "https://x/1"),
            ("On This Day: Bank of England founded", "https://x/2"),
            ("Bank of Japan raises rates to 1.5%", "https://x/3"),
        ])
        rows = conn.execute(f"SELECT a.title FROM articles_raw a WHERE 1=1{export_json._ARCHIVE_LINK_EXCL}").fetchall()
        self.assertEqual([r[0] for r in rows], ["Bank of Japan raises rates to 1.5%"])


class CountrySignalWindowTests(unittest.TestCase):
    """신호 색깔 = 최근 7일 ACTIVE 기사, 5건 미만이면 unknown. 말풍선 문구는 전일+당일 기사."""
    def _conn(self, rows):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE media_sources(source_id INTEGER, language TEXT, primary_country_code TEXT)")
        conn.execute("INSERT INTO media_sources VALUES (1, 'en', 'SG'), (2, 'en', 'LA')")
        conn.execute("""CREATE TABLE articles_raw(article_id INTEGER, source_id INTEGER, ai_score INTEGER, title TEXT,
                        title_ko TEXT, title_en TEXT, topics TEXT, event_type TEXT, summary_en TEXT,
                        duplicate_of INTEGER, primary_country TEXT, published_at TEXT)""")
        conn.executemany("INSERT INTO articles_raw VALUES (?,?,?,?,?,?,'',?,'',NULL,'',?)", rows)
        return conn

    def _signals(self, conn):
        from unittest import mock
        with mock.patch.object(export_json, "_country_indicators", return_value={}), \
             mock.patch.object(export_json.kb_network, "route_country", side_effect=lambda cc, _t: cc):
            return {s["cc"]: s for s in export_json._compute_country_signals(conn, days=1)}

    def test_one_sanction_among_two_today_is_not_risk_when_week_is_calm(self):
        rows = [(i, 1, 60, f"SG news {i}", f"싱가포르 기사 {i}", "", "", f"2026-12-{14 + i:02d}") for i in range(1, 5)]
        rows += [(5, 1, 70, "US adds Singapore firms to Entity List", "美 수출통제, 싱가포르 기업 추가", "", "SANCTION", "2026-12-20"),
                 (6, 1, 60, "DBS shares", "DBS 주가", "", "", "2026-12-19")]
        s = self._signals(self._conn(rows))
        self.assertEqual(s["SG"]["state"], "go")                  # 7일 6건 중 제재 1건
        self.assertEqual(s["SG"]["keyword"], "美 수출통제, 싱가포르…")   # 말풍선은 오늘 최고점 기사

    def test_fewer_than_five_week_articles_is_unknown(self):
        rows = [(1, 2, 66, "US sanctions Laos ISP", "미, 라오스 ISP 제재", "", "SANCTION", "2026-12-20"),
                (2, 2, 60, "Laos inflation", "라오스 물가", "", "", "2026-12-18")]
        s = self._signals(self._conn(rows))
        self.assertEqual(s["LA"]["state"], "unknown")


if __name__ == "__main__":
    unittest.main()
