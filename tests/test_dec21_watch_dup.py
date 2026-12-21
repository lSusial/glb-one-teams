"""12/21 TH 국가탭 같은 카드 2회 노출 — 사회 예외 경로로 이미 나간 기사를 관심 기사로 또 붙이던 문제."""
import sqlite3
import unittest
from datetime import date
from pathlib import Path

import config
import export_json as E


class WatchDuplicateTests(unittest.TestCase):
    def setUp(self):
        c = sqlite3.connect(':memory:')
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        c.executescript((Path(__file__).parents[1] / 'schema.sql').read_text())
        E._ensure_ai_columns(c)
        c.execute("INSERT INTO media_sources(source_id,media_name,primary_country_code,language,tier) "
                  "VALUES(1,'Bangkok Post','TH','en',1)")
        c.execute("INSERT INTO media_source_feeds(feed_id,source_id,feed_url,feed_section) VALUES(1,1,'https://x/rss','main')")
        today = date.today().isoformat()
        rows = [
            # 사회 토픽 53점 → 사회 예외 경로(SOCIETY_ACTIVE_FLOOR=45)로 이미 노출되는 기사
            (1, 'BBL sees gradual SME lending uptick - Bangkok Post', 'ECONOMY,SOCIETY', 53),
            # 관심 기사(45~54점) 후보
            (2, 'Bangkok Bank sees FDI driving 2027 growth', 'ECONOMY', 49),
        ]
        for aid, title, topics, score in rows:
            c.execute("""INSERT INTO articles_raw(article_id,source_id,feed_id,title,title_en,title_ko,summary_en,summary_ko,
                         link,content_hash,published_at,ai_score,topics,primary_country,full_text)
                         VALUES(?,1,1,?,?,?,?,?,?,?,?,?,?,'TH',?)""",
                      (aid, title, title, f'제목{aid}', f'{title}.', f'요약{aid}.', f'https://x/{aid}',
                       f'h{aid}', today, score, topics, 'Body text. ' * 40))
        c.commit()
        self.c = c

    def test_society_article_is_not_added_again_as_watch(self):
        self.assertEqual(E.country_watch_candidate_ids(self.c).get('TH'), [2])
        data = E.export_countries(self.c, write=False)
        th = next(x for x in data['countries'] if x['cc'] == 'TH')
        ids = [a['article_id'] for a in th['articles']]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(sorted(ids), [1, 2])
        self.assertLessEqual(len(ids), config.COUNTRY_WATCH_MAX)


if __name__ == '__main__':
    unittest.main()
