"""12/22 — MM·LA는 전일+당일 기사가 모자라면 지난 7일 기사로 채운다. 다른 나라는 그대로."""
import sqlite3
import unittest
from datetime import date, timedelta
from pathlib import Path

import export_json as E


class ThinCountryTests(unittest.TestCase):
    def setUp(self):
        c = sqlite3.connect(':memory:')
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        c.executescript((Path(__file__).parents[1] / 'schema.sql').read_text())
        E._ensure_ai_columns(c)
        c.execute("INSERT INTO media_sources(source_id,media_name,primary_country_code,language,tier) "
                  "VALUES(1,'Daily','MM','en',2)")
        c.execute("INSERT INTO media_source_feeds(feed_id,source_id,feed_url,feed_section) VALUES(1,1,'https://x/rss','main')")
        rows = [  # id, country, days ago, score, title
            (1, 'MM', 4, 60, 'Myanmar central bank changes kyat conversion rule'),
            (2, 'MM', 5, 48, 'Yangon banks face Myanmar cash shortage'),
            (3, 'MM', 9, 70, 'Myanmar budget deficit widens sharply'),
            (4, 'KH', 4, 70, 'Cambodia bank lending slows'),
            (5, 'VN', 0, 70, 'Vietnam credit growth accelerates'),
        ]
        for aid, cc, ago, score, title in rows:
            day = (date.today() - timedelta(days=ago)).isoformat()
            c.execute("""INSERT INTO articles_raw(article_id,source_id,feed_id,title,title_en,title_ko,summary_en,summary_ko,
                         link,content_hash,published_at,ai_score,topics,primary_country,full_text)
                         VALUES(?,1,1,?,?,?,?,?,?,?,?,?,'ECONOMY',?,?)""",
                      (aid, title, title, f'제목{aid}', f'{title}.', f'요약{aid}.', f'https://x/{aid}',
                       f'h{aid}', day, score, cc, 'Body text. ' * 40))
        c.commit()
        self.c = c

    def test_thin_country_is_filled_from_last_week_only(self):
        data = E.export_countries(self.c, write=False)
        got = {x['cc']: [a['article_id'] for a in x['articles']] for x in data['countries']}
        self.assertEqual(got['MM'], [1, 2])
        self.assertEqual(got['KH'], [])


if __name__ == '__main__':
    unittest.main()
