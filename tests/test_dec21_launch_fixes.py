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


class BlockedSourceTests(unittest.TestCase):
    def test_domain_and_publisher_blocked(self):
        import db
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE articles_raw (article_id INTEGER, link TEXT, publisher_name TEXT)")
        conn.executemany("INSERT INTO articles_raw VALUES (?,?,?)", [
            (1, "https://clb.org.hk/en/business/Hang-Seng-tumbles", "China Labour Bulletin"),
            (2, "https://finance.biggo.com/news/abc", "BigGo Finance"),
            (3, "https://news.google.com/rss/articles/CBM123", "Traders Union"),   # 미해소 링크 → 발행사명으로
            (4, "https://www.scmp.com/business/article/1", "SCMP"),
            (5, "https://www.reuters.com/markets/notbiggo.com-story/", "Reuters"),  # 경로에 도메인 문자열만 있음
        ])
        sql = f"SELECT article_id FROM articles_raw a WHERE 1=1{db.blocked_source_sql('a')}{db.blocked_publisher_sql('a')}"
        self.assertEqual([r[0] for r in conn.execute(sql)], [4, 5])


class HeadlineCodesTests(unittest.TestCase):
    def test_wrong_source_country_falls_back_to_global(self):
        import kb_network as K
        self.assertEqual(K.headline_codes(["ID"], "Malaysian banks cap digital payments at RM10,000",
                                          "말레이시아 은행, 디지털 결제 1만 링깃 한도"), ["GLOBAL"])
        self.assertEqual(K.headline_codes(["US"], "ECB raises interest rates again amid Iran war energy inflation",
                                          "ECB, 이란 전쟁發 에너지 인플레이션에 올해 세 번째 금리 인상"), ["GLOBAL"])

    def test_country_named_only_in_korean_or_by_shorthand_is_kept(self):
        import kb_network as K
        self.assertEqual(K.headline_codes(["IN"], "Retail inflation hits 25-month high of 6.2%",
                                          "인도 11월 소매물가 6.17%…25개월 만의 최고"), ["IN"])
        self.assertEqual(K.headline_codes(["CN"], "Tariff truce extended", "미중 관세 휴전 연장"), ["CN"])
        self.assertEqual(K.headline_codes(["ID"], "Indonesia", "인도네시아 금리 인상"), ["ID"])
        self.assertEqual(K.headline_codes(["IN"], "x", "인도네시아 금리 인상"), ["GLOBAL"])   # 인도 ≠ 인도네시아


class DropRepeatsTests(unittest.TestCase):
    def test_yesterday_rehash_and_same_day_duplicates_dropped(self):
        import briefing
        prev = [{"headline_en": "BOJ raises key rate to 1.5% in third hike this year", "source_article_ids": [1]}]
        items = [
            {"headline_en": "Bank of Japan raises policy rate to 1.5%, third hike this year", "source_article_ids": [5]},
            {"headline_en": "RBI minutes show 5-1 vote favouring 50bp hike", "source_article_ids": [6]},
            {"headline_en": "Rupee slides after RBI minutes", "source_article_ids": [6]},          # 같은 근거 기사
            {"headline_en": "Singapore adds export curbs on chips", "source_article_ids": [7]},
        ]
        out = briefing._drop_repeats(items, prev)
        self.assertEqual([it["source_article_ids"] for it in out], [[6], [7]])

    def test_new_development_kept(self):
        import briefing
        prev = [{"headline_en": "Bank of Japan policy meeting opens; rate hike in focus", "source_article_ids": [1]}]
        items = [{"headline_en": "BOJ raises key rate to 1.5%, highest in 31 years", "source_article_ids": [2]}]
        self.assertEqual(len(briefing._drop_repeats(items, prev)), 1)


class ThinSourceTests(unittest.TestCase):
    def test_source_body_len_ignores_html_and_title(self):
        title = "Trump suggests he wants to try again to fire Fed's Cook - Politico"
        summary = '<a href="https://x">Trump suggests he wants to try again to fire Fed&#39;s Cook</a>&nbsp;<font>Politico</font>'
        self.assertLess(tq.source_body_len(title, summary, 0), 30)
        self.assertEqual(tq.source_body_len(title, summary, 2400), 2400)

    def test_first_sentence(self):
        self.assertEqual(tq.first_sentence("트럼프가 쿡 이사 해임을 시사했다. 시장은 이를 신호로 받아들일 수 있다."),
                         "트럼프가 쿡 이사 해임을 시사했다.")
        self.assertEqual(tq.first_sentence("The U.S. Treasury acted. More follows."), "The U.S. Treasury acted.")

    def test_policy_strips_thin_cards_unless_sibling_has_body(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE articles_raw (article_id INTEGER, link TEXT, title TEXT, summary TEXT, "
                     "full_text TEXT, duplicate_of INTEGER)")
        conn.executemany("INSERT INTO articles_raw VALUES (?,?,?,?,?,?)", [
            (1, "https://a/1", "Headline only", "Headline only", None, None),
            (2, "https://a/2", "Paywalled rep", "Paywalled rep", None, None),
            (3, "https://b/3", "Sibling", "", "본문 " * 200, 2),             # 형제 기사에 본문 있음
        ])
        payload = {"articles": [
            {"u": "https://a/1", "q": "첫 문장이다. 지어낸 해석이다.", "q_en": "First. Made up.",
             "expanded_summary": "긴 요약", "expanded_summary_en": "long"},
            {"u": "https://a/2", "q": "첫 문장이다. 둘째 문장이다.", "expanded_summary": "다출처 종합",
             "expanded_summary_en": "multi-source"},
        ]}
        export_json._apply_thin_source_policy(conn, payload)
        a, b = payload["articles"]
        self.assertEqual((a["q"], a["q_en"], a["expanded_summary"], a["expanded_summary_en"]),
                         ("첫 문장이다.", "First.", "", ""))
        self.assertEqual((b["q"], b["expanded_summary"]), ("첫 문장이다. 둘째 문장이다.", "다출처 종합"))


class SameEventAndPresenceTests(unittest.TestCase):
    class _Provider:
        def __init__(self, data): self.data, self.calls = data, 0
        def complete_json(self, system, user, max_tokens=0):
            self.calls += 1
            return self.data

    def test_same_event_groups_keep_first(self):
        import briefing
        items = [{"headline_en": "US sanctions two Indian firms over Iran oil", "source_article_ids": [1]},
                 {"headline_en": "Japan exports rise", "source_article_ids": [2]},
                 {"headline_en": "US sanctions firms in China, India, UAE over Iranian oil", "source_article_ids": [3]}]
        rows = [{"article_id": i, "summary_en": "s"} for i in (1, 2, 3)]
        out = briefing._merge_same_events(self._Provider({"same_event_groups": [[3, 1]]}), items, rows)
        self.assertEqual([it["source_article_ids"] for it in out], [[1], [2]])

    def test_invalid_response_keeps_items(self):
        import briefing
        items = [{"headline_en": "a", "source_article_ids": [1]}, {"headline_en": "b", "source_article_ids": [2]}]
        rows = [{"article_id": 1, "summary_en": ""}, {"article_id": 2, "summary_en": ""}]
        self.assertEqual(len(briefing._merge_same_events(self._Provider({}), items, rows)), 2)
        self.assertEqual(len(briefing._merge_same_events(self._Provider({"same_event_groups": [["x", 9]]}), items, rows)), 2)

    def test_non_presence_only_item_dropped(self):
        import briefing
        rows = [{"article_id": 7, "title": "Canada's Alberta province says cyberattack may affect 350,000 people",
                 "title_ko": "", "summary_ko": "", "summary_en": "", "cc": "SG", "subject_cc": "CA"}]
        out = briefing._validate_highlight_sources([
            {"headline_ko": "캐나다 앨버타주 사이버공격", "headline_en": "Alberta cyberattack hits 350,000",
             "country_codes": ["CA"], "source_article_ids": [7]}], rows, 10)
        self.assertEqual(out, [])


class QualityKpiTests(unittest.TestCase):
    def test_compute_from_archive(self):
        import json, tempfile, pathlib
        import quality_kpi
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE media_sources(source_id INTEGER, media_name TEXT, primary_country_code TEXT);
            INSERT INTO media_sources VALUES (1, 'SCMP', 'HK'), (2, '거점국 주제확장', 'GLOBAL');
            CREATE TABLE articles_raw(article_id INTEGER, source_id INTEGER, link TEXT, title TEXT, summary TEXT,
                full_text TEXT, duplicate_of INTEGER, ai_score INTEGER, published_at TEXT, publisher_name TEXT);
            INSERT INTO articles_raw VALUES
              (1, 1, 'https://scmp.com/1', 'HK stocks', '', 'body ' || printf('%.400c', 'x'), NULL, 70, '2026-12-20', 'SCMP'),
              (2, 2, 'https://finance.biggo.com/2', 'HK IPO', 'HK IPO', NULL, NULL, 68, '2026-12-20', 'BigGo Finance');
        """)
        with tempfile.TemporaryDirectory() as tmp:
            arch = pathlib.Path(tmp)
            for day, hl in (("2026-12-20", "BOJ raises key rate to 1.5%"), ("2026-12-21", "BOJ raises key rate to 1.5% again")):
                (arch / day).mkdir()
                (arch / day / "countries.json").write_text(json.dumps({"content_date": "2026-12-20", "countries": [
                    {"cc": "HK", "signal": "go", "brief": {"status": "current"}, "articles": [
                        {"u": "https://scmp.com/1", "q": "홍콩 증시가 올랐다.", "expanded_summary": ""},
                        {"u": "https://finance.biggo.com/2", "q": "원문은 제목만 확인되어 세부 내용은 확인되지 않는다.",
                         "expanded_summary": ""}]}]}), encoding="utf-8")
                (arch / day / "pulse.json").write_text(json.dumps({"content_date": "2026-12-20", "daily_highlights": [
                    {"headline_en": hl, "headline_ko": "일본은행 인상", "country_codes": ["JP"],
                     "source_article_ids": [1], "source_articles": []}]}), encoding="utf-8")
            k = quality_kpi.compute(conn, "2026-12-21", archive=arch)
        self.assertEqual((k["cards"], k["card_body_pct"], k["active_body_pct"]), (2, 50.0, 50.0))
        self.assertEqual((k["top_repeat_pct"], k["blocked_shown"], k["meta_cards"]), (100.0, 1, 1))
        self.assertEqual((k["uncurated_pct"], k["top_flag_mismatch"], k["signal_changes"]), (50.0, 0, 0))


class HighlightCountryCapTests(unittest.TestCase):
    def _it(self, cc, name):
        return {"country_codes": [cc], "headline_ko": name}

    def test_select_does_not_overfill_one_country_when_min_count_met(self):
        import briefing
        items = [self._it("IN", f"in{i}") for i in range(6)] + [self._it(c, c) for c in ("ID", "JP", "CN", "SG", "US")]
        out = briefing._select_highlights(items, 10, 2, 0, 3)
        names = [i["headline_ko"] for i in out]
        self.assertEqual(sum(n.startswith("in") for n in names), 3)   # 1차 2건 + 채우기 1건까지만
        self.assertEqual(len(out), 8)                                   # 10건을 억지로 채우지 않음

    def test_select_fills_past_cap_only_to_min_count(self):
        import briefing
        items = [self._it("IN", f"in{i}") for i in range(8)] + [self._it("ID", "id0")]
        out = briefing._select_highlights(items, 10, 2, 0, 3)
        self.assertEqual(len(out), 8)

    def test_export_cap_on_stored_items(self):
        items = [self._it(c, n) for c, n in [("IN", "a"), ("IN", "b"), ("GLOBAL", "c"), ("US", "d"), ("ID", "e"),
                                              ("ID", "f"), ("CN", "g"), ("JP", "h"), ("IN", "i"), ("IN", "j")]]
        out = export_json.cap_highlight_countries(items)
        self.assertEqual([i["headline_ko"] for i in out], ["a", "b", "c", "d", "e", "f", "g", "h", "i"])


if __name__ == "__main__":
    unittest.main()
