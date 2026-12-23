"""
금액 검증 공용 유틸 (numeric_guard.py)

LLM이 생성·번역한 텍스트가 원문의 금액(USD·INR·거점 통화)을 그대로 보존했는지 확인한다.
단위 오변환(예: $133 billion → "133억 달러", 정답은 "1,330억 달러")을 잡기 위해
briefing.py(글로벌 핵심 출처검증)와 llm_translate.py(기사 번역)가 공용으로 쓴다.
"""
from __future__ import annotations

import re

# 생성·번역·보정의 첫 요청부터 같은 지시를 적용한다. 환산 힌트는 새 프롬프트에 넣지 않는다.
PRESERVE_MONEY_PROMPT = (
    "\n\nMonetary notation policy (overrides headline-length and style rules): "
    "Copy monetary expressions verbatim from the supplied source: keep the currency symbol/code, "
    "digits, decimal/grouping separators and scale unit together, including abbreviations. "
    "Examples: ₹14,500 crore, Rp 831.55 billion, £190 million, $3.7B. "
    "Do not calculate exchange-rate conversions, round amounts, translate currency/unit words, "
    "expand abbreviations or rewrite scales into 원/억/조. Never add a converted amount in parentheses. "
    "For bilingual output, write English first and copy its monetary expressions exactly into Korean; "
    "translate only the surrounding sentences. In a short headline, omit an amount entirely or "
    "exceed the target length rather than dropping its currency/unit or changing its notation."
    " Preserve exchange-rate direction: 'rupee at 95.22 per dollar' means 달러당 95.22루피, never 95.22달러. "
    "For percentage moves, preserve the stated month, year-on-year/month-on-month basis and trading session, "
    "even if a headline becomes longer. Korean fields must contain natural Korean, with no Japanese kana and no Chinese characters: "
    "write Chinese names and terms in Hangul (人力资源和社会保障部 → 인력자원사회보장부, 证券 → 증권)."
)

_UNITS = {"": 1, "m": 1e6, "million": 1e6, "bn": 1e9, "bil": 1e9, "bln": 1e9,
          "b": 1e9, "billion": 1e9, "trillion": 1e12, "quadrillion": 1e15}
_KO_UNITS = {"경": 1e16, "조": 1e12, "억": 1e8, "천만": 1e7, "백만": 1e6, "만": 1e4}
# 숫자는 반드시 숫자로 시작·끝나야 한다("US$, " 같은 문장부호만 잡혀 float 변환이 터지는 것 방지).
# 뒤 lookahead는 되추적으로 숫자 일부만 잡는 것을 막는다("$186.5억"이 186으로 읽히던 문제).
_NUM = r"\d+(?:[,.]\d+)*(?![,.]?\d)"
_KO_PART = rf"({_NUM})\s*(경|조|억|천만|백만|만)"
# 규모어 뒤 꼬리 숫자까지 한 금액으로("1만 8,051루피아" = 18,051 — 2026-10-20 ID 환율 번역 오탐)
_KO_AMOUNT = rf"((?:{_KO_PART}\s*)+)({_NUM})?\s*"
# 규모어 바로 뒤 꼬리 숫자는 단독 금액이 아니다(위 _KO_AMOUNT가 이미 셈)
_NOT_KO_TAIL = r"(?<![\d,.경조억만])(?<![경조억만]\s)"
# 영문 범위의 앞 숫자에 뒤 단위·통화기호를 붙인다("US$8 to 8.5 billion" → "US$8 billion to
# US$8.5 billion", "RM100-120 billion"). 안 그러면 앞 숫자가 8달러·100링깃으로 읽혀 정상 번역을
# 거부한다(2026-10-20 ID BI 개입·말레이 MBSB 기사).
_CUR_PRE = r"US\$|HK\$|S\$|\$|RM|Rp\.?\s?|Rs\.?\s?|Tk\.?\s?|৳|₹|¥|£|€"   # Tk: 'Tk4,500–4,800 crore'(12/23)
# 모든 통화·접두/접미·범위 패턴에 동일하게 적용한다. 'USD 547 mln'을 547달러로
# 읽어 정상적인 '5.47억 달러'를 보류한 사례(2026-11-04 주간 감사).
_SCALE_ALIASES = {"mln": "million", "mn": "million", "bln": "billion",
                  "bil": "billion", "bn": "billion", "tn": "trillion"}
_SCALE_ALIAS_RE = re.compile(
    r"(?<=\d)([\s-]*)(" + "|".join(_SCALE_ALIASES) + r")(?![A-Za-z])", re.I)
_RANGE_RE = re.compile(
    rf"({_CUR_PRE})?(\d+(?:[,.]\d+)*)\s*(-|–|to)\s*({_CUR_PRE})?(\d+(?:[,.]\d+)*)\s*-?\s*"
    r"(lakh crore|trillion|billion|million|crore|lakh|bln|bil|bn|mn|tn)(?![A-Za-z])", re.I)


_PRICE_RANGE_RE = re.compile(rf"({_CUR_PRE})\s?(\d+(?:[,.]\d+)*)\s*[-–]\s*(\d+(?:[,.]\d+)*)(?![\d,.])")


# 인도네시아식 금액(천 단위 '.', 소수점 ',' + triliun·miliar·juta·T·M)을 영어식으로 바꾼다.
# LLM이 'Rp 2.354 T'(2,354조 루피아)를 'Rp 2.354 trillion'(1,000분의 1)으로, 'Rp464,7 Triliun'을
# '46조 4,700억'(10분의 1)으로 옮긴 사례(2026-12 파일럿 피드백). 영어 단위(trillion 등)가 붙은
# 금액과 쉼표 구분 'Rp 15,000'은 이미 영어식이라 건드리지 않는다.
_ID_UNIT_EN = {"triliun": "trillion", "t": "trillion", "miliar": "billion", "m": "billion",
               "juta": "million", "jt": "million"}
_ID_AMOUNT_RE = re.compile(
    r"(\bRp\.?\s?)?(\d+(?:[.,]\d+)*)\s?(triliun|miliar|juta|jt|T|M)(?![A-Za-z0-9])", re.I)
# 단위 없는 점 구분 'Rp 18.395'(환율·가격)만. 'Rp 2.354 trillion'처럼 영어 단위가 붙으면 영어식 소수점이다.
_ID_BARE_RP_RE = re.compile(r"(\bRp\.?\s?)(\d{1,3}(?:\.\d{3})+(?:,\d+)?)(?![\d.,])"
                            r"(?!\s?-?(?:trillion|billion|million|bln|bil|bn|tn|mn|b|m)(?![A-Za-z]))", re.I)


def _id_to_en_number(num: str) -> str:
    return num.replace(".", "\0").replace(",", ".").replace("\0", ",")


def normalize_id_amounts(text: str) -> str:
    """'Rp 2.354 T' → 'Rp 2,354 trillion', 'Rp464,7 Triliun' → 'Rp464.7 trillion', 'Rp 18.395' → 'Rp 18,395'."""
    def unit(m):
        pre, num, u = m.groups()
        if u.lower() in ("t", "m", "jt") and not pre:   # 단독 T·M은 Rp가 붙을 때만 금액 단위
            return m[0]
        return f"{pre or ''}{_id_to_en_number(num)} {_ID_UNIT_EN[u.lower()]}"
    text = _ID_AMOUNT_RE.sub(unit, text or "")
    return _ID_BARE_RP_RE.sub(lambda m: m[1] + _id_to_en_number(m[2]), text)


def _expand_ranges(text: str) -> str:
    text = normalize_id_amounts(text)
    text = _SCALE_ALIAS_RE.sub(lambda m: m[1] + _SCALE_ALIASES[m[2].lower()], text)
    def sub(m):
        pre, a, sep, pre2, b, unit = m.groups()
        # "September 2026 to $44.4 billion"처럼 연도 뒤 to는 범위가 아니다 — "to"는 앞 숫자에
        # 통화기호가 있을 때만, 뒤 숫자에만 통화기호가 있으면 범위로 보지 않는다.
        if not pre and (sep.lower() == "to" or pre2):
            return m[0]
        return f"{pre or ''}{a} {unit} to {pre or ''}{b} {unit}"
    text = _RANGE_RE.sub(sub, text)
    # 단위 없는 가격 범위(주당 공모가 'Rs 1,065–1,119')는 양 끝을 모두 금액으로 — 한국어
    # '1,065~1,119루피'는 끝 값만 읽히지만 원문 쪽에 둘 다 있으면 대조가 맞는다.
    return _PRICE_RANGE_RE.sub(lambda m: f"{m[1]}{m[2]} to {m[1]}{m[3]}", text)


def _ko_total(m) -> float:
    return (sum(_to_float(n) * _KO_UNITS[u] for n, u in re.findall(_KO_PART, m.group(1)))
            + (_to_float(m.group(4)) if m.group(4) else 0))   # 4 = _KO_AMOUNT 꼬리 숫자


def _to_float(s: str) -> float:
    """금액 문자열 → float. 쉼표·마침표 중 한쪽이 2회 이상 반복되면 그쪽을 천단위
    구분자로 보고 모두 제거한다(인도네시아 루피아 등의 "2.574.000" 표기가 소수점
    여러 개로 읽혀 크래시난 사례 — 2026-10-20 랭커 실행 중 발견)."""
    if s.count(".") > 1 and "," not in s:
        return float(s.replace(".", ""))
    if s.count(",") > 1 and "." not in s:
        return float(s.replace(",", ""))
    return float(s.replace(",", ""))


def usd_values(text: str) -> list[float]:
    """텍스트에서 달러 금액을 전부 뽑아 절대값(USD) 리스트로 반환. 영어(달러기호·USD·billion 등
    단위어)와 한국어(조/억/만 달러, "1억9천만 달러" 같은 복합) 표기를 모두 인식한다."""
    text = _expand_ranges(text or "")
    values: list[float] = []
    # HK$·S$ 같은 다른 달러는 제외(US$는 포함) — 홍콩달러 금액이 USD로 잡혀 오판하지 않게
    # 단위어 앞 하이픈("$1-billion")도 허용 — 2026-10-20 필리핀 기사에서 "$1-billion"이
    # 단위 없이 $1로만 읽혀 10억 달러와 비교돼 오탐난 사례로 발견.
    # "USD 5-year sukuk"(5년물)처럼 기간이 붙은 숫자는 금액이 아니다(2026-10-21 아라다 수쿠크 오탐)
    for m in re.finditer(rf"(?:\bUS\$|(?<![A-Za-z])\$|\bUSD)\s*({_NUM})(?![-\s]*(?:years?|yr|months?|days?|weeks?)\b)"
                         rf"(?:\s*-?\s*(trillion|billion|million|bln|bil|bn|b|m)(?![A-Za-z])|\b|"
                         r"(?=(?:을|를|은|는|이|가|에|의|로|와|과|도|부터|까지|에서|보다)(?![가-힣])))",
                         text, re.I):
        values.append(_to_float(m.group(1)) * _UNITS[(m.group(2) or "").lower()])
    for m in re.finditer(
            rf"({_NUM})\s*[- ]?(trillion|billion|million|bn|m)\s*[- ]?(?:USD|US dollars?)\b",
            text, re.I):
        values.append(_to_float(m.group(1)) * _UNITS[m.group(2).lower()])
    for m in re.finditer(rf"{_KO_AMOUNT}달러", text):
        values.append(_ko_total(m))
    for m in re.finditer(rf"\$\s*({_NUM})\s*(조|억)", text):
        values.append(_to_float(m.group(1)) * _KO_UNITS[m.group(2)])
    # 제목체 '달러 432억 매입'(원문 $4.32 billion, 12/20 BD) — 통화가 앞에 오고 뒤에 다른 통화가 없을 때
    for m in re.finditer(rf"(?<!홍콩)(?<!싱가포르)달러\s{_KO_AMOUNT}(?!\s*(?:{_KO_CURRENCY_WORDS}|{_KO_COUNTERS}))", text):
        values.append(_ko_total(m))
    return values


_INR_UNITS = {"": 1, "lakh": 1e5, "crore": 1e7, "cr": 1e7, "million": 1e6, "mn": 1e6, "m": 1e6,
              "billion": 1e9, "bn": 1e9, "trillion": 1e12, "lakh crore": 1e12}
_INR_UNIT_RE = r"(lakh crore|lakh|crore|cr|trillion|billion|million|bn|mn|m)"


def inr_values(text: str) -> list[float]:
    """텍스트에서 인도 루피 금액을 뽑아 절대값(INR) 리스트로 반환. 영어(Rs/₹/INR + crore·lakh 등)와
    한국어(루피, "2조 2,568억 루피" 같은 복합) 표기를 인식한다. 인도네시아 루피아(Rp·루피아)는 제외."""
    text = _expand_ranges(text or "")
    values: list[float] = []
    # Rs 10,000 crore / ₹2,000 / Rs 22,568-crore
    for m in re.finditer(rf"(?:\bRs\.?|₹|\bINR)\s*({_NUM})(?:\s*-?\s*{_INR_UNIT_RE}(?![A-Za-z]))?", text, re.I):
        if re.match(r'\s*(?:per|to)\s+(?:US\s+|the\s+)?dollar\b', text[m.end():], re.I):
            continue
        values.append(_to_float(m.group(1)) * _INR_UNITS[(m.group(2) or "").lower()])
    # 통화기호 없이 쓰는 인도식 단위(10,000 crore rupees, 38.5 lakh) — 인도 기사에서 사실상 루피
    for m in re.finditer(rf"(?<![\w₹.,])({_NUM})\s*-?\s*(lakh crore|crore|lakh)(?![A-Za-z])", text, re.I):
        if not re.search(r"(?:Rs\.?|₹|INR|Tk\.?|৳|BDT)\s*$", text[:m.start()], re.I):   # 'Tk 1,200 crore'는 타카(12/23)
            values.append(_to_float(m.group(1)) * _INR_UNITS[m.group(2).lower()])
    for m in re.finditer(rf"{_KO_AMOUNT}루피(?!아)", text):
        if re.search(r'달러당\s*(?:약\s*)?$', text[max(0,m.start()-20):m.start()]):
            continue
        values.append(_ko_total(m))
    for m in re.finditer(rf"{_NOT_KO_TAIL}({_NUM})\s*루피(?!아)", text):
        if re.search(r'달러당\s*(?:약\s*)?$', text[max(0,m.start()-20):m.start()]):
            continue
        values.append(_to_float(m.group(1)))
    return values


# 거점 통화(2026-10-07 HK 브리핑 'HK$500 billion → 500억 홍콩달러' 10배 오류로 확대).
# 코드: (영문 앞 표기, 영문 뒤 표기, 한국어 표기).
_FX = {
    # 12/22 '238 million won → 2380억원'(1,000배). 양쪽 다 원화일 때만 값이 비교된다.
    "KRW": (r"₩|\bKRW|\bW(?=\d)", r"won", r"원(?!유|자재|자력|년|전|금|료|화|칙|인|장|내|산지|천|격|고|문|본)"),
    "HKD": (r"HK\$|\bHKD", r"Hong Kong dollars?", r"홍콩\s?달러"),
    "SGD": (r"(?<![A-Za-z])S\$|\bSGD", r"Singapore dollars?", r"싱가포르\s?달러"),
    "CNY": (r"\bRMB|\bCNY", r"yuan|renminbi", r"위안"),
    "JPY": (r"¥|\bJPY", r"yen", r"엔(?!화)"),
    "IDR": (r"\bRp\.?|\bIDR", r"rupiah", r"루피아"),
    "VND": (r"\bVND", r"dong|VND", r"동(?=\b|(?:으로|에서|보다|까지|을|은|이|의|에|과|도|로|는|이며|이고|이다|입니다|이었다|이라는)(?![가-힣]))"),
    "THB": (r"฿|\bTHB", r"baht", r"바트"),
    "GBP": (r"£|\bGBP", r"pounds?(?: sterling)?", r"파운드"),
    "EUR": (r"€|\bEUR", r"euros?", r"유로"),
    "PHP": (r"₱|\bPHP|\bP(?=\d)", r"pesos?", r"페소"),   # 필리핀 매체 "P90.8 billion"
    "MYR": (r"\bRM|\bMYR", r"ringgit", r"링깃"),
    "BDT": (r"৳|\bBDT|\bTk\.?", r"taka", r"타카"),
}
# 방글라데시 타카도 인도처럼 crore·lakh로 쓴다(Tk 20,000 crore = 2,000억 타카).
# 인도네시아어 규모어(triliun·miliar·juta) — 미번역 카드는 원제목이 그대로 비교된다(2026-10-26 Kompas)
_EN_UNIT_RE = (r"(lakh crore|quadrillion|trillion|triliun|billion|miliar|million|juta|crore|lakh"
               r"|bln|bil|bn|mn|tn|cr|b|m)")
_EN_UNITS = {**_UNITS, "mn": 1e6, "tn": 1e12, "b": 1e9,
             "crore": 1e7, "cr": 1e7, "lakh": 1e5, "lakh crore": 1e12,
             "triliun": 1e12, "miliar": 1e9, "juta": 1e6}


def fx_values(text: str, *, include_quotes: bool = True) -> dict[str, list[float]]:
    """USD·INR 외 거점 통화 금액을 {통화코드: [값]}으로 반환. 영어(HK$500 billion, 10 billion yuan)와
    한국어(5,000억 홍콩달러, 1.2조 엔) 표기를 인식한다. 금액이 없는 통화는 키가 없다."""
    text = _expand_ranges(text or "")
    def is_quote(match):
        # 한글 '~달러당'과 같은 영문 환율 표기. 양방향 번역 검사에서도 거래 금액과 섞지 않는다.
        suffix = text[match.end():match.end() + 45]
        return re.match(r"\s*(?:/\s*(?:USD|EUR|JPY|GBP|VND|IDR)\b|"
                        r"(?:per|to|a)\s+(?:the\s+|US\s+|U\.S\.\s+)?dollar\b)", suffix, re.I)

    out: dict[str, list[float]] = {}
    for code, (pre, post, ko) in _FX.items():
        vals: list[float] = []
        for m in re.finditer(rf"(?:{pre})\s*({_NUM})(?:\s*-?\s*{_EN_UNIT_RE}(?![A-Za-z]))?", text, re.I):
            if not include_quotes and is_quote(m):
                continue
            vals.append(_to_float(m.group(1)) * _EN_UNITS[(m.group(2) or "").lower()])
        # 통화 뒤 경계는 영숫자만 막는다 — \b면 '739.597 trillion VND로'처럼 한글 조사가 붙은 금액을 놓친다(2026-11-11 VN).
        for m in re.finditer(rf"({_NUM})\s*-?\s*(?:{_EN_UNIT_RE}[\s-]+)?(?:{post})(?![A-Za-z0-9])", text, re.I):
            if not include_quotes and is_quote(m):
                continue
            vals.append(_to_float(m.group(1)) * _EN_UNITS[(m.group(2) or "").lower()])
        for m in re.finditer(rf"{_KO_AMOUNT}(?:{ko})", text):
            prefix = text[max(0, m.start() - 40):m.start()]
            if re.search(r"(?:달러|유로|엔|위안|파운드|바트|링깃|루피|원)당\s*(?:약\s*)?$", prefix):
                continue   # '달러당 약 1.80만 루피아' 같은 환율 시세(2026-10-22 ID 브리핑). '계약당'·'건당'은 금액(12/23)
            # '루피아는 ... 1만 8,000루피아를 넘었고'처럼 통화가 주어인 문장의 작은 값은 환율 시세(2026-10-26 주간 ID)
            if _ko_total(m) < 1e6 and re.search(rf"(?:{ko})(?:화)?(?:는|은|가|이)\s[^.]*$", prefix):
                continue
            vals.append(_ko_total(m))
        # 규모어 없는 '동'은 환율·변동폭과 일반 단어의 구분이 어려워 기존 경계를 유지한다.
        bare_ko = r"동(?![가-힣])" if code == "VND" else ko
        for m in re.finditer(rf"{_NOT_KO_TAIL}({_NUM})\s*(?:{bare_ko})", text):
            # "엔·달러 환율은 ... 158엔" 같은 환율 시세는 금액이 아니다 — 단위 없는
            # 숫자가 조·억·만 같은 규모어 없이 나오면 거의 항상 환율/주가 같은 시세이고,
            # "환율" 근처(같은 문장)·"달러당 17,938루피아" 같은 "~당" 단위환율 표현에
            # 등장하면 특히 그렇다. 2026-10-15 JP "158엔", 2026-10-19 ID "달러당
            # 17,938루피아"가 각각 1조 엔·88조 루피아와 비교돼 오탐난 사례로 발견.
            prefix = text[max(0, m.start() - 40):m.start()]
            if "환율" in prefix or re.search(r"[가-힣]+당\s*(?:약\s*)?$", prefix):
                continue
            vals.append(_to_float(m.group(1)))
        if vals:
            out[code] = vals
    return out


# 한국어 표시용 금액 환산 — (앞 표기, 뒤 표기, 한국어 통화명). 긴 표기를 먼저 둔다(HK$ → $).
_KO_CUR = (
    (r"US\$|\bUSD", r"US dollars?|USD|dollars?", "달러"), (r"HK\$|\bHKD", r"Hong Kong dollars?|HKD", "홍콩달러"),
    (r"(?<![A-Za-z])S\$|\bSGD", r"Singapore dollars?|SGD", "싱가포르달러"),
    (r"(?<![A-Za-z])C\$|\bCAD", r"Canadian dollars?|CAD", "캐나다달러"),
    (r"(?<![A-Za-z])A\$|\bAUD", r"Australian dollars?|AUD", "호주달러"),
    (r"(?<![A-Za-z$])\$", None, "달러"),
    (r"₩|\bKRW|\bW(?=\d)", r"won|KRW", "원"), (r"₹|\bRs\.?|\bINR", r"Indian rupees?|rupees?|INR", "루피"),
    (r"\bRp\.?|\bIDR", r"rupiah|IDR", "루피아"), (r"\bRMB|\bCNY", r"yuan|renminbi|RMB|CNY", "위안"),
    (r"\bJPY", r"yen|JPY", "엔"), (r"\bVND", r"Vietnamese dong|dong|VND", "동"), (r"฿|\bTHB", r"baht|THB", "바트"),
    (r"£|\bGBP", r"pounds?|GBP", "파운드"), (r"€|\bEUR", r"euros?|EUR", "유로"),
    (r"\bRM|\bMYR", r"ringgit|MYR", "링깃"), (r"৳|\bBDT|\bTk\.?", r"taka|BDT", "타카"),
)
_KO_CUR_UNIT = r"(lakh crore|quadrillion|trillion|billion|million|crore|lakh|bln|bn|mn|tn|cr|b|m)"
_KO_CUR_RES = [
    (re.compile(rf"(?:{pre})\s*({_NUM})\s*-?\s*{_KO_CUR_UNIT}(?![A-Za-z])"
                + (rf"|(?<![\w.,$€£₹₩¥])({_NUM})[\s-]*{_KO_CUR_UNIT}[\s-]+(?:{post}|{name}(?!아))(?![A-Za-z])" if post else ""), re.I), name)
    for pre, post, name in _KO_CUR]
_KO_CUR_RANGE = re.compile(
    rf"({'|'.join(pre for pre, _, _ in _KO_CUR)})?\s*({_NUM})\s*[-–~]\s*(?:(?:{'|'.join(pre for pre, _, _ in _KO_CUR)})\s*)?"
    rf"({_NUM})\s*{_KO_CUR_UNIT}(?![A-Za-z])((?:\s+(?:{'|'.join(post for _, post, _ in _KO_CUR if post)})(?![A-Za-z]))?)", re.I)


def _ko_scale(value: float) -> str | None:
    """238000000 → '2억 3,800만'. 만 미만이 남으면(반올림해야 하면) None — 어림값을 지어내지 않는다."""
    n = round(value)
    if n < 10_000 or abs(value - n) > 1e-6 * value or n % 10_000 or n >= 10**20:
        return None
    parts = []
    for name, size in (("경", 10**16), ("조", 10**12), ("억", 10**8), ("만", 10**4)):
        q, n = divmod(n, size)
        if q:
            parts.append(f"{q:,}{name}")
    return " ".join(parts)


def _ko_exact(n: int) -> str:
    """925471502 → '9억 2,547만 1,502' (반올림 없음)."""
    parts = []
    for name, size in (("경", 10**16), ("조", 10**12), ("억", 10**8), ("만", 10**4), ("", 1)):
        q, n = divmod(n, size)
        if q:
            parts.append(f"{q:,}{name}")
    return " ".join(parts) or "0"


def amounts_to_korean(text: str) -> str:
    """영어식 금액을 한국어 표기로 바꾼다 — '238 million won' → '2억 3,800만 원', '$41 bn' → '410억 달러'.

    영어는 세 자리(million·billion), 한국어는 네 자리(만·억)로 끊어 환산을 LLM에 맡기면 가끔 틀린다
    (12/22 신한은행 베트남 238 million won → '2380억원'). LLM은 원문 표기를 그대로 옮기고 환산은 여기서만 한다.
    만 단위로 떨어지지 않거나 환산 뒤 다시 읽은 값이 원래 값과 다르면 원래 표기를 둔다."""
    if not text:
        return text or ""

    def spread(m):   # '$623–625 billion' → '$623 billion~$625 billion'
        pre, lo, hi, unit, post = m[1] or "", m[2], m[3], m[4], m[5] or ""
        return m[0] if not (pre or post) else f"{pre}{lo} {unit}{post}~{pre}{hi} {unit}{post}"

    # 인도네시아식 표기를 영어식으로 먼저 — 'Rp 2,5 Juta' → 'Rp 2.5 million'(12/23 홈 핵심 헤드라인)
    out = _KO_CUR_RANGE.sub(spread, normalize_id_amounts(text))
    # 인도식 자릿수('Rs 92,54,71,502')와 음차 단위('92크로르 루피')
    out = re.sub(r"(?:₹|\bRs\.?|\bINR)\s*(\d{1,2}(?:,\d{2})+,\d{3})(?![\d,.])",
                 lambda m: f"{_ko_exact(int(m[1].replace(',', '')))} 루피", out)
    out = re.sub(rf"(?<![\w.,])({_NUM})\s?(크로르|라크)(\s?루피)?",
                 lambda m: (f"{ko} 루피" if (ko := _ko_scale(_to_float(m[1]) * (1e7 if m[2] == '크로르' else 1e5)))
                            else m[0]), out)
    for rx, name in _KO_CUR_RES:
        def sub(m, name=name):
            if re.search(r"\d\s+to\s+$", m.string[:m.start()]):
                return m[0]   # '5 to 8 billion won' — 앞 숫자의 단위가 불분명
            g = [x for x in m.groups() if x]
            ko = _ko_scale(_to_float(g[0]) * _EN_UNITS[re.sub(r"\s+", " ", g[1].lower())])
            return f"{ko} {name}" if ko else m[0]
        out = rx.sub(sub, out)
    if out == text:
        return text
    out = _KO_JOSA_RE.sub(_fix_josa, out)
    return out if _same_amounts(text, out) else text


# 통화명이 바뀌면 조사도 맞춘다('$631 billion으로' → '6,310억 달러로'). 받침 있는 통화: 원·엔·위안·동·링깃
_KO_JOSA_RE = re.compile(r"(?<=[만억조경] )((?:홍콩|싱가포르|캐나다|호주)?달러|루피아|루피|파운드|유로|바트|타카|원|엔|위안|동|링깃)"
                         r"(\([^()]*\))?(으로|로|은|는|이|가|을|를|과|와|이었)(?=[\s,.)…·]|부터|써|$|(?<=이었)[가-힣])")
_JOSA = {"으로": ("으로", "로"), "로": ("으로", "로"), "은": ("은", "는"), "는": ("은", "는"), "이": ("이", "가"),
         "가": ("이", "가"), "을": ("을", "를"), "를": ("을", "를"), "과": ("과", "와"), "와": ("과", "와"),
         "이었": ("이었", "였")}


def _fix_josa(m) -> str:
    return m[1] + (m[2] or "") + _JOSA[m[3]][0 if m[1] in ("원", "엔", "위안", "동", "링깃") else 1]


def _same_amounts(before: str, after: str) -> bool:
    """환산 전후를 각각 다시 읽어 통화별 금액이 같은지(검사기가 못 읽던 표기를 새로 읽게 되는 것은 허용)."""
    a, b = amount_values(before), amount_values(after)
    return all(b.get(c) and not _mismatch(vals, b[c]) and not _mismatch(b[c], vals) for c, vals in a.items())


def _mismatch(src: list[float], out: list[float]) -> bool:
    if not src or not out:
        return False
    return any(not any(abs(o - s) <= max(1, abs(s)) * 0.02 for s in src) for o in out)


def usd_mismatch(source_text: str, output_text: str) -> bool:
    """output_text의 금액 중 source_text 어느 금액과도 2% 이내로 맞지 않는 게 있으면 True.
    둘 중 하나라도 금액이 없으면(비교 불가) False."""
    return _mismatch(usd_values(source_text), usd_values(output_text))


# 통화 표기 없이 쓴 한국어 금액('11월 재정적자 46조 4,700억' — 원문은 Rp464.7 trillion).
# 통화별 대조에서 빠지므로 원문의 모든 통화 금액과 값만 비교한다. 단위·조사·법 조항은 금액이 아니다.
_KO_CURRENCY_WORDS = (r"홍콩\s?달러|싱가포르\s?달러|달러|루피아|루피|위안|엔|동|바트|파운드|유로|페소|링깃|타카"
                      r"|짯|킵|리엘|원|USD|US\$|\$|Rp|[A-Z]{3}\b")
_KO_COUNTERS = r"명|건|주|개|대(?!출|금)|톤|배럴|가구|회|표|채|장|병|마리|배|평|곳|가지|년|달|일|시간|위|번|%|퍼센트|bp|bbl"


def bare_ko_amounts(text: str) -> list[float]:
    values = []
    for m in re.finditer(_KO_AMOUNT, text or ""):
        tail = text[m.end():m.end() + 10]
        unit_end = m.start(1) + len(m.group(1).rstrip())
        if (re.match(rf"\s*(?:천|백|[가-힣]{{0,5}}\s?(?:{_KO_CURRENCY_WORDS})|{_KO_COUNTERS})", tail)
                or (m.start() and re.match(r"[A-Za-z]", text[m.start() - 1]))       # 'G7 경제국'
                or re.match(r"[가-힣](?<![에의을를이가은는로도와과])", text[unit_end:unit_end + 1])):  # '경제'·'억제'
            continue
        if re.search(r"(?:달러|루피아|루피|위안|엔|동|바트|파운드|유로|페소|링깃|타카|원)\s*$", text[max(0, m.start() - 6):m.start()]):
            continue   # '루피아 46조'처럼 통화가 앞에 온 경우는 통화별 대조가 맡는다
        values.append(_ko_total(m))
    return values


def _bare_ko_mismatch(source_text: str, output_text: str) -> bool:
    source = [v for vals in amount_values(source_text).values() for v in vals]
    if not source:
        return False
    for value in bare_ko_amounts(output_text):
        if any(abs(value - s) <= max(1, abs(s)) * 0.02 for s in source):
            continue
        # '301조 관세'(Section 301) 같은 법 조항 번호 — 정수 N조이고 원문에 N이 그냥 숫자로 있으면 금액 아님
        n = value / 1e12
        if n == int(n) and re.search(rf"(?<![\d.,]){int(n)}(?![\d.,]|\s*(?:trillion|triliun|tn)\b)", source_text or "", re.I):
            continue
        return True
    return False


def amount_mismatch(source_text: str, output_text: str) -> bool:
    """USD·INR·거점 통화 금액을 통화별로 각각 대조한다(usd_mismatch 확장). 한쪽이라도 어긋나면 True."""
    if (fx_quote_issues(source_text, output_text)
            or usd_mismatch(source_text, output_text)
            or _mismatch(inr_values(source_text), inr_values(output_text))
            or _bare_ko_mismatch(source_text, output_text)):
        return True
    src, out = fx_values(source_text), fx_values(output_text)
    if out.get("KRW") and not src.get("KRW") and amount_values(source_text):
        return True   # 원문에 원화가 없는데 한국어에만 '1조원' — 금지한 환산값(12/21 MSEDCL, 12/18 폴란드 과태료)
    return any(_mismatch(src.get(code, []), vals) for code, vals in out.items())


def fx_quote_issues(source: str, output: str) -> list[str]:
    """현지통화/USD 시세가 같은 숫자의 USD 금액으로 바뀐 경우를 검출한다."""
    errors = []
    currencies = r'rupees?|\bINR\b|rupiah|\bIDR\b|yen|\bJPY\b|yuan|\bCNY\b|dong|\bVND\b|baht|\bTHB\b'
    for m in re.finditer(rf'({_NUM})\s*(?:per|to)\s+(?:the\s+|US\s+|U\.S\.\s+)?dollar\b', source or '', re.I):
        prefix = source[max(0, m.start()-150):m.start()]
        if not re.search(currencies, prefix, re.I):
            continue
        value = _to_float(m[1])
        # 원문이 같은 수의 독립 USD 금액도 명시했다면 단위 오역으로 단정하지 않는다.
        if any(abs(v-value) < .0001 for v in usd_values(source)):
            continue
        for quoted in re.finditer(rf'(?:\$\s*({_NUM})|({_NUM})\s*(?:달러|USD\b|dollars?\b))', output or '', re.I):
            if abs(_to_float(quoted[1] or quoted[2])-value) < .0001:
                errors.append(f'FX quote {m[1]} per USD became a USD amount')
    return list(dict.fromkeys(errors))


def amount_values(text: str, *, include_fx_quotes: bool = True) -> dict[str, list[float]]:
    """통화별 금액. 한쪽 언어에만 있는 통화도 검증할 수 있게 빈 통화는 제외한다."""
    return {code: vals for code, vals in {
        "USD": usd_values(text), "INR": inr_values(text), **fx_values(text, include_quotes=include_fx_quotes),
    }.items() if vals}


def unsupported_amounts(source_text: str, output_text: str) -> dict[str, list[float]]:
    """원문에 같은 통화·값으로 존재하지 않는 출력 금액(원문에 통화 자체가 없어도 검출)."""
    source = amount_values(source_text)
    return {code: missing for code, vals in amount_values(output_text).items()
            if (missing := [v for v in vals if not any(
                abs(v - s) <= max(1, abs(s)) * 0.02 for s in source.get(code, []))])}


def bilingual_amount_issues(english: dict, korean: dict) -> list[str]:
    """요약·이슈·전망 등의 대응 필드를 양방향 비교한다. 이슈 배열은 항목별로 검사한다."""
    issues = []
    for field in sorted(english.keys() | korean.keys()):
        en, ko = english.get(field, ""), korean.get(field, "")
        if isinstance(en, list) or isinstance(ko, list):
            if not isinstance(en, list) or not isinstance(ko, list):
                issues.append(f"{field}: EN/KO array type differs")
                continue
            if len(en) != len(ko):
                issues.append(f"{field}: EN/KO item count differs ({len(en)}/{len(ko)})")
            pairs = [(f"{field}[{i}]", e, k) for i, (e, k) in enumerate(zip(en, ko))]
        else:
            pairs = [(field, en, ko)]
        for label, e, k in pairs:
            e, k = str(e or ""), str(k or "")
            issues.extend(f'{label}: {issue}' for issue in fx_quote_issues(e, k))
            if bool(e.strip()) != bool(k.strip()):
                issues.append(f"{label}: missing {'KO' if e.strip() else 'EN'} text")
            for side, source, output in (("KO-only", e, k), ("EN-only", k, e)):
                for code, vals in unsupported_amounts(source, output).items():
                    if side == "EN-only":
                        # 한글 추출기는 '~달러당' 환율을 금액에서 제외한다. 그에 대응하는 영문
                        # VND/USD·per dollar 시세의 부재를 금액 누락으로 판단하지 않는다.
                        monetary = amount_values(output, include_fx_quotes=False).get(code, [])
                        vals = [v for v in vals if any(abs(v - m) <= max(1, abs(m)) * 0.02 for m in monetary)]
                        if not vals:
                            continue
                    issues.append(f"{label}: {side} {code} " + ", ".join(f"{v:,.12g}" for v in vals))
    return issues


def different_period_titles_supported(source: str, title_en: str, title_ko: str) -> bool:
    """명시적으로 월간/연간을 다룬 두 제목의 금액이 각각 원문에 있으면 번역 오류가 아니다.

    기간이 없거나 같거나 섞여 있으면 예외로 인정하지 않는다. 요약/본문 번역 검사에는 쓰지 않는다.
    """
    def periods(text):
        found = set()
        if re.search(r"\bmonthly\b|\bper month\b|\ba month\b|월(?:간|별)?(?![가-힣])", text, re.I):
            found.add("monthly")
        if re.search(r"\bannual(?:ly)?\b|\bper year\b|\bthis year\b|\b(?:in|for) 20\d\d\b|연(?:간)?(?![가-힣])|올해", text, re.I):
            found.add("annual")
        return found

    en_periods, ko_periods = periods(title_en), periods(title_ko)
    en_values, ko_values = amount_values(title_en), amount_values(title_ko)
    return (len(en_periods) == len(ko_periods) == 1 and en_periods != ko_periods
            and (en_periods | ko_periods) <= periods(source)
            and bool(en_values) and en_values.keys() == ko_values.keys()
            and not unsupported_amounts(source, title_en) and not unsupported_amounts(source, title_ko))


_KO_CURRENCY = {"USD": "달러", "INR": "루피", "HKD": "홍콩달러", "SGD": "싱가포르달러", "CNY": "위안",
                "JPY": "엔", "IDR": "루피아", "VND": "동", "THB": "바트", "GBP": "파운드", "EUR": "유로",
                "PHP": "페소", "MYR": "링깃", "BDT": "타카"}


def _ko_amount(v: float) -> str:
    """금액을 한국어 표기로(2e11 → '2,000억', 1.6601e12 → '1조 6,601억', 4.05e8 → '4.05억')."""
    if v >= 1e16:
        gyeong, rest = int(v // 1e16), round((v % 1e16) / 1e12)
        return f"{gyeong}경" + (f" {rest:,}조" if rest else "")
    if v >= 1e12:
        jo, rest = int(v // 1e12), round((v % 1e12) / 1e8)
        return f"{jo}조" + (f" {rest:,}억" if rest else "")
    if v >= 1e8:
        return f"{float(f'{v / 1e8:.4g}'):,g}억".replace(",", "@").replace("@", ",")
    return f"{float(f'{v / 1e4:.4g}'):,g}만"


def korean_amount_hints(text: str) -> str:
    """원문(영문)의 금액을 코드로 정확히 환산한 한국어 표기 목록. 번역·요약 프롬프트에 붙여
    LLM이 crore·billion을 억·조로 직접 옮기다 자릿수를 틀리는 것을 막는다(2026-10-07 방글라데시
    'Tk20,000 crore → 2조 타카' 등이 재생성마다 반복). 1만 미만(주가 등)은 생략, 없으면 ''."""
    found = {"USD": usd_values(text), "INR": inr_values(text), **fx_values(text)}
    items = []
    for code, vals in found.items():
        for v in vals:
            s = f"{_ko_amount(v)} {_KO_CURRENCY[code]}"
            if v >= 1e4 and s not in items:
                items.append(s)
    if not items:
        return ""
    # 영어 출력에 '(100억 파운드)'처럼 병기되는 일이 있어 한국어 전용임을 명시(2026-10-22 GB 브리핑)
    return ("금액 한국어 표기(원문 금액을 코드로 환산한 정확한 값 — 단위를 직접 환산하지 말고 이 값을 그대로 쓸 것. "
            "한국어 문장에만 쓰고 영어 문장에는 원문 표기만, 한국어 병기 금지): "
            + "; ".join(items))


def source_amount_conflicts(texts: list[str]) -> dict[str, list[float]]:
    """여러 출처가 같은 사건의 단일 금액을 서로 다르게 보도하면 통화별 값을 반환한다.

    한 출처 안에 여러 금액이 있으면 총액·부분액을 함께 설명하는 기사일 수 있어 자동
    충돌 판정에서 제외한다. 각 출처에서 단일 금액만 명확한 경우에만 2% 허용오차로
    비교해 오탐보다 누락을 택한다.
    """
    conflicts: dict[str, list[float]] = {}
    for currency, extract in (("USD", usd_values), ("INR", inr_values)):
        singles = []
        for text in texts:
            values = extract(text or "")
            unique = []
            for value in values:
                if not any(abs(value - old) <= max(1, abs(old)) * 0.02 for old in unique):
                    unique.append(value)
            if len(unique) == 1:
                singles.append(unique[0])
        distinct = []
        for value in singles:
            if not any(abs(value - old) <= max(1, abs(old)) * 0.02 for old in distinct):
                distinct.append(value)
        if len(distinct) >= 2:
            conflicts[currency] = sorted(distinct)
    return conflicts
