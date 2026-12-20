"""
국가별 거시지표(환율·주가지수) 수집 (indicators.py)

무료 소스만 사용, API 키 불필요:
  - 환율: open.er-api.com/v6/latest/USD — 1회 호출로 전체 통화(rates[통화코드] = 1 USD 당 현지통화)
  - 주가지수: yfinance(야후) — 종목별 조회. 실패해도 해당 카드만 스킵하고 파이프라인은 계속.

일자별 스냅샷을 indicators 테이블에 저장(국가별 config.INDICATOR_MAP 매핑 기준).
  - 환율 등락: DB에 저장된 직전 스냅샷과 비교(최초 실행은 prev_value/change가 없음 → null).
  - 지수 등락: yfinance가 주는 전일 종가를 그대로 사용(별도 DB 조회 불필요).

MMK 주의: open.er-api의 MMK는 미얀마 중앙은행 공식환율이며 시장환율과 괴리가 크다 —
해당 행에만 note를 남긴다.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timezone

import requests

import config

log = logging.getLogger("indicators")

_FX_API = "https://open.er-api.com/v6/latest/USD"
_FX_TIMEOUT = 15

_CREATE = """
CREATE TABLE IF NOT EXISTS indicators (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    date        TEXT NOT NULL,
    country     TEXT NOT NULL,
    kind        TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    label       TEXT,
    value       REAL,
    prev_value  REAL,
    change      REAL,
    change_pct  REAL,
    note        TEXT,
    fetched_at  TEXT,
    UNIQUE(date, country, kind, symbol)
)
"""


def ensure_table(conn) -> None:
    conn.execute(_CREATE)
    conn.commit()


def _fetch_fx_rates() -> dict:
    """open.er-api.com 1회 호출로 전체 통화 환율을 가져온다. 실패 시 빈 dict."""
    try:
        resp = requests.get(_FX_API, timeout=_FX_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
    except requests.exceptions.RequestException as e:
        log.warning("환율 API 호출 실패: %r", e)
        return {}
    if data.get("result") != "success":
        log.warning("환율 API 응답 이상: result=%s", data.get("result"))
        return {}
    return data.get("rates", {})


def _prev_value(conn, cc: str, kind: str, symbol: str, before_date: str) -> float | None:
    row = conn.execute(
        """SELECT value FROM indicators
           WHERE country = ? AND kind = ? AND symbol = ? AND date < ?
           ORDER BY date DESC LIMIT 1""",
        (cc, kind, symbol, before_date),
    ).fetchone()
    return row["value"] if row else None


def _upsert(cur, snap_date, cc, kind, symbol, label, value, prev_value, note, fetched_at):
    change = (value - prev_value) if prev_value is not None else None
    change_pct = (change / prev_value * 100) if prev_value else None
    cur.execute(
        """
        INSERT INTO indicators
            (date, country, kind, symbol, label, value, prev_value, change, change_pct, note, fetched_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(date, country, kind, symbol) DO UPDATE SET
            value = excluded.value, prev_value = excluded.prev_value,
            change = excluded.change, change_pct = excluded.change_pct,
            note = excluded.note, fetched_at = excluded.fetched_at
        """,
        (snap_date, cc, kind, symbol, label, value, prev_value, change, change_pct, note, fetched_at),
    )


def _close_pair(closes: list) -> tuple[float, float | None]:
    """yfinance 일봉 종가 목록 → (최신 종가, 직전 거래일 종가). 1개뿐이면 직전값 None."""
    if not closes:
        raise ValueError("empty history")
    value = float(closes[-1])
    prev_value = float(closes[-2]) if len(closes) > 1 else None
    return value, prev_value


def _write_policy_rates(conn, snap_date: str, fetched_at: str) -> int:
    """config.POLICY_RATES 표를 그대로 스냅샷에 기록 — API 호출 없음, 새 수집원 없음.
    표의 값이 바뀌면(수동 갱신) 다음날 export에 등락으로 자동 반영된다."""
    cur = conn.cursor()
    n = 0
    for cc, spec in config.POLICY_RATES.items():
        prev_value = _prev_value(conn, cc, "policy_rate", cc, snap_date)
        note = f"기준일 {spec['as_of']}"
        _upsert(cur, snap_date, cc, "policy_rate", cc, spec["label"], spec["value"], prev_value, note, fetched_at)
        n += 1
    return n


# ── 정책금리 표 낡음 감지 ──
# POLICY_RATES는 손으로 관리해 결정이 나도 아무도 모르면 그대로 남는다(2026-12 파일럿 피드백:
# BI-Rate 11·12월 인상, RBI·Fed·HKMA 12월 인상이 한꺼번에 미반영). 수집 기사 제목에서
# 중앙은행의 '결정' 기사를 찾아 금리 수치가 표와 다르면 경고만 한다(자동 수정은 하지 않음).
_CB_NAMES = {
    "US": r"\bFed\b|Federal Reserve|FOMC",
    "GB": r"Bank of England|\bBoE\b|\bBOE\b",
    "HK": r"\bHKMA\b",
    "CN": r"\bPBOC\b|\bPBoC\b|People'?s Bank of China",
    "JP": r"Bank of Japan|\bBOJ\b|\bBoJ\b",
    "IN": r"\bRBI\b|Reserve Bank of India",
    "VN": r"State Bank of Vietnam|\bSBV\b",
    "ID": r"Bank Indonesia|\bBI[ -]?Rate\b|suku bunga acuan",
    "MM": r"Central Bank of Myanmar|\bCBM\b",
    "TH": r"Bank of Thailand|\bBOT\b|\bBoT\b",
}
_DECISION = re.compile(r"\b(?:raise[sd]?|hike[sd]?|lift(?:s|ed)?|cut(?:s)?|lower(?:s|ed)?|hold(?:s)?|held|keep(?:s)?|kept"
                       r"|maintain(?:s|ed)?|leave[s]?|left|naik(?:kan)?|kerek|turun(?:kan)?|tahan|pertahankan)\b", re.I)
_FORECAST = re.compile(r"\b(?:expect\w*|seen|poised|likely|set to|may|might|could|would|forecast\w*|predict\w*|bets?"
                       r"|poll|preview|ahead of|odds|proyeksi|diperkirakan|prediksi|bakal|akan|ramal\w*|konsensus"
                       r"|consensus|outlook|if|plans?|planning|eyes|mulls|weighs|consider\w*|ready|next (?:week|month|meeting)|sources|reports?|will|set for|signals? (?:\w+ ){0,2}(?:rate )?(?:hike|cut)|to (?:hike|raise|cut|lower|hold|keep)|projection\w*)\b|\?", re.I)
_RATE_AFTER = re.compile(r"(?<!\bup )\b(?:to|at|jadi|menjadi|ke|level)\s+(\d+(?:[.,]\d+)?)\s*(?:%|percent|per cent|persen)?"
                         r"(?:\s*(?:-|–|to)\s*(\d+(?:[.,]\d+)?))?\s*(?:%|percent|per cent|persen)", re.I)


# 중앙은행 결정이 시중은행 예금·대출 금리를 끌어올렸다는 기사 — 수치가 정책금리가 아니다
# (2026-12-21 'BOJ rate hike lifts Japanese megabank deposit rates to 0.6%'가 JP 표 낡음으로 오탐).
_RETAIL_RATE = re.compile(r"\b(?:deposit|lending|loan|mortgage|savings|prime)\s+rates?\b|bunga (?:deposito|kredit)", re.I)


def _title_rate(cc: str, title: str) -> float | None:
    """cc 중앙은행의 결정 기사 제목에서 새 금리(범위면 상단). 전망·예상 기사, 다른 중앙은행이 주어인
    기사('HKMA Lifts ... With Fed'), 은행명보다 앞에 나온 수치('Inflation Holds at 3.6% as BoE ...')는 None."""
    if _FORECAST.search(title) or _RETAIL_RATE.search(title):
        return None
    hits = {c: m.start() for c, pat in _CB_NAMES.items() if (m := re.search(pat, title))}
    if cc not in hits or min(hits, key=hits.get) != cc:
        return None
    tail = title[hits[cc]:]
    m = _RATE_AFTER.search(tail)
    if not _DECISION.search(title) or not m:   # 동사는 앞에 올 수 있다('BI Naikkan BI Rate jadi 6,25%')
        return None
    return float((m.group(2) or m.group(1)).replace(",", "."))


def stale_policy_rates(conn, days: int = 21, min_articles: int = 2) -> list[dict]:
    """표의 결정일(as_of) 이후 기사 2건 이상이 표와 다른 금리 결정을 보도하면 [{cc, table, found, ...}]."""
    rows = conn.execute(
        "SELECT title, title_en, substr(published_at,1,10) d FROM articles_raw "
        "WHERE published_at >= date('now', ?)", (f"-{days} days",)).fetchall()
    out = []
    for cc, spec in config.POLICY_RATES.items():
        found: dict[float, dict] = {}   # 금리 → {제목: 게시일}
        for title, title_en, d in rows:
            if not d or d < spec["as_of"]:
                continue
            for t in {title or "", title_en or ""}:
                rate = _title_rate(cc, t)
                if rate is not None and 0 < rate < 30 and abs(rate - spec["value"]) > 1e-6:
                    found.setdefault(rate, {})[t[:90]] = d
        # 여러 번 바뀌었으면(11월 6.00 → 12월 6.25) 가장 최근 보도된 값
        for rate, titles in sorted(found.items(), key=lambda kv: max(kv[1].values()), reverse=True):
            if len(titles) >= min_articles:
                out.append({"cc": cc, "table": spec["value"], "as_of": spec["as_of"], "found": rate,
                            "n": len(titles), "sample": max(titles, key=titles.get)})
                break
    return out


def fetch_indicators(conn, snapshot_date: str | None = None) -> dict:
    """config.INDICATOR_MAP·POLICY_RATES·BOND10Y_MAP 기준으로 환율·지수·정책금리·
    국채금리를 수집해 indicators 테이블에 upsert."""
    ensure_table(conn)
    snap_date = snapshot_date or date.today().isoformat()
    fetched_at = datetime.now(timezone.utc).isoformat()
    stats = dict(fx=0, index=0, index_skipped=0, policy_rate=0, bond10y=0, bond10y_skipped=0)
    cur = conn.cursor()

    fx_rates = _fetch_fx_rates()

    for cc, spec in config.INDICATOR_MAP.items():
        currency = spec.get("fx")
        if not currency:
            continue
        value = fx_rates.get(currency)
        if value is None:
            log.warning("환율 없음(스킵): %s(%s)", cc, currency)
            continue
        prev_value = _prev_value(conn, cc, "fx", currency, snap_date)
        note = "미얀마 중앙은행 공식환율 — 시장환율과 괴리 있음" if currency == "MMK" else None
        _upsert(cur, snap_date, cc, "fx", currency, currency, value, prev_value, note, fetched_at)
        stats["fx"] += 1

    stats["policy_rate"] = _write_policy_rates(conn, snap_date, fetched_at)

    try:
        import yfinance as yf
    except ImportError:
        log.warning("yfinance 미설치 — 주가지수·국채금리 스킵(환율·정책금리만 수집됨)")
        yf = None

    if yf is not None:
        for cc, spec in config.INDICATOR_MAP.items():
            for idx in spec.get("indices", []):
                symbol, label = idx["symbol"], idx["label"]
                try:
                    hist = yf.Ticker(symbol).history(period="5d")
                    if hist.empty:
                        raise ValueError("empty history")
                    value, prev_value = _close_pair(hist["Close"].dropna().tolist())
                except Exception as e:  # noqa: BLE001 — 야후 실패는 조용히 스킵, 파이프라인 계속
                    log.warning("지수 조회 실패(스킵): %s %s — %r", cc, symbol, e)
                    stats["index_skipped"] += 1
                    continue
                # prev_value는 yfinance가 주는 직전 거래일 종가(국채와 같은 방식). 예전엔 DB의
                # 직전 실행 스냅샷과 비교해, 주말·휴장 다음 실행에서 같은 종가끼리 비교되어
                # 월요일 아침 지수가 전부 0.00%로 보였다(2026-12-21 11개 전부).
                _upsert(cur, snap_date, cc, "index", symbol, label, value, prev_value, None, fetched_at)
                stats["index"] += 1

        # 10년물 국채금리 — 무료·무키 커버리지 실측 결과 Yahoo Finance(yfinance)는
        # 미국(^TNX)만 제공(config.BOND10Y_MAP 참조). 값은 이미 %(연리) 단위.
        for cc, spec in config.BOND10Y_MAP.items():
            symbol, label = spec["symbol"], spec["label"]
            try:
                hist = yf.Ticker(symbol).history(period="5d")
                if hist.empty:
                    raise ValueError("empty history")
                value = float(hist["Close"].iloc[-1])
                prev_value = float(hist["Close"].iloc[-2]) if len(hist) > 1 else None
            except Exception as e:  # noqa: BLE001
                log.warning("국채금리 조회 실패(스킵): %s %s — %r", cc, symbol, e)
                stats["bond10y_skipped"] += 1
                continue
            _upsert(cur, snap_date, cc, "bond10y", symbol, label, value, prev_value, None, fetched_at)
            stats["bond10y"] += 1

    conn.commit()
    for st in stale_policy_rates(conn):
        log.warning("정책금리 표 확인 필요 — %s 표 %.2f%%(%s) · 이후 기사 %d건은 %.2f%%: %s",
                    st["cc"], st["table"], st["as_of"], st["n"], st["found"], st["sample"])
    log.info(
        "지표 수집 완료 — 환율=%d  지수=%d(스킵=%d)  정책금리=%d  국채금리=%d(스킵=%d)",
        stats["fx"], stats["index"], stats["index_skipped"],
        stats["policy_rate"], stats["bond10y"], stats["bond10y_skipped"],
    )
    return stats


# ===========================================================================
# 추세(시계열) 수집 — 스파크라인용 주간 종가 히스토리
# ---------------------------------------------------------------------------
# indicators 테이블(일 스냅샷·등락 배지)과 역할 분리:
#   - indicators         : 매일 1점, "현재값 + 어제 대비 등락"
#   - indicator_history  : 주 1회 채우는 6개월 주간 종가, "추세 스파크라인"
# yfinance history(period="6mo", interval="1wk") 한 번으로 종목별 주봉을 받는다.
# VM egress가 Yahoo를 막으므로 이 함수는 맥북(파이프라인 실제 실행 환경)에서 돈다.
# ===========================================================================

# 환율 추세용 yfinance FX 페어(= 1 USD 당 현지통화, indicators.fx 와 동일 방향).
# KHR·LAK·MMK 등 소통화는 Yahoo에 페어가 없어 히스토리 생략 → export가 일 스냅샷으로 폴백.
_FX_YF = {
    "VND": "VND=X", "CNY": "CNY=X", "JPY": "JPY=X", "HKD": "HKD=X",
    "INR": "INR=X", "IDR": "IDR=X", "SGD": "SGD=X", "THB": "THB=X", "GBP": "GBP=X",
}

_CREATE_HISTORY = """
CREATE TABLE IF NOT EXISTS indicator_history (
    country TEXT NOT NULL,
    kind    TEXT NOT NULL,      -- fx / index / bond10y
    symbol  TEXT NOT NULL,
    d       TEXT NOT NULL,      -- 주간 종가 날짜(YYYY-MM-DD)
    close   REAL NOT NULL,
    PRIMARY KEY (country, kind, symbol, d)
)
"""


def ensure_history_table(conn) -> None:
    conn.execute(_CREATE_HISTORY)
    conn.commit()


def _upsert_history(cur, cc, kind, symbol, series) -> int:
    """series = [(YYYY-MM-DD, close), ...]. 이미 있는 날짜는 값 갱신."""
    n = 0
    for d, close in series:
        if close is None:
            continue
        cur.execute(
            """INSERT INTO indicator_history (country, kind, symbol, d, close)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(country, kind, symbol, d) DO UPDATE SET close = excluded.close""",
            (cc, kind, symbol, d, float(close)),
        )
        n += 1
    return n


def _yf_weekly(yf, symbol: str, period: str, interval: str):
    """yfinance 주간 종가 → [(YYYY-MM-DD, close)]. 실패 시 빈 리스트."""
    try:
        hist = yf.Ticker(symbol).history(period=period, interval=interval)
        if hist.empty:
            return []
        out = []
        for idx, close in hist["Close"].items():
            if close == close:  # NaN 제외
                out.append((idx.date().isoformat(), float(close)))
        return out
    except Exception as e:  # noqa: BLE001 — 종목 실패는 조용히 스킵, 나머지 계속
        log.warning("히스토리 조회 실패(스킵): %s — %r", symbol, e)
        return []


def fetch_history(conn, period: str = "6mo", interval: str = "1wk") -> dict:
    """주가지수·국채·환율의 주간 종가 6개월치를 indicator_history 에 적재.
    정책금리는 계단식이라 추세선 대상 아님(제외)."""
    ensure_history_table(conn)
    try:
        import yfinance as yf
    except ImportError:
        log.warning("yfinance 미설치 — 히스토리 수집 불가")
        return dict(index=0, bond10y=0, fx=0, skipped=0)

    cur = conn.cursor()
    stats = dict(index=0, bond10y=0, fx=0, skipped=0)

    # 주가지수
    for cc, spec in config.INDICATOR_MAP.items():
        for idx in spec.get("indices", []):
            series = _yf_weekly(yf, idx["symbol"], period, interval)
            if not series:
                stats["skipped"] += 1
                continue
            _upsert_history(cur, cc, "index", idx["symbol"], series)
            stats["index"] += 1

    # 국채 10년물
    for cc, spec in config.BOND10Y_MAP.items():
        series = _yf_weekly(yf, spec["symbol"], period, interval)
        if not series:
            stats["skipped"] += 1
            continue
        _upsert_history(cur, cc, "bond10y", spec["symbol"], series)
        stats["bond10y"] += 1

    # 환율(yfinance FX 페어가 있는 통화만)
    for cc, spec in config.INDICATOR_MAP.items():
        currency = spec.get("fx")
        if not currency or currency not in _FX_YF:
            continue
        series = _yf_weekly(yf, _FX_YF[currency], period, interval)
        if not series:
            stats["skipped"] += 1
            continue
        _upsert_history(cur, cc, "fx", currency, series)
        stats["fx"] += 1

    conn.commit()
    log.info("히스토리 수집 완료 — 지수=%d  국채=%d  환율=%d  스킵=%d",
             stats["index"], stats["bond10y"], stats["fx"], stats["skipped"])
    return stats
