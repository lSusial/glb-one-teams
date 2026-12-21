"""화면 품질 지표(KPI)를 스냅샷 날짜별로 계산해 data/quality/kpi_history.json에 쌓는다 (2026-12-21).

화면 아카이브(data/export/archive/<날짜>/)와 DB로 계산하므로 지난 날짜도 소급할 수 있다.
본문 관련 지표는 '지금 DB'의 본문 보유 상태를 쓴다 — 나중에 본문을 더 확보하면 과거 날짜 값도
올라간다(재추출 효과 측정용으로는 오히려 이 성질을 쓴다).

  python main.py kpi                       # 최신 스냅샷 1건 기록 + 최근 14일 표
  python main.py kpi --from 2026-12-08     # 해당 날짜 이후 아카이브 전부 소급 기록
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import check_stats
import config
import db
import export_json
import kb_network
import llm_dedup
import text_quality

HISTORY = config.DATA_DIR / "quality" / "kpi_history.json"

# 표에 보여 줄 순서·라벨(낮을수록 좋은 지표는 lower=True)
METRICS = [
    ("active_body_pct", "ACTIVE 본문 확보%", False),
    ("card_body_pct", "국가탭 본문 있는 카드%", False),
    ("top_repeat_pct", "홈 핵심 3일 내 반복%", True),
    ("top_flag_mismatch", "홈 핵심 국기 오표시(건)", True),
    ("top_nonpresence", "홈 핵심 미진출국(건)", True),
    ("top_max_country", "홈 핵심 한 국가 최다(건)", True),
    ("uncurated_pct", "관리목록 밖 출처%", True),
    ("blocked_shown", "차단 출처 노출(건)", True),
    ("meta_cards", "메타 문장 카드(건)", True),
    ("briefs_not_current", "브리핑 지연·누락(국)", True),
    ("thin_countries", "기사 0~1건 국가(국)", True),
    ("signal_changes", "신호 변경(국)", True),
    ("cards", "국가탭 카드 수", False),
    ("ko_fixed", "영한 의미 오류 수정(건)", True),
    ("ko_unfixed", "영한 의미 오류 미수정·제외(건)", True),
    ("stale_capped", "옛 사건 차단(건)", True),
    ("thin_inputs", "제목만 입력 1문장 처리(건)", True),
]
_CHECK_KEYS = ("ko_fixed", "ko_unfixed", "stale_capped", "thin_inputs")


def _load(d: Path, name: str) -> dict:
    try:
        return json.loads((d / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _cards(node, out: list) -> list:
    if isinstance(node, list):
        for x in node:
            _cards(x, out)
    elif isinstance(node, dict):
        if node.get("u") and ("q" in node or "expanded_summary" in node):
            out.append(node)
        for v in node.values():
            if isinstance(v, (dict, list)):
                _cards(v, out)
    return out


def _pct(n: int, d: int) -> float | None:
    return round(n / d * 100, 1) if d else None


def compute(conn, snap: str, archive: Path | None = None) -> dict:
    """스냅샷 날짜 snap의 지표. 아카이브가 없으면 빈 dict."""
    archive = archive or (config.EXPORT_DIR / "archive")
    d = archive / snap
    countries, pulse = _load(d, "countries"), _load(d, "pulse")
    if not countries or not pulse:
        return {}
    checks = check_stats.load(snap)
    prev_dates = sorted(x.name for x in archive.iterdir() if x.is_dir() and x.name < snap)
    prev = archive / prev_dates[-1] if prev_dates else None
    prev_countries = _load(prev, "countries") if prev else {}

    tab_cards = [a for c in countries.get("countries", []) for a in c.get("articles", [])]
    highlights = pulse.get("daily_highlights") or []
    hl_cards = [a for h in highlights for a in h.get("source_articles", [])]
    shown = {a["u"]: a for a in tab_cards + hl_cards if a.get("u")}

    # 본문(지금 DB 기준)
    thin = export_json._thin_links(conn, [a["u"] for a in tab_cards])
    content = countries.get("content_date") or pulse.get("content_date") or snap
    lo = (date.fromisoformat(content) - timedelta(days=1)).isoformat()
    act = conn.execute(
        """SELECT COUNT(*), SUM(TRIM(COALESCE(full_text, '')) <> '') FROM articles_raw
           WHERE duplicate_of IS NULL AND ai_score >= ? AND substr(published_at, 1, 10) BETWEEN ? AND ?""",
        (config.AI_SCORE_ACTIVE_THRESHOLD, lo, content)).fetchone()

    # 출처
    links = list(shown)
    curated = {(n or "").lower() for (n,) in conn.execute("SELECT media_name FROM media_sources")
               if n and n not in config.SEARCH_FEED_NAMES and not n.startswith("GNews")}
    uncurated = blocked = 0
    has_pub = "publisher_name" in db.table_columns(conn)
    for i in range(0, len(links), 400):
        chunk = links[i:i + 400]
        ph = ",".join("?" * len(chunk))
        pub = db.publisher_expr() if has_pub else "m.media_name"
        rows = conn.execute(
            f"""SELECT a.link, m.media_name AS feed, {pub} AS publisher FROM articles_raw a
                JOIN media_sources m ON m.source_id = a.source_id WHERE a.link IN ({ph})""", chunk).fetchall()
        seen = set()
        for r in rows:
            if r["link"] in seen:
                continue
            seen.add(r["link"])
            feed = r["feed"] or ""
            if (feed in config.SEARCH_FEED_NAMES or feed.startswith("GNews")) \
                    and (r["publisher"] or "").strip().lower() not in curated:
                uncurated += 1
        allowed = {r[0] for r in conn.execute(
            f"SELECT a.link FROM articles_raw a WHERE a.link IN ({ph}){db.blocked_source_sql('a')}"
            + (db.blocked_publisher_sql("a") if has_pub else ""), chunk)}
        known = {r[0] for r in conn.execute(f"SELECT link FROM articles_raw WHERE link IN ({ph})", chunk)}
        blocked += len(known - allowed)

    # 홈 핵심
    # 최근 HIGHLIGHTS_REPEAT_DAYS일과 비교 — 어제만 보면 하루 건너 재노출(12/22 BOJ 인상)이 0%로 잡힌다
    prev_hl = [h for n in range(1, config.HIGHLIGHTS_REPEAT_DAYS + 1)
               for h in _load(archive / (date.fromisoformat(snap) - timedelta(days=n)).isoformat(), "pulse")
               .get("daily_highlights") or []]
    prev_ids = {a for h in prev_hl for a in (h.get("source_article_ids") or [])}
    prev_tok = [llm_dedup._tokens(h.get("headline_en")) for h in prev_hl]
    repeats = sum(1 for h in highlights
                  if set(h.get("source_article_ids") or []) & prev_ids
                  or any(llm_dedup.overlap(llm_dedup._tokens(h.get("headline_en")), p)
                         >= config.HIGHLIGHTS_REPEAT_OVERLAP for p in prev_tok))
    flag_bad = sum(1 for h in highlights
                   if kb_network.headline_codes(h.get("country_codes"), h.get("headline_en"),
                                                h.get("headline_ko")) != h.get("country_codes"))
    nonpresence = sum(1 for h in highlights
                      if h.get("country_codes") and all(c in config.NON_PRESENCE_CODES for c in h["country_codes"]))

    def has_meta(a):
        return any(text_quality.is_meta_sentence(s)
                   for f in ("q", "q_en", "expanded_summary", "expanded_summary_en")
                   for par in (a.get(f) or "").split("\n") for s in text_quality._sentences(par.strip()) if s)

    prev_sig = {c["cc"]: c.get("signal") for c in prev_countries.get("countries", [])}
    clist = countries.get("countries", [])
    return {
        "snapshot": snap, "content_date": content,
        "cards": len(tab_cards),
        "active_body_pct": _pct(int(act[1] or 0), int(act[0] or 0)),
        "card_body_pct": _pct(len(tab_cards) - sum(1 for a in tab_cards if a.get("u") in thin), len(tab_cards)),
        "top_count": len(highlights),
        "top_repeat_pct": _pct(repeats, len(highlights)) if prev_hl else None,
        "top_flag_mismatch": flag_bad,
        "top_nonpresence": nonpresence,
        "top_max_country": max(Counter(c for h in highlights for c in (h.get("country_codes") or [])
                                       if c != "GLOBAL").values(), default=0),
        "uncurated_pct": _pct(uncurated, len(links)),
        "blocked_shown": blocked,
        "meta_cards": sum(1 for a in _cards(countries, []) + hl_cards if has_meta(a)),
        "briefs_not_current": sum(1 for c in clist if (c.get("brief") or {}).get("status") != "current"),
        "thin_countries": sum(1 for c in clist if len(c.get("articles", [])) <= 1),
        "signal_changes": (sum(1 for c in clist if prev_sig.get(c["cc"]) not in (None, c.get("signal")))
                           if prev_sig else None),
        # 생성 단계 검증 건수(check_stats) — 기록이 없는 날(12/21 이전)은 '-'
        **{k: checks.get(k) for k in _CHECK_KEYS},
    }


def load_history() -> dict:
    try:
        return json.loads(HISTORY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def record(conn, snaps: list[str]) -> dict:
    hist = load_history()
    for s in snaps:
        k = compute(conn, s)
        if k:
            hist[s] = k
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    HISTORY.write_text(json.dumps(dict(sorted(hist.items())), ensure_ascii=False, indent=1), encoding="utf-8")
    return hist


def table(hist: dict, last: int = 14) -> str:
    dates = sorted(hist)[-last:]
    head = "| 지표 | " + " | ".join(d[5:] for d in dates) + " |"
    sep = "|---|" + "---:|" * len(dates)
    lines = [head, sep]
    for key, label, _lower in METRICS:
        vals = []
        for d in dates:
            v = hist[d].get(key)
            vals.append("-" if v is None else (f"{v:g}" if isinstance(v, (int, float)) else str(v)))
        lines.append(f"| {label} | " + " | ".join(vals) + " |")
    return "\n".join(lines)
