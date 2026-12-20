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


if __name__ == "__main__":
    unittest.main()
