"""2026-12-17 파일럿 피드백 — 인도네시아 금액 표기·한국어 금액 통화 누락·한자 혼입."""
import unittest

import numeric_guard
import text_quality


class IndonesianAmountTests(unittest.TestCase):
    def test_normalize_indonesian_notation(self):
        n = numeric_guard.normalize_id_amounts
        self.assertEqual(n("Harta Lenyap Rp 2.354 T - detikFinance"), "Harta Lenyap Rp 2,354 trillion - detikFinance")
        self.assertEqual(n("APBN Tekor Rp 464,7 Triliun"), "APBN Tekor Rp 464.7 trillion")
        self.assertEqual(n("Rp7,46 Triliun"), "Rp7.46 trillion")
        self.assertEqual(n("pendapatan Rp2.919 triliun"), "pendapatan Rp2,919 trillion")
        self.assertEqual(n("laba Rp 1.234,5 miliar"), "laba Rp 1,234.5 billion")
        self.assertEqual(n("kurs Rp 18.395 per dolar"), "kurs Rp 18,395 per dolar")

    def test_english_notation_untouched(self):
        n = numeric_guard.normalize_id_amounts
        for text in ("Rp 831.55 billion", "Rp 15,000 per share", "Rp464.7 trillion", "5 m long", "2 T-bills"):
            self.assertEqual(n(text), text)

    def test_misread_trillion_is_caught(self):
        src = "IHSG-Rupiah Lesu, Harta 50 Orang Terkaya RI Lenyap Rp 2.354 T"
        self.assertTrue(numeric_guard.amount_mismatch(src, "a loss of Rp 2.354 trillion"))
        self.assertFalse(numeric_guard.amount_mismatch(src, "a loss of Rp 2,354 trillion"))


class BareKoreanAmountTests(unittest.TestCase):
    SRC = "Defisit APBN 2026 Capai Rp464,7 Triliun per November Indonesia's deficit reached Rp464.7 trillion"

    def test_wrong_scale_without_currency_is_caught(self):
        self.assertTrue(numeric_guard.amount_mismatch(self.SRC, "11월 재정적자 46조 4,700억"))

    def test_correct_forms_pass(self):
        for ko in ("재정적자 464조 7,000억 루피아", "재정적자 Rp464.7 trillion", "재정적자 GDP 1.8%"):
            self.assertFalse(numeric_guard.amount_mismatch(self.SRC, ko), ko)

    def test_statute_numbers_and_counts_are_not_amounts(self):
        src = "USTR opens Section 301 probe covering $50 billion of imports"
        self.assertFalse(numeric_guard.amount_mismatch(src, "USTR, 301조 조사 착수…500억 달러 대상"))
        self.assertFalse(numeric_guard.amount_mismatch("population of 280 million, $5 billion plan",
                                                       "인구 2억 8천만 명, 50억 달러 계획"))


class HanjaLeakTests(unittest.TestCase):
    def test_chinese_left_untranslated(self):
        for ko in ("중국 재정부와 인력资源사회보장부가 발표했다", "카자흐스탄 证券거래소", "지방정부 融資平台 채권", "최初 7년 동안", "심리가 位축됐다"):
            self.assertTrue(text_quality.korean_issues("x", ko), ko)

    def test_headline_abbreviations_allowed(self):
        for ko in ("中 상무부, 미 수출통제 대응", "英 11월 물가 3.6% 동결", "美·印 무역합의", "스페인 前중앙은행 총재",
                   "인도 정유株 수혜", "인더스인드銀 성장계획", "전년比 2.2% 하락",
                   "여러 미국 주(州)의 실업보험", "에너지發 물가 압력"):
            self.assertFalse(text_quality.korean_issues("x", ko), ko)


if __name__ == "__main__":
    unittest.main()
