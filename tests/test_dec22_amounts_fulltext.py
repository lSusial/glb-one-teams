"""12/22 점검 — 원화 1,000배 오역, 금액 환산을 코드로, 한 문장 번역 덧붙임, 본문 한도, 홈 핵심 반복·영문 오류."""
import json
import os
import sqlite3
import sys
import unittest
from datetime import date, timedelta
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import briefing
import fulltext
import llm_ranker
import llm_translate
import numeric_guard as N
import semantic_check
import text_quality as T

SHINHAN_EN = 'Shinhan Bank Vietnam was hit by an embezzlement case totaling 238 million won ($179,000).'


class FakeProvider:
    model_id = 'test:model'

    def __init__(self, response=None):
        self.response = response
        self.users = []

    def complete_json(self, system, user, **kw):
        self.users.append(user)
        return self.response

    def complete_json_batch(self, requests):
        self.users.extend(r[2] for r in requests)
        return {r[0]: self.response for r in requests}


class WonGuardTests(unittest.TestCase):
    def test_won_scale_error_is_caught(self):
        self.assertTrue(N.amount_mismatch(SHINHAN_EN, '2380억원(179,000달러) 규모의 횡령'))
        self.assertFalse(N.amount_mismatch(SHINHAN_EN, '2억 3,800만원(17만 9,000달러) 규모의 횡령'))

    def test_won_words_that_are_not_money(self):
        self.assertNotIn('KRW', N.fx_values('원전 3기, ASEAN-5 원년 회원국, 5만 원금'))

    def test_title_shapes_that_slipped_through(self):
        self.assertTrue(N.amount_mismatch('BB buys $4.32b from banks', '방글라데시중앙은행 달러 432억 매입'))
        self.assertTrue(N.amount_mismatch('ED probes ₹600-crore Yes Bank loan deal', '예스뱅크 ED 조사, 6억 대출 거래'))
        self.assertTrue(N.amount_mismatch('MSEDCL plans ₹10,000 crore IPO', 'MSEDCL 1조원 IPO 추진'))
        self.assertFalse(N.amount_mismatch('ED probes ₹600-crore Yes Bank loan deal', '예스뱅크 ED 조사, 60억 루피 대출'))


class AmountsToKoreanTests(unittest.TestCase):
    def test_code_converts_scale(self):
        for src, want in (
                ('총 238 million won($179,000) 규모', '총 2억 3,800만 원($179,000) 규모'),
                ('대가로 $41 bn의 비용', '대가로 410억 달러의 비용'),
                ('₹92.54 crore 규모', '9억 2,540만 루피 규모'),
                ('약 $631 billion으로', '약 6,310억 달러로'),
                ('Rp 7.22 trillion이었고', '7조 2,200억 루피아였고'),
                ('HK$407.8 billion(US$52 billion)을 기록', '4,078억 홍콩달러(520억 달러)를 기록'),
                ('$623–625 billion을', '6,230억 달러~6,250억 달러를'),
                ('46.3 billion yen', '463억 엔'),
                ('신주 900 crore 루피를', '신주 90억 루피를'),
                ('시총 $4B를 넘어', '시총 40억 달러를 넘어')):
            self.assertEqual(N.amounts_to_korean(src), want)

    def test_unclear_amounts_are_left_alone(self):
        for s in ('5 to 8 billion won', '주당 £39.77($50.79)', 'from 2025 to 44.4 trillion won', '약 5.6 crore 가구',
                  '$1.23456 million', '60조 달러', ''):
            self.assertEqual(N.amounts_to_korean(s), s)

    def test_converted_text_still_passes_the_guard(self):
        for en in (SHINHAN_EN, 'Exports hit $623–625 billion', 'IPO raised Rp175.5 billion', 'cap at ₹5 lakh'):
            self.assertFalse(N.amount_mismatch(en, N.amounts_to_korean(en)))

    def test_localize_touches_only_korean_strings(self):
        node = {'q': '대가로 $41 bn의 비용', 'q_en': 'cost of $41 bn', 't': 'India pays $41 bn',
                'issues': ['발견 후 two개월 이상'], 'n': 3}
        out = T.localize_korean(node)
        self.assertEqual(out['q'], '대가로 410억 달러의 비용')
        self.assertEqual((out['q_en'], out['t'], out['n']), ('cost of $41 bn', 'India pays $41 bn', 3))
        self.assertEqual(out['issues'], ['발견 후 2개월 이상'])


class TranslationPaddingTests(unittest.TestCase):
    def test_one_sentence_english_with_two_korean_sentences_is_padded(self):
        en = 'The US Senate passed chip export controls targeting China.'
        self.assertTrue(T.padded_translation(en, '미 상원이 수출통제 법안을 통과시켰다. 확보가 더 어려워질 전망이다.'))
        self.assertFalse(T.padded_translation(en, '미 상원이 수출통제 법안을 통과시켰다.'))
        self.assertFalse(T.padded_translation(en + ' The House votes next.', '통과시켰다. 하원이 표결한다.'))

    def test_translate_repairs_wrong_won_and_padding(self):
        db = sqlite3.connect(':memory:')
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.executescript('''
            CREATE TABLE media_sources(source_id INTEGER PRIMARY KEY, primary_country_code TEXT, tier INTEGER, media_name TEXT);
            INSERT INTO media_sources VALUES(1,'VN',1,'News');
            CREATE TABLE articles_raw(article_id INTEGER PRIMARY KEY, source_id INTEGER, title TEXT, title_en TEXT,
                title_ko TEXT, summary_en TEXT, summary_ko TEXT, duplicate_of INTEGER, ai_score INTEGER, topics TEXT,
                published_at TEXT, link TEXT);''')
        today = date.today().isoformat()
        db.execute('INSERT INTO articles_raw VALUES(1,1,?,?,?,?,?,NULL,60,NULL,?,?)',
                   ('Shinhan case', 'Shinhan Bank Vietnam embezzlement', '신한은행 횡령', SHINHAN_EN,
                    '2380억원(179,000달러) 규모의 횡령이 발생했다.', today, 'https://x/1'))
        p = FakeProvider({'title_ko': '신한은행 횡령',
                          'summary': '신한은행 베트남에서 2억 3,800만 원($179,000) 규모 횡령이 발생했다. 우려가 커질 전망이다.'})
        with patch.object(llm_translate, '_long_window_visible_ids', return_value=set()), \
                patch('export_json.country_watch_candidate_ids', return_value={}):
            llm_translate.run_translate(db, p)
        self.assertEqual(db.execute('SELECT summary_ko FROM articles_raw').fetchone()[0],
                         '신한은행 베트남에서 2억 3,800만 원($179,000) 규모 횡령이 발생했다.')
        self.assertIn('2억 3,800만 원', p.users[0])   # 환산은 코드가 해서 넘긴다


class FulltextBudgetTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript('''
            CREATE TABLE media_sources(source_id INTEGER PRIMARY KEY, primary_country_code TEXT, tier INTEGER, media_name TEXT);
            INSERT INTO media_sources VALUES(1,'US',1,'News');
            CREATE TABLE articles_raw(article_id INTEGER PRIMARY KEY, source_id INTEGER, title TEXT, link TEXT,
                publisher_name TEXT, full_text TEXT, duplicate_of INTEGER, published_at TEXT, llm_prefilter TEXT,
                ai_score INTEGER, filter_score INTEGER, fulltext_status TEXT, fulltext_attempted_at TEXT,
                fulltext_failure_reason TEXT);''')

    def add(self, aid, link, pub=None, score=None, fs=5, status=None, reason=None):
        self.db.execute("INSERT INTO articles_raw VALUES(?,1,'t',?,?,NULL,NULL,?,'keep',?,?,?,"
                        "CASE WHEN ? IS NULL THEN NULL ELSE datetime('now','-5 days') END,?)",
                        (aid, link, pub, date.today().isoformat(), score, fs, status, status, reason))

    def run_targets(self, **kw):
        got = []
        with patch.object(fulltext, 'decode_serial', side_effect=lambda pairs, failed=None: {}), \
                patch.object(fulltext, '_extract', side_effect=lambda u: (got.append(u), ('Body ' * 50, None))[1]):
            stats = fulltext.run_fulltext(self.db, **kw)
        return got, stats

    def test_first_pass_skips_already_scored_articles(self):
        self.add(1, 'https://a.com/old', score=60, fs=9)
        self.add(2, 'https://a.com/new', fs=3)
        got, _ = self.run_targets(limit=1, unscored_only=True)
        self.assertEqual(got, ['https://a.com/new'])

    def test_publisher_that_never_yields_a_body_is_skipped_before_decoding(self):
        for i in range(10, 18):
            self.add(i, f'https://www.reuters.com/{i}', pub='Reuters', status='extract_failed', reason='http_403')
        self.db.execute("UPDATE articles_raw SET fulltext_attempted_at=datetime('now','-1 days')")
        self.add(1, 'https://news.google.com/rss/1', pub='Reuters')
        self.add(2, 'https://news.google.com/rss/2', pub='Khaosod')
        self.assertEqual(fulltext._dead_publisher_ids(self.db, [1, 2]), {1})

    def test_reversed_paragraphs_are_dropped(self):
        rev = 'ehT gnitareneg rewop fo eht tnemeerga dna eht noiger ni soaL'
        self.assertEqual(T.drop_reversed_lines(f'Readable first line of the story.\n{rev}'),
                         'Readable first line of the story.')

    def test_reversed_line_with_one_common_marker_is_dropped(self):
        # article_id=510351 실제 줄 — 기존 표지어는 'dna' 하나뿐이라 안 걸렸다(2026-12-22).
        rev = '.snoitidnoc rehtaew no sdneped tuptuo esuaceb etautculf nac noitareneg rewop dniw dna raloS'
        self.assertEqual(T.drop_reversed_lines(f'Readable first line of the story.\n{rev}'),
                         'Readable first line of the story.')

    def test_forward_line_with_short_words_is_kept(self):
        text = 'Readable first line.\nIt is said the bank can lend as it has been told by the regulator.'
        self.assertEqual(T.drop_reversed_lines(text), text)


class PublishedWeekdayTests(unittest.TestCase):
    def test_weekday_is_given(self):
        self.assertIn('2026-12-20 (일요일)', llm_ranker._published_line({'published_at': '2026-12-20T00:58:57+00:00'}))
        self.assertEqual(llm_ranker._published_line({'published_at': None}), '')


class HighlightAccuracyTests(unittest.TestCase):
    SRC = ('Trump cited a $90 billion U.S. trade deficit with South Korea at a summit. '
           'Census data showed the goods deficit at $81.7 billion for January through October.')

    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE articles_raw(article_id INTEGER PRIMARY KEY, title_ko TEXT, title_en TEXT, '
                        'summary_ko TEXT, summary_en TEXT, expanded_summary TEXT, expanded_summary_en TEXT)')
        self.db.execute('INSERT INTO articles_raw(article_id, summary_en) VALUES(1, ?)', (self.SRC,))
        self.item = {'headline_en': 'Trump cites $81.7 billion trade deficit at summit',
                     'headline_ko': '트럼프, 정상회담서 무역적자 900억 달러 언급', 'source_article_ids': [1]}

    def test_wrong_english_is_fixed_and_right_korean_kept(self):
        p = FakeProvider({'results': [{'id': 'h0', 'ok': False, 'error_type': 'number', 'issue': 'EN misstates SRC',
                                       'fixed_en': 'Trump cites $90 billion trade deficit at summit',
                                       'fixed_ko': '트럼프, 정상회담서 무역적자 900억 달러 언급'}]})
        kept = briefing._verify_highlights_ko(self.db, p, [self.item])
        self.assertIn('SRC: Trump cited a $90 billion', p.users[0])
        self.assertEqual(kept[0]['headline_en'], 'Trump cites $90 billion trade deficit at summit')
        self.assertEqual(kept[0]['headline_ko'], '트럼프, 정상회담서 무역적자 900억 달러 언급')

    def test_headline_whose_languages_disagree_on_amount_is_dropped(self):
        p = FakeProvider({'results': [{'id': 'h0', 'ok': True}]})
        self.assertEqual(briefing._verify_highlights_ko(self.db, p, [self.item]), [])

    def test_fixed_en_not_supported_by_source_is_ignored(self):
        p = FakeProvider({'results': [{'id': 'a', 'ok': False, 'error_type': 'number', 'issue': 'x',
                                       'fixed_en': 'Trump cites $70 billion deficit', 'fixed_ko': '트럼프 700억 달러 언급'}]})
        r = semantic_check.check_pairs(p, [{'id': 'a', 'en': 'Trump cites $81.7 billion deficit',
                                            'ko': '트럼프 900억 달러 언급', 'src': self.SRC}])
        self.assertIsNone(r['a']['fixed'])
        self.assertIsNone(r['a']['fixed_en'])


class HighlightRepeatTests(unittest.TestCase):
    def test_previous_highlights_cover_three_days(self):
        db = sqlite3.connect(':memory:')
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        briefing.ensure_highlights_table(db)
        d = date(2026, 12, 22)
        for n in (1, 2, 3, 4):
            db.execute('INSERT INTO daily_highlights(date, items) VALUES(?, ?)',
                       ((d - timedelta(days=n)).isoformat(), json.dumps([{'headline_en': f'day-{n}'}])))
        self.assertEqual([p['headline_en'] for p in briefing._previous_highlights(db, d.isoformat())],
                         ['day-1', 'day-2', 'day-3'])

    def test_reworded_repeat_of_previous_day_is_removed(self):
        items = [{'headline_en': 'Indonesia finalizes US trade deal amendment with 18% tariff', 'source_article_ids': [1]},
                 {'headline_en': 'HKMA to issue AI agent guidance', 'source_article_ids': [2]}]
        prev = [{'headline_en': 'Indonesia and US agree 18% cap on additional import tariffs'}]
        p = FakeProvider({'same_event_groups': [], 'repeats': [1]})
        out = briefing._merge_same_events(p, items, [], prev)
        self.assertEqual([i['source_article_ids'] for i in out], [[2]])
        self.assertIn('PREVIOUS:', p.users[0])
        # 이전 목록이 없으면 repeats는 무시한다
        self.assertEqual(len(briefing._merge_same_events(FakeProvider({'repeats': [1]}), items, [])), 2)

    def test_repeat_removal_keeps_the_minimum_count(self):
        items = [{'headline_en': f'story {i}', 'source_article_ids': [i]} for i in range(1, 6)]
        p = FakeProvider({'repeats': [1, 2, 3]})
        out = briefing._merge_same_events(p, items, [], [{'headline_en': 'old'}], floor=4)
        self.assertEqual([i['source_article_ids'][0] for i in out], [1, 2, 4, 5])

    def test_short_list_is_topped_up_from_unused_candidates(self):
        db = sqlite3.connect(':memory:')
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.execute('CREATE TABLE articles_raw(article_id INTEGER PRIMARY KEY)')
        rows = [{'article_id': i, 'title': f'title {i}', 'title_ko': '', 'summary_ko': '', 'summary_en': ''}
                for i in (1, 2)]
        have = {'headline_en': 'Central bank holds rate', 'headline_ko': '중앙은행 금리 동결',
                'country_codes': ['US'], 'source_article_ids': [1]}
        p = FakeProvider({'highlights': [{'headline_en': 'Regulator fines lender', 'headline_ko': '감독당국, 은행에 과태료',
                                          'country_codes': ['GB'], 'source_article_ids': [2]}]})
        user = '상위 기사:\n- [article_id=1] a\n- [article_id=2] b'
        out = briefing._top_up_highlights(db, p, [have], rows, user, [])
        self.assertEqual([i['source_article_ids'] for i in out], [[1], [2]])
        self.assertNotIn('[article_id=1]', p.users[0])

    def test_older_repeats_fill_the_list_but_yesterdays_do_not(self):
        db = sqlite3.connect(':memory:')
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.execute('CREATE TABLE articles_raw(article_id INTEGER PRIMARY KEY)')
        briefing.ensure_highlights_table(db)
        for day, head in (('2026-12-21', 'Indonesia finalizes tariff deal'), ('2026-12-20', 'Bank of Japan raises rate')):
            db.execute('INSERT INTO daily_highlights(date, items) VALUES(?, ?)',
                       (day, json.dumps([{'headline_en': head}])))

        def item(aid, head, cc):
            return {'headline_en': head, 'headline_ko': '제목', 'country_codes': [cc], 'source_article_ids': [aid]}
        have = [item(1, 'Regulator fines lender', 'GB')]
        spare = [item(2, 'Indonesia finalizes tariff deal', 'ID'), item(3, 'Bank of Japan raises rate', 'JP')]
        out = briefing._fill_from_older_repeats(db, FakeProvider({'results': []}), have, spare, '2026-12-22')
        self.assertEqual([i['source_article_ids'] for i in out], [[1], [3]])


if __name__ == '__main__':
    unittest.main()
