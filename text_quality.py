"""번역에서 사라지는 수치 기준과 한국어의 가나 혼입 검사. 외부 호출 없음."""
import re

import numeric_guard

KANA_RE = re.compile(r'[\u3040-\u30ff]')
# 한국어 기사체의 한 글자 약칭(美·中·英·前·向 등)만 허용하고, 그 밖의 한자는 번역 누락으로 본다
# ('인력资源사회보장부', '证券거래소', '融資平台' — 2026-12 파일럿 피드백).
_HANJA_OK = '美中日英印韓北獨佛露伊濠前現新舊向産行號對與野株銀比發'
HANJA_LEAK_RE = re.compile(rf'(?![{_HANJA_OK}])[\u3400-\u9fff\uf900-\ufaff]')
_HANJA_GLOSS_RE = re.compile(r'\([\u3400-\u9fff\uf900-\ufaff]{1,6}\)')   # '주(州)'처럼 괄호 병기는 정상


def hanja_leak(text: str) -> bool:
    return bool(HANJA_LEAK_RE.search(_HANJA_GLOSS_RE.sub('', text or '')))


def foreign_script(text: str) -> bool:
    """한국어 출력에 일본어 가나나 번역 안 된 한자가 섞였는지."""
    return bool(KANA_RE.search(text or '') or hanja_leak(text))
_MONTHS = 'January February March April May June July August September October November December'.split()
_MOVE = re.compile(r'\b(?:down|up|fell|fall|drop|rose|rise|gain|lost|declin|slid|slump|plung|tumb|grew|growth|increas|decreas|jump|surg)', re.I)
_PCT = re.compile(r'\d+(?:\.\d+)?\s*%')


def _attached(pattern: str, text: str, pct):
    """비교 기준은 같은 문장의 가장 가까운 등락률에만 연결한다."""
    percentages = list(_PCT.finditer(text or ''))
    for marker in re.finditer(pattern, text or '', re.I):
        def distance(value):
            return max(marker.start()-value.end(), value.start()-marker.end(), 0)
        owner = min(percentages, key=distance, default=None)
        # 경제 캘린더의 '(YoY) above expectations (...) ... Actual (...)'는
        # 맨 앞 비교 기준을 예상치·실제치가 공유한다.
        shared_calendar = (percentages and marker.end() <= percentages[0].start()
                           and re.search(r'\b(?:above|below|matches)\s+(?:expectations?|forecasts?).*\bactual\b', text, re.I))
        if owner is None or (owner.start() != pct.start() and not shared_calendar) or distance(pct) > 90:
            continue
        gap = text[min(marker.end(), pct.end()):max(marker.start(), pct.start())]
        if not re.search(r'[.!?;]\s+|\n', gap):
            yield marker


def period_issues(source: str, output: str) -> list[str]:
    """출력에 남긴 등락률의 명시적 월간/전년/전월 기준이 사라졌는지 검사한다."""
    issues = []
    for m in _PCT.finditer(source or ''):
        matches = [p for p in _PCT.finditer(output or '') if p[0].replace(' ', '') == m[0].replace(' ', '')]
        if not matches:
            continue  # 제목에서 수치 자체를 생략하는 것은 허용한다.
        def retained(pattern):
            return any(any(_attached(pattern, output, p)) for p in matches)
        context = source[max(0, m.start()-90):m.end()+65]
        if not _MOVE.search(context):
            continue
        # 정책금리의 수준은 같은 문장에 다른 성장률이 있어도 등락률이 아니다.
        if re.search(r'\b(?:policy|interest|benchmark) rates?\s+(?:(?:is|was|were|held|set|kept)\s+)*(?:at|to|of)\s*$',
                     source[max(0,m.start()-70):m.start()], re.I):
            continue
        for pattern, target, label in (
            (r'year[- ]on[- ]year|\byoy\b', r'전년|year[- ]on[- ]year|\byoy\b', '전년 대비'),
            (r'month[- ]on[- ]month|\bmom\b', r'전월|month[- ]on[- ]month|\bmom\b', '전월 대비'),
            (r'quarter[- ]on[- ]quarter|\bqoq\b', r'전분기|quarter[- ]on[- ]quarter|\bqoq\b', '전분기 대비'),
        ):
            if any(_attached(pattern, source, m)) and not retained(target):
                issues.append(label)
        for marker in _attached(r'\bin\s+Q([1-4])\b', source, m):
            quarter = marker[1]
            if not retained(rf'{quarter}분기|\bQ{quarter}\b'):
                issues.append(f'{quarter}분기')
        months = '|'.join(_MONTHS)
        range_pattern = rf'\b(?:in|during|for|over)\s+(?:the\s+)?({months})\s*(?:[-–—]|to|through)\s*({months})\b'
        ranges = list(_attached(range_pattern, source, m))
        for marker in ranges:
            first, last = [_MONTHS.index(v.capitalize())+1 for v in marker.groups()]
            target = (rf'(?<!\d){first}(?:월)?\s*(?:[~\-–—]|월부터)\s*{last}월|'
                      rf'\b{marker[1]}\s*(?:[-–—]|to|through)\s*{marker[2]}\b')
            if not retained(target):
                issues.append(f'{first}~{last}월 누적')
        for n, month in enumerate(_MONTHS, 1):
            # 날짜(October 15)와 월간 실적(in October)을 구분한다.
            for marker in _attached(rf'\b(?:in|during|for|over)\s+{month}\b(?!\s+\d{{1,2}}\b)', source, m):
                if any(r.start() <= marker.start() < r.end() for r in ranges):
                    continue
                if not retained(rf'(?<!\d){n}월|\b{month}\b|월간|한\s*달'):
                    issues.append(f'{n}월 월간')
    return list(dict.fromkeys(issues))


def korean_issues(source: str, output: str, *, headline: bool = False) -> list[str]:
    errors = ['한국어에 가나 혼입'] if KANA_RE.search(output or '') else []
    if hanja_leak(output):
        errors.append('한국어에 한자 혼입')
    if headline:
        errors += [f'수치 기간 누락: {p}' for p in period_issues(source, output)]
    return errors


def has_briefing_evidence(title: str, summary: str) -> bool:
    """제목 재탕·구체 정보 부재를 명시한 요약은 브리핑 근거로 쓰지 않는다."""
    if not (summary or '').strip():
        return False
    summary = re.sub(r'\s+', ' ', summary).strip()
    normalize = lambda value: re.sub(r'[\W_]+', ' ', value or '').strip().lower()
    head, text = normalize(title), normalize(summary)
    # 한 문장으로 결정을 전달하는 제목은 유효하다. 반복문·행사 표제만 걸러낸다.
    if head and not text.replace(head, '').strip() and (
            text != head or re.search(r'opening remarks|press conference|transcript|모두발언|연설문', head)):
        return False
    limited = re.search(
        r'(?:source text|provided (?:text|source|summary)|available (?:source text|text|information))'
        r'.{0,100}(?:limited to (?:the )?(?:title|headline)|'
        r'(?:does not|do not) (?:provide|include|contain) (?:any )?(?:specific|concrete) (?:figures|details|information)|'
        r'(?:specific|concrete) (?:figures|details|policy decisions).{0,40}(?:cannot|can not) be confirmed)|'
        r'\bsource(?: text(?: provided| supplied)?| article)? (?:provides?|contains?|includes?) only (?:a |the )?(?:headline|title)|'
        r'\bsource text(?: provided| supplied)? is (?:a |the )?(?:headline|title).{0,50}\bonly\b|'
        r'원문.{0,45}(?:제목.{0,25}(?:한정|반복)|구체.{0,25}확인할 수 없)',
        summary, re.I)
    return not bool(limited)


def informationless_index_recap(title: str, summary: str) -> bool:
    """지수 수치를 전혀 확보하지 못한 정형 마감 기사만 제외한다."""
    return bool(re.search(r'how major .*stock indexes fared', title or '', re.I)
                and re.search(r'not available|unavailable|no further (?:figures|numbers)|not .*provided', summary or '', re.I)
                and not re.search(r'\d[\d,.]*\s*(?:%|points?|포인트)', summary or '', re.I))

# ── 요약 속 '원문은 제목만…' 류 메타 문장 제거 (2026-12-21) ──
# 본문 없이 제목·짧은 스니펫만으로 만든 요약에 모델이 "확보된 원문은 제목에 한정되어 … 확인되지 않는다"
# 같은 자기 설명을 붙여 모달에 그대로 노출됐다(12/15~21 카드 360장 중 120장). 프롬프트로는 안 막혀
# 저장된 문장을 노출 직전에 결정적으로 지운다. 원문·제목 같은 '자료' 명사와 '확인 불가' 류 서술이
# 한 문장에 함께 있을 때만 지운다 — "사망자 수는 확인되지 않았다" 같은 기사 사실은 남는다.
_META_SRC_KO = (r'원문|전문(?:이|은|을|만)|제목(?:과|만|에|이|뿐|수준|으로)|헤드라인|요약문|발췌|리드(?:만|문)|'
                r'기사 본문|보도 내용|(?:이|해당|확보된|제공된|공급된|입수 가능한|확인 가능한|원문) ?(?:자료|텍스트|내용|정보)|'
                r'유료 (?:장벽|구독)|페이월|이번 요약|기사 요약|보도(?:만으로는|에서는)|출처만으로는')
_META_LIM_KO = (r'확인되지 않|확인할 수 없|확인하지 못|확인이 어렵|확인 불가|한정되|한정돼|그쳐|그친다|그치며|'
                r'담겨 있지 않|담고 있지 않|제공되지 않|명시되어 있지 않|명시돼 있지 않|명시되지 않|'
                r'포함되어 있지 않|포함돼 있지 않|포함되지 않|나와 있지 않|알 수 없|끊겨|잘려|열람되지 않|열람할 수 없|'
                r'이 전부|만 확인되|에 근거하|을 바탕으로 작성|를 바탕으로 작성|밝히지 않')
_META_SRC_EN = (r'\b(?:source (?:text|material|article|content|snippet)s?|the (?:article|report|piece|source)\b|'
                r'headlines?|snippets?|standfirst|excerpts?|full (?:text|article|story)|paywall|(?:the )?(?:available )?reporting(?: available)?|'
                r'(?:available|provided|supplied) (?:text|material|information|summary|excerpt|content)|this summary)')
_META_LIM_EN = (r'\b(?:not available|unavailable|does not (?:say|specify|include|provide|give|detail|state|mention)|'
                r"doesn't (?:say|specify|include|provide|give)|is limited to|are limited to|limited to (?:a|the)|"
                r'not specified|not (?:stated|disclosed|detailed) in|unclear from|no further|only (?:a|the) (?:headline|snippet)|'
                r'cut off|truncated|behind a paywall|is based (?:only )?on|could not be (?:confirmed|verified)|'
                r'cannot be (?:confirmed|verified|determined)|not (?:included|provided))')
_META_KO_RE = re.compile(rf'(?:{_META_SRC_KO}).*?(?:{_META_LIM_KO})|(?:{_META_LIM_KO}).*?(?:{_META_SRC_KO})'
                         rf'|^(?:따라서|이에 따라|이 때문에)\b.*?(?:{_META_LIM_KO})')
_META_EN_RE = re.compile(rf'(?:{_META_SRC_EN}).*?(?:{_META_LIM_EN})|(?:{_META_LIM_EN}).*?(?:{_META_SRC_EN})', re.I)
_SENT_SPLIT = re.compile(r'(?<=[.!?。])\s+')
_ABBR_END = re.compile(r'(?:\b(?:[A-Z]\.){1,3}|\b(?:Mr|Ms|Mrs|Dr|Inc|Co|Ltd|Corp|No|St|vs|Jan|Feb|Mar|Apr|Jun|Jul|Aug|'
                       r'Sep|Sept|Oct|Nov|Dec|e\.g|i\.e|approx|est)\.)$')


def _sentences(par: str) -> list[str]:
    out: list[str] = []
    for piece in _SENT_SPLIT.split(par):
        if out and _ABBR_END.search(out[-1]):
            out[-1] = f'{out[-1]} {piece}'
        else:
            out.append(piece)
    return out


def is_meta_sentence(sentence: str) -> bool:
    return bool(_META_KO_RE.search(sentence) or _META_EN_RE.search(sentence))


def strip_meta_sentences(text: str) -> str:
    """요약에서 출처 자료의 한계를 설명하는 메타 문장만 지운다(문단 구분 유지)."""
    if not text:
        return text or ''
    parts = re.split(r'(\n+)', text)
    kept: list[str] = []
    for part in parts:
        if not part or part.startswith('\n'):
            kept.append(part)
            continue
        sents = [s for s in _sentences(part.strip()) if s and not is_meta_sentence(s)]
        kept.append(' '.join(sents))
    out = ''.join(kept)
    out = re.sub(r'\n{3,}', '\n\n', re.sub(r'(?:^\n+|\n+$)', '', out))
    return re.sub(r'\n+(?=\n\n)', '', out).strip()


_NUM_WORDS = {w: str(i) for i, w in enumerate(
    'one two three four five six seven eight nine ten'.split(), 1)}
_NUM_WORD_KO = re.compile(r'(?<![A-Za-z])(' + '|'.join(_NUM_WORDS) + r')\s?(?=개월|개|년|명|곳|건|주(?:간|일)?\s|차례|배|가지|일(?:간)?\s)', re.I)


def fix_number_words(text: str) -> str:
    """'two개월' → '2개월' — 금액 표기 보존 지시를 따르다 영어 수사를 그대로 둔 번역(12/22 VN 브리핑)."""
    return _NUM_WORD_KO.sub(lambda m: _NUM_WORDS[m[1].lower()], text or '')


_HANGUL_RE = re.compile(r'[가-힣]')


def localize_korean(node):
    """export payload의 한국어 문자열에서 영어식 금액·수사를 한국어 표기로 바꾼 사본을 돌려준다.
    한글이 없는 문자열(영어 제목 등)과 *_en 필드는 그대로 둔다."""
    if isinstance(node, dict):
        return {k: v if k.endswith('_en') else localize_korean(v) for k, v in node.items()}
    if isinstance(node, list):
        return [localize_korean(x) for x in node]
    if isinstance(node, str) and _HANGUL_RE.search(node):
        return fix_number_words(numeric_guard.amounts_to_korean(node))
    return node


def clean_meta_in_payload(node) -> None:
    """export payload의 기사 카드(q/q_en/expanded_summary/_en)에서 메타 문장을 제자리 제거.
    - 카드 요약(q)은 전부 지워지면 원문 유지(빈 카드 방지).
    - 긴 요약은 한쪽이라도 비면 양쪽을 비운다 — 모달은 긴 요약이 없으면 q로 폴백하는데, 한쪽만
      비면 한국어 화면에 영문 긴 요약이 뜬다(shared-modal.js 폴백 순서)."""
    if isinstance(node, list):
        for x in node:
            clean_meta_in_payload(x)
        return
    if not isinstance(node, dict):
        return
    for k in ('q', 'q_en'):
        if isinstance(node.get(k), str) and node[k]:
            c = strip_meta_sentences(node[k])
            if c:
                node[k] = c
    if 'expanded_summary' in node or 'expanded_summary_en' in node:
        ko, en = node.get('expanded_summary') or '', node.get('expanded_summary_en') or ''
        cko, cen = strip_meta_sentences(ko), strip_meta_sentences(en)
        if (ko and not cko) or (en and not cen):
            cko = cen = ''
        if 'expanded_summary' in node:
            node['expanded_summary'] = cko
        if 'expanded_summary_en' in node:
            node['expanded_summary_en'] = cen
    for v in node.values():
        if isinstance(v, (dict, list)):
            clean_meta_in_payload(v)


# ── 제목만 있는 기사 판정 (2026-12-21) ──
# 본문 없이 제목(+짧은 RSS 스니펫)만으로 만든 카드가 국가 탭의 36%(12/15~21, 130/360)였고, 모델이
# 제목에 없는 해석("시장은 … 받아들일 수 있다")이나 남의 발언("분석가들은 …")을 지어냈다.
def source_body_len(title: str | None, summary: str | None, full_text_len: int | None) -> int:
    """원문에서 제목을 뺀 실제 본문 길이(자). RSS 요약의 HTML 태그·제목 반복은 뺀다."""
    import html as _html
    t = (title or '').strip()
    s = _html.unescape(re.sub(r'<[^>]+>', ' ', summary or ''))
    for piece in sorted({t, re.sub(r'\s+-\s+[^-]+$', '', t)}, key=len, reverse=True):
        if piece:
            s = s.replace(piece, ' ')
    s = re.sub(r'\s+', ' ', s).strip()
    return max(int(full_text_len or 0), len(s))


def padded_translation(en: str | None, ko: str | None) -> bool:
    """영문 기준본은 한 문장인데 한국어가 두 문장 이상 — 번역 단계가 배경·전망을 지어 붙인 경우.

    12/22 점검: 한 문장 영문 182건 전부가 해당("…전망이다", "…확인되지 않았다" 등 원문에 없는 문장)."""
    def count(t):
        return sum(len(_sentences(p.strip())) for p in (t or '').split('\n') if p.strip())
    return count(en) == 1 and count(ko) > 1


# 뒤집어도 영어·베트남어·인니어 단어가 아닌 흔한 기능어만(ta·sa·si·sah는 현지어라 제외) — 510351 줄은 기존 목록에선 'dna' 하나뿐이라 안 걸렸다(2026-12-22).
_REV_WORDS = re.compile(r'(?<![a-z])(?:eht|dna|fo|ot|ni|taht|htiw|rof|yb|eb|nac|lliw|morf|esuaceb)(?![a-z])', re.I)
_FWD_WORDS = re.compile(r'(?<![a-z])(?:the|and|of|that|with|for)(?![a-z])', re.I)


def drop_reversed_lines(text: str | None) -> str:
    """글자 순서가 뒤집힌 문단을 뺀다. 방콕포스트는 첫 문단 뒤를 거꾸로 적어 보내 랭커에 읽을 수 없는 글이
    들어갔다(11/20~12/22 29건, article_id=510351은 매일 채점 실패). 되돌려 읽지 않고 없는 본문으로 친다."""
    return '\n'.join(l for l in (text or '').split('\n')
                     if not (len(_REV_WORDS.findall(l)) >= 2 and not _FWD_WORDS.search(l)))


def first_sentence(text: str | None) -> str:
    """첫 문단의 첫 문장(약어 'U.S.' 등은 자르지 않음)."""
    par = next((p.strip() for p in (text or '').split('\n') if p.strip()), '')
    sents = _sentences(par)
    return sents[0] if sents else par
