"""A 묶음(2026-12-21) — 영한 의미 대조·옛 사건 차단·제목만 입력 1문장 규칙·검증 건수 기록."""
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import briefing
import check_stats
import config
import llm_ranker
import quality_kpi
import semantic_check


class FakeProvider:
    model_id = 'test:model'

    def __init__(self, response=None, fail=False):
        self.response = response
        self.fail = fail
        self.users = []

    def complete_json(self, system, user, **kw):
        self.users.append(user)
        if self.fail:
            raise RuntimeError('API unavailable')
        return self.response

    def complete_json_batch(self, requests):
        self.users.extend(r[2] for r in requests)
        return {r[0]: self.response for r in requests}


DEFICIT_EN = 'U.S. trade deficit with South Korea widened to $66 billion'


class SemanticCheckTests(unittest.TestCase):
    def test_reversed_actor_is_flagged_and_valid_fix_kept(self):
        p = FakeProvider({'results': [{'id': 'a', 'ok': False, 'error_type': 'actor', 'issue': '주어 반전',
                                       'fixed_ko': '미국의 대한 무역적자 660억 달러로 확대'}]})
        res = semantic_check.check_pairs(p, [{'id': 'a', 'en': DEFICIT_EN,
                                              'ko': '한국의 대미 무역적자 660억 달러로 확대'}])
        self.assertFalse(res['a']['ok'])
        self.assertEqual(res['a']['fixed'], '미국의 대한 무역적자 660억 달러로 확대')

    def test_fix_that_changes_amount_is_rejected(self):
        p = FakeProvider({'results': [{'id': 'a', 'ok': False, 'error_type': 'actor', 'issue': '주어 반전',
                                       'fixed_ko': '미국의 대한 무역적자 6600억 달러로 확대'}]})
        res = semantic_check.check_pairs(p, [{'id': 'a', 'en': DEFICIT_EN, 'ko': '한국의 대미 무역적자'}])
        self.assertIsNone(res['a']['fixed'])

    def test_api_failure_and_unknown_ids_change_nothing(self):
        pairs = [{'id': 'a', 'en': 'x', 'ko': 'y'}]
        self.assertEqual(semantic_check.check_pairs(FakeProvider(fail=True), pairs), {})
        self.assertEqual(semantic_check.check_pairs(
            FakeProvider({'results': [{'id': 'zz', 'ok': False, 'fixed_ko': 'q'}]}), pairs), {})

    def test_flag_without_error_type_or_with_unchanged_fix_counts_as_ok(self):
        # 12/21 첫 실행: "no real error"라고 쓰면서 ok=false, fixed_ko=원문 그대로 3건
        ko = '한국의 대미 무역적자 확대'
        p = FakeProvider({'results': [
            {'id': 'a', 'ok': False, 'error_type': 'actor', 'issue': 'consistent, no real error',
             'fixed_ko': ' 한국의 대미  무역적자 확대'},
            {'id': 'b', 'ok': False, 'issue': 'KO is consistent', 'fixed_ko': '다른 문장'},
        ]})
        res = semantic_check.check_pairs(p, [{'id': 'a', 'en': DEFICIT_EN, 'ko': ko},
                                             {'id': 'b', 'en': DEFICIT_EN, 'ko': ko}])
        self.assertTrue(res['a']['ok'])
        self.assertTrue(res['b']['ok'])

    def test_empty_pairs_make_no_call(self):
        p = FakeProvider({'results': []})
        self.assertEqual(semantic_check.check_pairs(p, [{'id': 'a', 'en': '', 'ko': '번역'}]), {})
        self.assertEqual(p.users, [])


class HighlightVerifyTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.execute('''CREATE TABLE articles_raw(article_id INTEGER PRIMARY KEY, title_ko TEXT,
                           title_en TEXT, summary_ko TEXT, summary_en TEXT,
                           expanded_summary TEXT, expanded_summary_en TEXT)''')
        self.db.execute("INSERT INTO articles_raw VALUES(1,'한국 대미 적자 확대',?,"
                        "'한국의 대미 무역적자가 660억 달러로 늘었다.',?,NULL,NULL)",
                        (DEFICIT_EN, DEFICIT_EN + '.'))
        self.addCleanup(self.db.close)
        self.items = [
            {'headline_ko': '한국의 대미 무역적자 확대', 'headline_en': DEFICIT_EN, 'source_article_ids': [1]},
            {'headline_ko': '일본은행 금리 인상', 'headline_en': 'BOJ raises rates', 'source_article_ids': []},
        ]

    def test_headline_and_source_fields_are_fixed(self):
        p = FakeProvider({'results': [
            {'id': 'h0', 'ok': False, 'error_type': 'actor', 'issue': '주어 반전', 'fixed_ko': '미국의 대한 무역적자 확대'},
            {'id': 'h1', 'ok': True},
            {'id': 's1', 'ok': False, 'error_type': 'actor', 'issue': '주어 반전',
             'fixed_ko': '미국의 대한 무역적자가 660억 달러로 늘었다.'},
        ]})
        kept = briefing._verify_highlights_ko(self.db, p, self.items)
        self.assertEqual([k['headline_ko'] for k in kept], ['미국의 대한 무역적자 확대', '일본은행 금리 인상'])
        self.assertEqual(self.db.execute('SELECT summary_ko FROM articles_raw').fetchone()[0],
                         '미국의 대한 무역적자가 660억 달러로 늘었다.')
        self.assertIn('[s1]', p.users[0])   # 근거 기사 카드 요약도 대조 대상

    def test_wrong_headline_without_valid_fix_is_dropped(self):
        p = FakeProvider({'results': [{'id': 'h0', 'ok': False, 'error_type': 'actor', 'issue': '주어 반전', 'fixed_ko': ''}]})
        kept = briefing._verify_highlights_ko(self.db, p, self.items)
        self.assertEqual([k['headline_en'] for k in kept], ['BOJ raises rates'])

    def test_failed_check_keeps_everything(self):
        kept = briefing._verify_highlights_ko(self.db, FakeProvider(fail=True), self.items)
        self.assertEqual(kept, self.items)


class BriefingVerifyTests(unittest.TestCase):
    def test_wrong_brief_summary_is_fixed_and_rules_rows_skipped(self):
        db = sqlite3.connect(':memory:')
        db.row_factory = sqlite3.Row
        briefing.ensure_table(db)
        today = date.today().isoformat()
        db.execute("INSERT INTO country_briefings(cc, briefing_date, briefing_type, summary, summary_en, "
                   "outlook, outlook_en, model) VALUES('JP', ?, 'daily', '일본은행이 12월 19일 금리를 인상했다.', "
                   "'The BOJ raised rates on Dec. 18.', '추가 인상 전망', 'More hikes seen', 'test:model')", (today,))
        db.execute("INSERT INTO country_briefings(cc, briefing_date, briefing_type, summary, summary_en, model) "
                   "VALUES('LA', ?, 'daily', '기사 부족', 'Not enough news', 'rules:insufficient-evidence')", (today,))
        p = FakeProvider({'results': [{'id': 's:JP', 'ok': False, 'error_type': 'date', 'issue': '날짜 오류',
                                       'fixed_ko': '일본은행이 12월 18일 금리를 인상했다.'}]})
        out = briefing.verify_briefing_ko(db, p, today, 'daily')
        self.assertEqual(out, {'fixed': 1, 'unfixed': 0})
        self.assertEqual(db.execute("SELECT summary FROM country_briefings WHERE cc='JP'").fetchone()[0],
                         '일본은행이 12월 18일 금리를 인상했다.')
        self.assertNotIn('s:LA', p.users[0])


class StaleEventTests(unittest.TestCase):
    def test_stale_rule(self):
        self.assertTrue(llm_ranker._stale_event(2020, '2026-12-16T03:00:00'))
        self.assertTrue(llm_ranker._stale_event(2024, '2026-12-16'))
        self.assertFalse(llm_ranker._stale_event(2025, '2026-01-05'))
        self.assertFalse(llm_ranker._stale_event(None, '2026-12-16'))
        self.assertEqual(llm_ranker._event_year('2020'), 2020)
        self.assertIsNone(llm_ranker._event_year('unknown'))
        self.assertIsNone(llm_ranker._event_year(None))


class RankAccuracyTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            CREATE TABLE media_sources(source_id INTEGER PRIMARY KEY,
                primary_country_code TEXT, tier INTEGER, media_name TEXT);
            INSERT INTO media_sources VALUES(1, 'TH', 1, 'Test News');
            CREATE TABLE articles_raw(article_id INTEGER PRIMARY KEY, source_id INTEGER,
                title TEXT, summary TEXT, full_text TEXT, link TEXT, publisher_name TEXT,
                duplicate_of INTEGER, published_at TEXT, llm_prefilter TEXT,
                ai_score INTEGER, filter_score INTEGER);
        ''')
        pub = date.today().isoformat()
        self.db.executemany(
            "INSERT INTO articles_raw VALUES(?,1,?,?,?,?,NULL,NULL,?,'keep',NULL,?)",
            [(1, 'Thai foreign minister resigns', 'Thai foreign minister resigns', None,
              'https://example.com/1', pub, 10),
             (2, 'Thai central bank holds rate', 'The Bank of Thailand kept its policy rate unchanged '
              'at 1.25% on Wednesday, citing slowing inflation and weak exports. ' * 3,
              'Long full text body. ' * 30, 'https://example.com/2', pub, 9)])
        self.db.commit()
        self.addCleanup(self.db.close)

    @staticmethod
    def response(event_year):
        return {'score_factors': {'directness': 4, 'magnitude': 4, 'urgency': 3, 'novelty': 2},
                'title_ko': '태국 외무장관 사임', 'title_en': 'Thai foreign minister resigns',
                'summary_en': 'Thailand foreign minister resigned.', 'topics': ['GEO'],
                'event_type': [], 'primary_country': 'TH', 'event_year': event_year}

    def test_old_event_is_capped_below_active_and_year_stored(self):
        stats = llm_ranker.run_rank(self.db, provider=FakeProvider(self.response(2020)))
        rows = {r['article_id']: r for r in self.db.execute('SELECT article_id, ai_score, event_year FROM articles_raw')}
        self.assertEqual(stats['stale_capped'], 2)
        self.assertEqual(rows[1]['ai_score'], config.STALE_EVENT_MAX_SCORE)
        self.assertEqual(rows[1]['event_year'], 2020)
        self.assertLess(rows[1]['ai_score'], config.AI_SCORE_ACTIVE_THRESHOLD)

    def test_current_event_keeps_score(self):
        stats = llm_ranker.run_rank(self.db, provider=FakeProvider(self.response(date.today().year)))
        self.assertEqual(stats['stale_capped'], 0)
        self.assertGreater(self.db.execute('SELECT ai_score FROM articles_raw WHERE article_id=1').fetchone()[0],
                           config.STALE_EVENT_MAX_SCORE)

    def test_headline_only_input_gets_one_sentence_rule(self):
        p = FakeProvider(self.response(None))
        stats = llm_ranker.run_rank(self.db, provider=p)
        self.assertEqual(stats['thin_inputs'], 1)
        thin = [u for u in p.users if 'resigns' in u]
        full = [u for u in p.users if 'holds rate' in u]
        self.assertIn('입력이 제목뿐임', thin[0])
        self.assertNotIn('입력이 제목뿐임', full[0])

    def test_schema_asks_for_event_year(self):
        self.assertIn('"event_year"', llm_ranker._system_prompt())
        self.assertIn('"event_year"', llm_ranker._system_prompt_light())


class CheckStatsTests(unittest.TestCase):
    def test_disabled_by_default_and_counts_when_enabled(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(check_stats, 'DIR', Path(tmp)):
            check_stats.bump('ko_fixed', 2, day='2026-12-22')
            self.assertEqual(check_stats.load('2026-12-22'), {})
            with patch.object(check_stats, 'ENABLED', True):
                check_stats.bump('ko_fixed', 2, day='2026-12-22')
                check_stats.bump('ko_fixed', 1, day='2026-12-22')
                check_stats.bump('stale_capped', 0, day='2026-12-22')
            self.assertEqual(check_stats.load('2026-12-22'), {'ko_fixed': 3})

    def test_kpi_table_lists_check_metrics(self):
        keys = [k for k, _l, _x in quality_kpi.METRICS]
        for k in ('ko_fixed', 'ko_unfixed', 'stale_capped', 'thin_inputs'):
            self.assertIn(k, keys)


if __name__ == '__main__':
    unittest.main()
