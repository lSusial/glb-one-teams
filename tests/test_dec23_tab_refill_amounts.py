"""12/23 — 접은 뒤 탭에 새로 올라온 같은 사건 카드, 한국어 화면에 남은 영어식 금액."""
import os
import sqlite3
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import llm_dedup
import numeric_guard as N


class SeqProvider:
    """호출마다 다음 판정을 돌려준다."""
    def __init__(self, answers):
        self.answers, self.calls = list(answers), 0

    def complete_json(self, system, user, **kw):
        self.calls += 1
        return {'same_event_groups': self.answers.pop(0) if self.answers else []}


class TabRefillTests(unittest.TestCase):
    def test_card_that_moves_up_after_a_fold_is_checked_again(self):
        # HK 탭: 1·2를 접자 3(같은 증권사 해킹, 다른 매체)이 빈자리로 올라왔는데 검사 없이 노출됐다.
        db = sqlite3.connect(':memory:')
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.execute('CREATE TABLE articles_raw(article_id INTEGER PRIMARY KEY, title TEXT, title_en TEXT, '
                   'summary_en TEXT, duplicate_of INTEGER, dup_by_ai INTEGER DEFAULT 0)')
        for i, t in ((1, 'HKEX says Hong Kong brokerage halts trading over cyber incident'),
                     (2, 'Hong Kong probes unauthorized stock trades after brokerage cyber incident'),
                     (3, 'Cyberattacks risk unauthorized trades at Hong Kong brokerage'),
                     (4, 'New World debt rescue wins proxy adviser backing')):
            db.execute('INSERT INTO articles_raw(article_id, title, summary_en) VALUES(?,?,?)', (i, t, t))

        def screen(conn, write=False):
            shown = [r[0] for r in conn.execute(
                'SELECT article_id FROM articles_raw WHERE duplicate_of IS NULL ORDER BY article_id')][:2]
            return {'countries': [{'cc': 'HK', 'articles': [{'article_id': i} for i in shown]}]}

        provider = SeqProvider([[[1, 2]], [[1, 2]], []])
        with patch('export_json.export_countries', side_effect=screen):
            stats = llm_dedup.merge_tab_duplicates(db, provider)
        got = [r[0] for r in db.execute('SELECT duplicate_of FROM articles_raw ORDER BY article_id')]
        self.assertEqual((got, stats['merged']), ([None, 1, 1, None], 2))

    def test_country_without_folds_is_not_asked_again(self):
        db = sqlite3.connect(':memory:')
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.execute('CREATE TABLE articles_raw(article_id INTEGER PRIMARY KEY, title TEXT, title_en TEXT, '
                   'summary_en TEXT, duplicate_of INTEGER, dup_by_ai INTEGER DEFAULT 0)')
        for i in (1, 2):
            db.execute('INSERT INTO articles_raw(article_id, title, summary_en) VALUES(?,?,?)', (i, f't{i}', f't{i}'))
        screen = {'countries': [{'cc': 'SG', 'articles': [{'article_id': 1}, {'article_id': 2}]}]}
        provider = SeqProvider([[]])
        with patch('export_json.export_countries', return_value=screen):
            llm_dedup.merge_tab_duplicates(db, provider)
        self.assertEqual(provider.calls, 1)


class KoreanAmountTests(unittest.TestCase):
    def test_per_unit_amount_is_converted(self):
        # '계약당'의 '~당'을 환율('달러당')로 보고 금액 재확인이 실패해 원래 표기로 되돌아갔다(12/23 ID 브리핑).
        self.assertEqual(N.amounts_to_korean('계약당 Rp 2.5 million의 업로드 수수료'),
                         '계약당 250만 루피아의 업로드 수수료')

    def test_rate_quote_is_still_not_an_amount(self):
        self.assertNotIn('IDR', N.amount_values('달러당 약 1.80만 루피아'))

    def test_indonesian_notation_in_korean_headline(self):
        self.assertEqual(N.amounts_to_korean('DSI, 수출에 건당 Rp 2,5 Juta 부과'), 'DSI, 수출에 건당 250만 루피아 부과')

    def test_taka_crore_is_not_read_as_rupees(self):
        self.assertEqual(N.amounts_to_korean('Tk 1,200 crore 규모의 채권'), '120억 타카 규모의 채권')
        self.assertEqual(N.amounts_to_korean('부실대출은 Tk 1 lakh crore를 넘으며'), '부실대출은 1조 타카를 넘으며')
        self.assertNotIn('INR', N.amount_values('Tk 1,200 crore'))
        self.assertEqual(N.amounts_to_korean('손실과 Tk4,500–4,800 crore의 추가'), '손실과 450억 타카~480억 타카의 추가')

    def test_existing_conversions_unchanged(self):
        self.assertEqual(N.amounts_to_korean('총 238 million won 규모'), '총 2억 3,800만 원 규모')
        self.assertEqual(N.amounts_to_korean('Rs 10,000 crore를 조달'), '1,000억 루피를 조달')


if __name__ == '__main__':
    unittest.main()
