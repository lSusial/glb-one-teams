"""12/23 — 미얀마·라오스 현지 경제 기사가 제목 금융 키워드 부재로 키워드 필터에서 떨어지던 문제."""
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import keyword_filter as K


def _db():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.execute('CREATE TABLE media_sources(source_id INTEGER PRIMARY KEY, language TEXT, tier INTEGER, '
               'primary_country_code TEXT)')
    db.execute("CREATE TABLE articles_raw(article_id INTEGER PRIMARY KEY, source_id INTEGER, title TEXT, "
               "summary TEXT, filter_stage INTEGER, filter_decision TEXT DEFAULT 'pending', filter_reason TEXT, "
               "filter_score INTEGER)")
    db.executemany('INSERT INTO media_sources VALUES(?,?,?,?)', [(1, 'en', 2, 'MM'), (2, 'en', 2, 'LA'), (3, 'en', 2, 'TH')])
    return db


class ThinCountryFilterTests(unittest.TestCase):
    def test_local_story_naming_the_country_passes_in_mm_and_la_only(self):
        db = _db()
        self.addCleanup(db.close)
        rows = [(1, 1, 'Another Myanmar Garment Factory Shuts Amid H&M Exit'),
                (2, 2, 'Laos Commissions Nam Ngum 3 Hydropower Plant After Years of Delays'),
                (3, 3, 'Thailand Commissions New Hydropower Plant After Years of Delays'),
                (4, 1, 'Contact - The Irrawaddy'),
                (5, 1, 'South Korea Impeached Its Chief Justice For His Conduct, Not His Rulings')]
        db.executemany('INSERT INTO articles_raw(article_id, source_id, title, summary) VALUES(?,?,?,"")', rows)
        K.run_keyword_filter(db)
        got = {r[0]: r[1] for r in db.execute('SELECT article_id, filter_decision FROM articles_raw')}
        self.assertEqual(got, {1: 'passed', 2: 'passed', 3: 'rejected', 4: 'rejected', 5: 'rejected'})


if __name__ == '__main__':
    unittest.main()
