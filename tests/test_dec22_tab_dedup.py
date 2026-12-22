"""12/22 — 국가 탭 같은 사건 카드 2장, 인도식 숫자 표기."""
import os
import sqlite3
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import llm_dedup
import numeric_guard as N


class FakeProvider:
    def __init__(self, groups):
        self.groups = groups

    def complete_json(self, system, user, **kw):
        return {'same_event_groups': self.groups}


class TabDuplicateTests(unittest.TestCase):
    def test_same_incident_is_folded_and_unrelated_card_is_not(self):
        db = sqlite3.connect(':memory:')
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.execute('CREATE TABLE articles_raw(article_id INTEGER PRIMARY KEY, title TEXT, title_en TEXT, '
                   'summary_en TEXT, duplicate_of INTEGER, dup_by_ai INTEGER DEFAULT 0)')
        for i, t in ((1, 'Bank of Maharashtra cyber fraud hits shares'),
                     (2, 'Cyber fraudsters siphon money from Bank of Maharashtra'),
                     (3, 'India signs trade deal with Canada')):
            db.execute('INSERT INTO articles_raw(article_id, title, summary_en) VALUES(?,?,?)', (i, t, t))
        screen = {'countries': [{'cc': 'IN', 'articles': [{'article_id': i} for i in (1, 2, 3)]}]}
        with patch('export_json.export_countries', return_value=screen):
            stats = llm_dedup.merge_tab_duplicates(db, FakeProvider([[1, 2], [1, 3]]))
        got = [r[0] for r in db.execute('SELECT duplicate_of FROM articles_raw ORDER BY article_id')]
        self.assertEqual((got, stats['merged']), ([None, 1, None], 1))


class IndianNumberTests(unittest.TestCase):
    def test_indian_grouping_and_transliterated_units(self):
        self.assertEqual(N.amounts_to_korean('Rs 92,54,71,502가 연루'), '9억 2,547만 1,502 루피가 연루')
        self.assertEqual(N.amounts_to_korean('92크로르 루피 해킹'), '9억 2,000만 루피 해킹')
        self.assertEqual(N.amounts_to_korean('거의 5 trillion rupees를 공급'), '거의 5조 루피를 공급')


if __name__ == '__main__':
    unittest.main()
