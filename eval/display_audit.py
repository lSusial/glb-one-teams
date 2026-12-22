"""표시 감사 — export 결과(화면에 실제 나가는 카드)의 신뢰성 문제를 자동 점검한다 (2026-09-21).

"화면에서 볼 때마다 하나씩 나온다"는 문제를 사람 눈 대신 코드로 훑기 위한 읽기 전용 리포트.
LLM 호출·DB 쓰기 없음. export 직후 돌린다:

  python3 eval/display_audit.py                    # data/export + data/news.db
  python3 eval/display_audit.py --export-dir X --db Y --stale-days 3 --json

점검 항목 (카드 = export JSON 안의 기사 항목)
  1 EMPTY_SUMMARY      요약(q/expanded)이 비어 있는 카드 — 모달에 '요약 없음'이 뜬다
  2 STALE              게시 후 N일 넘은 기사가 국가 탭에 노출
  3 PREVIEW_SHOWN      '결정 임박/ahead of…' 예고 기사가 결정 후에도 노출(2일 이상 경과)
  4 COUNTRY_MISMATCH   국가 탭의 카드가 그 나라를 다룬 기사가 아님(주제국가≠탭)
  5 NEAR_DUP_IN_TAB    같은 탭 안에서 같은 사건으로 보이는 카드 3건 이상 뭉침
  6 JUNK_TITLE         'Index of /', 404, 봇차단 등 쓰레기 제목
  7 UNRELATED_LINKS    모달 '관련 기사 링크'가 본 기사와 무관해 보임(요약 겹침 낮음)
  8 TITLE_SUMMARY_GAP  제목과 요약이 거의 안 겹침(요약 오류·엉뚱한 본문 의심)
  9 HIDDEN_NEWER_REP   AI 중복판정에서 더 새롭고 점수 같거나 높은 기사가 오래된 대표 밑에 숨음
 10 THIN_TABS          노출 0~1건인 국가 탭
 11 SELF_TITLE_MISMATCH 모달 '관련 기사 링크'의 자기참조(rl[0])가 카드 헤드라인과 다른 제목으로
                        표시됨 — url은 같은데 원문(raw) 제목을 써서 다른 기사처럼 보이는 버그
                        (2026-09-22 인도 탭 '러시아 제재법' 기사에서 실제 발견)
 12 HIGHLIGHT_SOURCE_MISSING 홈 탑이슈에 검증된 source_article_ids가 없음
 13 HIGHLIGHT_SOURCE_INVALID 저장된 근거 ID가 DB·export 근거 기사와 일치하지 않음
 14 AMOUNT_MISMATCH    카드(제목·요약·모달)·국가 브리핑·주간 요약의 한국어 금액(USD·INR)이 영문과 다름
                        (2026-09-28 인도 RBI 모달 $18.65 billion → "$18.65억", Rs 10,000 crore → "1조 루피" 등)
 15 STALE_WEEKLY       주간 탭이 기준일보다 14일 넘게 지난 주를 보여줌(주간 브리핑 미생성)
 16 STALE_SPARK        지표 탭 6개월 추세(주봉) 마지막 점이 기준일보다 13일 넘게 지남(주 1회 indicators-history 미실행)
 17 SUPERSEDED         같은 탭에 연기·취소 등 후속 기사가 있는데 이전 예고성 기사가 함께 노출
                        (2026-09-28 IN 탭 '3일 파업 28일 개시' 옆에 '파업 연기'가 이미 있었음)
 18 KO_MISSING         한국어 요약(q)이 비어 한국어 화면에 영어 요약이 뜨는 카드 — 번역 대상 누락·거절
 19 SOURCE_AMOUNT_CONFLICT 다출처 종합 후보의 단일 금액이 출처끼리 충돌해 종합을 보류한 기사
 20 PAST_DEADLINE      만료·시행·마감 등 앞으로의 일로 쓴 날짜가 기준일보다 이미 지남
                       (2026-10-07 CN 희토류 유예 '2025-11-10 만료' — 실제 2026, 연도 오류). 과거형 배경 날짜는 제외
 21 CATEGORY_MISMATCH  지정학(geopolitics) 분류인데 본문에 지정학 신호(전쟁·제재·관세·선거·군사 등)가 없음
                       (2026-10-08 KB은행 협동조합 인수설 부인 = 지배구조·규제 기사가 markets+geopolitics)
 22 POLICY_RATE_STALE  정책금리 표(config.POLICY_RATES) 결정일 이후 기사 2건 이상이 다른 금리 결정을 보도
                       (2026-12 파일럿 피드백 — BI-Rate 11·12월 인상 등 4개국 미반영)
등급: BLOCKING(--strict 시 배포 차단) = 탑이슈 출처 무결성·금액 오류·쓰레기 제목. 나머지는 검토 경고.
STALE_DAILY_BRIEFING / DAILY_BRIEFING_MISSING: 화면 기준일과 다른 일일 브리핑·미갱신 상태 경고.
'점검 통과'가 '정확함'을 뜻하진 않는다 — 규칙으로 잡히는 결함만 센다.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import db  # noqa: E402
import export_json  # noqa: E402
import indicators  # noqa: E402
import llm_dedup as L  # noqa: E402
import numeric_guard  # noqa: E402
import text_quality  # noqa: E402

JUNK_RE = re.compile(
    r"^index of /|wp-content|^404\b|not found|just a moment|access denied|attention required|"
    r"enable javascript|captcha|cloudflare|are you a robot|^subscribe|^sign in|^log in|page unavailable",
    re.I)


# 배포 전 차단 — 화면에 틀린 사실(출처 없는 탑이슈·틀린 금액)이나 기사 아닌 페이지가 나가는 경우만.
# 규칙 기반 추정(날짜·분류·관련성·중복 등)은 오탐 여지가 있어 검토 경고로 남긴다.
BLOCKING = ("HIGHLIGHT_SOURCE_MISSING", "HIGHLIGHT_SOURCE_INVALID", "AMOUNT_MISMATCH", "JUNK_TITLE")

_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_DATE = (r"(?P<mon>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
         r"Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+(?P<day>\d{1,2}),?\s+(?P<year>20\d\d)")
# 앞으로의 일을 말하는 동사 바로 뒤(30자 안) 날짜만 본다 — 'was formalized on Nov 7, 2025' 같은 배경 날짜 제외
_FORWARD_DATE_RE = re.compile(
    r"\b(?:expires?|expiring|will expire|(?:is )?set to (?:expire|take effect)|takes? effect|will take effect|"
    r"comes? into (?:force|effect)|goes into effect|effective (?:from|on)|deadline (?:of|on|is)|due (?:on|by)|"
    r"scheduled (?:for|on)|will be (?:held|decided|announced|implemented|enforced))\b[^.;]{0,30}?" + _DATE, re.I)
_KO_FORWARD_DATE_RE = re.compile(
    r"(?P<year>20\d\d)년\s*(?P<mon>\d{1,2})월\s*(?P<day>\d{1,2})일\s*(?:에|부터|까지)?\s*"
    r"(?:만료|시행|발효|마감)(?:되|될|된다|하|할|예정)")


def past_deadlines(text: str | None, as_of: date) -> list[tuple[str, date]]:
    """text에서 '만료·시행·마감' 등 앞으로의 일로 쓴 날짜 중 as_of보다 앞선 것 [(원문 구절, 날짜)]."""
    out = []
    for rx, ko in ((_FORWARD_DATE_RE, False), (_KO_FORWARD_DATE_RE, True)):
        for m in rx.finditer(text or ""):
            mon = int(m["mon"]) if ko else _MONTHS[m["mon"][:3].lower()]
            try:
                d = date(int(m["year"]), mon, int(m["day"]))
            except ValueError:
                continue
            if d < as_of:
                out.append((m.group(0), d))
    return out


import category_guard

_GEO_SIGNAL_RE = category_guard.GEO_SIGNAL_RE    # eval/·production(category_guard.py) 공용
_GOVERNANCE_RE = category_guard.GOVERNANCE_RE
# 헤드라인이 반올림 표현("nears $1 trillion")을 쓰고 본문이 정확한 수치($938 billion)를
# 쓰는 건 번역 오류가 아니라 원문 저널리즘 관행이다(2026-10-15 CN 무역흑자 기사로 발견).
# AMOUNT_MISMATCH의 (q_en, t_en) 비교(제목↔요약 둘 다 영어 — 통화 바꿔치기 탐지용)에서만
# 이 표현이 제목에 있으면 건너뛴다.
_ROUNDING_RE = re.compile(
    r"\b(?:near(?:s|ing)?|approach(?:es|ing)?|top(?:s|ping)?|surpass(?:es|ing)?|"
    r"exceed(?:s|ing)?|close to|cusp of|verge of|brink of|edge(?:s|ing)? (?:toward|past)|"
    r"on track to)\b", re.I)



def _title_sums_summary(t_en: str, q_en: str) -> bool:
    """제목 금액이 요약 금액 두 개의 합이면 True — 'SpaceX $2조 + Tesla $1.5조 = $3.5 trillion merger'
    같은 합산 표기(2026-10-22). (q_en, t_en) 비교에서만 쓴다."""
    q = numeric_guard.usd_values(q_en)
    sums = [a + b for i, a in enumerate(q) for b in q[i + 1:]]
    t = [v for v in numeric_guard.usd_values(t_en)
         if not any(abs(v - s) <= abs(s) * 0.02 for s in q)]
    return bool(t) and all(any(abs(v - s) <= s * 0.02 for s in sums) for v in t)

def _title_amount_from_source(t_en: str, raw_title: str) -> bool:
    """영문 제목 금액이 전부 원문 제목에 같은 통화로 있으면 True — 'The Philippines and the $100 Oil Shock'처럼
    원문 헤드라인의 금액을 옮긴 것은 번역 오류가 아니다(2026-10-23 배포 차단 오탐). (q_en, t_en) 비교에서만 쓴다."""
    return bool(numeric_guard.amount_values(t_en or "")) and not numeric_guard.unsupported_amounts(
        raw_title or "", t_en or "")

def category_mismatch(card) -> str | None:
    """지정학(geopolitics) 주·보조 분류인데 영문 본문에 지정학 신호가 하나도 없으면 사유 문자열.
    실측(9/23~10/8 카드 43건 중 10건 표시): 은행 파산·소비자 부채·제인스트리트 소송·KB 협동조합 등.
    판정 로직은 category_guard.py 공용(production의 fix_ungrounded_geo()와 동일 규칙)."""
    if "geopolitics" not in (card.get("c"), card.get("c2")):
        return None
    text = " ".join(card.get(k) or "" for k in ("t_en", "q_en", "expanded_summary_en"))
    reason = category_guard.ungrounded_geo_reason(text)
    return f"지정학 {reason}" if reason else None


def walk(o, path=""):
    """export JSON 안의 카드({t, u} 를 가진 dict)를 (경로, 카드)로 순회."""
    if isinstance(o, dict):
        if "t" in o and "u" in o:
            yield path, o
            return
        for k, v in o.items():
            yield from walk(v, f"{path}/{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from walk(v, f"{path}[{i}]")


def load_cards(export_dir: Path):
    """[(file, where, cc_tab_or_None, card)] — countries.json은 국가 탭별로 cc를 붙인다."""
    out = []
    for name in ("countries", "pulse", "topics"):
        p = export_dir / f"{name}.json"
        if not p.exists():
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        if name == "countries":
            for c in d.get("countries", []):
                for a in c.get("articles", []):
                    out.append((name, f"국가탭 {c['cc']}", c["cc"], a))
            for sec in ("non_presence", "korean_fi", "personnel"):
                for a in (d.get(sec) or {}).get("articles", []):
                    out.append((name, sec, None, a))
        else:
            for path, card in walk(d):
                out.append((name, path.split("[")[0], card.get("cc"), card))
    return out


def snapshot(export_dir: Path) -> date:
    try:
        d = json.loads((export_dir / "countries.json").read_text(encoding="utf-8"))
        return datetime.strptime(d["snapshot_date"], "%Y-%m-%d").date()
    except Exception:
        return date.today()


def short(card, n=52):
    return f"{card.get('d', '')} {(card.get('t') or card.get('t_en') or '')[:n]}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--export-dir", default=str(config.EXPORT_DIR))
    ap.add_argument("--db", default=str(config.DB_PATH))
    ap.add_argument("--stale-days", type=int, default=3)
    ap.add_argument("--json", action="store_true", help="요약 집계를 JSON 한 줄로도 출력")
    ap.add_argument("--strict", action="store_true", help="BLOCKING 항목이 하나라도 있으면 종료코드 1(배포 차단)")
    ap.add_argument("--hold-out", help="BLOCKING 항목의 대상(기사 링크·브리핑)을 JSON으로 저장 — "
                                       "deploy_web.sh가 AI 재보정·보류 export에 쓴다")
    args = ap.parse_args()

    export_dir = Path(args.export_dir)
    cards = load_cards(export_dir)
    today = snapshot(export_dir)
    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    tabs = [(w, cc, a) for f, w, cc, a in cards if f == "countries" and w.startswith("국가탭")]

    issues: dict[str, list[str]] = {}
    # BLOCKING 대상 — links: {url: [[영문 필드, 한글 필드, 영문, 한글], ...]}, briefs: [[cc, 유형]]
    hold = {"links": {}, "briefs": []}

    def add(key, msg, link=None, pair=None, brief=None):
        issues.setdefault(key, []).append(msg)
        if link:
            hold["links"].setdefault(link, [])
            if pair:
                hold["links"][link].append(pair)
        if brief and list(brief) not in hold["briefs"]:
            hold["briefs"].append(list(brief))

    @lru_cache(maxsize=None)
    def db_row(link):
        return db.article_by_url(conn, link)

    # 12~13 홈 탑이슈 출처 무결성. 새 계약은 생성 시 검증된 article_id를 저장하고
    # export가 해당 기사 카드를 source_articles로 직접 포함해야 한다.
    try:
        pulse = json.loads((export_dir / "pulse.json").read_text(encoding="utf-8"))
    except Exception:
        pulse = {}
    for i, h in enumerate(pulse.get("daily_highlights") or [], 1):
        head = (h.get("headline_ko") or h.get("headline_en") or "")[:52]
        ids = []
        for value in h.get("source_article_ids") or []:
            try:
                aid = int(value)
            except (TypeError, ValueError):
                continue
            if aid not in ids:
                ids.append(aid)
        if not ids:
            add("HIGHLIGHT_SOURCE_MISSING", f"Top {i} '{head}'")
            continue
        placeholders = ",".join("?" for _ in ids)
        found = {r[0] for r in conn.execute(
            f"SELECT article_id FROM articles_raw WHERE article_id IN ({placeholders})", ids)}
        exported = {int(a["article_id"]) for a in (h.get("source_articles") or [])
                    if isinstance(a, dict) and str(a.get("article_id", "")).isdigit()}
        if found != set(ids) or exported != set(ids):
            add("HIGHLIGHT_SOURCE_INVALID",
                f"Top {i} '{head}' · 저장={ids} DB={sorted(found)} export={sorted(exported)}")

    # 1 EMPTY_SUMMARY  (모든 파일의 카드)
    seen = set()
    for f, w, cc, a in cards:
        if not (a.get("q") or a.get("q_en") or a.get("expanded_summary") or a.get("expanded_summary_en")):
            k = (a["u"], w)
            if k not in seen:
                seen.add(k)
                add("EMPTY_SUMMARY", f"[{f}:{w}] {short(a)} (score={a.get('score')})")

    checked_quality = set()
    for f,w,cc,a in cards:
        if a.get('u') in checked_quality:
            continue
        checked_quality.add(a.get('u'))
        for field in ('t','q','expanded_summary'):
            if text_quality.foreign_script(a.get(field) or ''):
                add('LANGUAGE_LEAK',f'[{f}:{w}] {field}: {short(a)}')
        periods = text_quality.period_issues(a.get('t_en') or '', a.get('t') or '')
        if periods:
            add('PERIOD_MISSING',f'[{f}:{w}] {periods}: {short(a)}')
    for i,h in enumerate(pulse.get('daily_highlights') or [],1):
        source = ' '.join((a.get('t_en') or '')+' '+(a.get('q_en') or '')
                          for a in h.get('source_articles') or [])
        for field in ('headline_en','headline_ko'):
            periods = text_quality.period_issues(source,h.get(field) or '')
            if periods:
                add('PERIOD_MISSING',f'Top {i} {field}: {periods}')
        if text_quality.foreign_script(h.get('headline_ko') or ''):
            add('LANGUAGE_LEAK',f'Top {i} headline_ko')

    # 2 STALE / 3 PREVIEW_SHOWN (국가 탭)
    for w, cc, a in tabs:
        try:
            age = (today - datetime.strptime(a["d"], "%Y-%m-%d").date()).days
        except Exception:
            continue
        if age >= args.stale_days and not (cc in config.THIN_COUNTRY_CODES and age < config.THIN_COUNTRY_DAYS):
            add("STALE", f"[{w}] {age}일 전 · {short(a)}")
        if age >= 2 and L.is_preview(a.get("t_en"), a.get("t")):
            add("PREVIEW_SHOWN", f"[{w}] 예고성 기사가 {age}일째 노출 · {short(a)}")

    # 4 COUNTRY_MISMATCH (국가 탭 vs 주제국가)
    for w, cc, a in tabs:
        r = db_row(a["u"])
        if r and r["primary_country"] and r["primary_country"] not in (cc,):
            tag = "GLOBAL" if r["primary_country"] == "GLOBAL" else r["primary_country"]
            add("COUNTRY_MISMATCH", f"[{w}] 주제국가={tag} · {short(a)}")

    # 5 NEAR_DUP_IN_TAB (같은 탭 안 근접중복 뭉침: 겹침 ≥ 0.3인 카드끼리 연결요소 3건+)
    by_tab: dict[str, list] = {}
    for w, cc, a in tabs:
        by_tab.setdefault(w, []).append(a)
    for w, arts in by_tab.items():
        toks = [L._tokens((a.get("t_en") or "") + " " + (a.get("q_en") or "")) for a in arts]
        parent = list(range(len(arts)))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for i in range(len(arts)):
            for j in range(i + 1, len(arts)):
                if L.overlap(toks[i], toks[j]) >= 0.3:
                    parent[find(i)] = find(j)
        comps: dict[int, list] = {}
        for i in range(len(arts)):
            comps.setdefault(find(i), []).append(i)
        for comp in comps.values():
            if len(comp) >= 3:
                add("NEAR_DUP_IN_TAB", f"[{w}] 같은 사건 {len(comp)}건 · " +
                    " | ".join((arts[i].get("t_en") or arts[i].get("t") or "")[:34] for i in comp[:3]))

    # 6 JUNK_TITLE / 8 TITLE_SUMMARY_GAP / 7 UNRELATED_LINKS
    for f, w, cc, a in cards:
        title = a.get("t_en") or a.get("t") or ""
        if JUNK_RE.search(title.strip()) or JUNK_RE.search(a.get("t") or ""):
            add("JUNK_TITLE", f"[{f}:{w}] {short(a, 80)}", link=a.get("u"))
        summ = a.get("q_en") or a.get("expanded_summary_en") or ""
        tt, st = L._tokens(title), L._tokens(summ)
        if len(tt) >= 3 and len(st) >= 5 and L.overlap(tt, st) < 0.1:
            add("TITLE_SUMMARY_GAP", f"[{f}:{w}] 제목↔요약 겹침 {L.overlap(tt, st):.2f} · {short(a)}")
        rl0 = (a.get("rl") or [None])[0]
        if rl0 and rl0.get("u") == a.get("u"):
            head_tk = L._tokens((a.get("t") or "") + " " + (a.get("t_en") or ""))
            self_tk = L._tokens(rl0.get("t") or "")
            if len(head_tk) >= 3 and len(self_tk) >= 3 and L.overlap(head_tk, self_tk) < 0.15:
                add("SELF_TITLE_MISMATCH",
                    f"[{f}:{w}] 카드 제목 '{short(a, 40)}' ↔ 관련링크 자기참조 '{(rl0.get('t') or '')[:40]}'")
    checked_links = set()
    for f, w, cc, a in cards:
        rl = a.get("rl") or []
        base = L._tokens(a.get("q_en") or a.get("t_en") or "")
        rep = db_row(a["u"]) or {"title": a.get("t_en") or "", "title_en": a.get("t_en"),
                                 "summary_en": a.get("q_en")}
        for x in rl[1:]:
            pair = (a.get("u"), x.get("u"))
            if pair in checked_links:
                continue
            checked_links.add(pair)
            r = db_row(x["u"])
            if not r:
                continue
            ov = L.overlap(base, L._tokens((r["title"] or "") + " " + (r["summary_en"] or "")))
            # export와 같은 기준(겹침 + 제목의 같은 기관·기업·정책 앵커) — 공통 주제어만 겹친 연결을 잡는다
            if not export_json._same_story_for_link(rep, r):
                add("UNRELATED_LINKS", f"[{f}:{w}] {short(a, 34)} ↔ 관련: {(x.get('t') or '')[:40]} (겹침 {ov:.2f})")

    # 9 HIDDEN_NEWER_REP (더 새 기사뿐 아니라 더 높은 점수의 기사나 ACTIVE 자식이
    # 비노출 대표 밑에 숨은 경우도 포함한다. 대표>=55 조건을 걸면 가장 심각한 후자를 놓친다.)
    # 동점(child_score == rep_score)일 때는 llm_dedup.pick_rep()이 "게시 최신"보다 "현지언론
    # 우선"을 먼저 본다 — 대표 매체가 주제국가 소속이고 자식 매체는 아니면, 자식이 하루
    # 늦게 나왔어도 대표 유지가 의도된 결과다(2026-10-16, NYT·US보도 vs NHK World 등).
    # 그 경우만 거짓양성이므로 제외한다. 점수가 다르면(자식이 더 높음) 여전히 그대로 잡는다.
    # media_sources·source_id가 없는 구형/최소 스키마에서도 동작하도록 있을 때만 조인한다.
    article_cols = {c[1] for c in conn.execute("PRAGMA table_info(articles_raw)")}
    has_media_join = "source_id" in article_cols and conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='media_sources'").fetchone()
    if has_media_join:
        media_select = (", mc.primary_country_code c_media_cc, mr.primary_country_code r_media_cc, "
                        "mc.tier c_tier, mr.tier r_tier, "
                        f"{db.effective_country_expr(article_alias='r', media_alias='mr')} AS subject")
        media_join = ("JOIN media_sources mc ON mc.source_id = c.source_id "
                      "JOIN media_sources mr ON mr.source_id = r.source_id")
    else:
        media_select, media_join = (", NULL c_media_cc, NULL r_media_cc, NULL c_tier, NULL r_tier, "
                                    "NULL subject"), ""
    for r in conn.execute(
            f"""SELECT c.article_id cid, COALESCE(c.title_en,c.title) ct,
                      c.published_at cp, c.ai_score cs,
                      r.article_id rid, COALESCE(r.title_en,r.title) rt,
                      r.published_at rp, r.ai_score rs
                      {media_select}
               FROM articles_raw c JOIN articles_raw r ON r.article_id = c.duplicate_of
               {media_join}
               WHERE c.dup_by_ai = 1 AND r.duplicate_of IS NULL
                 AND r.published_at >= date(?, '-6 day')""",
            (today.isoformat(),)):
        meta = {
            r["cid"]: {"score": r["cs"], "pub": r["cp"], "titles": [r["ct"]], "media_cc": r["c_media_cc"],
                       "tier": r["c_tier"]},
            r["rid"]: {"score": r["rs"], "pub": r["rp"], "titles": [r["rt"]], "media_cc": r["r_media_cc"],
                       "tier": r["r_tier"]},
        }
        if L.pick_rep([r["rid"], r["cid"]], meta, r["subject"]) == r["cid"]:
            add("HIDDEN_NEWER_REP",
                f"대표 {r['rp'][:10]} {r['rs']}점 '{(r['rt'] or '')[:38]}' 밑에 "
                f"자식 {r['cp'][:10]} {r['cs']}점 '{(r['ct'] or '')[:38]}'")

    # 10 THIN_TABS
    counts = {}
    for w, cc, a in tabs:
        counts[cc] = counts.get(cc, 0) + 1
    try:
        d = json.loads((export_dir / "countries.json").read_text(encoding="utf-8"))
        for c in d.get("countries", []):
            n = counts.get(c["cc"], 0)
            if n <= 1:
                add("THIN_TABS", f"{c['cc']} 노출 {n}건")
    except Exception:
        pass

    # 14 AMOUNT_MISMATCH — 저장 시점에 검증이 없던 필드(모달 긴 요약 등)도 화면 기준으로 다시 본다
    seen_amount = set()
    for f, w, cc, a in cards:
        if a.get("u") in seen_amount:
            continue
        seen_amount.add(a.get("u"))
        # (q_en, t_en): 영문 제목 금액이 영문 요약과 다름(Rp 9.1조 → "$9.1 trillion" 같은 통화 바꿔치기)
        for en, ko in (("t_en", "t"), ("q_en", "q"), ("expanded_summary_en", "expanded_summary"),
                       ("q_en", "t_en")):
            if en == "q_en" and ko == "t_en" and (_ROUNDING_RE.search(a.get("t_en") or "")
                                                   or _title_sums_summary(a.get("t_en") or "", a.get("q_en") or "")
                                                   or _title_amount_from_source(a.get("t_en") or "",
                                                                                (db_row(a.get("u")) or {"title": ""})["title"])):
                continue
            if a.get(en) and a.get(ko) and numeric_guard.amount_mismatch(a[en], a[ko]):
                if (en, ko) == ("t_en", "t"):
                    source = db_row(a.get("u"))
                    source_text = " ".join(source[k] or "" for k in ("title", "summary", "full_text")
                                           if source is not None and k in source.keys())
                    if numeric_guard.different_period_titles_supported(source_text, a[en], a[ko]):
                        continue
                add("AMOUNT_MISMATCH", f"{w} {ko}: {short(a)} · {a.get('u', '')[:70]}",
                    link=a.get("u"), pair=[en, ko, a[en], a[ko]])

    def load(name):
        try:
            return json.loads((export_dir / f"{name}.json").read_text(encoding="utf-8"))
        except Exception:
            return {}

    for c in load("countries").get("countries", []):
        b = c.get("brief") or {}
        if b.get('date') and b['date'] != today.isoformat():
            add('STALE_DAILY_BRIEFING', f'{c["cc"]} 화면 {today} · 브리핑 {b["date"]}')
        elif b.get('status') == 'unavailable' or not (b.get('date') and (b.get('ko') or b.get('en'))):
            add('DAILY_BRIEFING_MISSING', f'{c["cc"]} 일일 브리핑 미갱신')
        if text_quality.foreign_script(b.get('ko') or ''):
            add('LANGUAGE_LEAK',f'국가 브리핑 {c["cc"]}')
        if b.get("ko") and b.get("en") and numeric_guard.bilingual_amount_issues(
                {"summary": b["en"]}, {"summary": b["ko"]}):
            add("AMOUNT_MISMATCH", f"국가 브리핑 {c['cc']}", brief=(c["cc"], "daily"))

    # 15 STALE_WEEKLY / 주간 금액
    for c in load("weekly").get("countries", []):
        fields = ("summary", "issues", "outlook", "keywords", "key_stat")
        ko = {k: c.get(k) or ([] if k in ("issues", "keywords") else "") for k in fields}
        en = {k: c.get(k + "_en") or ([] if k in ("issues", "keywords") else "") for k in fields}
        differences = numeric_guard.bilingual_amount_issues(en, ko)
        if text_quality.foreign_script(json.dumps(ko,ensure_ascii=False)):
            add('LANGUAGE_LEAK',f'주간 {c["cc"]}')
        if differences:
            add("AMOUNT_MISMATCH", f"주간 {c['cc']} ({c.get('week_start')}~{c.get('week_end')}) — "
                + "; ".join(differences[:3]),
                brief=(c["cc"], "weekly"))
        try:
            lag = (today - date.fromisoformat(c["week_end"])).days
        except (KeyError, TypeError, ValueError):
            continue
        if lag > 14:
            add("STALE_WEEKLY", f"{c['cc']} {c.get('week_start')}~{c['week_end']} ({lag}일 전)")

    # 16 STALE_SPARK
    for c in load("markets").get("countries", []):
        for i in c.get("indicators") or []:
            sp = i.get("spark") or []
            try:
                lag = (today - date.fromisoformat(sp[-1]["d"])).days if sp else None
            except (KeyError, TypeError, ValueError):
                continue
            if lag is not None and lag > 13:   # 주 1회 백필이면 정상 최대 13일
                add("STALE_SPARK", f"{c['cc']} {i.get('label')} 마지막 {sp[-1]['d']} ({lag}일 전)")

    # 22 POLICY_RATE_STALE — 정책금리 표(config.POLICY_RATES)가 수집 기사의 금리 결정과 다름
    for st in indicators.stale_policy_rates(conn):
        add("POLICY_RATE_STALE", f"{st['cc']} 표 {st['table']:.2f}%({st['as_of']}) · 이후 기사 {st['n']}건 "
            f"{st['found']:.2f}% — config.POLICY_RATES 확인: {st['sample']}")

    # 17 SUPERSEDED — export와 같은 규칙(llm_dedup.superseded_ids)으로 국가 탭별 재확인
    by_tab: dict[str, list] = {}
    for w, cc, a in tabs:
        by_tab.setdefault(cc, []).append(a)
    for cc, arts in by_tab.items():
        gone = L.superseded_ids([(i, a.get("d"), a.get("t_en") or a.get("t")) for i, a in enumerate(arts)])
        for i in sorted(gone):
            add("SUPERSEDED", f"{cc} {short(arts[i])}")

    # 18 KO_MISSING
    seen_ko = set()
    for f, w, cc, a in cards:
        if a.get("u") in seen_ko:
            continue
        seen_ko.add(a.get("u"))
        if a.get("q_en") and not (a.get("q") or "").strip():
            add("KO_MISSING", f"{w} {short(a)} (score={a.get('score')})")

    # 19 SOURCE_AMOUNT_CONFLICT — 랭커가 출처 간 확정 금액 충돌을 감지해 종합을 보류한 건
    cols = {r[1] for r in conn.execute("PRAGMA table_info(articles_raw)")}
    if "source_conflict" in cols:
        for r in conn.execute(
                "SELECT article_id, title, source_conflict FROM articles_raw "
                "WHERE ai_score >= ? AND duplicate_of IS NULL AND source_conflict IS NOT NULL",
                (config.AI_SCORE_ACTIVE_THRESHOLD,)):
            add("SOURCE_AMOUNT_CONFLICT",
                f"#{r['article_id']} {(r['title'] or '')[:60]} · {r['source_conflict']}")

    # 20 PAST_DEADLINE / 21 CATEGORY_MISMATCH (화면 카드 기준, 같은 기사 1회)
    seen_check = set()
    for f, w, cc, a in cards:
        if a.get("u") in seen_check:
            continue
        seen_check.add(a.get("u"))
        try:
            pub = date.fromisoformat((a.get("d") or "")[:10])
        except ValueError:
            pub = today
        for key in ("t_en", "q_en", "expanded_summary_en", "t", "q", "expanded_summary"):
            hits = past_deadlines(a.get(key), today)
            if hits:
                phrase, d = hits[0]
                why = "게시일보다 앞섬(연도 오류 의심)" if d < pub else "기준일 기준 이미 지남"
                add("PAST_DEADLINE", f"{w} {key} '{phrase}' — {why} · {short(a)}")
                break
        reason = category_mismatch(a)
        if reason:
            add("CATEGORY_MISMATCH", f"{w} [{a.get('c')}+{a.get('c2') or '-'}] {reason} · {short(a)}")

    order = ["EMPTY_SUMMARY", "STALE", "PREVIEW_SHOWN", "COUNTRY_MISMATCH", "NEAR_DUP_IN_TAB",
             "JUNK_TITLE", "UNRELATED_LINKS", "TITLE_SUMMARY_GAP", "HIDDEN_NEWER_REP", "THIN_TABS",
             "SELF_TITLE_MISMATCH", "HIGHLIGHT_SOURCE_MISSING", "HIGHLIGHT_SOURCE_INVALID",
             "AMOUNT_MISMATCH", "STALE_WEEKLY", "STALE_SPARK", "SUPERSEDED", "KO_MISSING",
             "SOURCE_AMOUNT_CONFLICT", "PAST_DEADLINE", "CATEGORY_MISMATCH", "LANGUAGE_LEAK", "PERIOD_MISSING",
             "STALE_DAILY_BRIEFING", "DAILY_BRIEFING_MISSING", "POLICY_RATE_STALE"]
    print(f"표시 감사 — 기준일 {today} · 카드 {len(cards)}장 (국가탭 {len(tabs)}장) · export={export_dir}")
    print("-" * 78)
    for k in order:
        v = issues.get(k, [])
        grade = "차단" if k in BLOCKING else "경고"
        print(f"{'✔' if not v else '✖'} {k:<24} {len(v):>3}건  [{grade}]")
    print("-" * 78)
    for k in order:
        v = issues.get(k, [])
        if not v:
            continue
        print(f"\n[{k}] {len(v)}건")
        for m in v[:12]:
            print("  -", m)
        if len(v) > 12:
            print(f"  … 외 {len(v) - 12}건")
    if args.json:
        print(json.dumps({k: len(issues.get(k, [])) for k in order}, ensure_ascii=False))
    blocked = [k for k in BLOCKING if issues.get(k)]
    if args.hold_out:
        hold["messages"] = [f"{k}: {m}" for k in blocked for m in issues[k]]
        Path(args.hold_out).write_text(json.dumps(hold, ensure_ascii=False, indent=1), encoding="utf-8")
    if blocked:
        print(f"\n배포 차단 항목: {', '.join(blocked)}" + ("" if args.strict else " (--strict 아님 — 보고만)"))
    return 1 if args.strict and blocked else 0


if __name__ == "__main__":
    sys.exit(main())
