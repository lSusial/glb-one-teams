"""
glb-one-teams 공용 설정 — 경로·임계값·LLM 파라미터 단일 출처.

기존 main.py에 흩어져 있던 경로 상수를 여기로 모은다(리팩토링).
AI 레이어(llm_*, briefing, export)도 이 값을 공유한다.
"""
from __future__ import annotations

import os
from pathlib import Path

# ── 경로 ────────────────────────────────────────────────────────
ROOT        = Path(__file__).resolve().parent
DATA_DIR    = ROOT / "data"
DB_PATH     = DATA_DIR / "news.db"
SCHEMA      = ROOT / "schema.sql"
SOURCES     = ROOT / "sources.yaml"
TAXONOMY    = ROOT / "taxonomy.yaml"
EXPORT_DIR  = DATA_DIR / "export"            # data/export/*.json (UI 데이터 계약)
REPORT_PATH = DATA_DIR / "availability_report.md"

# ── LLM 프로바이더 ───────────────────────────────────────────────
# 환경변수로 오버라이드 가능: LLM_PROVIDER, ANTHROPIC_API_KEY
DEFAULT_PROVIDER = os.environ.get("LLM_PROVIDER", "anthropic")

# 작업별 모델 분리 — 싼 모델로 거르고, 좋은 모델로 분석/합성 (비용 최적화)
ANTHROPIC_MODEL_FAST  = "claude-haiku-5-5"   # llm_prefilter/dedup/expand/translate (저비용·고속) — 10/13 Haiku 5.5로 전환(가격 1/10, 캐싱 개선)
ANTHROPIC_MODEL_SMART = "claude-haiku-5-5"   # llm_ranker / briefing — Sonnet 5.5 승격은 10/14 보류(모델 ID·호환성 미검증 상태로 판단 유보),
                                               # 둘 다 Haiku 5.5 유지. 보류 배경은 docs/work_log.md 10/14자 참조.
ANTHROPIC_MAX_TOKENS  = 1024

# OpenAI 등 추가 시 사용할 자리(어댑터는 llm_provider.py)
OPENAI_MODEL_FAST  = "gpt-4o-mini"
OPENAI_MODEL_SMART = "gpt-4o"

LLM_MAX_RETRIES = 2
LLM_RETRY_BASE_SEC = 2.0

# ── Message Batches API (비실시간 일괄 처리 → 토큰 50% 할인) ─────────
# 일일 파이프라인은 지연에 둔감하므로 배치가 기본. --sync 또는 LLM_USE_BATCH=0 로 끄면 동기 호출.
LLM_USE_BATCH        = os.environ.get("LLM_USE_BATCH", "1") not in ("0", "false", "False")
LLM_BATCH_MIN        = 2       # 요청 수가 이보다 적으면 배치 안 함(오버헤드 방지 → 동기)
LLM_BATCH_CHUNK      = 10000   # 배치당 최대 요청 수(API 한도)
LLM_BATCH_POLL_SEC   = 10      # 완료 폴링 간격(초)
LLM_BATCH_MAX_WAIT_SEC = 24 * 3600   # 배치 최대 대기(초, API SLA=24h)

# ── AI 파이프라인 파라미터 ───────────────────────────────────────
# 상한이 낮으면 filter_score 뒤쪽(소규모 거점: GB꼬리·MM·KH)이 미처리로 밀려 WATCH가 됨.
# Haiku+배치(50%↓)라 처리비용이 싸므로 하루 물량을 다 소화하게 상향.
#
# 2026-09-03 재조정 — 800 은 실제로 병목이었다.
# 일일 운용은 `python main.py ai --days 2` 라 한 번에 "최근 2일 게시분"이 대상인데,
# news.db 실측(최근 21일) 2일창 크기가 350~1,632건으로 편차가 크다:
#     8/27 1,632  8/19 1,427  8/20 1,411  8/28 1,490  9/02 1,200  …  8/16 50
# 창이 상한을 넘긴 날의 초과분은 다음 날이면 창 밖으로 밀려나 **영구 미처리**가 된다.
# 이렇게 새 나간 누적치가 21일간 4,728건(현재 총 백로그 5,739건의 대부분).
#   상한별 21일 누락:  800 → 4,728건 / 1200 → 1,218건 / 1600 → 32건
# → 1600 채택(피크일까지 흡수). 800→1600 이면 실제 처리량은 하루 평균 약 +220건.
#
# 비용(Haiku+배치 실측 기준): prefilter 약 0.3원/건, rank 약 2원/건.
#   → 평균 하루 +300원 안팎. 8일 이상 지난 기존 백로그는 --days 2 창 밖이라 건드리지 않는다
#     (오래된 뉴스라 처리할 이유도 없음 — 이 상향은 "앞으로 안 새게" 하는 조치).
#
# RANK_LIMIT: 2026-09-08 재조정 — 400은 실제로 병목이었다.
# 최근 30일 실측 2일창 keep 합계가 400을 절반 가까운 날에서 초과(예: 08/12~13
# 552건, 08/19~20 506건, 08/09~10 489건, 08/24~25 488건, 09/07~08 429건 등).
# 초과분은 PREFILTER_LIMIT과 같은 이유로 --days 2 창 밖으로 밀려나 영구 미처리됨.
# → 700 채택(실측 피크 552를 여유있게 흡수). 비용은 rank가 prefilter의 약 6배라
#   피크일에만 최대 +600원 안팎(매일 아님, 평시엔 영향 거의 없음).
PREFILTER_LIMIT = 2400       # 한 번 실행에 처리할 최대 기사 수(prefilter) — 10/14 1600→2400(Haiku 5.5 전환으로 비용 여력 생겨 백로그 흡수 확대)
PREFILTER_SUMMARY_MAXLEN = 900  # prefilter 프롬프트에 넣는 RSS 요약 최대 길이(자) — 10/14 600→900(비용 여력 재투자, llm_prefilter.py에서 사용)
RANK_LIMIT      = 1200       # 한 번 실행에 처리할 최대 기사 수(ranker) — 10/14 700→900, 11/27 900→1200(11/26 keep 1009건 중 127건 미채점 → 흡수)

# Ollama 로컬 LLM 엔드포인트 — rag_search.py(synthesize_answer)에서 사용
OLLAMA_URL = "http://localhost:11434/api/chat"

# RAG 벡터 저장소(rag_embed.py / rag_search.py) — 2026-10-23
# 점수/판정 완료된 기사(ai_score 또는 llm_prefilter 보유)를 임베딩해 의미검색.
RAG_EMBED_MODEL  = "bge-m3"          # Ollama 임베딩 모델 (다국어 KR/EN, 1024차원)
RAG_EMBED_URL    = "http://localhost:11434/api/embed"
RAG_EMBED_BATCH  = 32                 # 한 번의 /api/embed 호출에 묶어 보낼 기사 수
RAG_SEARCH_TOPK  = 10                 # 검색 기본 반환 건수
AI_BACKLOG_MAX_DAYS = 7      # 수집 공백 뒤 미처리 passed/keep를 자동 복구할 최대 과거 일수
SPARSE_RESCUE_PER_COUNTRY = 2 # 최근 창에서 keep=0인 진출국의 drop 후보를 rank까지 재검토할 수
SPARSE_RESCUE_MIN_FILTER_SCORE = 5

# ── 본문 추출(fulltext.py) ───────────────────────────────────────
# prefilter 통과분만 원문 본문 추출(무료). 스니펫(~141B) 대신 본문으로 rank 품질↑.
FULLTEXT_LIMIT   = 500       # 한 번 실행에 본문 추출할 최대 기사 수 — 11/24 400→500(keep 하루 ~700건, 노출 기사 본문률 60%→40% 하락)
FULLTEXT_DEAD_HOST_DAYS = 14      # 이 기간에
FULLTEXT_DEAD_HOST_MIN_TRIES = 8  # 이만큼 시도해 성공 0건인 호스트는 건너뜀(로이터·블룸버그·FT 페이월, 봇 차단 매체)
# 1차 채점 후 상위 후보 본문 추가 확보 한도. 2026-12-21 60→300: 12/08~20 ACTIVE 대표 1,609건 중 본문 없는
# 797건의 절반(408건)이 한 번도 시도되지 않았다(1차 추출 500건 한도 밖 + 이 단계 60건). 사이트별 성공률로
# 추정한 효과는 본문 확보율 50.5% → 약 67%. 성공분만 재채점하므로 비용은 하루 수백 원 수준.
PRIORITY_FULLTEXT_LIMIT = 300
PRIORITY_FULLTEXT_MIN_SCORE = 50  # 관심 뉴스 하한 이상만 추가 확보·재채점
FULLTEXT_WORKERS = 12        # 병렬 fetch 수
FULLTEXT_DOMAIN_WORKERS = 2 # 같은 호스트의 동시 fetch 상한
FULLTEXT_RETRY_DAYS = 3      # 401/403 등 접근 제한 URL 재시도 간격
FULLTEXT_TRANSIENT_RETRY_HOURS = 6  # 429·5xx·네트워크 오류
FULLTEXT_EMPTY_RETRY_HOURS = 12     # 빈 본문·파싱/주소 해소 실패(짧은 처리창 내 재시도)
DISPLAY_FULLTEXT_LIMIT = 150  # 링크 해소 후 실제 노출 기사·검증된 관련 출처 보강 상한(2026-12-21 60→150)
DISPLAY_LINK_RESOLVE_LIMIT = 150  # rank 후 노출 기사 GN 링크 추가 해소 한도(순차 요청·Google 429 방지)
FULLTEXT_MAXLEN  = 12000     # 저장 본문 최대 길이(자)
RANK_BODY_MAXLEN = 2400      # rank 프롬프트에 넣는 본문 최대 길이(자) — 2026-08-31 토큰 다이어트로 4000→2000→1200까지
                              # 줄였던 것을, 10/14 Haiku 5.5 전환 후 비용 여력 생겨 2400으로 재확대(근거강도·금액정확도 개선 기대)

# ── 다출처 종합 요약(2026-08-26 회의 결정: 저작권 완화) ────────────────
# keyword_filter.run_dedup()이 만든 duplicate_of 클러스터(제목유사도≥0.75,
# 같은 국가·발행일 — 사실상 "같은 사건, 다른 매체")를 rank 입력으로 재사용.
# 클러스터 크기(대표+중복)가 이 값 이상이면 여러 출처를 함께 프롬프트에 넣어
# "종합" 요약(단일 기사 패러프레이즈 아님)을 생성 — 미만이면 기존 단일기사 방식.
SYNTH_MIN_SOURCES    = 3      # 이 값 미만이면 다출처 종합 없이 기존 방식(단일 기사)
SYNTH_MAX_SOURCES    = 5      # 프롬프트 비용 관리 — 클러스터가 더 커도 이 개수까지만
SYNTH_SNIPPET_MAXLEN = 1000   # 다출처 프롬프트에서 소스 1건당 본문/요약 최대 길이(자) — 10/14 600→1000(비용 여력 재투자)

# ai_score(0~100) 가 이 값 이상이면 UI에서 ACTIVE(노출), 미만은 SOURCE WATCH
# 60→55: 임계 바로 아래(50~59)에 준수한 거시·금융 뉴스가 몰려 있어 노출 폭을 넓힘
AI_SCORE_ACTIVE_THRESHOLD = 55
COUNTRY_WATCH_FLOOR = 45       # 관심 기사 후보로 허용하는 점수 하한(SOCIETY_ACTIVE_FLOOR와 동일 선)
COUNTRY_WATCH_TRIGGER = 2      # ACTIVE가 이 값 미만(얇은 국가 포함)인 국가만 관심 기사로 보충
COUNTRY_WATCH_MAX = 2          # 보충 후 국가당 최대 기사 수(ACTIVE+관심 합산)
THIN_COUNTRY_CODES = ("MM", "LA")   # 기사가 원래 적은 나라 — 전일+당일이 TRIGGER 미만이면 지난 기사로 MAX까지
THIN_COUNTRY_DAYS = 7
# 2026-10-15: ACTIVE==0일 때만 1건 보충하던 걸 확대 — 라오스처럼 0건은 물론 1건뿐인
# '얇은' 국가도 바로 밑 점수대(45~54) 기사로 최소 2건은 보여준다.

# 국가 브리핑에 투입할 기사 상한(국가·기간당)
BRIEFING_MAX_ARTICLES = 25

# '오늘의 글로벌 핵심'(briefing.generate_daily_highlights)에 투입할 기사 상한
# 출력 개수(HIGHLIGHTS_COUNT)를 3→10으로 늘리며 합성 재료도 함께 상향(25→40)
HIGHLIGHTS_MAX_ARTICLES = 40

# '오늘의 글로벌 핵심' 출력 항목 수(2026-08-26: 3 → 10, 전체 진출국 커버리지 확대)
HIGHLIGHTS_COUNT = 10
# 탑이슈 국가 쏠림 방지(2026-10-23: 10/23 Top10 9건 중 4건이 ID). 후보풀·최종 선택 모두 국가 상한,
# 국가 하나에 귀속되지 않는 GLOBAL 공통 리스크(유가·AI 매도 등)는 최소 슬롯 보장.
HIGHLIGHTS_POOL_PER_COUNTRY = 6   # LLM 후보풀(40건)에서 한 국가(GLOBAL 포함)가 차지할 최대 건수
HIGHLIGHTS_PER_COUNTRY = 2        # 최종 탑이슈에서 한 국가가 차지할 최대 건수(1차 선택)
HIGHLIGHTS_PER_COUNTRY_MAX = 3    # 빈 칸을 채울 때도 넘지 않는 국가당 상한(2026-12-21, 인도 4/10건 쏠림)
HIGHLIGHTS_MIN_COUNT = 8          # 상한 때문에 모자라면 이 건수까지는 보여 준다(그 아래로만 상한 없이 채움)
HIGHLIGHTS_MIN_GLOBAL = 2         # 최종 탑이슈에 GLOBAL 항목 최소 건수(후보가 있을 때)
HIGHLIGHTS_MAX_GLOBAL = 3         # 최종 탑이슈에 GLOBAL 항목 최대 건수
HIGHLIGHTS_EXTRA = 5              # 상한 적용 후 탈락분을 채우도록 LLM에 더 요청할 항목 수
HIGHLIGHTS_REPEAT_DAYS = 3        # 홈 핵심 반복 검사 기간(일) — 어제만 보면 하루 건너 재노출(12/22 BOJ 인상)
HIGHLIGHTS_REPEAT_OVERLAP = 0.6   # 어제·오늘 다른 항목과 헤드라인 토큰 겹침이 이 이상이면 같은 내용으로 보고 뺀다(2026-12-21)
# 제목을 뺀 본문(전문 또는 RSS 요약)이 이 길이(자) 미만이고 같은 사건의 다른 매체 기사도 그렇다면
# '제목만 있는 기사' — 화면엔 긴 요약 없이 카드 요약 첫 문장만, 홈 Top Issues 후보에서는 제외(2026-12-21).
THIN_SOURCE_CHARS = 150

# 옛 기사 재유통 차단(2026-12-21) — 랭커가 보도된 사건의 연도(event_year)를 함께 내고, 게시 연도보다
# 이만큼 이상 오래된 사건이면 ACTIVE 아래로 점수를 묶는다(12/16 Yeni Safak '태국 외무장관 사임'=2020년 사건).
STALE_EVENT_YEARS = 2
STALE_EVENT_MAX_SCORE = 30

# '오늘의 핵심 뉴스'(Global) 다양성 — 한 나라·같은 사건 도배 방지
TOP_NEWS_PER_COUNTRY = 2      # 핵심 뉴스 블록에서 한 국가 최대 노출 수
TOP_NEWS_SIM         = 0.5    # 제목 유사도 이 이상이면 근접 중복으로 제외(0~1)

# ── 수집(collector.py) 튜닝 ──────────────────────────────────────
# 한국 일부 매체는 봇 UA를 403으로 차단 → 일반 브라우저 UA 사용
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
REQUEST_TIMEOUT_SEC   = 20
MAX_PARALLEL_FETCH    = 8
RETRY_DELAYS          = (1, 3)   # 일반 5xx/네트워크 오류 재시도 대기(초): 1회→1s, 2회→3s

# 429/503("얌전한 클라이언트" 대응) 전용 — 일반 5xx보다 훨씬 길게 대기 + 지터.
# Google이 결과 무시(bozo)가 아니라 명시적으로 차단 신호를 보내는 상태코드이므로 별도 취급.
RATE_LIMIT_STATUSES     = (429, 503)
RATE_LIMIT_RETRY_DELAYS = (5, 15, 45)   # 1회→5s, 2회→15s, 3회→45s (기본값, Retry-After 있으면 그 값 우선)
RATE_LIMIT_JITTER_FRAC  = 0.3           # 대기시간에 0~30% 지터 추가(동시 재시도 몰림 방지)

# Google News(news.google.com) 피드는 direct RSS와 분리된 저병렬 풀 + 요청 간 딜레이로 처리.
GNEWS_FETCH_DELAY  = 1.5   # Google News 요청 사이 최소 간격(초, 지터 포함하면 실제로는 더 김)
GNEWS_MAX_PARALLEL = 3     # Google News 전용 풀 병렬 수 (direct RSS는 MAX_PARALLEL_FETCH=8 유지)

# ── 국가별 거시지표(indicators.py) ────────────────────────────────
# fx: open.er-api.com 통화코드(1 USD = X {통화}). None이면 환율 카드 없음(예: US).
# indices: yfinance 티커 목록(화면 표시 라벨 포함). 국가에 지수가 없으면 빈 리스트.
# short: 국가별 시장 신호 보드(compact) 등 좁은 공간용 축약 라벨.
INDICATOR_MAP: dict[str, dict] = {
    "GB": {"fx": "GBP", "indices": [{"symbol": "^FTSE",     "label": "FTSE100",   "short": "FTSE"}]},
    "US": {"fx": None,  "indices": [{"symbol": "^GSPC",     "label": "S&P500",    "short": "S&P"},
                                     {"symbol": "^IXIC",     "label": "나스닥종합", "short": "나스닥"}]},
    "HK": {"fx": "HKD", "indices": [{"symbol": "^HSI",      "label": "항셍지수",   "short": "항셍"}]},
    "CN": {"fx": "CNY", "indices": [{"symbol": "000001.SS", "label": "상하이종합", "short": "상해"}]},
    "JP": {"fx": "JPY", "indices": [{"symbol": "^N225",     "label": "닛케이225",  "short": "닛케이"}]},
    "SG": {"fx": "SGD", "indices": [{"symbol": "^STI",      "label": "STI",       "short": "STI"}]},
    "IN": {"fx": "INR", "indices": [{"symbol": "^NSEI",     "label": "NIFTY50",   "short": "Nifty"}]},
    # VN: 베트남 지수를 직접 커버하는 무료 티커가 없어 미국 상장 VanEck Vietnam ETF로 대체
    "VN": {"fx": "VND", "indices": [{"symbol": "VNM",       "label": "VN (VNM ETF)", "short": "VNM"}]},
    "ID": {"fx": "IDR", "indices": [{"symbol": "^JKSE",     "label": "자카르타종합", "short": "JCI"}]},
    "MM": {"fx": "MMK", "indices": []},   # 지수 없음, 환율만(공식환율 — indicators.py 참조)
    "KH": {"fx": "KHR", "indices": []},   # 지수 없음, 환율만
    # TH: 2026-08-28 진출국 편입. ^SET.BK 실측 성공(1600.70, 실제 종가 일치) —
    # 다만 yfinance가 히스토리를 1일치만 반환해 등락은 fx와 동일하게 DB 스냅샷
    # 누적으로 채워진다(당일은 None, 다음날부터 등락 표시).
    "TH": {"fx": "THB", "indices": [{"symbol": "^SET.BK", "label": "SET지수", "short": "SET"}]},
    "LA": {"fx": "LAK", "indices": []},   # 지수 없음(MM·KH와 동일 취급), 환율만
}

# 국가별 정책금리(기준금리) — 무료 실시간 API가 약해(중앙은행마다 발표 형식이
# 달라 표준화된 API 없음) 소형 표로 직접 관리한다. 자주 안 바뀌므로 값이
# 바뀔 때 이 표만 수정(as_of 갱신). 리서치 기준일 2026-08-28, 2026-11-20 재점검
# (파일럿 설문에서 일본 금리 오류 보고 — 9~11월 인상분 GB·US·HK·JP·IN 미반영이었음).
# 2026-12-18 재점검(파일럿 피드백 — BI-Rate 11·12월 인상 미반영): US·HK·IN·ID 갱신, GB 12/17 동결 확인.
# 표가 다시 낡지 않도록 indicators.stale_policy_rates()가 수집 기사의 금리 결정과 대조해 경고한다.
# as_of = 마지막으로 확인한 결정일. VN·MM은 11/20 재점검 때 변경 근거를 찾지 못해 기존 값 유지.
# SG(MAS는 S$NEER 절상밴드로 운용 — 비교 가능한 단일 정책금리 없음)와
# KH(달러화 경제, 공식 정책금리 없음)는 표에서 제외 — export에서 자동 생략.
POLICY_RATES: dict[str, dict] = {
    "GB": {"value": 4.00, "label": "BOE 기준금리",        "as_of": "2026-12-17"},
    "US": {"value": 4.25, "label": "Fed 기준금리(상단)",   "as_of": "2026-12-09"},
    "HK": {"value": 4.50, "label": "HKMA 기준금리",        "as_of": "2026-12-10"},
    "CN": {"value": 1.40, "label": "PBOC 7일 역레포",      "as_of": "2026-11-20"},
    "JP": {"value": 1.50, "label": "BOJ 정책금리",         "as_of": "2026-12-18"},
    "IN": {"value": 6.00, "label": "RBI 레포금리",         "as_of": "2026-12-04"},
    "VN": {"value": 4.50, "label": "SBV 재할인금리",       "as_of": "2026-06-30"},
    "ID": {"value": 6.25, "label": "BI-Rate(7일 역레포)",  "as_of": "2026-12-16"},
    "MM": {"value": 9.00, "label": "CBM 정책금리",         "as_of": "2026-06-30"},
    "TH": {"value": 1.00, "label": "BOT 정책금리",         "as_of": "2026-10-28"},
    # LA: 신뢰할 만한 정책금리 시드값 확보 어려움 — 표에서 제외(export 자동 생략)
}

# 10년물 국채금리 — 무료·무키로 안정적으로 잡히는 티커를 실측한 결과 Yahoo
# Finance(yfinance)는 미국(^TNX)만 제공(타국 XX10Y=RR류 티커는 전부 404).
# stooq.com도 최근 봇 차단(JS 챌린지)이 걸려 스크립트로 못 가져옴 — 커버리지
# 넓히려면 유료/API키 필요 소스가 필요해 이번엔 미국만 수집하고 나머지는 생략.
BOND10Y_MAP: dict[str, dict] = {
    "US": {"symbol": "^TNX", "label": "미국 10년물 국채"},
}

# 국가별 시장 신호 보드 3단계(go/warn/stop) 임계 — mood_level(0~100, 높을수록 안정) 기준.
SIGNAL_GO_THRESHOLD   = 70   # 이상 = 안정
SIGNAL_WARN_THRESHOLD = 55   # 이상(70 미만) = 주의, 그 미만 = 경계
# 신호 색깔은 최근 7일 기사로 판정하고(뉴스 목록·말풍선 문구는 전일+당일 그대로), 그 기간 ACTIVE 기사가
# 5건 미만이면 '기사 부족'(unknown). 2026-12-21: 전일+당일 1~3건으로 판정해 제재 기사 1건에 '경계'가
# 뜨고 7일간 상태가 23번 바뀜 → 같은 기간 시뮬레이션에서 7일·5건 기준은 6번.
SIGNAL_WINDOW_DAYS   = 6     # _date_clause 기준(최신 게시일 포함 7일)
SIGNAL_MIN_ARTICLES  = 5
# 직전 날짜의 색에서 바뀌려면 경계값을 이만큼 더 넘어야 한다(점수가 70 근처에서 오르내리며 매일 색이 바뀜).
# 2026-12-22: 최근 21일 시뮬레이션 변경 61회 → 5점이면 24회.
SIGNAL_HYSTERESIS    = 5

# ── 노출 차단 출처 (2026-12-21) ──
# Google News 검색 피드로 들어오는 콘텐츠팜·AI 재가공·브로커 홍보·SNS. 링크 도메인이나 발행사명이 맞으면
# 국가 탭·모니터링·홈·브리핑 입력에서 모두 뺀다(수집·채점은 그대로라 목록만 고치면 다음 export부터 반영).
# 예: clb.org.hk(중국노동통신 도메인에 RTHK·로이터 시황 재가공 글)가 항셍지수 Top Issue 근거였다.
BLOCKED_SOURCE_DOMAINS = (
    "clb.org.hk", "biggo.com", "tradersunion.com", "tradingview.com", "wisevoter.com", "legal500.com",
    "facebook.com", "digg.com", "kalkine.com.au", "kalkine.ca", "mlq.ai", "startupfortune.com", "briefs.co",
    "ad-hoc-news.de", "indexbox.io", "coingabbar.com", "richtv.io", "londoninsider.co.uk", "moomoo.com",
    "tipranks.com", "forexfactory.com", "tmgm.com", "primexbt.com", "dailyvoa.com", "journalarta.com",
    "nacionale.com", "streamlinefeed.co.ke", "equiti.com",
)
# 링크가 news.google.com 그대로(미해소)면 도메인을 알 수 없어 발행사명으로도 막는다(소문자 비교).
BLOCKED_PUBLISHERS = (
    "biggo finance", "finance.biggo.com", "traders union", "tradingview", "china labour bulletin", "clb.org.hk",
    "wisevoter", "legal 500", "facebook", "digg", "kalkine", "kalkine.ca", "mlq.ai", "startup fortune",
    "briefs finance", "ad hoc news", "ad-hoc-news.de", "indexbox", "coingabbar", "richtv.io", "london insider",
    "moomoo", "tipranks", "forex factory", "www.tmgm.com", "primexbt", "daily voice of asia", "journalarta",
    "nacionale", "newscord", "newsbreak: local news & alerts", "equiti global", "www.equiti.com",
    "streamlinefeed.co.ke",
)
# 검색형 피드(sources.yaml의 큐레이션 매체가 아님). 여기서 온 기사 중 media_sources에 없는 발행사는
# 다른 독립 매체가 같은 사건을 보도했을 때만 홈 Top Issues 후보가 된다.
SEARCH_FEED_NAMES = ("거점국 주제확장", "제재 모니터")   # + 'GNews <국가>' 피드 전부

# ── KB 진출국 / 미진출국 (docs/design_미진출국.md) ─────────────────
# 진출국 13개(위 INDICATOR_MAP·kb_network.KB_NETWORK와 동일 거점 — 2026-08-28
# 태국·라오스 편입, 제품 기준. 실제 KB 지점 없는 "관심시장" 포함)는 국가별 화면
# 그대로 유지. 아래 13개국은 "한국계 은행은 있지만 KB는 없는" 시장 — 국가 구분
# 없이 통합 피드로만 노출한다(⚠️ 잠정 리스트, 이 한 곳에서만 수정하면 됨).
NON_PRESENCE_COUNTRIES: dict[str, dict] = {
    "PH": {"name_ko": "필리핀",     "name_en": "Philippines", "flag": "🇵🇭"},
    "MY": {"name_ko": "말레이시아", "name_en": "Malaysia",    "flag": "🇲🇾"},
    "BD": {"name_ko": "방글라데시", "name_en": "Bangladesh",  "flag": "🇧🇩"},
    "PL": {"name_ko": "폴란드",     "name_en": "Poland",      "flag": "🇵🇱"},
    "DE": {"name_ko": "독일",       "name_en": "Germany",     "flag": "🇩🇪"},
    "FR": {"name_ko": "프랑스",     "name_en": "France",      "flag": "🇫🇷"},
    "KZ": {"name_ko": "카자흐스탄", "name_en": "Kazakhstan",  "flag": "🇰🇿"},
    "UZ": {"name_ko": "우즈베키스탄", "name_en": "Uzbekistan", "flag": "🇺🇿"},
    "AE": {"name_ko": "UAE",        "name_en": "UAE",         "flag": "🇦🇪"},
    "BR": {"name_ko": "브라질",     "name_en": "Brazil",      "flag": "🇧🇷"},
    "MX": {"name_ko": "멕시코",     "name_en": "Mexico",      "flag": "🇲🇽"},
    "AU": {"name_ko": "호주",       "name_en": "Australia",   "flag": "🇦🇺"},
    "CA": {"name_ko": "캐나다",     "name_en": "Canada",      "flag": "🇨🇦"},
}
NON_PRESENCE_CODES = tuple(NON_PRESENCE_COUNTRIES.keys())

# 미진출국 통합 피드 근접중복(의역) 클러스터링 — 같은 국가 내 제목 토큰 Jaccard 유사도가
# 이 값 이상이면 같은 사건으로 보고 대표 1건만 남긴다(export_json._compute_non_presence).
NON_PRESENCE_DEDUP_SIM = 0.5

# 현지 경제 기사가 적은 거점 — 제목에 금융 키워드가 없어도 국가명만 나오면 키워드 필터 통과(관련성은
# LLM 프리필터가 거른다). 12/23 'Myanmar Garment Factory Shuts'·'Laos Commissions Nam Ngum 3 Hydropower'가 탈락.
THIN_FILTER_COUNTRIES = ("MM", "LA")

# 국가 피드 노출 제어 (2026-09-17, 피드백 후속 — 인도 UPI·미국 Fed 류 스토리 홍수 방지)
COUNTRY_MAX_ARTICLES   = 8      # 국가당 노출 최대 기사 수(스토리 dedup 후 상한)
COUNTRY_STORY_DEDUP_SIM = 0.38  # 같은 스토리 근접중복 병합 임계(제목+요약 토큰 겹침, 0~1)
SOCIETY_ACTIVE_FLOOR = 45   # 사회뉴스 전용 노출 floor(export 국가탭 예외 경로·번역 대상 공용)
DEDUP_MIN_OVERLAP = 0.25   # [9/28 제목 전용 전환 후 재측정 필요: python3 eval/eval_dedup_guard.py] AI 중복판정 오묶음 가드: 묶인 기사끼리 제목+요약 토큰 겹침 계수가 이 미만이면 같은 사건으로 잇지 않는다(llm_dedup.split_by_overlap). 라벨 70쌍 평가(eval/eval_dedup_guard.py): 0.25=오묶음 20/31 제거·진짜 중복 37/39 유지, 0.30부터 진짜 중복이 급감(30/39)
DEDUP_PAIR_MIN_OVERLAP = 0.08  # LLM이 SAME인 제목쌍의 최소 겹침. 공통 고유 주체도 반드시 있어야 함
DEDUP_CANDIDATE_OVERLAP = 0.08  # LLM에 보낼 후보쌍 최소 겹침(최종 병합 가드보다 넓게 잡아 recall 확보)
DEDUP_MAX_NEIGHBORS = 6         # 2026-10-15: 2는 고볼륨 단일 이벤트 날(예: 싱가포르 MAS 통화정책
                                 # 발표 40여 건)에 같은 사건이 5개 이상 섬으로 쪼개지는 원인이었다
                                 # (NEAR_DUP_IN_TAB). 6으로 올려 실측 15건 통합 확인(기존 최대
                                 # 4~7건씩 쪼개지던 게 1개 그룹으로). LLM 비용은 fast(Haiku)
                                 # 모델이라 영향 작고, 가드(DEDUP_MIN_OVERLAP)는 그대로라 오탐
                                 # 방지력은 유지(eval/eval_dedup_guard.py 라벨 70쌍 회귀 불변).
DEDUP_PAIRS_PER_REQUEST = 20    # Haiku가 뒤쪽 pair 판정을 생략하지 않는 크기(라벨 회귀평가 기준)


def is_presence(cc: str) -> bool:
    """KB 진출국이면 True. 14개 미진출국 화이트리스트에 없는 코드는 전부 True
    (GLOBAL 등 기존 코드의 동작을 바꾸지 않기 위한 안전한 기본값)."""
    return cc not in NON_PRESENCE_COUNTRIES
