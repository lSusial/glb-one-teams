"""
DB → UI 데이터 계약(JSON) export (export_json.py)

화면 코딩과 무관한 백엔드 export. 설계: mockups/HANDOFF.md / 데이터_AI_카테고리_설계.md
현재: countries.json(현지언론 Intelligence 화면) 구현. 나머지 화면(subs/topics/brief)은
동일 패턴으로 확장한다.

UI 매핑 (현지언론 기사 카드):
  c=topics→ui키, src=매체, d=날짜, t=제목, q=summary_ko, u=link
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta, timezone

import config
import db
import kb_network
import llm_dedup
import ranking
import taxonomy
import text_quality

log = logging.getLogger("export_json")

_TEMPLATE = config.ROOT / "web" / "countries.html"   # 현지언론 화면 템플릿

# 거점 국기 이모지. GLOBAL은 국가 화면(13개 거점)에서는 제외하고, 횡단 화면(Pulse 등)에서만 사용.
# TH·LA: 2026-08-28 진출국 편입(제품 기준, 실제 KB 지점 없는 "관심시장" — kb_network.py 참조).
_FLAGS_ALL = {"GB": "🇬🇧", "US": "🇺🇸", "JP": "🇯🇵", "HK": "🇭🇰", "SG": "🇸🇬", "CN": "🇨🇳",
              "VN": "🇻🇳", "IN": "🇮🇳", "MM": "🇲🇲", "ID": "🇮🇩", "KH": "🇰🇭",
              "TH": "🇹🇭", "LA": "🇱🇦", "GLOBAL": "🌐"}
_FLAGS = {cc: f for cc, f in _FLAGS_ALL.items() if cc != "GLOBAL"}

# 진출국 13개 한/영 국가명 — country_signals(국가별 시장 신호 보드)에서 사용.
_PRESENCE_NAMES_KO = {"GB": "영국", "US": "미국", "HK": "홍콩", "CN": "중국", "JP": "일본",
                       "SG": "싱가포르", "IN": "인도", "VN": "베트남", "MM": "미얀마",
                       "ID": "인도네시아", "KH": "캄보디아", "TH": "태국", "LA": "라오스"}
_PRESENCE_NAMES_EN = {"GB": "UK", "US": "US", "HK": "Hong Kong", "CN": "China", "JP": "Japan",
                       "SG": "Singapore", "IN": "India", "VN": "Vietnam", "MM": "Myanmar",
                       "ID": "Indonesia", "KH": "Cambodia", "TH": "Thailand", "LA": "Laos"}

# 배포 전 감사(display_audit)의 차단 항목을 AI 재보정해도 못 고치면 그 기사·브리핑만 빼고
# 내보낸다(2026-10-26 — 1~2건 때문에 화면 전체 배포가 사흘 멈춤). 이 연결에서만 같은 이름의
# TEMP VIEW가 원본 테이블을 가려 모든 export 쿼리에 자동 적용된다(DB는 바뀌지 않음).
_HOLD_ACTIVE = False


def apply_hold(conn, hold: dict) -> None:
    global _HOLD_ACTIVE
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS _hold_links(link TEXT PRIMARY KEY)")
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS _hold_briefs(cc TEXT, briefing_type TEXT)")
    conn.executemany("INSERT OR IGNORE INTO _hold_links VALUES (?)", [(u,) for u in hold.get("links") or {}])
    conn.executemany("INSERT INTO _hold_briefs VALUES (?, ?)", [tuple(b) for b in hold.get("briefs") or []])
    conn.execute("CREATE TEMP VIEW IF NOT EXISTS articles_raw AS SELECT * FROM main.articles_raw "
                 "WHERE link NOT IN (SELECT link FROM _hold_links)")
    conn.execute("CREATE TEMP VIEW IF NOT EXISTS country_briefings AS SELECT * FROM main.country_briefings b "
                 "WHERE NOT EXISTS (SELECT 1 FROM _hold_briefs h "
                 "WHERE h.cc = b.cc AND h.briefing_type = b.briefing_type)")
    _HOLD_ACTIVE = True


# MMK/KHR — 시장환율이 아닌 별도 체계임을 보드에 짧게 표시.
_FX_NOTE = {"MMK": "공식", "KHR": "페그"}


def _country_display(cc: str) -> tuple[str, str, str]:
    """국가코드 -> (국기, 한국어명, 영어명). 진출·미진출 어느 쪽이든 해석 — 주제국가
    표시(라벨 보정)용. 2026-09-11(피드백 7)."""
    if cc in config.NON_PRESENCE_COUNTRIES:
        meta = config.NON_PRESENCE_COUNTRIES[cc]
        return meta.get("flag", ""), meta.get("name_ko", cc), meta.get("name_en", cc)
    return _FLAGS_ALL.get(cc, ""), _PRESENCE_NAMES_KO.get(cc, cc), _PRESENCE_NAMES_EN.get(cc, cc)


def _eff_cc(r) -> str:
    """표시용 유효 국가 = 주제국가(primary_country) 우선, 없으면 매체 국적(cc).
    인사동향·한국계금융·모니터링·미진출 피드에서 '기사가 다루는 국가'를 보이기 위함.
    진출국 현지언론 피드(export_countries)도 동일 우선순위로 라우팅한다
    (SQL의 COALESCE(NULLIF(a.primary_country,''), m.primary_country_code)) —
    2026-09-22: 매체국적만 쓰면 "미국 매체가 쓴 한국 기사"가 US 탭에 뜨는 오분류가 생겨 변경."""
    try:
        pc = r["primary_country"]
    except (IndexError, KeyError):
        pc = None
    return kb_network.route_country(pc or r["cc"], _route_text(r))


def _route_text(r) -> str | None:
    """국가 언급 판정용 영문 텍스트. 영문 요약이 없는 행(구 데이터·summary_en 미선택)은 None → 판단 보류."""
    keys = r.keys()
    if "summary_en" not in keys or not (r["summary_en"] or "").strip():
        return None
    title_en = r["title_en"] if "title_en" in keys else ""
    return f"{r['title'] or ''} {title_en or ''} {r['summary_en']}"


def _snapshot_date(conn=None, date: str | None = None) -> str:
    """스냅샷 라벨 날짜 — 가장 최근 수집(fetch_runs) 시작 시각의 현지 날짜 기준.

    export가 실행되는 순간의 날짜를 쓰면, AI 분석이 자정을 넘겨 끝났을 때 전일 수집분이
    다음날 날짜로 아카이브돼 날짜 선택기가 어긋난다(2026-10-01 발견: 9/30 수집분이 다음날
    04시에 export되며 '10/1' 폴더에 저장되고, '9/30' 폴더엔 그 전날 아침의 낡은 스냅샷만
    남았음). conn이 없거나 수집 이력이 없으면 현재 날짜로 폴백한다."""
    if date:
        return date
    if conn is not None:
        try:
            row = conn.execute(
                "SELECT started_at FROM fetch_runs ORDER BY run_id DESC LIMIT 1"
            ).fetchone()
        except Exception:
            row = None
        if row and row["started_at"]:
            try:
                dt = datetime.strptime(row["started_at"], "%Y-%m-%d %H:%M:%S")
                return dt.replace(tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d")
            except ValueError:
                pass
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")


def _write_json(name: str, payload: dict) -> None:
    """최신본 + 날짜 아카이브(archive/YYYY-MM-DD/) 저장 + 날짜 인덱스(dates.json) 갱신."""
    (config.EXPORT_DIR / f"{name}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    date = payload.get("snapshot_date") or _snapshot_date()
    adir = config.EXPORT_DIR / "archive" / date
    adir.mkdir(parents=True, exist_ok=True)
    (adir / f"{name}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    idx = config.EXPORT_DIR / "archive" / "dates.json"
    dates = json.loads(idx.read_text(encoding="utf-8")) if idx.exists() else []
    if date not in dates:
        dates.append(date)
        dates.sort(reverse=True)
        idx.write_text(json.dumps(dates, ensure_ascii=False), encoding="utf-8")


def cap_highlight_countries(items: list) -> list:
    """저장된 홈 핵심에 진출국당 HIGHLIGHTS_PER_COUNTRY_MAX 상한을 적용(중요도 순서 유지). 그러면
    HIGHLIGHTS_MIN_COUNT에 못 미칠 때만 뺀 항목을 앞에서부터 되살린다 — 생성 규칙과 같은 기준을
    기존 데이터(12/21 인도 4/10건)에도 적용."""
    hard, floor = config.HIGHLIGHTS_PER_COUNTRY_MAX, config.HIGHLIGHTS_MIN_COUNT
    kept, skipped, used = [], [], {}
    for i, it in enumerate(items):
        codes = [c for c in it.get("country_codes") or [] if c != "GLOBAL"]
        if any(used.get(c, 0) >= hard for c in codes):
            skipped.append(i)
            continue
        kept.append(i)
        for c in codes:
            used[c] = used.get(c, 0) + 1
    for i in skipped:
        if len(kept) >= floor:
            break
        kept.append(i)
    return [items[i] for i in sorted(kept)]


def _thin_links(conn, links) -> set:
    """대표 기사와 같은 사건 형제 기사가 모두 '제목만 있는 기사'(본문 < config.THIN_SOURCE_CHARS)인 링크."""
    links = [u for u in dict.fromkeys(links) if u]
    if not links or not {"full_text", "summary", "duplicate_of"} <= db.table_columns(conn):
        return set()
    th = config.THIN_SOURCE_CHARS
    has_body: dict[str, bool] = {}
    for i in range(0, len(links), 400):
        chunk = links[i:i + 400]
        reps = conn.execute(
            f"""SELECT article_id, link, title, summary, length(COALESCE(full_text, '')) AS ft
                FROM articles_raw WHERE link IN ({",".join("?" * len(chunk))})""", chunk).fetchall()
        rep_link = {}
        for r in reps:
            rep_link[r["article_id"]] = r["link"]
            ok = text_quality.source_body_len(r["title"], r["summary"], r["ft"]) >= th
            has_body[r["link"]] = has_body.get(r["link"], False) or ok
        ids = list(rep_link)
        for j in range(0, len(ids), 400):
            sub = ids[j:j + 400]
            for s in conn.execute(
                    f"""SELECT duplicate_of, title, summary, length(COALESCE(full_text, '')) AS ft
                        FROM articles_raw WHERE duplicate_of IN ({",".join("?" * len(sub))})""", sub):
                if text_quality.source_body_len(s["title"], s["summary"], s["ft"]) >= th:
                    has_body[rep_link[s["duplicate_of"]]] = True
    return {u for u, ok in has_body.items() if not ok}


def _apply_thin_source_policy(conn, payload) -> None:
    """제목만 있는 기사 카드는 긴 요약을 내보내지 않고(모달은 카드 요약으로 폴백) 카드 요약도 첫 문장만
    남긴다 — 제목만으로 2~4문단을 쓰면서 원문에 없는 해석·발언을 지어내던 문제(2026-12-21)."""
    cards = []

    def walk(node):
        if isinstance(node, list):
            for x in node:
                walk(x)
        elif isinstance(node, dict):
            if node.get("u") and ("q" in node or "expanded_summary" in node):
                cards.append(node)
            for v in node.values():
                if isinstance(v, (dict, list)):
                    walk(v)

    walk(payload)
    thin = _thin_links(conn, [c["u"] for c in cards])
    for c in cards:
        if c["u"] not in thin:
            continue
        for k in ("q", "q_en"):
            if c.get(k):
                c[k] = text_quality.first_sentence(c[k])
        for k in ("expanded_summary", "expanded_summary_en"):
            if k in c:
                c[k] = ""


def _inject_html(template, tag_id: str, out_name: str, payload: dict) -> None:
    """템플릿(web/*.html)의 <script id="{tag_id}">null</script>에 payload를 주입해
    자기완결 HTML(data/export/{out_name}.html)로 저장 — 오프라인 열람/Pages 배포 겸용."""
    if not template.exists():
        return
    data_js = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    html = template.read_text(encoding="utf-8").replace(
        f'<script id="{tag_id}" type="application/json">null</script>',
        f'<script id="{tag_id}" type="application/json">{data_js}</script>')
    (config.EXPORT_DIR / f"{out_name}.html").write_text(html, encoding="utf-8")


def _ensure_ai_columns(conn) -> None:
    """export 가 참조하는 AI 컬럼을 멱등 보장(AI 미실행 환경에서도 export 동작)."""
    db.ensure_columns(conn, "articles_raw", [
        ("summary_ko",        "ALTER TABLE articles_raw ADD COLUMN summary_ko        TEXT"),
        ("kb_implication",    "ALTER TABLE articles_raw ADD COLUMN kb_implication    TEXT"),
        ("summary_en",        "ALTER TABLE articles_raw ADD COLUMN summary_en        TEXT"),
        ("kb_implication_en", "ALTER TABLE articles_raw ADD COLUMN kb_implication_en TEXT"),
        ("primary_country",   "ALTER TABLE articles_raw ADD COLUMN primary_country   TEXT"),
        ("publisher_name",    "ALTER TABLE articles_raw ADD COLUMN publisher_name    TEXT"),
    ])


def _daily_briefs(conn, snapshot: str | None = None) -> dict:
    """기준일까지의 일일 브리핑을 반환하고 전일 재사용·근거 부족 상태를 명시한다.

    snapshot(기준일)보다 하루 넘게 지난 브리핑은 내보내지 않는다 — 생성 실패·금액 검증 거부가
    이어지면 옛 브리핑이 그대로 남아 보였다(2026-10-07 IN 탭에 10/1자 '준비 중' 문구가 6일째 노출)."""
    try:
        cols = [c[1] for c in conn.execute("PRAGMA table_info(country_briefings)")]
    except Exception:
        return {}
    if "cc" not in cols:
        return {}
    has_en = "summary_en" in cols
    sel = "cc, summary, briefing_date" + (", summary_en" if has_en else "")
    sel += ", model" if "model" in cols else ""
    rows = conn.execute(
        f"SELECT {sel} FROM country_briefings WHERE briefing_type='daily' "
        "ORDER BY briefing_date DESC, generated_at DESC"
    ).fetchall()
    oldest = None
    if snapshot:
        oldest = (datetime.strptime(snapshot, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    out = {}
    seen = set()
    for r in rows:
        cc = r["cc"]
        if snapshot and (r["briefing_date"] or "") > snapshot:
            continue  # 과거 스냅샷에 미래 브리핑을 쓰거나, 정상 과거 행을 가리지 않는다.
        if cc in seen:           # 국가별 최신 1건만
            continue
        seen.add(cc)
        if oldest and (r["briefing_date"] or "") < oldest:
            continue
        out[cc] = {
            "ko": r["summary"] or "",
            "en": (r["summary_en"] if has_en else "") or "",
            "date": r["briefing_date"],
            "status": "delayed" if snapshot and r["briefing_date"] != snapshot else "current",
        }
        if not (out[cc]['ko'] or out[cc]['en']) and (r['model'] if 'model' in cols else '') != 'rules:insufficient-evidence':
            del out[cc]
            continue
        if (r['model'] if 'model' in cols else '') == 'rules:insufficient-evidence' or not text_quality.has_briefing_evidence(
                '', out[cc]['en'] or out[cc]['ko']):
            out[cc].update(ko='해당 기간에 브리핑을 작성할 충분한 근거가 없습니다.',
                           en='There is insufficient evidence for a briefing in this period.')
            if out[cc]['status'] == 'current':
                out[cc]['status'] = 'insufficient_evidence'
    return out


_INDICATOR_KIND_ORDER = "CASE kind WHEN 'fx' THEN 1 WHEN 'index' THEN 2 WHEN 'policy_rate' THEN 3 WHEN 'bond10y' THEN 4 ELSE 5 END"


def _indicator_spark(conn, cc: str, kind: str, symbol: str, n: int = 7) -> list | None:
    """최근 n영업일 스냅샷 값(오래된→최신 순) — fx·index 미니 스파크라인용.
    새 수집원 없음(이미 쌓인 일별 indicators 스냅샷 재사용). 2건 미만이면 None(카드에서 생략)."""
    rows = conn.execute(
        """SELECT value FROM indicators
           WHERE country = ? AND kind = ? AND symbol = ? AND value IS NOT NULL
           ORDER BY date DESC LIMIT ?""",
        (cc, kind, symbol, n),
    ).fetchall()
    vals = [r["value"] for r in rows]
    vals.reverse()
    return vals if len(vals) >= 2 else None


def _country_indicators(conn) -> dict:
    """국가별 최신 거시지표 스냅샷(indicators.py) —
    {cc: [{kind,symbol,label,value,change,change_pct,note,spark?}, ...]}.
    표시 순서 = 환율·지수(기본 3종 기준) → 정책금리 → 국채금리(있는 국가만 보조 표기)."""
    try:
        cols = [c[1] for c in conn.execute("PRAGMA table_info(indicators)")]
    except Exception:
        return {}
    if "country" not in cols:
        return {}
    rows = conn.execute(
        f"""SELECT country, kind, symbol, label, value, change, change_pct, note
           FROM indicators WHERE date = (SELECT MAX(date) FROM indicators)
           ORDER BY country, {_INDICATOR_KIND_ORDER}"""
    ).fetchall()
    out: dict[str, list] = {}
    for r in rows:
        item = {
            "kind": r["kind"], "symbol": r["symbol"], "label": r["label"],
            "value": r["value"], "change": r["change"], "change_pct": r["change_pct"],
            "note": r["note"],
        }
        if r["kind"] in ("fx", "index"):
            spark = _indicator_spark(conn, r["country"], r["kind"], r["symbol"])
            if spark:
                item["spark"] = spark
        out.setdefault(r["country"], []).append(item)
    return out


def _t_en(r) -> str:
    """영어 화면용 기사 제목.

    우선순위: ① LLM 영어 헤드라인(title_en) ② 영어 매체면 원문 제목 ③ 한국어 제목.
    title_en 은 2026-09-03 도입이라 이전 채점분은 비어 있다 → 폴백 필요.
    원문 제목은 구글뉴스 " - 매체명" 꼬리가 붙어 있어 제거한다.
    """
    keys = r.keys()
    te = ((r["title_en"] if "title_en" in keys else None) or "").strip()
    if te:
        return te
    title = ((r["title"] if "title" in keys else None) or "").strip()
    lang = (r["language"] if "language" in keys else None) or ""
    if lang == "en" and title:
        return re.sub(r"\s+-\s+[^-]{1,60}$", "", title).strip() or title
    return ((r["title_ko"] if "title_ko" in keys else None) or title)


def _daily_highlights(conn) -> list:
    """오늘의 글로벌 핵심 최신본과 검증된 근거 기사 카드.

    새 데이터는 source_article_ids로 원문을 직접 연결한다. 구 데이터에는 이 필드가
    없으므로 source_articles가 빈 배열로 나가며 brief.html의 제한된 유사도 폴백만 쓴다.
    """
    _ensure_ai_columns(conn)
    try:
        cols = [c[1] for c in conn.execute("PRAGMA table_info(daily_highlights)")]
    except Exception:
        return []
    if "items" not in cols:
        return []
    row = conn.execute(
        "SELECT items FROM daily_highlights ORDER BY date DESC LIMIT 1"
    ).fetchone()
    if not row:
        return []
    try:
        items = json.loads(row["items"]) or []
    except Exception:
        return []

    ids = []
    for item in items:
        for value in item.get("source_article_ids") or []:
            try:
                aid = int(value)
            except (TypeError, ValueError):
                continue
            if aid not in ids:
                ids.append(aid)
    if not ids:
        for item in items:
            item["source_articles"] = []
        return items

    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"""SELECT a.article_id, a.ai_score, a.title, a.title_ko, a.title_en, m.language,
                   a.summary_ko, a.summary_en, a.expanded_summary, a.expanded_summary_en,
                   a.link, a.published_at, a.topics, {db.publisher_expr()} AS media_name,
                   {db.effective_country_expr()} AS cc
            FROM articles_raw a JOIN media_sources m ON m.source_id = a.source_id
            WHERE a.article_id IN ({placeholders}){db.blocked_source_sql("a")}{db.blocked_publisher_sql("a")}""",
        ids,
    ).fetchall()
    by_id = {int(r["article_id"]): r for r in rows}
    siblings = _story_links_map(conn)

    def card(r):
        return {
            "article_id": r["article_id"], "cc": kb_network.route_country(r["cc"], _route_text(r)),
            "src": r["media_name"],
            "d": (r["published_at"] or "")[:10],
            "t": r["title_ko"] or r["title"], "t_en": _t_en(r),
            "q": r["summary_ko"] or "", "q_en": r["summary_en"] or "",
            "expanded_summary": r["expanded_summary"] or "",
            "expanded_summary_en": r["expanded_summary_en"] or "",
            "u": r["link"], "score": r["ai_score"],
            "rl": _related_links(r, None, siblings.get(r["article_id"], []), []),
        }

    kept = []
    for item in items:
        source_articles = []
        for value in item.get("source_article_ids") or []:
            try:
                aid = int(value)
            except (TypeError, ValueError):
                continue
            if aid in by_id:
                source_articles.append(card(by_id[aid]))
        item["source_articles"] = source_articles
        # 근거가 전부 차단 출처(config.BLOCKED_*)면 출처 없는 핵심이 되므로 뺀다(2026-12-21)
        if item.get("source_article_ids") and not source_articles:
            continue
        # 저장된 국가 태그도 헤드라인 언급으로 검증(생성 시점 검증이 없던 기존 데이터 포함)
        item["country_codes"] = kb_network.headline_codes(item.get("country_codes"), item.get("headline_en"),
                                                         item.get("headline_ko"))
        if all(c in config.NON_PRESENCE_CODES for c in item["country_codes"]):
            continue   # 미진출국 단독 항목(12/21 캐나다 앨버타주 해킹 CA)
        # 보류 export: 근거 기사가 보류됐거나 원래 없던 항목은 출처 없는 핵심이 되므로 뺀다
        if _HOLD_ACTIVE and (not source_articles or len(source_articles) < len(set(item.get("source_article_ids") or []))):
            continue
        kept.append(item)
    return cap_highlight_countries(kept)   # 진출국당 상한(생성 규칙과 동일, 2026-12-21)


def _daily_quiz(conn) -> dict | None:
    """오늘의 탑이슈 퀴즈 최신본 (daily_quiz, 2~4지선다 1문항)."""
    try:
        cols = [c[1] for c in conn.execute("PRAGMA table_info(daily_quiz)")]
    except Exception:
        return None
    if "question_ko" not in cols:
        return None
    row = conn.execute(
        """SELECT question_ko, question_en, choices_ko, choices_en, correct_index,
                  explanation_ko, explanation_en, source_article_id
           FROM daily_quiz ORDER BY date DESC LIMIT 1"""
    ).fetchone()
    if not row:
        return None
    try:
        choices_ko = json.loads(row["choices_ko"]) or []
        choices_en = json.loads(row["choices_en"]) or []
    except Exception:
        return None
    if not choices_ko or not choices_en:
        return None
    return {
        "q": row["question_ko"], "q_en": row["question_en"],
        "choices": choices_ko, "choices_en": choices_en,
        "correct_index": row["correct_index"],
        "explanation": row["explanation_ko"] or "", "explanation_en": row["explanation_en"] or "",
        "source_article_id": row["source_article_id"],
    }


def _compute_non_presence(conn, days: int = 1, limit: int = 40) -> list[dict]:
    """KB 미진출국(14개, docs/design_미진출국.md) 통합 피드 — 국가 구분 없이
    ai_score 상위 limit개. ACTIVE 임계(55점) 게이트는 적용하지 않는다 — 거점이
    없는 시장이라 점수 루브릭 자체가 낮게 잡히므로, 랭킹만 됐으면(ai_score IS
    NOT NULL) 상대적으로 중요한 순서로 노출한다.

    근접중복(의역) 클러스터링: 같은 국가(cc) 내에서 제목 토큰 겹침 비율(교집합/min,
    Jaccard와 동등한 대안 — 길이가 다른 헤드라인 쌍에서도 안정적)이
    config.NON_PRESENCE_DEDUP_SIM 이상이면 같은 사건으로 보고 대표 1건만 남긴다.
    후보를 복합 rank_score(ranking.py) 순으로 정렬하므로 각 클러스터에서 가장
    먼저 나오는 기사가 곧 대표(랭킹 최고)가 된다."""
    if not config.NON_PRESENCE_CODES:
        return []
    dc, dparams = _date_clause(days)
    ph = ",".join("?" * len(config.NON_PRESENCE_CODES))
    fetch_limit = limit * 5   # 클러스터링으로 줄어들 것을 감안해 후보를 넉넉히 뽑음
    rows = conn.execute(
        f"""SELECT a.article_id, a.title, a.title_ko, a.title_en, m.language, a.summary_ko, a.summary_en, a.topics, a.korean_fi,
                   a.event_type, a.personnel_move, m.tier,
                   a.link, a.published_at, a.ai_score, m.primary_country_code cc,
                   {db.publisher_expr()} AS media_name, a.primary_country
            FROM articles_raw a JOIN media_sources m ON m.source_id = a.source_id
            WHERE a.ai_score IS NOT NULL AND a.duplicate_of IS NULL AND a.ai_model LIKE '%:%'
              AND m.primary_country_code IN ({ph}){dc}{_ARCHIVE_LINK_EXCL}
            ORDER BY a.ai_score DESC, a.published_at DESC LIMIT ?""",
        (*config.NON_PRESENCE_CODES, *dparams, fetch_limit),
    ).fetchall()
    # 표시 정렬은 복합 rank_score(ranking.py) — ai_score 양자화(대부분 동점) 보완.
    cm = ranking.cluster_sizes(conn)
    rows = ranking.order(conn, rows, cluster_map=cm)

    clusters: dict[str, list[dict]] = {}   # cc -> [{"row": Row, "tk": set, "n": int}, ...]
    for r in rows:
        bucket = clusters.setdefault(_eff_cc(r), [])
        tk = _sig_tokens(_strip_source_suffix(r["title"]))
        for c in bucket:
            if _overlap_ratio(tk, c["tk"]) >= config.NON_PRESENCE_DEDUP_SIM:
                c["n"] += 1
                break
        else:
            bucket.append({"row": r, "tk": tk, "n": 1})

    reps = [c for bucket in clusters.values() for c in bucket]
    reps.sort(key=lambda c: ranking.rank_score(c["row"], cm.get(c["row"]["article_id"], 0)), reverse=True)
    reps = reps[:limit]

    out = []
    for c in reps:
        r = c["row"]
        cc = _eff_cc(r)
        flag, cc_label, cc_label_en = _country_display(cc)
        codes = [x for x in (r["topics"] or "").split(",") if x]
        out.append(dict(
            cc=cc, flag=flag,
            cc_label=cc_label, cc_label_en=cc_label_en,
            src=r["media_name"], d=(r["published_at"] or "")[:10],
            t=r["title_ko"] or r["title"], t_en=_t_en(r), q=r["summary_ko"] or "", q_en=r["summary_en"] or "",
            **taxonomy.cat_fields(codes), score=r["ai_score"], u=r["link"],
            related_count=c["n"] - 1,
            rank_score=ranking.rank_score(r, cm.get(r["article_id"], 0)),
            kfi=[x for x in (r["korean_fi"] or "").split(",") if x],
        ))
    return out


def _release_key(row):
    """같은 날의 금리·실업수당·실명 사이버경고 발표를 식별하는 제한적인 사건 키."""
    keys = row.keys()
    get = lambda k: (row[k] or '') if k in keys else ''
    title = get('title_en') or get('title')
    if not get('published_at'):
        return None
    if llm_dedup.is_preview(title):
        return None
    tokens = llm_dedup._tokens(title)
    if {'jobless', 'claims'} <= tokens:
        metric = 'continuing' if tokens & {'continuing','continued','insured'} else 'initial'
        return ('jobless', get('primary_country') or get('cc'), metric, (get('published_at'))[:10])
    if 'cert' in tokens and tokens & {'warns','warning','advisory'}:
        campaign = re.search(r'''\b(?:group|campaign|operation),?\s+(?:(?:it calls|called|known as|dubbed|named)\s+)?['"]([^'"]{4,50})['"]''',
                             get('summary_en'), re.I)
        if campaign:
            return ('cyber_advisory',get('cc'),campaign[1].lower(),get('published_at')[:10])
    banks = tokens & {'boe', 'boj', 'rbi', 'fed', 'bankindonesia', 'hkma'}
    if len(banks) == 1 and 'rate' in tokens and not tokens & {'reserve','mortgage','capital','deposit'}:
        action = next((action for action, forms in (
            ('raise', {'raise','hike'}), ('cut', {'cut','reduce'}), ('hold', {'hold','holds','held'}))
            if tokens & forms), None)
        match = re.search(r'rates?\s+(?:to|at)\s+(\d+(?:\.\d+)?)%', title+' '+get('summary_en'), re.I)
        if action:
            return ('rates', next(iter(banks)), action, float(match[1]) if match else None, get('published_at')[:10])
    return None


def _same_release(a, b):
    ka, kb = _release_key(a), _release_key(b)
    if ka and kb and ka[0] == kb[0] == 'rates' and ka[1:3] == kb[1:3] and ka[-1] == kb[-1] and ka[-1]:
        if ka[3] is None or kb[3] is None:
            # 수치가 없는 재보도는 같은 날·기관·방향과 제목 겹침까지 확인한다.
            return llm_dedup.overlap(llm_dedup._tokens(a['title_en'] or a['title']),
                                     llm_dedup._tokens(b['title_en'] or b['title'])) >= .4
    return bool(ka and kb and ka == kb and ka[-1])


def _dedup_country_feed(rows, cm):
    """국가 피드 근접중복 축소 — 같은 스토리 여러 각도를 대표 1건으로 접는다.
    rows는 rank_score 내림차순 정렬 가정(대표=버킷 첫=최고 rank).
    시그니처=_story_sig(영문 제목+요약), 임계=config.COUNTRY_STORY_DEDUP_SIM.
    반환: (대표만 남긴 rows, {article_id: 묶인 기사 수}, {article_id: 대표 외 묶인 rows}).
    세 번째 값은 모달 '관련 기사 링크'에 쓴다(같은 사건을 다룬 실제 기사만)."""
    buckets = []
    for r in rows:
        if text_quality.informationless_index_recap(r['title_en'] or r['title'], r['summary_en']):
            continue
        tk = _story_sig(r)
        for b in buckets:
            first = b['mem'][0]
            kr, kb = _release_key(r), _release_key(first)
            if kr and kb and kr[0] == kb[0]:
                same = _same_release(r, first)
            else:
                same = _overlap_ratio(tk, b["tk"]) >= config.COUNTRY_STORY_DEDUP_SIM
            if same:
                b["mem"].append(r); break
        else:
            buckets.append({"tk": tk, "mem": [r]})
    reps, sizes, members = [], {}, {}
    for b in buckets:
        rep = max(b["mem"], key=_rep_key(b["mem"]))
        reps.append(rep)            # 버킷 순서 = 첫 멤버(최고 rank) 순서
        sizes[rep["article_id"]] = len(b["mem"])
        members[rep["article_id"]] = [m for m in b["mem"] if m is not rep]
    return reps, sizes, members


# 지수 일일 등락 기사(제목이 지수명·'국가 stocks/shares'로 시작). 제목·요약 표현이 매번 달라
# 근접중복에 안 걸리고 한 탭에 여러 장 뜬다(2026-10-20 ID 탭 폭락·반등 카드). 개별 종목·업종 주가,
# 부속절('… as stocks slump')은 제외되도록 제목 첫머리만 본다.
_INDEX_NAMES = (r"IHSG|JCI|IDX Composite|Jakarta Composite|Sensex|Nifty(?: 50)?|Nikkei(?: 225)?|Topix|"
                r"Hang Seng|Straits Times Index|STI|VN-?Index|SET index|FTSE(?: 100)?|S&P 500|Dow(?: Jones)?|"
                r"Nasdaq(?: 100)?|Shanghai Composite|CSI 300|Wall Street")
_MARKET_STOCKS = (r"(?:Indian|India|Indonesian?|Japanese|Japan|Tokyo|Chinese|China|Hong Kong|Singapore|"
                  r"Vietnamese|Vietnam|Thai|Thailand|UK|British|London|US|U\.S\.|Asian|European|Korean?|"
                  r"South Korea|Malaysian?|Australian?|Cambodian?|Philippine|Gulf)(?:'s)? "
                  r"(?:stocks|shares|equities|stock markets?|bourse)")
_INDEX_MOVE_RE = re.compile(
    rf"^(?:\w+'s\s+)?(?:{_INDEX_NAMES}|{_MARKET_STOCKS})(?:,\s*(?:{_INDEX_NAMES}))?\s+(?:\w+\s+){{0,2}}?"
    r"(?:rise|rose|fall|fell|drop|rebound|gain|slump|close|end|open|trade|rall|tumble|surge|plunge|slide|"
    r"slid|sink|sank|climb|jump|decline|retreat|extend|edge|recover|snap|hit|suffer|dip|post|set)\w*\b", re.I)


def _keep_latest_index_move(rows):
    """국가 탭에서 지수 일일 등락 기사는 가장 최신 1건만 남긴다(나머지 순서 유지)."""
    moves = [r for r in rows if _INDEX_MOVE_RE.search(r["title_en"] or r["title"] or "")]
    if len(moves) < 2:
        return rows
    latest = max(moves, key=lambda r: r["published_at"] or "")
    drop = {id(r) for r in moves if r is not latest}
    return [r for r in rows if id(r) not in drop]


def _rep_key(mem):
    """같은 사건 묶음의 대표 선정 키: 결과 기사(예고 아님) → ai_score → 최신 → 출처 tier → 입력(rank) 순.
    ai_score가 같은 여러 매체 보도(10/8 RBI 인상 3건 모두 77)에서 예고 기사가 대표가 되지 않게 한다."""
    pos = {id(m): i for i, m in enumerate(mem)}

    def key(r):
        keys = r.keys()
        val = lambda k: r[k] if k in keys else None   # noqa: E731
        tier = val("tier")
        return (not llm_dedup.is_preview(val("title_ko"), val("title_en"), val("title")),
                val("ai_score") or 0, (val("published_at") or "")[:10],
                -(tier if tier is not None else 9), -pos[id(r)])
    return key


def _drop_superseded(conn, rows):
    """같은 사건의 후속(연기·취소)이나 결과 기사가 있으면 앞선 예고 기사를, 기준일보다 오래된 예고 기사를 뺀다.
    국가탭·홈 핵심뉴스 공용(10/7 홈·인도 탭에 RBI '인상 추진'과 '25bp 인상'이 함께 노출)."""
    gone = llm_dedup.superseded_ids([(a["article_id"], a["published_at"] or "",
                                      a["title_en"] or a["title"] or "") for a in rows])
    gone |= llm_dedup.expired_preview_ids(
        [(a["article_id"], a["published_at"] or "", a["title_ko"], a["title_en"], a["title"])
         for a in rows],
        _snapshot_date(conn))
    return [a for a in rows if a["article_id"] not in gone]


# 매체 태그/토픽 아카이브 페이지는 실제 기사가 아니다(korean_fi·personnel과 같은 기준). 국가탭·모니터링·
# 홈 핵심뉴스·미진출국 카드에 적용 — 2026-09-29 IN 인옥스 IPO 원문 링크가 ET 'pvr-inox-compensation-order'
# 토픽 페이지였고, 10/1엔 국가탭에서 빠진 뒤에도 모니터링 탭에 남았음.
_ARCHIVE_LINK_EXCL = (" AND a.link NOT LIKE '%/tag/%' AND a.link NOT LIKE '%/tags/%'"
                      " AND a.link NOT LIKE '%/topic/%' AND a.link NOT LIKE '%/topics/%'"
                      # '오늘의 역사'류 회고 기사도 실제 뉴스가 아니다 — 2026-12-21 인사동향에 "Today in Canada's
                      # Political History: November 26, 2012, Mark Carney named Governor of the Bank of England"가
                      # '카니, 영국 중앙은행 총재 임명'으로 노출됨(LIKE는 ASCII 대소문자 무시).
                      " AND a.title NOT LIKE '%today in % history%' AND a.title NOT LIKE '%this day in history%'"
                      " AND a.title NOT LIKE '%on this day%' AND a.title NOT LIKE '%years ago today%'"
                      + db.blocked_source_sql("a"))   # 콘텐츠팜 등 차단 출처(config.BLOCKED_*, 2026-12-21)
_RL_MAX = 4   # 모달 '관련 기사 링크' 최대 개수(본 기사 포함 — 원문 1 + 같은 사건 3). 2026-09-29 5→4
_RELATED_MIN_OVERLAP = 0.12
_RELATED_SAME_TEXT = 0.45   # 제목 앵커가 없어도 같은 사건으로 볼 본문 겹침(사실상 같은 기사 재탕)
# 여러 별개 사건에 공통으로 쓰이는 정책·주제어 — 관련뉴스 고유 앵커로 인정하지 않는다
_LINK_THEME_WORDS = {
    "supervision", "supervisory", "oversight", "regulation", "regulations", "regulatory", "regulator",
    "regulators", "rule", "rules", "reform", "reforms", "overhaul", "merger", "mergers", "law", "laws",
    "bill", "new", "major", "plan", "plans", "announces", "announced", "says", "said", "report", "reports",
    "data", "growth", "inflation", "loans", "loan", "credit", "lenders", "lending", "capital", "risk",
    "risks", "investors", "investment", "structure", "framework", "changes", "change", "defends",
}


def _same_story_for_link(rep, child) -> bool:
    """관련 링크는 대표 기사와 최소한의 사건 단서가 겹칠 때만 노출한다.

    AI 중복판정이 BOJ라는 기관·금리 인상이라는 주제만 같은 별개 보도를 한 그룹으로
    묶더라도, 모달에서는 근거가 다른 기사를 같은 사건의 출처처럼 보여주지 않는다.
    """
    if _same_release(rep, child):
        return True

    def value(row, key):
        try:
            return row[key] or ""
        except (KeyError, IndexError, TypeError):
            return ""

    rep_text = " ".join(value(rep, k) for k in ("title", "title_en", "summary_en"))
    child_text = " ".join(value(child, k) for k in ("title", "title_en", "summary_en"))
    ov = llm_dedup.overlap(llm_dedup._tokens(rep_text), llm_dedup._tokens(child_text))
    if ov < _RELATED_MIN_OVERLAP:
        return False
    # 공통 키워드(감독·개혁·합병 같은 주제어)만 겹친 별개 보도는 잇지 않는다 — 제목에 같은 기관·기업·인물·
    # 정책명(고유 앵커)이 있어야 같은 사건으로 본다. 본문이 거의 같으면(재탕) 앵커 없이도 허용.
    # 2026-10-08 미 연준 감독체계 개편 기사에 FDIC 감독·합병 개혁 기사가 관련뉴스로 붙음.
    rep_title = llm_dedup._tokens(" ".join(value(rep, k) for k in ("title", "title_en")))
    child_title_text = value(child, "title_en") or value(child, "title")
    child_title = llm_dedup._tokens(child_title_text)
    anchors = (rep_title & child_title) - llm_dedup._EVENT_GENERIC - _LINK_THEME_WORDS
    # 헤드라인의 본 사건은 전혀 다르고, ``as/amid/while`` 뒤 배경 설명에만 대표
    # 사건이 등장하는 기사도 중복 그룹에 잘못 들어올 수 있다. 관련 링크는 근거
    # 기사처럼 보이므로 이런 문맥상 언급은 제외한다. 링크가 하나 줄어드는 편이
    # 서로 다른 사건을 같은 출처로 제시하는 것보다 안전하다.
    primary_clause = re.split(r"\b(?:as|amid|while)\b", child_title_text, maxsplit=1,
                              flags=re.I)[0]
    if primary_clause != child_title_text:
        primary_anchors = ((rep_title & llm_dedup._tokens(primary_clause))
                           - llm_dedup._EVENT_GENERIC - _LINK_THEME_WORDS)
        if not primary_anchors and ov < _RELATED_SAME_TEXT:
            return False
    # 고유명 하나만 같은 별개 사업은 관련 기사로 묶지 않는다.
    # 실전 예: Fairfax의 IDBI은행 인수 ↔ Fairfax의 캐나다 비료 대인도 수출.
    # 같은 회사의 같은 분기 실적·주가 반응은 'Q3' / 'third-quarter', 'earnings' / 'profit'처럼
    # 표현이 달라 고유 앵커가 회사명 하나만 남기도 한다. 기간과 실적 사건을 함께 확인한다.
    def earnings_periods(text):
        periods = set(re.findall(r"\bq([1-4])\b", text, re.I))
        for word, quarter in (("first", "1"), ("second", "2"), ("third", "3"), ("fourth", "4")):
            if re.search(rf"\b{word}[- ]quarter\b", text, re.I):
                periods.add(quarter)
        return periods

    earnings = re.compile(r"\b(?:earnings|profits?)\b", re.I)
    rep_head = value(rep, "title_en") or value(rep, "title")
    rep_periods = earnings_periods(rep_head) or earnings_periods(rep_text)
    child_periods = earnings_periods(child_title_text) or earnings_periods(child_text)
    both_earnings = bool(earnings.search(rep_head) and earnings.search(child_title_text))
    if both_earnings and rep_periods and child_periods and not rep_periods & child_periods:
        return False
    if len(anchors) >= 2 or ov >= _RELATED_SAME_TEXT:
        return True
    entity_anchors = anchors - {"profit", "profits", "earnings", "quarter", "third", "growth", "slows"}
    return bool(entity_anchors and both_earnings and rep_periods & child_periods)


def _story_links_map(conn) -> dict[int, list[dict]]:
    """대표 article_id → 같은 사건을 다룬 다른 기사 [{t,u,src}] (duplicate_of 형제).
    '관련 기사'는 실제로 같은 스토리인 것만 쓴다 — 같은 국가·토픽이 겹친다는 이유로
    무관한 기사를 붙이지 않는다(2026-09-21 오연결 수정).
    제목은 카드 본문 헤드라인과 동일하게 title_ko(있으면) 우선 — 원문 title을 쓰면
    같은 기사인데도 다른 기사처럼 보이는 표시 불일치가 생긴다(2026-09-22 수정)."""
    out: dict[int, list[dict]] = {}
    for r in conn.execute(
        "SELECT a.duplicate_of AS rep, a.title AS title, a.title_en AS title_en, "
        "a.title_ko AS title_ko, a.summary_en AS summary_en, a.link AS link, "
        f"{db.publisher_expr()} AS src, p.title AS rep_title, p.title_en AS rep_title_en, "
        "p.summary_en AS rep_summary_en "
        "FROM articles_raw a JOIN articles_raw p ON p.article_id = a.duplicate_of "
        "JOIN media_sources m ON m.source_id = a.source_id "
        "WHERE a.duplicate_of IS NOT NULL "
        "ORDER BY a.ai_score DESC, a.published_at DESC"
    ):
        if not _same_story_for_link(
                {"title": r["rep_title"], "title_en": r["rep_title_en"],
                 "summary_en": r["rep_summary_en"]}, r):
            continue
        disp = r["title_ko"] or r["title"]
        out.setdefault(int(r["rep"]), []).append(
            {"t": (disp or "")[:100], "t_en": _t_en(r)[:100], "u": r["link"], "src": r["src"]})
    return out


def _related_links(a, synth_links, siblings, members, conn=None) -> list[dict]:
    """본 기사 + 같은 사건 기사만. 우선순위: 다출처 종합 소스 → duplicate_of 형제 →
    피드 스토리 묶음 멤버. 없으면 본 기사 링크 1건(모달은 이 경우 '원문' 1개만 표시).
    표시 제목은 카드 헤드라인(t = title_ko or title)과 반드시 일치시킨다 — 원문
    title(raw)을 쓰면 같은 기사의 자기 참조가 마치 다른/무관한 기사처럼 보인다
    (2026-09-22: 인도 탭 '러시아 제재법' 기사에서 발견 — url은 동일한데 자기 참조
    링크 제목이 원문 영문 헤드라인이라 AI가 다듬은 카드 제목과 달라 보였음)."""
    keys = a.keys()
    self_title = (a["title_ko"] if "title_ko" in keys else None) or a["title"]
    rl = [{"t": self_title[:100], "t_en": _t_en(a)[:100], "u": a["link"], "src": a["media_name"]}]
    seen = {a["link"]}
    # 같은 매체·같은 제목은 주소가 달라도 같은 기사다 — 직접 피드 링크와 Google News 경유 링크로
    # 두 번 수집된 VnExpress 기사가 관련 기사에 똑같이 2개 떴다(2026-12-18 VN 중심환율).
    def title_keys(src, *titles):
        src = (src or "").strip().lower()
        return {(src, k) for t in titles if (k := re.sub(r"\W+", " ", (t or "").lower()).strip())}
    seen_titles = title_keys(a["media_name"], self_title, _t_en(a))

    def add(t, u, src, t_en=None):
        if not u or u in seen or title_keys(src, t, t_en) & seen_titles:
            return
        seen.add(u)
        seen_titles.update(title_keys(src, t, t_en))
        rl.append({"t": (t or "")[:100], "t_en": (t_en or t or "")[:100], "u": u, "src": src})

    for x in (synth_links or []):
        if not conn or not x.get("u"):
            continue
        source = db.article_by_url(conn, x["u"])
        if source is None or not _same_story_for_link(a, source):
            continue
        add(x.get("t"), x.get("u"), x.get("src"))
    for x in siblings:
        add(x["t"], x["u"], x["src"], x.get("t_en"))
    for m in members:
        if not _same_story_for_link(a, m):
            continue
        m_keys = m.keys()
        m_title = (m["title_ko"] if "title_ko" in m_keys else None) or m["title"]
        add(m_title, m["link"], m["media_name"], _t_en(m))
    return rl[:_RL_MAX]


def _cluster_dedup(rows, cm, sig, threshold, rep="rank"):
    """근접중복 클러스터링 공통 로직 (korean_fi·personnel 공유, 2026-09-15 추출).
    rows는 rank_score 내림차순 정렬 가정. sig(r)=시그니처 토큰, threshold=병합 임계.
    rep='rank'  → 대표=최고 rank_score 멤버(입력 순서상 첫).
    rep='latest'→ 대표=가장 최근 보도(인사 arc의 최종 단계).
    반환: [(대표 row, 클러스터 크기)], 대표(=멤버 최고) rank_score 내림차순."""
    buckets: list[dict] = []   # 국가 구분 없는 단일 풀 — cc 오분류 케이스까지 잡기 위함
    for r in rows:
        tk = sig(r)
        for b in buckets:
            if _overlap_ratio(tk, b["tk"]) >= threshold:
                b["mem"].append(r)
                break
        else:
            buckets.append({"tk": tk, "mem": [r]})

    def _rk(m):
        return ranking.rank_score(m, cm.get(m["article_id"], 0))
    for b in buckets:
        if rep == "latest":
            b["mem"].sort(key=lambda x: (x["published_at"] or ""), reverse=True)
            b["row"] = b["mem"][0]
        else:
            b["row"] = max(b["mem"], key=_rk)
        b["n"] = len(b["mem"])
    buckets.sort(key=lambda b: max(_rk(m) for m in b["mem"]), reverse=True)
    return [(b["row"], b["n"]) for b in buckets]


def _compute_korean_fi(conn, days: int | None = 30, limit: int = 30) -> list[dict]:
    """한국계 금융기관(신한·하나·우리·IBK·KDB·NH농협·수출입) 언급 기사 모아보기
    (2026-08-26 회의 결정) — keyword_filter.run_korean_fi_tag()가 키워드로 태깅한
    korean_fi 컬럼을 그대로 조회, 별도 수집·AI 호출 없음.

    현지(진출 11개국 + 미진출 14개국) 활동만 대상 — 국내(KR) 뉴스는 이 기관들의
    국내 CSR·공시성 기사가 압도적으로 많아 "현지 동향"이라는 취지에 안 맞아 제외.
    ACTIVE(55점) 게이트 없음 — 활동 자체가 희소해 게이트를 걸면 거의 항상 빈
    화면이 된다(_compute_non_presence와 같은 원칙). ai_score 순 정렬만.

    days=30(2026-08-28 상향, 원래 14) — 실 데이터 기준 전체 수집 이력 통틀어
    매치가 10건뿐일 만큼 신호가 희소해서, 14일 창은 거의 항상 빈 화면이 됨을
    확인. 30일로 늘려도 여전히 드물게 노출되는 게 정상(수집원 자체가 한국계
    은행 해외 활동을 겨냥한 전용 쿼리가 아니라 국가 단위 광범위 검색이라 —
    적중률을 근본적으로 올리려면 기관·국가별 전용 sources.yaml 쿼리 추가 필요,
    이번 스코프 밖).

    link이 매체의 태그/토픽 아카이브 페이지(/tag/, /tags/, /topic/, /topics/)인
    기사는 제외 — 실제 기사가 아니라 "이 키워드가 언급된 기사 모음" 목록 페이지라
    fulltext 추출이 그 페이지에 있던 완전히 무관한 다른 기사 내용을 긁어오는
    사례를 테스트 중 실제로 발견함(예: vietnamnews.vn/tags/.../industrial-bank-
    of-korea-ibk-vietnam.html → 본문이 엉뚱한 홍콩 기업 실적 기사로 채워짐,
    title_ko도 그 무관한 내용으로 잘못 생성됨). korean_fi 키워드 매치 자체는
    맞지만 "현지 동향" 기사로 보여줄 내용이 아니므로 링크 패턴으로 걸러낸다.

    근접중복 클러스터링(2026-09-15, _compute_personnel과 동일 원칙 이식): 같은
    사건이 여러 매체·며칠에 걸쳐 재탕되거나 GNews 광역검색 특성상 엉뚱한
    국가코드로 잡히는 경우가 있어, 국가 구분 없이 전체를 한 풀로 묶어 제목
    토큰 겹침(NON_PRESENCE_DEDUP_SIM) 기준으로 중복을 접는다."""
    dc, params = _date_clause(days)
    all_cc = list(_FLAGS.keys()) + list(config.NON_PRESENCE_CODES)
    ph = ",".join("?" * len(all_cc))
    fetch_limit = limit * 5   # 클러스터링으로 줄어들 것을 감안해 후보를 넉넉히 뽑음
    rows = conn.execute(
        f"""SELECT a.article_id, a.title, a.title_ko, a.title_en, m.language, a.summary_ko, a.summary_en, a.korean_fi, a.topics,
                   a.event_type, a.personnel_move, m.tier,
                   a.link, a.published_at, a.ai_score, m.primary_country_code cc,
                   {db.publisher_expr()} AS media_name, a.primary_country
            FROM articles_raw a JOIN media_sources m ON m.source_id = a.source_id
            WHERE a.korean_fi IS NOT NULL AND a.korean_fi != '' AND a.duplicate_of IS NULL
              AND (COALESCE(a.summary_ko, '') != '' OR COALESCE(a.summary_en, '') != ''){_ARCHIVE_LINK_EXCL}
              AND {db.effective_country_expr()} IN ({ph}){dc}
            ORDER BY a.ai_score DESC LIMIT ?""",
        (*all_cc, *params, fetch_limit),
    ).fetchall()
    cm = ranking.cluster_sizes(conn)
    rows = ranking.order(conn, rows, cluster_map=cm)   # 표시 정렬 = 복합 rank_score

    clusters = _cluster_dedup(
        rows, cm,
        sig=lambda r: _sig_tokens(_strip_source_suffix(r["title"]) + " " + (r["summary_en"] or "")),
        threshold=_PERSONNEL_DEDUP_SIM, rep="rank",
    )[:limit]

    out = []
    for r, n in clusters:
        cc = _eff_cc(r)
        flag, label, label_en = _country_display(cc)
        codes = [x for x in (r["topics"] or "").split(",") if x]
        out.append(dict(
            cc=cc, flag=flag, cc_label=label, cc_label_en=label_en,
            kfi=[x for x in (r["korean_fi"] or "").split(",") if x],
            src=r["media_name"], d=(r["published_at"] or "")[:10],
            t=r["title_ko"] or r["title"], t_en=_t_en(r), q=r["summary_ko"] or "", q_en=r["summary_en"] or "",
            **taxonomy.cat_fields(codes), score=r["ai_score"], u=r["link"],
            related_count=n - 1,
            rank_score=ranking.rank_score(r, cm.get(r["article_id"], 0)),
        ))
    return out


_PERSONNEL_DEDUP_SIM = 0.30   # 인사동향 근접중복 임계(제목+summary_en, 2026-09-15 튜닝)


def _compute_personnel(conn, days: int | None = 30, limit: int = 30) -> list[dict]:
    """금융기관·중앙은행·감독당국 인사동향(리더십 교체) 모아보기 (2026-08-28).
    keyword_filter.run_personnel_tag()가 키워드로 태깅한 personnel_move 컬럼을
    그대로 조회, 별도 수집·AI 호출 없음.

    korean_fi(한국계 7개 기관 한정)와 달리 특정 기관에 국한하지 않고 KB
    네트워크(진출 11개국) + 미진출 14개국 전체의 금융권 리더십 동향을 폭넓게
    노출 — 사용자 요청(2026-08-28)으로 korean_fi 섹션과 별개의 새 섹션으로 신설.
    국내(KR)·GLOBAL 뉴스는 제외(다른 두 모아보기 함수와 동일 원칙).
    ACTIVE 게이트 없음 — 신호 자체가 희소해 게이트를 걸면 항상 빈 화면이 됨.

    근접중복 클러스터링(2026-09-08): 한 인사 이벤트(지명→발언→취임 등)가 몇 주에
    걸쳐 여러 매체에 보도되고, GNews 광역검색 특성상 실제로는 다른 나라 기사인데
    엉뚱한 국가코드로 잡히는 경우도 있어(예: 인도네시아 총재 취임 기사가 GB/JP/MM
    매체로 태깅) _compute_non_presence와 달리 국가 구분 없이 전체를 한 풀로
    클러스터링한다(같은 사건 판정 기준은 동일: 제목 토큰 겹침 ≥ NON_PRESENCE_DEDUP_SIM)."""
    dc, params = _date_clause(days)
    all_cc = list(_FLAGS.keys()) + list(config.NON_PRESENCE_CODES)
    ph = ",".join("?" * len(all_cc))
    fetch_limit = limit * 5   # 클러스터링으로 줄어들 것을 감안해 후보를 넉넉히 뽑음
    rows = conn.execute(
        f"""SELECT a.article_id, a.title, a.title_ko, a.title_en, m.language, a.summary_ko, a.summary_en, a.topics,
                   a.korean_fi, a.event_type, a.personnel_move, m.tier,
                   a.link, a.published_at, a.ai_score, m.primary_country_code cc,
                   {db.publisher_expr()} AS media_name, a.primary_country
            FROM articles_raw a JOIN media_sources m ON m.source_id = a.source_id
            WHERE a.personnel_move = 1 AND a.ai_score IS NOT NULL AND a.duplicate_of IS NULL{_ARCHIVE_LINK_EXCL}
              AND m.primary_country_code IN ({ph}){dc}
            ORDER BY a.ai_score DESC LIMIT ?""",
        (*all_cc, *params, fetch_limit),
    ).fetchall()
    cm = ranking.cluster_sizes(conn)
    rows = ranking.order(conn, rows, cluster_map=cm)

    clusters = _cluster_dedup(
        rows, cm,
        sig=lambda r: _sig_tokens(_strip_source_suffix(r["title"]) + " " + (r["summary_en"] or "")),
        threshold=_PERSONNEL_DEDUP_SIM, rep="latest",
    )[:limit]

    out = []
    for r, n in clusters:
        cc = _eff_cc(r)
        flag, label, label_en = _country_display(cc)
        codes = [x for x in (r["topics"] or "").split(",") if x]
        out.append(dict(
            cc=cc, flag=flag, cc_label=label, cc_label_en=label_en,
            src=r["media_name"], d=(r["published_at"] or "")[:10],
            t=r["title_ko"] or r["title"], t_en=_t_en(r), q=r["summary_ko"] or "", q_en=r["summary_en"] or "",
            **taxonomy.cat_fields(codes), score=r["ai_score"], u=r["link"],
            related_count=n - 1,
            rank_score=ranking.rank_score(r, cm.get(r["article_id"], 0)),
        ))
    return out


_SOCIETY_ACTIVE_FLOOR = config.SOCIETY_ACTIVE_FLOOR   # 사회뉴스 전용 노출 floor(금융55보다 낮게 — 최저임금·노조·실업 등 금융인접 중요건만)
_SOCIETY_MAX_PER = 3         # 국가당 되살릴 사회기사 최대 수


def country_watch_candidate_ids(conn, days: int = 1) -> dict[str, list[int]]:
    """ACTIVE가 COUNTRY_WATCH_TRIGGER 미만(0건은 물론 1건뿐인 '얇은' 국가도 포함)인
    진출국별로 45~54점 관심 기사를 COUNTRY_WATCH_MAX까지 채울 후보를 고른다."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(articles_raw)")}
    media_cols = {r[1] for r in conn.execute("PRAGMA table_info(media_sources)")}
    title_en = "a.title_en" if "title_en" in cols else "NULL"
    source_ok = "COALESCE(a.source_conflict, '') = ''" if "source_conflict" in cols else "1=1"
    body_ok = "COALESCE(a.full_text, '') <> ''" if "full_text" in cols else "0"
    tier = "m.tier" if "tier" in media_cols else "1"
    link_excl = _ARCHIVE_LINK_EXCL if "link" in cols else ""
    dc, params = _date_clause(days)
    active_counts: dict[str, int] = {}
    for r in conn.execute(
        f"""SELECT {db.effective_country_expr()} AS cc, COUNT(*) AS n
            FROM articles_raw a JOIN media_sources m ON m.source_id=a.source_id
            WHERE a.duplicate_of IS NULL
              AND ((a.ai_score >= ?{dc})
                   OR (a.topics LIKE '%SOCIETY%' AND a.ai_score >= ?{dc}))
            GROUP BY cc""",
        (config.AI_SCORE_ACTIVE_THRESHOLD, *params,
         config.SOCIETY_ACTIVE_FLOOR, *params)):
        active_counts[r["cc"]] = r["n"]
    rows = conn.execute(
        f"""SELECT a.article_id, {db.effective_country_expr()} AS cc,
                   a.title, a.title_ko, {title_en} AS title_en, a.published_at,
                   a.ai_score, {tier} AS tier, a.topics
            FROM articles_raw a JOIN media_sources m ON m.source_id=a.source_id
            WHERE a.duplicate_of IS NULL
              AND a.ai_score >= ? AND a.ai_score < ?{dc}
              AND {source_ok}
              AND COALESCE(a.summary_en, '') <> ''
              AND ({body_ok} OR {tier} <= 1)
              {link_excl}
            ORDER BY a.ai_score DESC, tier ASC, a.published_at DESC""",
        (config.COUNTRY_WATCH_FLOOR, config.AI_SCORE_ACTIVE_THRESHOLD, *params),
    ).fetchall()
    out: dict[str, list[int]] = {}
    as_of = _snapshot_date(conn)
    for r in rows:
        cc = r["cc"]
        if cc not in _FLAGS or active_counts.get(cc, 0) >= config.COUNTRY_WATCH_TRIGGER:
            continue
        if "SOCIETY" in (r["topics"] or "") and r["ai_score"] >= config.SOCIETY_ACTIVE_FLOOR:
            # 사회 예외 경로로 이미 국가탭에 나가고 active_counts에도 잡힌 기사 — 관심 기사로 또 넣으면
            # 같은 카드가 두 번 뜬다(12/21 TH 'BBL 중소기업 대출', 11/13 MM·12/03 HK·KH·12/10 GB).
            continue
        slot = out.setdefault(cc, [])
        if len(slot) >= config.COUNTRY_WATCH_MAX - active_counts.get(cc, 0):
            continue
        if llm_dedup.expired_preview_ids(
                [(r["article_id"], r["published_at"],
                  r["title_ko"], r["title_en"], r["title"])], as_of):
            continue
        slot.append(r["article_id"])
    return out


def _thin_fill_rows(conn, cc: str, have: set[int], need: int) -> list:
    """MM·LA처럼 기사가 적은 나라의 빈 자리를 지난 THIN_COUNTRY_DAYS일 기사로 채운다(55점 이상 우선, 최신순).

    55점 미만은 관심 기사와 같은 조건(본문 확보 또는 Tier 1, 출처 충돌 없음)이어야 한다."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(articles_raw)")}
    source_ok = " AND COALESCE(a.source_conflict, '') = ''" if "source_conflict" in cols else ""
    body_ok = "COALESCE(a.full_text, '') <> ''" if "full_text" in cols else "0"
    dc, params = _date_clause(config.THIN_COUNTRY_DAYS - 1)
    rows = conn.execute(
        f"""SELECT a.article_id, a.title, a.title_ko, a.title_en, m.language,
                   a.summary_ko, a.summary_en, a.expanded_summary, a.expanded_summary_en,
                   a.event_type, a.personnel_move, m.tier, a.topics, a.link,
                   a.published_at, a.ai_score, a.source_links, a.korean_fi,
                   {db.publisher_expr()} AS media_name, a.primary_country, m.primary_country_code cc
            FROM articles_raw a JOIN media_sources m ON m.source_id = a.source_id
            WHERE {db.effective_country_expr()} = ? AND a.duplicate_of IS NULL
              AND COALESCE(a.summary_en, '') <> ''
              AND (a.ai_score >= ? OR (a.ai_score >= ? AND ({body_ok} OR m.tier <= 1){source_ok}))
              {dc}{_ARCHIVE_LINK_EXCL}{db.blocked_publisher_sql("a")}
            ORDER BY (a.ai_score >= ?) DESC, a.published_at DESC, a.ai_score DESC""",
        (cc, config.AI_SCORE_ACTIVE_THRESHOLD, config.COUNTRY_WATCH_FLOOR, *params,
         config.AI_SCORE_ACTIVE_THRESHOLD),
    ).fetchall()
    as_of, out = _snapshot_date(conn), []
    for r in rows:
        if len(out) >= need:
            break
        if (r["article_id"] in have or not _on_country_tab(r, cc) or llm_dedup.expired_preview_ids(
                [(r["article_id"], r["published_at"], r["title_ko"], r["title_en"], r["title"])], as_of)):
            continue
        out.append(r)
    return out


def visible_article_ids(conn) -> set[int]:
    """실제 화면 선택 로직으로 긴 요약 생성 대상을 고른다. 관련 링크는 별도 카드가 아니다."""
    urls, ids = set(), set()

    def collect(value):
        if isinstance(value, dict):
            if value.get("t") and value.get("u"):
                if value.get("article_id") is not None:
                    ids.add(int(value["article_id"]))
                else:
                    urls.add(value["u"])
            for key, child in value.items():
                if key != "rl":
                    collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    collect(export_countries(conn, write=False))
    collect(_compute_topics(conn, days=7))
    collect(_compute_top_news(conn))
    collect(_daily_highlights(conn))
    for url in urls:
        row = db.article_by_url(conn, url)
        if row:
            ids.add(int(row["article_id"]))
    return ids


def _on_country_tab(r, cc: str) -> bool:
    """이 나라를 한 번도 언급하지 않는 기사는 탭에서 뺀다(주제국가 미지정 → 매체 국적 폴백 오분류).
    AI가 매체 국가와 다른 주제국가로 보낸 기사는 그대로 둔다 — Times of India의 'SpaceX·Tesla 합병'(AI 주제국가 US)이
    미국 국명이 없어 US 탭에서 빠졌다(2026-10-22)."""
    keys = r.keys()
    pc = ((r["primary_country"] if "primary_country" in keys else None) or "").upper()
    if pc == cc and pc != (r["cc"] or "").upper():
        return True
    title_en = r["title_en"] if "title_en" in keys else None
    return kb_network.mentions_country(cc, f"{r['title']} {title_en or ''} {r['summary_en'] or ''}")


def country_tab_order(conn, rows, cm):
    """국가 탭 카드 순서: rank_score 정렬 → 예고 정리 → 근접중복 축소 → 지수 등락 최신 1건.
    국가 일일 브리핑도 같은 순서로 기사를 골라 탭 카드와 브리핑 내용이 어긋나지 않게 한다
    (2026-10-22 US 브리핑은 SpaceX, 탭 카드는 연준 1건). 반환은 _dedup_country_feed와 같다."""
    ordered = ranking.order(conn, rows, cluster_map=cm)   # 표시 정렬 = 복합 rank_score
    # 연기·취소·결과 기사가 있으면 그 전 예고성 기사를 내린다(파업 '개시'와 '연기'가 같이 뜨던 문제)
    ordered = _drop_superseded(conn, ordered)
    # 근접중복 스토리 축소(같은 사건 여러 각도 → 대표 1건). UPI·Fed 류 홍수 방지.
    ordered, dedup_n, story_mem = _dedup_country_feed(ordered, cm)
    return _keep_latest_index_move(ordered), dedup_n, story_mem


def export_countries(conn, active_only: bool = True, days: int = 1, write: bool = True) -> dict:
    _ensure_ai_columns(conn)
    dc, dparams = _date_clause(days)   # 현지언론 = 전일+당일 (max-1일 이후)
    briefs = _daily_briefs(conn, _snapshot_date(conn))
    indicators = _country_indicators(conn)
    """국가별 기사를 UI 데이터 계약(countries.json)으로 내보낸다.

    active_only=True  (기본, AI 실행 후): ai_score >= AI_SCORE_ACTIVE_THRESHOLD 인 ACTIVE 기사만.
    active_only=False (Phase 1, AI 없이): 키워드 필터 통과(passed) 기사. 요약(q)·시사점(k)은 비어있을 수 있음.
    """
    config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    if active_only:
        # SOCIETY만 예외: 사회뉴스는 KB-금융 루브릭상 저점이라 55점엔 다 걸림. 완전히
        # 금융 무관은 아니므로(최저임금·노조·실업 등) 낮은 floor로 상위 몇 건만 통과.
        # 날짜 범위는 전일+당일로 동일(dc) — 나머지 카테고리도 그대로.
        # 사회가 아예 없는 국가는 프론트가 탭 자동숨김.
        where = ("(a.ai_score >= ?" + dc +
                 " OR (a.topics LIKE '%SOCIETY%' AND a.ai_score >= ?" + dc + "))"
                 " AND a.duplicate_of IS NULL")
        params_tail = (config.AI_SCORE_ACTIVE_THRESHOLD, *dparams, _SOCIETY_ACTIVE_FLOOR, *dparams)
        order = "a.ai_score DESC, a.published_at DESC"
        dc, dparams = "", ()   # 날짜조건을 where에 직접 넣었으니 템플릿 {dc}는 비운다
    else:
        where, params_tail = "a.filter_decision = 'passed' AND a.duplicate_of IS NULL", ()
        order = "a.published_at DESC"

    countries = []
    total = 0

    cm = ranking.cluster_sizes(conn)   # 표시 정렬용 복합 rank_score 재료(export 1회 계산)
    siblings_map = _story_links_map(conn)   # 모달 관련 기사(같은 사건) 재료
    watch_candidates = country_watch_candidate_ids(conn, days) if active_only else {}
    # 국가 상태(안정/주의/경계)는 홈 지도와 같은 판정을 그대로 쓴다 — 2026-11 설문에서
    # 캄보디아 상태가 화면마다 달라 보인다는 지적(뉴스 화면엔 상태가 없고 "Watch" 문구만 겹침).
    signal_by_cc = {s["cc"]: s["state"] for s in _compute_country_signals(conn, days=days)} if active_only else {}
    for cc, flag in _FLAGS.items():
        watch_ids = set()
        rows = conn.execute(
            f"""
            SELECT a.article_id, a.title, a.title_ko, a.title_en, m.language, a.summary_ko, a.summary_en,
                   a.expanded_summary, a.expanded_summary_en, a.event_type, a.personnel_move, m.tier,
                   a.topics, a.link, a.published_at, a.ai_score, a.source_links, a.korean_fi,
                   {db.publisher_expr()} AS media_name, a.primary_country,
                   m.primary_country_code cc
            FROM articles_raw a
            JOIN media_sources m ON m.source_id = a.source_id
            WHERE {db.effective_country_expr()} = ?
              AND {where}{dc}{_ARCHIVE_LINK_EXCL}{db.blocked_publisher_sql("a")}
            ORDER BY {order}
            LIMIT {60 if active_only else 20}
            """,
            (cc, *params_tail, *dparams),
        ).fetchall()
        rows = [r for r in rows if _on_country_tab(r, cc)]
        dedup_n = {}
        story_mem = {}
        if active_only:
            ordered, dedup_n, story_mem = country_tab_order(conn, rows, cm)
            rows = ordered[:config.COUNTRY_MAX_ARTICLES]        # 국가당 노출 상한
            # 상한에서 밀린 사회기사 몇 건 되살림(위 where로 이미 후보에 포함됨).
            have = {a["article_id"] for a in rows}
            extra = [a for a in ordered[config.COUNTRY_MAX_ARTICLES:]
                     if a["article_id"] not in have and "SOCIETY" in (a["topics"] or "")][:_SOCIETY_MAX_PER]
            rows = rows + extra

            # ACTIVE가 COUNTRY_WATCH_TRIGGER 미만(0건뿐 아니라 1건뿐인 얇은 국가도)인 국가는
            # 45~54점 후보로 COUNTRY_WATCH_MAX까지 채운다. 빈 화면을 채우려고 전체 임계를
            # 낮추지 않고, 본문 확보 또는 Tier 1 출처라는 최소 근거가 있으며 출처 충돌·번역
            # 누락이 없는 기사만 허용한다(country_watch_candidate_ids 쿼리에서 이미 필터됨).
            ids = watch_candidates.get(cc) or []
            if len(rows) < config.COUNTRY_WATCH_TRIGGER and ids:
                placeholders = ",".join("?" for _ in ids)
                watch_rows = conn.execute(
                    f"""
                    SELECT a.article_id, a.title, a.title_ko, a.title_en, m.language,
                           a.summary_ko, a.summary_en, a.expanded_summary, a.expanded_summary_en,
                           a.event_type, a.personnel_move, m.tier, a.topics, a.link,
                           a.published_at, a.ai_score, a.source_links, a.korean_fi,
                           {db.publisher_expr()} AS media_name, m.primary_country_code cc
                    FROM articles_raw a
                    JOIN media_sources m ON m.source_id = a.source_id
                    WHERE a.article_id IN ({placeholders})
                    ORDER BY a.ai_score DESC
                    """,
                    ids,
                ).fetchall()
                have = {a["article_id"] for a in rows}
                watch_rows = [a for a in watch_rows if a["article_id"] not in have]
                rows = rows + watch_rows[:config.COUNTRY_WATCH_MAX - len(rows)]
                watch_ids = {a["article_id"] for a in watch_rows}

            if cc in config.THIN_COUNTRY_CODES and len(rows) < config.COUNTRY_WATCH_TRIGGER:
                older = _thin_fill_rows(conn, cc, {a["article_id"] for a in rows},
                                        config.COUNTRY_WATCH_MAX - len(rows))
                rows = rows + older
                watch_ids |= {a["article_id"] for a in older
                              if a["ai_score"] < config.AI_SCORE_ACTIVE_THRESHOLD}

        articles = []
        for i, a in enumerate(rows):
            is_watch = a["article_id"] in watch_ids
            codes = [c for c in (a["topics"] or "").split(",") if c]
            # related links: 같은 사건을 다룬 실제 기사만(다출처 종합 소스 → duplicate_of 형제 →
            # 피드 스토리 묶음). 같은 국가·토픽이 겹친다는 이유로 무관한 기사를 붙이지 않는다.
            synth_links = None
            if a["source_links"]:
                try:
                    synth_links = json.loads(a["source_links"]) or None
                except Exception:
                    synth_links = None
            rl = _related_links(a, synth_links,
                                siblings_map.get(a["article_id"], []),
                                story_mem.get(a["article_id"], []), conn=conn)
            articles.append({
                "article_id": a["article_id"],
                # 55점 미만으로 뜨는 건 오직 SOCIETY 예외 경로뿐 → 사회 탭에만 노출(정책 등 오염 방지)
                **({"c": "society", "c2": ""}
                   if (active_only and not is_watch and a["ai_score"] is not None
                       and a["ai_score"] < config.AI_SCORE_ACTIVE_THRESHOLD)
                   else taxonomy.cat_fields(codes)),
                "src": a["media_name"],
                "d": (a["published_at"] or "")[:10],
                "t": a["title_ko"] or a["title"],
                "t_en": _t_en(a),
                "q": a["summary_ko"] or "",
                "q_en": a["summary_en"] or "",
                "expanded_summary": a["expanded_summary"] or "",
                "expanded_summary_en": a["expanded_summary_en"] or "",
                "u": a["link"],
                "rl": rl,
                "score": a["ai_score"],
                "watch": is_watch,
                "rank_score": ranking.rank_score(a, cm.get(a["article_id"], 0)),
                "kfi": [c for c in (a["korean_fi"] or "").split(",") if c],
                "dupn": dedup_n.get(a["article_id"], 1),  # 묶인 유사기사 수(1=단독)
            })
        total += len(articles)
        kfi_count = sum(1 for x in articles if x["kfi"])
        countries.append({
            "cc": cc,
            "flag": flag,
            "presence": "진출",                 # KB 진출국 — docs/design_미진출국.md
            "status": "WATCH" if watch_ids else "ACTIVE" if articles else "SOURCE WATCH",
            "signal": signal_by_cc.get(cc, "unknown"),   # go/warn/stop/unknown — brief.html 지도와 동일
            "count": len(articles),
            "kfi_count": kfi_count,              # 한국계 금융기관 태깅된 기사 수(거점 커버리지 배지용)
            "brief": briefs.get(cc) or {"ko": "브리핑을 아직 갱신하지 못했습니다.",
                "en": "The briefing has not been updated yet.", "date": None, "status": "unavailable"},
            "articles": articles,
            "indicators": indicators.get(cc, []),  # 환율·주가지수 최신 스냅샷 — 없으면 빈 리스트
        })

    non_presence = _compute_non_presence(conn)
    korean_fi = _compute_korean_fi(conn)
    personnel = _compute_personnel(conn)

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "snapshot_date": _snapshot_date(conn),
        "content_date": conn.execute("SELECT MAX(substr(published_at,1,10)) FROM articles_raw").fetchone()[0],
        "mode": "active" if active_only else "passed",
        "active_threshold": config.AI_SCORE_ACTIVE_THRESHOLD if active_only else None,
        "countries": countries,
        "non_presence": {"count": len(non_presence), "articles": non_presence},
        "korean_fi": {"count": len(korean_fi), "articles": korean_fi},
        "personnel": {"count": len(personnel), "articles": personnel},
    }
    if not write:
        return payload
    _apply_thin_source_policy(conn, payload)      # 제목만 있는 기사: 긴 요약 비노출·카드 요약 첫 문장(2026-12-21)
    text_quality.clean_meta_in_payload(payload)   # 요약 속 "원문은 제목만…" 메타 문장 제거(2026-12-21)
    payload = text_quality.localize_korean(payload)   # '$41 bn' → '410억 달러' 환산은 여기서 코드가 한다
    _write_json("countries", payload)
    path = config.EXPORT_DIR / "countries.json"

    _inject_html(_TEMPLATE, "countries-data", "countries", payload)

    log.info("countries.json 작성 — 국가=%d  ACTIVE 기사=%d  미진출국 기사=%d  → %s",
             len(countries), total, len(non_presence), path)
    return {"countries": len(countries), "articles": total, "path": str(path)}


# ---------------------------------------------------------------------------
# Global Pulse — 카테고리별 시장 온도 (뉴스 분석 도출: ai_score·topics 집계)
# ---------------------------------------------------------------------------
_PULSE_TEMPLATE = config.ROOT / "web" / "brief.html"

_PULSE_COLORS = {
    "ECONOMY": "#2b5f9e", "MARKETS": "#2f7d4f", "TECH": "#6a3fb5",
    "GEO": "#b23b3b", "POLICY": "#8b5a2b", "SOCIETY": "#6b7280",
}


def _pulse_cats() -> list[tuple[str, str, str, str]]:
    """taxonomy.yaml의 현재 주제축을 온도 데이터 계약으로 변환한다."""
    return [(code, taxonomy.label(code, "ko"), taxonomy.label(code, "en"),
             _PULSE_COLORS.get(code, "#6b7280")) for code in taxonomy.codes()]


def _compute_pulse(conn, days: int | None = None) -> list[dict]:
    """랭킹된 기사(ai_score·topics)로 카테고리별 온도(0~100)를 계산.

    온도 = 0.6×평균중요도 + 0.4×상대물량  (주목도=강도+빈도). days 지정 시 최근 N일만.
    """
    date_clause, params = _date_clause(days, alias="a")
    # KB 미진출국은 온도 집계에서 제외 — 거점 없는 시장 뉴스가 카테고리 온도를 왜곡하지 않도록.
    ph = ",".join("?" * len(config.NON_PRESENCE_CODES))
    exc = (f" AND {db.effective_country_expr()} NOT IN ({ph})"
           if config.NON_PRESENCE_CODES else "")
    exp = list(config.NON_PRESENCE_CODES)
    rows = conn.execute(
        f"SELECT a.ai_score, a.topics FROM articles_raw a "
        f"JOIN media_sources m ON m.source_id = a.source_id "
        f"WHERE a.ai_score IS NOT NULL AND a.topics IS NOT NULL AND a.topics <> ''{date_clause}{exc}",
        (*params, *exp),
    ).fetchall()

    pulse_cats = _pulse_cats()
    buckets: dict[str, list[int]] = {code: [] for code, _, _, _ in pulse_cats}
    for r in rows:
        codes = set((r["topics"] or "").split(","))
        for code in buckets:
            if code in codes:
                buckets[code].append(r["ai_score"])

    max_n = max((len(v) for v in buckets.values()), default=0) or 1
    cats = []
    for code, label, label_en, color in pulse_cats:
        s = buckets[code]
        n = len(s)
        avg = sum(s) / n if n else 0
        temp = round(min(100, 0.6 * avg + 0.4 * (n / max_n * 100)))
        cats.append(dict(code=code, label=label, label_en=label_en, color=color,
                         temp=temp, count=n, avg=round(avg)))
    return cats


def _date_clause(days, alias="a"):
    """최신 데이터일 기준 최근 N일 창 (스냅샷·실시간 모두 안전). days 없으면 전체."""
    return db.days_clause_data(days, alias)


def _compute_key_flows(conn, days: int | None = None, limit: int = 6) -> list[dict]:
    """중요도 상위 기사 = '오늘의 핵심 흐름' (카테고리 무관·국가 무관, 카테고리는 배지로만 표시).

    한 카테고리가 여러 개여도 OK(경제 2~3, 금융사고 4…), 없는 카테고리는 노출 안 함.
    """
    dc, params = _date_clause(days)
    rows = conn.execute(
        f"""SELECT a.article_id, a.ai_score, a.title, a.summary_ko, a.summary_en, a.topics,
                   a.published_at, a.event_type, a.korean_fi, a.personnel_move, m.tier,
                   m.primary_country_code cc
            FROM articles_raw a JOIN media_sources m ON m.source_id = a.source_id
            WHERE a.ai_score >= ? AND a.duplicate_of IS NULL AND a.ai_model LIKE '%:%'{dc}
            ORDER BY a.ai_score DESC LIMIT ?""",
        (config.AI_SCORE_ACTIVE_THRESHOLD, *params, limit * 4),
    ).fetchall()
    rows = ranking.order(conn, rows)[:limit]   # 표시 정렬 = 복합 rank_score
    flows = []
    for r in rows:
        codes = [c for c in (r["topics"] or "").split(",") if c]
        flows.append(dict(cc=r["cc"], flag=_FLAGS_ALL.get(r["cc"], ""), title=r["title"],
                          summary=(r["summary_ko"] or "")[:170], summary_en=(r["summary_en"] or "")[:170],
                          **taxonomy.cat_fields(codes), score=r["ai_score"]))
    return flows


_TN_STOP = set("a an the of to in on for and or with at by from as is are be after just against "
               "over into up out will its news com vs amid".split())


def _sig_tokens(text: str) -> set:
    """제목 유사도용 유의미 토큰(소문자·불용어 제거·3자+)."""
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower())
            if w not in _TN_STOP and len(w) > 2}


def _story_sig(r) -> set:
    """같은 사건 판정용 시그니처 — 영문 기준본(title_en·summary_en, 없으면 원제목) 토큰.
    _sig_tokens는 [a-z0-9]만 보므로 한국어 제목·요약으로 만들면 빈 집합이 되어 근접중복 축소가
    사실상 꺼져 있었다(2026-10-08 IN 탭 RBI 금리 인상 3건 동시 노출)."""
    keys = r.keys()
    title = (r["title_en"] if "title_en" in keys else None) or r["title"] or ""
    summary = (r["summary_en"] if "summary_en" in keys else None) or ""
    return _sig_tokens(f"{title} {summary}"[:600])


def _same_story(tk: set, seen: list) -> bool:
    return any(_overlap_ratio(tk, s) >= config.COUNTRY_STORY_DEDUP_SIM for s in seen)


def _jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


_SRC_SUFFIX_RE = re.compile(r"\s+-\s+[^-]{2,40}$")


def _strip_source_suffix(title: str) -> str:
    """'Headline - Source Name' 패턴에서 매체명 접미사를 뗀다(유사도 계산용,
    표시용 제목은 그대로 둠). 같은 매체가 쓴 무관한 두 기사가 매체명 토큰
    때문에 유사하게 잡히는 오탐을 줄인다."""
    return _SRC_SUFFIX_RE.sub("", title or "")


def _overlap_ratio(a: set, b: set) -> float:
    """Jaccard와 동등한 대안 — 교집합/min(len). 짧은 헤드라인과 긴 헤드라인이
    같은 사건이어도 Jaccard는 낮게 나오는 문제를 보정(미진출국 피드 근접중복용)."""
    return len(a & b) / min(len(a), len(b)) if a and b else 0.0


def _compute_top_news(conn, days: int | None = None, limit: int = 8) -> list[dict]:
    """전 거점 중요도 TOP = '오늘의 핵심 뉴스'.

    다양성: ① 제목 근접중복(같은 기사 재탕) 제외  ② 국가별 상한(도배 방지).
    후보 풀을 넉넉히 뽑아 위 규칙 적용 후 limit 만큼.
    """
    dc, params = _date_clause(days)
    # KB 미진출국은 제외 — 이 블록은 진출 11개 거점 횡단 요약용.
    ph = ",".join("?" * len(config.NON_PRESENCE_CODES))
    exc = (f" AND {db.effective_country_expr()} NOT IN ({ph})"
           if config.NON_PRESENCE_CODES else "")
    exp = list(config.NON_PRESENCE_CODES)
    rows = conn.execute(
        f"""SELECT a.article_id, a.ai_score, a.title, a.title_ko, a.title_en, m.language, a.summary_ko, a.summary_en,
                   a.expanded_summary, a.expanded_summary_en, a.event_type, a.korean_fi, a.personnel_move, m.tier,
                   a.topics, a.link, a.published_at,
                   {db.effective_country_expr()} cc,
                   {db.publisher_expr()} AS media_name, a.primary_country
            FROM articles_raw a JOIN media_sources m ON m.source_id = a.source_id
            WHERE a.ai_score >= ? AND a.duplicate_of IS NULL{dc}{exc}{_ARCHIVE_LINK_EXCL}
            ORDER BY a.ai_score DESC, a.published_at DESC LIMIT 60""",
        (config.AI_SCORE_ACTIVE_THRESHOLD, *params, *exp),
    ).fetchall()
    rows = ranking.order(conn, rows)   # 표시 정렬 = 복합 rank_score(근접중복·국가상한은 아래서 적용)
    siblings_map = _story_links_map(conn)
    # 국가탭과 같은 기준: 결과가 나온 예고 기사 제외 → 같은 사건 다른 매체는 대표 1건(나머지는 관련뉴스로)
    rows, _sizes, story_mem = _dedup_country_feed(_drop_superseded(conn, rows), {})

    out, seen_tokens, per_cc = [], [], {}
    for r in rows:
        tk = _sig_tokens(r["title"])
        if any(_jaccard(tk, s) >= config.TOP_NEWS_SIM for s in seen_tokens):
            continue                                   # 근접 중복(같은 기사 재탕)
        cc = kb_network.route_country(r["cc"], _route_text(r))   # 매체 국가로 샌 GLOBAL 사건은 GLOBAL로
        if per_cc.get(cc, 0) >= config.TOP_NEWS_PER_COUNTRY:
            continue                                   # 국가별 상한
        codes = [c for c in (r["topics"] or "").split(",") if c]
        # related: 같은 사건 기사(duplicate_of 형제·같은 사건 묶음 멤버)만 — 같은 국가·토픽 겹침으로 붙이지 않음
        rl = _related_links(r, None, siblings_map.get(r["article_id"], []), story_mem.get(r["article_id"], []))
        t_ko = r["title_ko"] if "title_ko" in r.keys() else None
        out.append(dict(cc=cc, flag=_FLAGS_ALL.get(cc, ""), src=r["media_name"],
                        d=(r["published_at"] or "")[:10],
                        t=t_ko or r["title"], t_en=_t_en(r), q=r["summary_ko"] or "",
                        q_en=r["summary_en"] or "",
                        expanded_summary=r["expanded_summary"] or "",
                        expanded_summary_en=r["expanded_summary_en"] or "",
                        **taxonomy.cat_fields(codes), score=r["ai_score"], u=r["link"], rl=rl))
        seen_tokens.append(tk)
        per_cc[cc] = per_cc.get(cc, 0) + 1
        if len(out) >= limit:
            break
    return out


_MOOD_TIERS = [  # (mood_level 하한, 아이콘, 라벨ko, 라벨en)
    (80, "☀️", "맑음",     "Clear"),
    (60, "⛅", "구름조금", "Partly Cloudy"),
    (40, "☁️", "흐림",     "Cloudy"),
    (20, "🌧️", "비",       "Rainy"),
    (0,  "🌀", "태풍",     "Storm"),
]


def _mood_tier(level: int) -> tuple[str, str, str]:
    for floor, icon, ko, en in _MOOD_TIERS:
        if level >= floor:
            return icon, ko, en
    return _MOOD_TIERS[-1][1:]


def _mood_level(arts: list, cc_indicators: list) -> tuple[int, str]:
    """국가별 무드 스코어(0~100, 높을수록 안정) + 추세(▲안정화/▼악화/→중립).

    country_section(top-5 이슈)·country_signals(11개 전부 신호판)가 공유하는
    핵심 계산 — 여기 로직을 바꾸면 두 화면 모두 바뀐다.
    arts 가 비어있으면(그날 ACTIVE 기사 없음) 중립값(70·→)을 반환한다.
    """
    if not arts:
        return 70, "→"
    n = len(arts)
    # topics의 RISK 코드는 2026-09 카테고리 개편 때 사라졌다. 현재 위험 사건은
    # 별도 이벤트축의 SANCTION·INCIDENT로 판정한다. ai_score는 중요도이지
    # 부정적 방향이 아니므로 스트레스 계산에 넣지 않는다.
    risk_n = sum(1 for r in arts
                 if {"SANCTION", "INCIDENT"} & set((r["event_type"] or "").split(",")))
    risk_pct = risk_n / n * 100

    badness = []
    for ind in cc_indicators:
        # policy_rate·bond10y는 무드 계산에 넣지 않음(fx·index 전제로 설계된 방향성
        # 해석이 안 맞음 — 국채금리 하락이 항상 "나쁨"은 아님). 표시 전용.
        if ind["kind"] not in ("fx", "index") or ind.get("change_pct") is None:
            continue
        pct = ind["change_pct"]
        # fx: 값 상승=현지통화 약세(나쁨) / index: 하락=나쁨 — 일간 변동폭이 보통
        # ±0.5%대라 ±2.5%를 0~100 스케일로 잡아야 추세가 실제로 갈린다.
        b = (50 + pct * 20) if ind["kind"] == "fx" else (50 - pct * 20)
        badness.append(max(0.0, min(100.0, b)))

    if badness:
        ind_avg = sum(badness) / len(badness)
        stress = 0.6 * risk_pct + 0.4 * ind_avg
        trend = "▼" if ind_avg > 55 else ("▲" if ind_avg < 45 else "→")
    else:
        stress = 0.75 * risk_pct
        trend = "→"   # 지표 없음 — 모멘텀 이력 스냅샷이 없어 중립 처리

    mood_level = round(max(0, min(100, 100 - stress)))
    return mood_level, trend


def _short_keyword(text: str, maxwords: int, maxlen: int) -> str:
    """지도 말풍선용 짧은 키워드로 축약 — 전체 헤드라인 대신 앞부분 단어만 노출.

    말풍선(.pop-topic) 공간이 좁아 헤드라인 원문을 그대로 넣으면 줄글처럼 길게
    보인다. 앞 몇 단어만 남기고(단어 경계 절단) 말줄임표를 붙여 짧은 태그처럼
    보이게 한다. maxlen은 단어 하나가 비정상적으로 길 때의 안전장치.
    """
    if not text:
        return text
    text = text.strip()
    words = text.split(" ")
    truncated = len(words) > maxwords
    cut = " ".join(words[:maxwords])
    if len(cut) > maxlen:
        cut = cut[:maxlen]
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        truncated = True
    if not truncated:
        return text
    return cut.rstrip(" ,.-–—:;") + "…"


def _signal_band(mood_level: int | None) -> str:
    """mood_level → 3단계 신호(go/warn/stop). 임계는 config에서 조정."""
    if mood_level is None:
        return "unknown"
    if mood_level >= config.SIGNAL_GO_THRESHOLD:
        return "go"
    if mood_level >= config.SIGNAL_WARN_THRESHOLD:
        return "warn"
    return "stop"


def _steady_band(mood_level: int, prev: str | None) -> str:
    """직전 색(prev)을 고려한 신호 — 경계를 SIGNAL_HYSTERESIS점 넘게 벗어나야 바꾼다."""
    rank = {"stop": 0, "warn": 1, "go": 2}
    raw = _signal_band(mood_level)
    if prev not in rank or raw == prev:
        return raw
    margin = config.SIGNAL_HYSTERESIS
    return _signal_band(mood_level + margin if rank[raw] < rank[prev] else mood_level - margin)


def _previous_signals(snapshot_date: str) -> dict[str, str]:
    """snapshot_date 직전 아카이브의 국가별 신호. 같은 날 다시 export해도 결과가 같다(없으면 빈 dict)."""
    root = config.EXPORT_DIR / "archive"
    days = sorted((p.name for p in root.glob("*/") if p.name < snapshot_date), reverse=True) if root.exists() else []
    for day in days[:1]:
        try:
            data = json.loads((root / day / "countries.json").read_text(encoding="utf-8"))
            return {c["cc"]: c.get("signal") for c in data.get("countries", [])}
        except (OSError, ValueError, KeyError, AttributeError):
            pass
    return {}


def _compute_country_section(conn, days: int | None = 1, top_n: int = 5) -> list[dict]:
    """brief.html '국가별 오늘의 이슈' + '시장 무드 배지'가 공유하는 top-N 국가 블록.

    docs/신규기능_설계_20260821.md ④⑤. 대상 풀 = 진출국 11개(미진출국 제외).
    선정 = 그날 ACTIVE 기사의 ai_score 합(이슈 강도) 상위 top_n — 조용한 날은
    소형 거점도 자연히 진입한다. 신규 LLM 호출 없음: title_ko(랭킹 시 이미
    생성됨)를 이슈 문구·대표 키워드로 재활용한다.
    """
    dc, params = _date_clause(days)
    ph = ",".join("?" * len(_FLAGS))
    rows = conn.execute(
        f"""SELECT a.ai_score, a.title, a.title_ko, a.title_en, m.language, a.topics, a.event_type,
                   a.summary_en, {db.effective_country_expr()} cc
            FROM articles_raw a JOIN media_sources m ON m.source_id = a.source_id
            WHERE a.ai_score >= ? AND a.duplicate_of IS NULL
              AND {db.effective_country_expr()} IN ({ph}){dc}
            ORDER BY a.ai_score DESC""",
        (config.AI_SCORE_ACTIVE_THRESHOLD, *_FLAGS.keys(), *params),
    ).fetchall()

    by_cc: dict[str, list] = {}
    for r in rows:
        if kb_network.route_country(r["cc"], _route_text(r)) == r["cc"]:   # 그 나라를 다루는 기사만
            by_cc.setdefault(r["cc"], []).append(r)
    if not by_cc:
        return []

    intensity = {cc: sum(r["ai_score"] for r in arts) for cc, arts in by_cc.items()}
    top_ccs = sorted(by_cc, key=lambda cc: intensity[cc], reverse=True)[:top_n]

    indicators = _country_indicators(conn)

    out = []
    for cc in top_ccs:
        arts = by_cc[cc]
        n = len(arts)
        mood_level, trend = _mood_level(arts, indicators.get(cc, []))
        icon, mood_ko, mood_en = _mood_tier(mood_level)

        titles_ko = [r["title_ko"] or r["title"] for r in arts[:3]]
        titles_en = [r["title"] for r in arts[:3]]

        out.append(dict(
            cc=cc, flag=_FLAGS_ALL.get(cc, ""),
            mood_level=mood_level, mood_icon=icon, mood_ko=mood_ko, mood_en=mood_en,
            trend=trend,
            keyword=titles_ko[0] if titles_ko else "", keyword_en=titles_en[0] if titles_en else "",
            issues=titles_ko, issues_en=titles_en,
            basis_count=n,
        ))
    return out


def _index_short_label(symbol: str) -> str | None:
    for spec in config.INDICATOR_MAP.values():
        for idx in spec.get("indices", []):
            if idx["symbol"] == symbol:
                return idx.get("short") or idx.get("label")
    return None


def _compute_country_signals(conn, days: int | None = 1) -> list[dict]:
    """국가별 시장 신호 보드(진출국 13개 전부) — docs/mockups/국가신호_board.html.

    country_section(top-5 이슈)과 같은 _mood_level() 계산을 재사용하되, 제한
    없이 13개 전부 반환한다. 색깔은 최근 7일 ACTIVE 기사로 판정하고, 5건 미만이면 unknown('기사 부족').
    """
    ph = ",".join("?" * len(_FLAGS))

    def active_by_cc(window_days):
        dc, params = _date_clause(window_days)
        rows = conn.execute(
            f"""SELECT a.ai_score, a.title, a.title_ko, a.title_en, m.language, a.topics, a.event_type,
                       a.summary_en, {db.effective_country_expr()} cc
                FROM articles_raw a JOIN media_sources m ON m.source_id = a.source_id
                WHERE a.ai_score >= ? AND a.duplicate_of IS NULL
                  AND {db.effective_country_expr()} IN ({ph}){dc}
                ORDER BY a.ai_score DESC""",
            (config.AI_SCORE_ACTIVE_THRESHOLD, *_FLAGS.keys(), *params),
        ).fetchall()
        by_cc: dict[str, list] = {cc: [] for cc in _FLAGS}
        for r in rows:
            if kb_network.route_country(r["cc"], _route_text(r)) == r["cc"]:
                by_cc[r["cc"]].append(r)
        return by_cc

    by_cc = active_by_cc(days)   # 말풍선 문구 = 화면 기준일(전일+당일) 기사
    # 색깔 판정은 최근 7일 기사(config.SIGNAL_WINDOW_DAYS) — 하루 1~3건으로는 제재 기사 1건에 '경계'가 뜬다
    sig_by_cc = active_by_cc(max(days, config.SIGNAL_WINDOW_DAYS)) if days else by_cc

    indicators = _country_indicators(conn)
    prev_states = _previous_signals(_snapshot_date(conn))

    out = []
    for cc, flag in _FLAGS.items():
        arts = by_cc[cc]
        sig_arts = sig_by_cc[cc]
        cc_inds = indicators.get(cc, [])
        mood_level, _trend = _mood_level(sig_arts, cc_inds)
        state = (_steady_band(mood_level, prev_states.get(cc))
                 if len(sig_arts) >= config.SIGNAL_MIN_ARTICLES else "unknown")

        idx_list, fx = [], None
        for ind in cc_inds:
            if ind["kind"] == "index":
                idx_list.append({
                    "label": _index_short_label(ind["symbol"]) or ind.get("label") or ind["symbol"],
                    "change_pct": ind.get("change_pct"),
                })
            elif ind["kind"] == "fx":
                fx = {"symbol": ind["symbol"], "value": ind.get("value"),
                      "note": _FX_NOTE.get(ind["symbol"])}

        if arts:
            raw_ko = arts[0]["title_ko"] or arts[0]["title"]
            raw_en = arts[0]["title"]
            keyword, keyword_en = _short_keyword(raw_ko, 3, 16), _short_keyword(raw_en, 4, 26)
        else:
            keyword, keyword_en = "오늘 특이사항 없음", "No notable news today"

        out.append(dict(
            cc=cc, flag=flag, name=_PRESENCE_NAMES_KO.get(cc, cc), name_en=_PRESENCE_NAMES_EN.get(cc, cc),
            state=state, mood_level=mood_level,
            index=idx_list, fx=fx,
            keyword=keyword, keyword_en=keyword_en,
        ))
    return out


def _market_ticker(conn) -> list[dict]:
    """홈 GLOBAL MARKETS 티커 — 진출국 13개국의 fx/index/policy_rate 스냅샷.

    countries.json의 country_indicators()와 같은 소스(indicators 테이블)를
    재사용해 pulse.json에도 노출한다 — 홈 탭에서 countries.json 전체(기사·KFI·
    인사동향 포함)를 별도로 불러올 필요가 없도록.
    """
    indicators = _country_indicators(conn)
    out = []
    for cc, flag in _FLAGS.items():
        inds = [i for i in indicators.get(cc, []) if i.get("value") is not None]
        out.append(dict(
            cc=cc, flag=flag, name=_PRESENCE_NAMES_KO.get(cc, cc), name_en=_PRESENCE_NAMES_EN.get(cc, cc),
            indicators=[{"kind": i["kind"], "label": i["label"], "value": i["value"],
                         "change_pct": i["change_pct"]} for i in inds],
        ))
    return out


def export_pulse(conn, days: int | None = None) -> dict:
    """pulse.json + brief.html(온도계 화면) 생성."""
    if days is None: days = 1          # 첫 화면 = 전일+당일 ('오늘의 ...')
    config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    top_news = _compute_top_news(conn, days=days, limit=10)
    daily_highlights = _daily_highlights(conn)
    content_dates = [a.get("d") for h in daily_highlights for a in h.get("source_articles", [])
                     if a.get("d")]
    if not content_dates:
        content_dates = [a.get("d") for a in top_news if a.get("d")]
    snapshot_date = _snapshot_date(conn)
    today_active = conn.execute(
        """SELECT COUNT(*) FROM articles_raw
           WHERE duplicate_of IS NULL AND ai_score >= ? AND substr(published_at,1,10)=?""",
        (config.AI_SCORE_ACTIVE_THRESHOLD, snapshot_date),
    ).fetchone()[0]
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "snapshot_date": snapshot_date,
        "content_date": max(content_dates, default=snapshot_date),
        "today_active_count": today_active,
        "days": days,
        "categories": _compute_pulse(conn, days=days),
        "top_news": top_news,
        "daily_highlights": daily_highlights,
        "daily_quiz": _daily_quiz(conn),
        "country_section": _compute_country_section(conn, days=days),
        "country_signals": _compute_country_signals(conn, days=days),
        "market_ticker": _market_ticker(conn),
    }
    _apply_thin_source_policy(conn, payload)      # 제목만 있는 기사: 긴 요약 비노출·카드 요약 첫 문장(2026-12-21)
    text_quality.clean_meta_in_payload(payload)   # 요약 속 "원문은 제목만…" 메타 문장 제거(2026-12-21)
    payload = text_quality.localize_korean(payload)   # '$41 bn' → '410억 달러' 환산은 여기서 코드가 한다
    _write_json("pulse", payload)

    _inject_html(_PULSE_TEMPLATE, "pulse-data", "brief", payload)

    hottest = max(payload["categories"], key=lambda c: c["temp"], default=None)
    log.info("pulse.json 작성 — 카테고리=%d  최고=%s", len(payload["categories"]),
             f"{hottest['label']} {hottest['temp']}°" if hottest else "-")
    return {"categories": len(payload["categories"]), "path": str(config.EXPORT_DIR / "pulse.json")}


# ---------------------------------------------------------------------------
# 주간 브리핑 (국가별) — country_briefings(weekly) 기반
# ---------------------------------------------------------------------------
_WEEKLY_TEMPLATE = config.ROOT / "web" / "weekly.html"


_WEEKLY_STALE_DAYS = 14   # eval/display_audit.py STALE_WEEKLY와 같은 기준


def _weekly_briefs(conn) -> list[dict]:
    """country_briefings(weekly) 최신본을 국가별 1건으로 반환(한/영).

    최신본이 14일 넘게 지났으면(주간 생성이 며칠 누락된 경우) 낡은 내용을 최신인 것처럼
    보여주지 않고 '이번 주 자료 부족' 상태로 내보낸다(2026-10-15 — IN·HK 등이 18일 전
    브리핑을 그대로 보여주던 문제. STALE_WEEKLY로 감사에서는 잡혔지만 화면은 안 바뀌었음)."""
    import briefing as briefing_mod
    try:
        cols = [c[1] for c in conn.execute("PRAGMA table_info(country_briefings)")]
    except Exception:
        return []
    if "cc" not in cols:
        return []
    wanted = ["cc", "summary", "summary_en", "issues", "issues_en", "outlook",
              "outlook_en", "keywords", "keywords_en", "key_stat", "key_stat_en",
              "week_start", "week_end"]
    sel = ", ".join(c for c in wanted if c in cols)
    rows = conn.execute(
        f"SELECT {sel} FROM country_briefings WHERE briefing_type='weekly' "
        "ORDER BY briefing_date DESC, generated_at DESC"
    ).fetchall()

    def jl(v):
        try:
            return json.loads(v) if v else []
        except Exception:
            return []

    today = date.today()
    cur_week_start, cur_week_end = briefing_mod._last_completed_week(today)

    seen, out = set(), []
    for r in rows:
        cc = r["cc"]
        if cc in seen or cc in ("KR", "GLOBAL"):
            continue
        seen.add(cc)
        k = r.keys()
        g = lambda c: (r[c] if c in k else "") or ""
        week_end = g("week_end")
        stale = False
        if week_end:
            try:
                stale = (today - date.fromisoformat(week_end)).days > _WEEKLY_STALE_DAYS
            except ValueError:
                pass
        if stale:
            out.append(dict(
                cc=cc, flag=_FLAGS_ALL.get(cc, ""),
                summary="이번 주 자료가 부족해 브리핑을 만들지 못했습니다.",
                summary_en="Not enough material this week to generate a briefing.",
                issues=[], issues_en=[], outlook="", outlook_en="",
                keywords=[], keywords_en=[], key_stat="", key_stat_en="",
                week_start=cur_week_start, week_end=cur_week_end,
            ))
            continue
        out.append(dict(
            cc=cc, flag=_FLAGS_ALL.get(cc, ""),
            summary=g("summary"), summary_en=g("summary_en"),
            issues=jl(r["issues"] if "issues" in k else None),
            issues_en=jl(r["issues_en"] if "issues_en" in k else None),
            outlook=g("outlook"), outlook_en=g("outlook_en"),
            keywords=jl(r["keywords"] if "keywords" in k else None),
            keywords_en=jl(r["keywords_en"] if "keywords_en" in k else None),
            key_stat=g("key_stat"), key_stat_en=g("key_stat_en"),
            week_start=g("week_start"), week_end=g("week_end"),
        ))
    return out


def export_weekly(conn) -> dict:
    """weekly.json + weekly.html(국가별 주간 브리핑) 생성."""
    config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "snapshot_date": _snapshot_date(conn),
        "countries": _weekly_briefs(conn),
    }
    payload = text_quality.localize_korean(payload)   # '$41 bn' → '410억 달러' 환산은 여기서 코드가 한다
    _write_json("weekly", payload)
    _inject_html(_WEEKLY_TEMPLATE, "weekly-data", "weekly", payload)
    log.info("weekly.json 작성 — 국가=%d", len(payload["countries"]))
    return {"countries": len(payload["countries"]), "path": str(config.EXPORT_DIR / "weekly.json")}


# ---------------------------------------------------------------------------
# 모니터링(TopicWatch) — 이벤트 유형(축 E)별 뉴스. 주제축(topics, 축 C)과는 별개 —
# 카드에 표시되는 배지(c 필드)는 계속 topics 기반, 탭 분류만 event_type 기반.
# ---------------------------------------------------------------------------
_TOPICS_TEMPLATE = config.ROOT / "web" / "topics.html"

_EVENT_CATS = [
    ("REG",      "reg",      "규제",     "Regulation"),
    ("DEAL",     "deal",     "거래·투자", "Deals·Investment"),
    ("INCIDENT", "incident", "사건사고", "Incidents"),
    ("SANCTION", "sanction", "제재",     "Sanctions"),
]


def _event_bucket(rows: list, code: str, max_per: int, build) -> tuple[list, set]:
    """rows(이미 rank_score 순 정렬)에서 event_type 코드가 code인 기사를 최대 max_per개
    골라 (기사 dict 리스트, 국가코드 집합)으로 반환. build(row)가 표시 필드를 만든다
    (진출/미진출 카드 필드가 달라 호출부에서 주입; c 필드는 topics 기반으로 build 내부에서 유도)."""
    arts, ccs, seen = [], set(), []
    for r in rows:
        ev_codes = [c.strip() for c in (r["event_type"] or "").split(",") if c.strip()]
        if code not in ev_codes:
            continue
        story = _story_sig(r)
        if _same_story(story, seen):
            continue                     # 같은 사건 다른 매체(KR 은행 해킹 2건 동시 노출, 2026-10-08)
        seen.append(story)
        art = build(r)
        arts.append(art)
        ccs.add(art["cc"])
        if len(arts) >= max_per:
            break
    return arts, ccs


def _pres_topic_article(r, cm: dict) -> dict:
    cc = _eff_cc(r)
    flag, _lk, _le = _country_display(cc)
    topic_codes = [c.strip() for c in (r["topics"] or "").split(",") if c.strip()]
    return dict(cc=cc, flag=flag, presence="진출",
                src=r["media_name"], d=(r["published_at"] or "")[:10],
                t=r["title_ko"] or r["title"], t_en=_t_en(r), q=r["summary_ko"] or "",
                q_en=r["summary_en"] or "",
                expanded_summary=r["expanded_summary"] or "",
                expanded_summary_en=r["expanded_summary_en"] or "",
                **taxonomy.cat_fields(topic_codes), score=r["ai_score"], u=r["link"],
                rank_score=ranking.rank_score(r, cm.get(r["article_id"], 0)))


def _np_topic_article(r, cm: dict) -> dict:
    cc = _eff_cc(r)
    flag, cc_label, cc_label_en = _country_display(cc)
    topic_codes = [c.strip() for c in (r["topics"] or "").split(",") if c.strip()]
    return dict(cc=cc, flag=flag,
                cc_label=cc_label, cc_label_en=cc_label_en,
                presence="미진출",
                src=r["media_name"], d=(r["published_at"] or "")[:10],
                t=r["title_ko"] or r["title"], t_en=_t_en(r), q=r["summary_ko"] or "",
                q_en=r["summary_en"] or "",
                **taxonomy.cat_fields(topic_codes), score=r["ai_score"], u=r["link"],
                rank_score=ranking.rank_score(r, cm.get(r["article_id"], 0)))


def _compute_topics(conn, days: int | None = None, max_per: int = 15) -> list[dict]:
    """이벤트 유형(REG/DEAL/INCIDENT)별로 ACTIVE 기사를 묶어 반환 — 진출국(presence=진출)·
    미진출국(presence=미진출) 카테고리를 함께 담은 하나의 리스트(같은 code가 그룹별로
    최대 2개 등장, UI는 presence로 필터). 미진출은 ACTIVE 임계 게이트 없이 ai_score
    랭킹만(비-거점 시장은 루브릭이 낮게 잡히므로 — _compute_non_presence와 동일 원칙).
    이벤트 유형이 하나도 없는 기사(일반 시황 등)는 어느 탭에도 나타나지 않는다."""
    dc, params = _date_clause(days)

    exc, exp = db.exclude_countries_clause(config.NON_PRESENCE_CODES)
    pres_rows = conn.execute(
        f"""SELECT a.article_id, a.ai_score, a.title, a.title_ko, a.title_en, m.language, a.summary, a.summary_ko,
                   a.summary_en, a.expanded_summary, a.expanded_summary_en,
                   a.topics, a.event_type, a.link, a.korean_fi, a.personnel_move, m.tier,
                   a.published_at, m.primary_country_code cc,
                   {db.publisher_expr()} AS media_name, a.primary_country
            FROM articles_raw a JOIN media_sources m ON m.source_id = a.source_id
            WHERE a.ai_score >= ? AND a.duplicate_of IS NULL AND a.ai_model LIKE '%:%'{dc}{exc}{_ARCHIVE_LINK_EXCL}
            ORDER BY a.ai_score DESC""",
        (config.AI_SCORE_ACTIVE_THRESHOLD, *params, *exp),
    ).fetchall()

    np_rows = []
    if config.NON_PRESENCE_CODES:
        ph = ",".join("?" * len(config.NON_PRESENCE_CODES))
        np_rows = conn.execute(
            f"""SELECT a.article_id, a.ai_score, a.title, a.title_ko, a.title_en, m.language, a.summary_ko, a.summary_en, a.topics,
                       a.event_type, a.link, a.published_at, a.korean_fi, a.personnel_move, m.tier,
                       m.primary_country_code cc, {db.publisher_expr()} AS media_name, a.primary_country
                FROM articles_raw a JOIN media_sources m ON m.source_id = a.source_id
                WHERE a.ai_score IS NOT NULL AND a.duplicate_of IS NULL AND a.ai_model LIKE '%:%'
                  AND m.primary_country_code IN ({ph}){dc}{_ARCHIVE_LINK_EXCL}
                ORDER BY a.ai_score DESC""",
            (*config.NON_PRESENCE_CODES, *params),
        ).fetchall()

    # 표시 정렬 = 복합 rank_score(ranking.py) — 버킷은 정렬된 순서대로 앞에서부터 담는다.
    cm = ranking.cluster_sizes(conn)
    pres_rows = ranking.order(conn, pres_rows, cluster_map=cm)
    np_rows = ranking.order(conn, np_rows, cluster_map=cm)

    categories = []
    for code, ui, label_ko, label_en in _EVENT_CATS:
        arts, ccs = _event_bucket(pres_rows, code, max_per, lambda r: _pres_topic_article(r, cm))
        if arts:
            categories.append(dict(code=code, ui=ui, label=label_ko, label_en=label_en,
                                   presence="진출", count=len(arts), ccs=sorted(ccs),
                                   articles=arts))
        arts_np, ccs_np = _event_bucket(np_rows, code, max_per, lambda r: _np_topic_article(r, cm))
        if arts_np:
            categories.append(dict(code=code, ui=ui, label=label_ko, label_en=label_en,
                                   presence="미진출", count=len(arts_np), ccs=sorted(ccs_np),
                                   articles=arts_np))
    return categories


def export_topics(conn, days: int | None = None) -> dict:
    """topics.json + topics.html(TopicWatch 화면) 생성."""
    if days is None: days = 7
    config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    cats = _compute_topics(conn, days=days)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "snapshot_date": _snapshot_date(conn),
        "days": days,
        "categories": cats,
    }
    _apply_thin_source_policy(conn, payload)      # 제목만 있는 기사: 긴 요약 비노출·카드 요약 첫 문장(2026-12-21)
    text_quality.clean_meta_in_payload(payload)   # 요약 속 "원문은 제목만…" 메타 문장 제거(2026-12-21)
    payload = text_quality.localize_korean(payload)   # '$41 bn' → '410억 달러' 환산은 여기서 코드가 한다
    _write_json("topics", payload)
    _inject_html(_TOPICS_TEMPLATE, "topics-data", "topics", payload)
    log.info("topics.json 작성 — 카테고리=%d", len(cats))
    return {"categories": len(cats), "path": str(config.EXPORT_DIR / "topics.json")}


# ===========================================================================
# markets.json / markets.html — 경제지표(추세) 화면
# ---------------------------------------------------------------------------
# indicators(일 스냅샷: 현재값·등락) + indicator_history(주봉: 추세) 를 합쳐
# 국가별 지표 카드 데이터로 export. 스파크라인 값은 indicator_history 우선,
# 없으면 indicators 일 스냅샷 시계열로 폴백(둘 다 실데이터).
# 값이 없는 지표는 아예 제외(화면에서 "데이터 없음" 행 미표시).
# ===========================================================================
_MARKETS_TEMPLATE = config.ROOT / "web" / "markets.html"
_MARKETS_KIND_ORDER = ["index", "fx", "policy_rate", "bond10y"]
_MARKETS_KIND_LABEL_KO = {"index": "주가지수", "fx": "환율", "policy_rate": "정책금리", "bond10y": "국채 10Y"}
_MARKETS_KIND_LABEL_EN = {"index": "Index", "fx": "FX", "policy_rate": "Policy Rate", "bond10y": "10Y Bond"}


def _markets_spark(conn, cc: str, kind: str, symbol: str, latest_date: str) -> list:
    """(cc,kind,symbol) 주봉 시계열 — [{d, v}, ...]. 히스토리 우선, 없으면 일 스냅샷 폴백.
    날짜를 같이 내려줘야 프런트에서 1개월/3개월/6개월 기간 토글이 가능하다."""
    rows = conn.execute(
        "SELECT d, close FROM indicator_history WHERE country=? AND kind=? AND symbol=? ORDER BY d",
        (cc, kind, symbol),
    ).fetchall()
    if rows:
        return [{"d": r["d"], "v": round(r["close"], 6)} for r in rows]
    # 폴백: indicators 일 스냅샷(실데이터지만 희소)
    rows = conn.execute(
        "SELECT date AS d, value AS v FROM indicators WHERE country=? AND kind=? AND symbol=? AND value IS NOT NULL ORDER BY date",
        (cc, kind, symbol),
    ).fetchall()
    return [{"d": r["d"], "v": round(r["v"], 6)} for r in rows]


def export_markets(conn) -> dict:
    """markets.json + markets.html(경제지표 추세 화면) 생성."""
    config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    # 히스토리 테이블이 없어도(맥북 미수집) 폴백으로 동작하도록 멱등 보장
    try:
        import indicators as _ind
        _ind.ensure_history_table(conn)
    except Exception:  # noqa: BLE001
        pass

    row = conn.execute("SELECT MAX(date) AS d FROM indicators").fetchone()
    latest = row["d"] if row and row["d"] else _snapshot_date(conn)

    countries = []
    for cc in _PRESENCE_NAMES_KO:  # 진출 13개국 순서
        snap = conn.execute(
            """SELECT kind, symbol, label, value, change, change_pct
               FROM indicators WHERE date=? AND country=? ORDER BY kind""",
            (latest, cc),
        ).fetchall()
        by_kind = {}
        for r in snap:
            by_kind.setdefault(r["kind"], []).append(r)

        inds = []
        for kind in _MARKETS_KIND_ORDER:
            for r in by_kind.get(kind, []):
                if r["value"] is None:      # 값 없는 지표 제외
                    continue
                spark = [] if kind == "policy_rate" else _markets_spark(conn, cc, kind, r["symbol"], latest)
                inds.append({
                    "kind": kind,
                    "label": r["label"],
                    "label_kind_ko": _MARKETS_KIND_LABEL_KO[kind],
                    "label_kind_en": _MARKETS_KIND_LABEL_EN[kind],
                    "value": round(r["value"], 6),
                    "change_pct": round(r["change_pct"], 2) if r["change_pct"] is not None else None,
                    "change": round(r["change"], 6) if r["change"] is not None else None,   # 금리는 bp로 표시
                    "spark": spark,   # [{d, v}, ...] 최대 6개월 — 기간 토글(1/3/6개월)은 프런트에서 필터링
                })
        if not inds:
            continue
        countries.append({
            "cc": cc,
            "name_ko": _PRESENCE_NAMES_KO[cc],
            "name_en": _PRESENCE_NAMES_EN[cc],
            "indicators": inds,
        })

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "snapshot_date": _snapshot_date(conn),
        "indicator_date": latest,
        "countries": countries,
    }
    _write_json("markets", payload)
    _inject_html(_MARKETS_TEMPLATE, "markets-data", "markets", payload)
    n_ind = sum(len(c["indicators"]) for c in countries)
    log.info("markets.json 작성 — 국가=%d  지표=%d", len(countries), n_ind)
    return {"countries": len(countries), "indicators": n_ind, "path": str(config.EXPORT_DIR / "markets.json")}
