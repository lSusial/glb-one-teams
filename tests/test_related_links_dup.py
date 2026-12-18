"""관련 기사 중복(같은 매체·같은 제목, 주소만 다름) — 2026-12-18 VN 중심환율 모달."""
import unittest

import export_json


class RelatedLinkDupTests(unittest.TestCase):
    def test_same_outlet_same_title_different_url_is_dropped(self):
        a = {"title": "Vietnam's central exchange rate hits record high", "title_ko": "베트남 기준환율 사상 최고",
             "title_en": "Vietnam's central exchange rate hits record high",
             "link": "https://e.vnexpress.net/news/x-5157242.html", "media_name": "VnExpress International"}
        siblings = [
            {"t": "베트남 기준환율 사상 최고", "t_en": "Vietnam's central exchange rate hits record high",
             "u": "https://news.google.com/rss/articles/CBMi...", "src": "VnExpress International"},
            {"t": "베트남 기준환율 사상 최고", "t_en": "Central rate hits record", "u": "https://vnexpress-other",
             "src": "Tuoi Tre"},
        ]
        rl = export_json._related_links(a, None, siblings, [])
        self.assertEqual([x["src"] for x in rl], ["VnExpress International", "Tuoi Tre"])


if __name__ == "__main__":
    unittest.main()
