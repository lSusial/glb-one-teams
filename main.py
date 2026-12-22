"""
glb-one-teams 파이프라인 CLI

수집(AI 없음):
  python main.py init              # DB 초기화 + sources.yaml 동기화
  python main.py fetch             # 피드 수집
  python main.py filter            # 키워드 필터 + 중복 탐지
  python main.py filter --refilter # 전체 기사 재필터링
  python main.py dedup             # 중복 탐지만 별도 실행
  python main.py run               # fetch → filter → dedup 한 번에
  python main.py report            # 매체 가용성 리포트
  python main.py indicators        # 국가별 거시지표(환율·주가지수) 수집
  python main.py list [--limit N]  # 최근 수집 기사 출력

AI 레이어(별도 — ANTHROPIC_API_KEY 필요, 미설정 시 즉시 안내 후 중단):
  python main.py prefilter [--days N]  # LLM 1차 관문 (keep/drop)
  python main.py rank [--days N]       # AI 분석[영어] (score/summary_en/topics/kb_implication_en)
  python main.py translate [--days N]  # 영어 기준본 → 한국어 번역 (표시분만, 저비용)
  python main.py brief                 # 국가별 브리핑 생성
  python main.py highlights            # 오늘의 글로벌 핵심 생성(전 거점 횡단)
  python main.py ai [--days N]         # prefilter → rank → translate → brief → highlights 한 번에
  python main.py dedup-repair [--apply]  # 저장된 AI 중복그룹 소급 보정(오묶음 해제·대표 재선출). 기본 dry-run
  python main.py export            # DB → data/export/countries.json (ACTIVE)
  python main.py export --passed   # AI 없이 필터 통과 기사로 export (Phase 1)
  python main.py admin             # 관리자 페이지 생성 (data/export/admin.html)

발송:
  python main.py broadcast                   # 최신 daily 브리핑 전 거점 Telegram 발송
  python main.py broadcast --dry-run         # 실제 발송 없이 메시지 미리보기
  python main.py broadcast --date 2026-08-06 # 특정 날짜
  python main.py broadcast --cc JP           # 특정 거점만
  python main.py broadcast --type weekly     # 주간 브리핑
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from pathlib import Path


def _load_dotenv(path: Path = Path(__file__).parent / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()

import check_stats
import collector
import config
import db
import keyword_filter

REPORT_PATH = config.REPORT_PATH


# ---------------------------------------------------------------------------
# 수집 단계
# ---------------------------------------------------------------------------
def cmd_init(_args):
    conn = collector.init_db(config.DB_PATH, config.SCHEMA)
    collector.sync_sources(conn, config.SOURCES)
    n_sources = conn.execute("SELECT COUNT(*) AS c FROM media_sources").fetchone()["c"]
    n_feeds   = conn.execute("SELECT COUNT(*) AS c FROM media_source_feeds").fetchone()["c"]
    print(f"[init] db={config.DB_PATH}  sources={n_sources}  feeds={n_feeds}")


def _rate_limit_summary(conn) -> str:
    """직전 run 종료 시점의 media_source_feeds.last_status 기준 429/503 최종실패 건수."""
    row = conn.execute(
        """SELECT
               SUM(CASE WHEN last_status = 429 THEN 1 ELSE 0 END) AS n429,
               SUM(CASE WHEN last_status = 503 THEN 1 ELSE 0 END) AS n503
           FROM media_source_feeds WHERE is_active = 1"""
    ).fetchone()
    n429, n503 = row["n429"] or 0, row["n503"] or 0
    if not n429 and not n503:
        return "rate-limit 최종실패=0"
    return f"rate-limit 최종실패: 429={n429} 503={n503}"


def cmd_fetch(_args):
    if not config.DB_PATH.exists():
        print("DB가 없습니다. 먼저 `python main.py init` 실행하세요.", file=sys.stderr)
        sys.exit(1)
    conn = db.open_conn()
    collector.sync_sources(conn, config.SOURCES)
    run_id = collector.run_fetch_all(conn)
    run = conn.execute("SELECT * FROM fetch_runs WHERE run_id = ?", (run_id,)).fetchone()
    print(f"[fetch] run_id={run_id}  feeds={run['feeds_total']} "
          f"(ok={run['feeds_ok']} fail={run['feeds_failed']})  "
          f"new={run['new_articles']} dup={run['dup_articles']}  "
          f"[{_rate_limit_summary(conn)}]")


def cmd_filter(args):
    conn = db.open_conn()
    stats = keyword_filter.run_keyword_filter(conn, refilter_all=getattr(args, "refilter", False))
    t = stats["total"]
    if t == 0:
        print("[filter] 처리할 기사 없음")
        return
    p, r = stats["passed"], stats["rejected"]
    print(f"[filter] 처리={t:,}  통과={p:,}({p/t*100:.1f}%)  거부={r:,}({r/t*100:.1f}%)")


def cmd_dedup(args):
    conn = db.open_conn()
    keyword_filter.ensure_dedup_column(conn)
    stats = keyword_filter.run_dedup(conn, recheck=getattr(args, "recheck", False))
    c, d = stats["checked"], stats["duplicates"]
    if c == 0:
        print("[dedup] 처리할 기사 없음")
        return
    print(f"[dedup] 검사={c:,}  중복표시={d:,}({d/c*100:.1f}%)")


def cmd_korean_fi(args):
    conn = db.open_conn()
    stats = keyword_filter.run_korean_fi_tag(conn, recheck=getattr(args, "recheck", False))
    c, t = stats["checked"], stats["tagged"]
    if c == 0:
        print("[korean-fi] 처리할 기사 없음")
        return
    print(f"[korean-fi] 검사={c:,}  태깅={t:,}({t/c*100:.1f}%)")


def cmd_personnel(args):
    conn = db.open_conn()
    stats = keyword_filter.run_personnel_tag(conn, recheck=getattr(args, "recheck", False))
    c, t = stats["checked"], stats["tagged"]
    if c == 0:
        print("[personnel] 처리할 기사 없음")
        return
    print(f"[personnel] 검사={c:,}  태깅={t:,}({t/c*100:.1f}%)")


def cmd_backfill_country(args):
    import keyword_filter
    conn = db.open_conn()
    s = keyword_filter.backfill_primary_country(conn, recheck=getattr(args, "recheck", False))
    print(f"[backfill-country] 대상={s['total']}  채움={s['filled']}")


def cmd_geo_guard(args):
    import category_guard
    conn = db.open_conn()
    s = category_guard.fix_ungrounded_geo(conn, days=getattr(args, "days", None))
    print(f"[geo-guard] 검사={s['checked']}  보정={s['fixed']}")


def cmd_run(_args):
    """fetch → filter → dedup → 한국계 금융기관·인사동향 태깅 순서 실행 (수집 전용, AI 없음)."""
    print("=" * 50)
    print("[run] 수집 파이프라인 시작")
    print("=" * 50)

    conn = collector.init_db(config.DB_PATH, config.SCHEMA) if not config.DB_PATH.exists() else db.open_conn()
    collector.sync_sources(conn, config.SOURCES)

    print("\n▶ [1/5] 피드 수집...")
    run_id = collector.run_fetch_all(conn)
    run = conn.execute("SELECT * FROM fetch_runs WHERE run_id = ?", (run_id,)).fetchone()
    print(f"   feeds={run['feeds_total']} (ok={run['feeds_ok']} fail={run['feeds_failed']})  "
          f"new={run['new_articles']} dup={run['dup_articles']}  [{_rate_limit_summary(conn)}]")

    conn = db.open_conn()

    print("\n▶ [2/5] 키워드 필터...")
    stats = keyword_filter.run_keyword_filter(conn)
    if stats["total"] > 0:
        print(f"   처리={stats['total']:,}  통과={stats['passed']:,}  거부={stats['rejected']:,}")
    else:
        print("   처리할 기사 없음")

    print("\n▶ [3/5] 중복 제거...")
    keyword_filter.ensure_dedup_column(conn)
    stats = keyword_filter.run_dedup(conn)
    if stats["checked"] > 0:
        print(f"   검사={stats['checked']:,}  중복={stats['duplicates']:,}")
    else:
        print("   처리할 기사 없음")

    print("\n▶ [4/5] 한국계 금융기관 태깅...")
    stats = keyword_filter.run_korean_fi_tag(conn)
    if stats["checked"] > 0:
        print(f"   검사={stats['checked']:,}  태깅={stats['tagged']:,}")
    else:
        print("   처리할 기사 없음")

    print("\n▶ [5/5] 인사동향 태깅...")
    stats = keyword_filter.run_personnel_tag(conn)
    if stats["checked"] > 0:
        print(f"   검사={stats['checked']:,}  태깅={stats['tagged']:,}")
    else:
        print("   처리할 기사 없음")

    print("\n" + "=" * 50)
    print("[run] 완료")
    print("=" * 50)


def cmd_report(_args):
    conn = db.open_conn()
    REPORT_PATH.write_text(collector.build_availability_report(conn), encoding="utf-8")
    print(f"[report] wrote {REPORT_PATH}")


def cmd_quality(args):
    import quality_report
    conn = db.open_conn()
    report = quality_report.build_report(conn, days=args.days, export_dir=config.EXPORT_DIR)
    paths = quality_report.write_report(report)
    print(quality_report.to_markdown(report))
    print(f"[quality] JSON={paths['json']}  Markdown={paths['markdown']}")
    try:   # 화면 품질 지표를 날짜별로 쌓는다(배포 때마다 자동, 실패해도 배포는 계속)
        import quality_kpi
        snap = report.get("export_snapshot_date") or report.get("snapshot_date")
        dates = sorted(d.name for d in (config.EXPORT_DIR / "archive").iterdir() if d.is_dir() and d.name[:2] == "20")
        if dates:
            hist = quality_kpi.record(conn, [snap if snap in dates else dates[-1]])
            print(quality_kpi.table(hist, last=7))
    except Exception as e:  # noqa: BLE001
        print(f"[kpi] 기록 실패(무시): {e!r}")
    if args.strict and any(a["severity"] == "critical" for a in report["alerts"]):
        raise SystemExit(1)


def cmd_indicators(_args):
    import indicators
    conn = db.open_conn()
    s = indicators.fetch_indicators(conn)
    print(f"[indicators] 환율={s['fx']}  지수={s['index']}(스킵={s['index_skipped']})"
          f"  정책금리={s['policy_rate']}  국채금리={s['bond10y']}(스킵={s['bond10y_skipped']})")



def cmd_indicators_history(_args):
    import indicators
    conn = db.open_conn()
    s = indicators.fetch_history(conn)
    print(f"[indicators-history] 지수={s['index']}  국채={s['bond10y']}  환율={s['fx']}  스킵={s['skipped']}")

def cmd_list(args):
    conn = db.open_conn()
    rows = conn.execute("""
        SELECT m.media_name, a.title, a.published_at, a.filter_decision
        FROM articles_raw a JOIN media_sources m ON m.source_id = a.source_id
        ORDER BY a.fetched_at DESC LIMIT ?
    """, (args.limit,)).fetchall()
    for r in rows:
        print(f"[{r['filter_decision']:8s}] [{r['media_name']}] {r['published_at'] or '-'}  {r['title'][:70]}")


# ---------------------------------------------------------------------------
# AI 단계 (지연 임포트 — anthropic 미설치 환경에서도 수집 명령은 동작)
# ---------------------------------------------------------------------------
def _ai_guard(fn, label):
    """AI 명령 공통 래퍼 — 키/패키지 누락을 친절히 안내."""
    try:
        return fn()
    except RuntimeError as e:
        print(f"[{label}] 중단: {e}", file=sys.stderr)
        sys.exit(2)


def _batch_flag(args):
    """--sync 지정 시 False(동기), 아니면 None(config 기본=배치·50%할인)."""
    return False if getattr(args, "sync", False) else None


def cmd_prefilter(args):
    import llm_prefilter
    conn = db.open_conn()
    ub = _batch_flag(args)
    s = _ai_guard(lambda: llm_prefilter.run_prefilter(conn, days=getattr(args, "days", None), use_batch=ub), "prefilter")
    print(f"[prefilter] 처리={s['total']}  keep={s['keep']}  drop={s['drop']}")


def cmd_resolve_links(args):
    import fulltext
    conn = db.open_conn()
    s = _ai_guard(lambda: fulltext.resolve_display_links(conn, days=getattr(args, "days", None)),
                  "resolve-links")
    print(f"[resolve-links] 대상={s['total']}  해소={s['resolved']}")


def cmd_fulltext(args):
    import fulltext
    conn = db.open_conn()
    since = getattr(args, "since", None)
    if since:
        # 지난 기간 재추출(재채점 없음) — 본문 확보율 개선 효과를 과거 데이터로 측정할 때(2026-12-21)
        until = getattr(args, "until", None) or "9999-12-31"
        ids = [r[0] for r in conn.execute(
            """SELECT article_id FROM articles_raw
               WHERE duplicate_of IS NULL AND ai_score >= ? AND TRIM(COALESCE(full_text, '')) = ''
                 AND substr(published_at, 1, 10) BETWEEN ? AND ?""",
            (getattr(args, "min_score", None) or config.AI_SCORE_ACTIVE_THRESHOLD, since, until))]
        s = _ai_guard(lambda: fulltext.run_fulltext(conn, article_ids=ids, limit=max(len(ids), 1),
                                                    balance_countries=True), "fulltext")
        print(f"[fulltext] 기간 {since}~{until} 본문 없는 대표 {len(ids)}건 → 대상={s['total']}  "
              f"본문={s['extracted']}  URL해소={s['resolved']}  실패={s['failed']}  "
              f"건너뜀(성공0 호스트)={s['skipped_dead_host']}  사유={s['failure_reasons']}")
        return
    s = _ai_guard(lambda: fulltext.run_fulltext(conn, days=getattr(args, "days", None)), "fulltext")
    print(f"[fulltext] 대상={s['total']}  본문={s['extracted']}  URL해소={s['resolved']}  실패={s['failed']}")


def cmd_kpi(args):
    import quality_kpi
    conn = db.open_conn()
    archive = config.EXPORT_DIR / "archive"
    dates = sorted(d.name for d in archive.iterdir() if d.is_dir() and d.name[:2] == "20")
    since = getattr(args, "since", None)
    snaps = [d for d in dates if d >= since] if since else dates[-1:]
    hist = quality_kpi.record(conn, snaps)
    print(quality_kpi.table(hist, last=getattr(args, "last", None) or 14))
    print(f"[kpi] 기록 {len(snaps)}일 → {quality_kpi.HISTORY}")


def cmd_rank(args):
    import llm_ranker
    conn = db.open_conn()
    ub = _batch_flag(args)
    rd = getattr(args, "redo_days", None)
    s = _ai_guard(lambda: llm_ranker.run_rank(conn, days=getattr(args, "days", None), redo_days=rd, use_batch=ub), "rank")
    print(f"[rank] 처리={s['ranked']}  실패보존={s.get('failed', 0)}  ACTIVE={s['active']}"
          f"  출처충돌={s.get('source_conflicts', 0)}"
          + (f"  (재랭킹 {rd}일창)" if rd else ""))


def cmd_expand(args):
    import export_json
    import llm_expand
    conn = db.open_conn()
    ub = _batch_flag(args)
    rd = getattr(args, "redo_days", None)
    s = _ai_guard(lambda: llm_expand.run_expand(conn, use_batch=ub, redo_days=rd,
        article_ids=export_json.visible_article_ids(conn)), "expand")
    print(f"[expand] 대상={s['total']}  작성={s['written']}  다출처={s['synthesized']}"
          + (f"  (재생성 {rd}일창)" if rd else ""))


def cmd_translate(args):
    import llm_translate
    conn = db.open_conn()
    ub = _batch_flag(args)
    s = _ai_guard(lambda: llm_translate.run_translate(
        conn, days=getattr(args, "days", None), use_batch=ub,
        article_ids=getattr(args, "article_id", None)), "translate")
    print(f"[translate] 대상={s['total']}  KO채움={s['ko']}  EN채움={s['en']}")


def cmd_brief(args):
    import briefing
    conn = db.open_conn()
    ub = _batch_flag(args)
    s = _ai_guard(
        lambda: briefing.run_briefing(conn, briefing_type=getattr(args, "type", "weekly"),
                                      days=getattr(args, "days", None), use_batch=ub),
        "brief",
    )
    print(f"[brief] 국가={s['countries']}  작성={s['written']}")


def cmd_highlights(_args):
    import briefing
    conn = db.open_conn()
    s = _ai_guard(lambda: briefing.generate_daily_highlights(conn), "highlights")
    print(f"[highlights] 작성={s['written']}")


def cmd_tab_dedup(_args):
    import llm_dedup
    conn = db.open_conn()
    s = _ai_guard(lambda: llm_dedup.merge_tab_duplicates(conn), "tab-dedup")
    print(f"[tab-dedup] 접음={s['merged']}건")


def cmd_quiz(_args):
    import briefing
    conn = db.open_conn()
    s = _ai_guard(lambda: briefing.generate_daily_quiz(conn), "quiz")
    print(f"[quiz] 작성={s['written']}")


def cmd_ai_dedup(args):
    """AI 근접중복 판정 — 같은 사건 다른 표현을 묶어 duplicate_of 마킹."""
    import llm_dedup
    conn = db.open_conn()
    s = _ai_guard(lambda: llm_dedup.run_dedup(conn, days=getattr(args, "days", 3),
                                              use_batch=_batch_flag(args)), "ai-dedup")
    print(f"[ai-dedup] 국가={s['countries']} 검사={s['reviewed']} "
          f"실패보존={s['failed']} 중복마킹={s['marked']}건 가드해제={s.get('released', 0)}건")


def cmd_dedup_repair(args):
    """저장된 AI 그룹 소급 보정 — 겹침 가드로 오묶음을 풀고 대표를 새 규칙으로 재선출(LLM 비용 0).
    기본은 dry-run(DB 무변경). --apply 면 DB를 백업(data/backups)한 뒤 반영한다."""
    import sqlite3
    from datetime import datetime
    import llm_dedup
    conn = db.open_conn()
    llm_dedup.ensure_columns(conn)
    if args.apply:
        dst = config.DATA_DIR / "backups" / f"news.db.pre-dedup-repair-{datetime.now():%Y%m%d_%H%M%S}"
        dst.parent.mkdir(exist_ok=True)
        bk = sqlite3.connect(dst)
        conn.backup(bk)
        ok = bk.execute("PRAGMA quick_check").fetchone()[0]
        bk.close()
        if ok != "ok":
            raise SystemExit(f"[dedup-repair] 백업 검증 실패({ok}) — 중단. DB는 변경되지 않았다.")
        print(f"[dedup-repair] 백업 완료 → {dst}")
    s = llm_dedup.repair_existing(conn, threshold=args.threshold, apply=args.apply,
                                  days=args.days, rep_ids=args.rep_id)
    print(f"[dedup-repair] {'적용' if args.apply else 'dry-run(DB 무변경)'} — 그룹={s['groups']} "
          f"자식={s['children']} 그룹에서 풀림={s['released']} 대표교체/분리={s['rep_changed']} "
          f"키워드중복 이동={s['keyword_repointed']}")
    for line in s["rep_change_examples"][:8]:
        print("   ", line)
    for line in s["released_examples"][:8]:
        print("    풀림:", line)
    if not args.apply:
        suffix = ("".join(f" --rep-id {x}" for x in args.rep_id) if args.rep_id
                  else f" --days {args.days}" if args.days else "")
        print(f"[dedup-repair] 반영하려면: python3 main.py dedup-repair --apply{suffix}  (백업 후 적용)")


def _expanded_ai_days(conn, requested_days: int | None) -> int | None:
    """고정 처리창 밖에 막 진입한 미처리 후보가 있으면 제한적으로 창을 넓힌다."""
    if not requested_days:
        return requested_days
    row = conn.execute(
        """SELECT MAX(substr(published_at,1,10)) newest,
                  MIN(CASE WHEN filter_decision='passed' AND duplicate_of IS NULL
                                AND (llm_prefilter IS NULL OR (llm_prefilter='keep' AND ai_score IS NULL))
                           THEN substr(published_at,1,10) END) oldest_pending
           FROM articles_raw"""
    ).fetchone()
    if not row or not row["newest"] or not row["oldest_pending"]:
        return requested_days
    try:
        from datetime import date
        age = (date.fromisoformat(row["newest"]) - date.fromisoformat(row["oldest_pending"])).days
    except (TypeError, ValueError):
        return requested_days
    return max(requested_days, min(max(age, 0), config.AI_BACKLOG_MAX_DAYS))


def _recover_display_fulltext(conn, use_batch):
    """링크 해소 후 실제 노출 기사와 검증된 출처만 한도 내에서 본문 보강한다."""
    import export_json
    import fulltext
    import llm_ranker

    visible = sorted(export_json.visible_article_ids(conn))
    candidates, parent_by_id = [], {}
    for aid in visible:
        row = conn.execute(
            f"""SELECT a.full_text, {db.publisher_expr()} AS media_name
                FROM articles_raw a JOIN media_sources m ON m.source_id=a.source_id
                WHERE a.article_id=? AND a.duplicate_of IS NULL""", (aid,),
        ).fetchone()
        if row is None or (row["full_text"] or "").strip():
            continue
        candidates.append(aid)
        parent_by_id[aid] = aid
        for source in llm_ranker._cluster_sources(conn, aid, row["media_name"]):
            if not (source["full_text"] or "").strip():
                candidates.append(source["article_id"])
                parent_by_id[source["article_id"]] = aid
    recovered = fulltext.run_fulltext(
        conn, article_ids=candidates, limit=config.DISPLAY_FULLTEXT_LIMIT,
        balance_countries=True, direct_only=True,
    )
    rerank_ids = sorted({parent_by_id[aid] for aid in recovered["extracted_ids"]})
    reranked = (llm_ranker.run_rank(conn, article_ids=rerank_ids, use_batch=use_batch)
                if rerank_ids else {"ranked": 0, "failed": 0})
    print(f"   노출={len(visible)} 본문={recovered['extracted']} "
          f"재분석={reranked['ranked']} 실패보존={reranked.get('failed', 0)} "
          f"추출실패={recovered['failure_reasons']}")
    return recovered


def cmd_ai(args):
    """prefilter → fulltext/rank → 상위 후보 재분석 → dedup → 후속 생성 순서 실행."""
    import briefing
    import export_json
    import category_guard
    import llm_prefilter
    import llm_ranker
    import llm_expand
    import llm_translate
    import llm_dedup
    import fulltext
    conn = db.open_conn()
    days = _expanded_ai_days(conn, getattr(args, "days", None))
    requested_days = getattr(args, "days", None)
    if requested_days and days != requested_days:
        print(f"▶ 미처리 백로그 감지: AI 처리창 {requested_days}일 → {days}일 자동 확대")
    ub = _batch_flag(args)
    print("▶ [1/8] LLM 프리필터...")
    s1 = _ai_guard(lambda: llm_prefilter.run_prefilter(conn, days=days, use_batch=ub), "ai")
    print(f"   keep={s1['keep']} drop={s1['drop']}")
    rescue = llm_prefilter.rescue_sparse_countries(conn, days=days)
    print(f"   얇은 국가 재검토={rescue['rescued']}건 ({rescue['countries']}개국)")
    print("▶ [2/8] 본문 추출(keep 원문)...")
    sf = _ai_guard(lambda: fulltext.run_fulltext(conn, days=days, unscored_only=True), "ai")
    print(f"   본문={sf['extracted']} URL해소={sf['resolved']} 실패={sf['failed']}")
    print("▶ [3/8] AI 분석[영어]...")
    s2 = _ai_guard(lambda: llm_ranker.run_rank(conn, days=days, use_batch=ub), "ai")
    print(f"   ranked={s2['ranked']} 실패보존={s2.get('failed', 0)} ACTIVE={s2['active']} "
          f"출처충돌={s2.get('source_conflicts', 0)}")
    print("▶ 상위 후보 본문 추가 확보·재분석...")
    sp = _ai_guard(
        lambda: fulltext.run_fulltext(
            conn, days=requested_days, limit=config.PRIORITY_FULLTEXT_LIMIT,   # 넓어진 창의 지난 기사에 한도를 쓰지 않는다
            min_score=config.PRIORITY_FULLTEXT_MIN_SCORE, balance_countries=True,
        ),
        "ai",
    )
    rerank_ids = sp.get("extracted_ids", [])
    sr = (_ai_guard(lambda: llm_ranker.run_rank(
        conn, article_ids=rerank_ids, use_batch=ub,
    ), "ai") if rerank_ids else {"ranked": 0, "failed": 0})
    print(f"   본문={sp['extracted']} 재분석={sr['ranked']} 실패보존={sr.get('failed', 0)}")
    print("▶ AI 근접중복 판정(노출 후보 → duplicate_of)...")
    sd = _ai_guard(lambda: llm_dedup.run_dedup(conn, days=days, use_batch=ub), "ai")
    print(f"   중복마킹={sd['marked']}건 (국가 {sd['countries']}, "
          f"검사={sd['reviewed']}, 실패보존={sd['failed']}, 가드해제={sd.get('released', 0)})")
    reps = llm_dedup.refresh_representatives(conn, days=days or 7, apply=True)
    print(f"   기존 그룹 대표 교체={reps['rep_changed']}건")
    print("▶ 노출 기사 원문 링크 해소(Google News → 원문, 점수순·순차)...")
    sl = _ai_guard(lambda: fulltext.resolve_display_links(conn, days=days), "ai")
    print(f"   대상={sl['total']} 해소={sl['resolved']}")
    print("▶ 링크 해소 후 노출 기사·관련 출처 본문 보강...")
    _ai_guard(lambda: _recover_display_fulltext(conn, use_batch=ub), "ai")
    # 마지막 재분석으로 점수·제목이 바뀌었으므로, 후속 생성 대상 선택 전에 대표를 다시 고른다.
    reps = llm_dedup.refresh_representatives(conn, days=days or 7, apply=True)
    print(f"   본문 보강 후 그룹 대표 교체={reps['rep_changed']}건")
    print("▶ 국가 탭 같은 사건 카드 접기...")
    std = _ai_guard(lambda: llm_dedup.merge_tab_duplicates(conn), "ai")
    print(f"   접음={std['merged']}건")
    print("▶ [4/8] 모달 긴 요약(노출 기사만)...")
    se = _ai_guard(lambda: llm_expand.run_expand(conn, use_batch=ub,
        article_ids=export_json.visible_article_ids(conn)), "ai")
    print(f"   대상={se['total']} 작성={se['written']} 다출처={se['synthesized']}")
    print("▶ 지정학(GEO) 과다분류 보정...")
    sg = _ai_guard(lambda: category_guard.fix_ungrounded_geo(conn, days=days), "ai")
    print(f"   검사={sg['checked']} 보정={sg['fixed']}")
    print("▶ [5/8] 한국어 번역(표시분)...")
    st = _ai_guard(lambda: llm_translate.run_translate(conn, days=days, use_batch=ub), "ai")
    print(f"   KO채움={st['ko']} EN채움={st['en']}")
    print("▶ [6/8] 국가 일일 브리핑(현지언론 상단, 전일+당일)...")
    # 백로그 복구창과 화면의 일일 브리핑 기간(전일+당일)은 독립적이다.
    s3 = _ai_guard(lambda: briefing.run_briefing(conn, briefing_type="daily", days=1, use_batch=ub), "ai")
    print(f"   written={s3['written']}")
    print("▶ [7/8] 오늘의 글로벌 핵심...")
    s4 = _ai_guard(lambda: briefing.generate_daily_highlights(conn), "ai")
    print(f"   written={s4['written']}")
    print("▶ [8/8] 탑이슈 퀴즈...")
    s5 = _ai_guard(lambda: briefing.generate_daily_quiz(conn), "ai")
    print(f"   written={s5['written']}")


def cmd_repair_blocked(args):
    import amount_repair
    hold = json.loads(Path(args.hold).read_text(encoding="utf-8"))
    conn = db.open_conn()
    for line in amount_repair.repair(conn, hold):
        print("  " + line)


def cmd_export(args):
    import export_json
    conn = db.open_conn()
    if getattr(args, "hold", None):
        hold = json.loads(Path(args.hold).read_text(encoding="utf-8"))
        export_json.apply_hold(conn, hold)
        print(f"[export] 보류 적용 — 기사 {len(hold.get('links') or {})}건, 브리핑 {len(hold.get('briefs') or [])}건")
    active_only = not getattr(args, "passed", False)
    s = export_json.export_countries(conn, active_only=active_only)
    mode = "ACTIVE(ai_score≥임계)" if active_only else "passed(AI 없음)"
    print(f"[export] mode={mode}  countries={s['countries']}  articles={s['articles']}  → {s['path']}")
    p = export_json.export_pulse(conn)
    print(f"[export] pulse categories={p['categories']}  → {p['path']}")
    w = export_json.export_weekly(conn)
    print(f"[export] weekly 국가={w['countries']}  → {w['path']}")
    t = export_json.export_topics(conn)
    print(f"[export] topics categories={t['categories']}  → {t['path']}")
    m = export_json.export_markets(conn)
    print(f"[export] markets 국가={m['countries']}  지표={m['indicators']}  → {m['path']}")

    # 기사 상세 모달(공용 컴포넌트) — 템플릿 주입 대상이 아닌 순수 정적 JS라
    # _inject_html이 안 건드림. brief/countries/topics.html이 참조하므로
    # export 때마다 그대로 복사해 배포 산출물과 항상 동기화(수동 복사 방치 방지).
    shared_js = config.ROOT / "web" / "shared-modal.js"
    if shared_js.exists():
        shutil.copy2(shared_js, config.EXPORT_DIR / "shared-modal.js")
        print(f"[export] shared-modal.js 복사 → {config.EXPORT_DIR / 'shared-modal.js'}")

    # 리디자인 공용 CSS/스프라이트(2026-09) — shared-modal.js와 동일 패턴으로 복사.
    # intro.html : 첫 진입 인트로 연출(자기완결, 데이터 주입 없음).
    # index.html : 진입 게이트(/ → intro.html). 둘 다 템플릿이 아니라 정적 파일이라
    #              _inject_html 대상이 아니고 여기서 그대로 복사한다.
    for name in ("shared-tokens.css", "shared-sprite.js", "intro.html", "intro.mp4", "index.html", "links.html", "shared-glossary.js", "shared-datenav.js"):
        src = config.ROOT / "web" / name
        if src.exists():
            shutil.copy2(src, config.EXPORT_DIR / name)
            print(f"[export] {name} 복사 → {config.EXPORT_DIR / name}")


def cmd_admin(_args):
    import admin_export
    conn = db.open_conn()
    r = admin_export.export_admin(conn)
    print(f"[admin] articles={r['articles']}  sources={r['sources']}  → {r['html'] or r['json']}")


def cmd_eval(args):
    import subprocess
    cmd = [sys.executable, "eval/run_eval.py", "--mode", args.mode]
    if args.sync:
        cmd.append("--sync")
    if args.threshold != 55:
        cmd += ["--threshold", str(args.threshold)]
    if args.eval_file:
        cmd += ["--eval-file", args.eval_file]
    if args.rubric != "both":
        cmd += ["--rubric", args.rubric]
    subprocess.run(cmd, check=True)


def cmd_broadcast(args):
    import broadcaster
    conn = db.open_conn()
    r = broadcaster.run_broadcast(
        conn,
        briefing_date=getattr(args, "date", None),
        briefing_type=getattr(args, "type", "daily"),
        cc_filter=getattr(args, "cc", None),
        dry_run=getattr(args, "dry_run", False),
    )
    print(f"[broadcast] date={r['date']}  sent={r['sent']}  skipped={r['skipped']}  failed={r['failed']}")


# ---------------------------------------------------------------------------
def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-5s %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )
    p = argparse.ArgumentParser(description="glb-one-teams 파이프라인")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init",   help="DB 초기화 및 sources.yaml 동기화")
    sub.add_parser("fetch",  help="전체 활성 피드 1회 수집")
    sub.add_parser("report", help="매체 가용성 리포트 생성")
    qlt = sub.add_parser("quality", help="최신 데이터 품질·국가·소스 수율 리포트(무료)")
    qlt.add_argument("--days", type=int, default=1, help="최신 게시일 기준 과거 N일 추가 포함(기본 1=전일+당일)")
    qlt.add_argument("--strict", action="store_true", help="critical 경보가 있으면 종료코드 1")
    sub.add_parser("run",    help="fetch → filter → dedup 순서 실행")
    sub.add_parser("indicators", help="국가별 거시지표(환율·주가지수) 수집")
    sub.add_parser("indicators-history", help="지표 6개월 주간 추세(스파크라인용) 수집 — 맥북에서 실행")

    flt = sub.add_parser("filter", help="키워드 필터 실행")
    flt.add_argument("--refilter", action="store_true", help="전체 기사 재처리")

    ded = sub.add_parser("dedup", help="중복 기사 탐지")
    ded.add_argument("--recheck", action="store_true", help="전체 재탐지")

    kfi = sub.add_parser("korean-fi", help="한국계 금융기관(신한·하나 등) 언급 태깅")
    kfi.add_argument("--recheck", action="store_true", help="전체 재태깅")

    pers = sub.add_parser("personnel", help="금융기관·중앙은행 인사동향(리더십 교체) 언급 태깅")
    pers.add_argument("--recheck", action="store_true", help="전체 재태깅")
    geog = sub.add_parser("geo-guard", help="지정학(GEO) 과다분류 보정(신호 없으면 토픽에서 제거)")
    geog.add_argument("--days", type=int, help="최근 N일 게시분만(기본 전체)")

    bfc = sub.add_parser("backfill-country", help="기존기사 primary_country 보수적 키워드 폴백(무료, LLM 없음)")
    bfc.add_argument("--recheck", action="store_true", help="전체 재계산")

    lst = sub.add_parser("list", help="최근 수집 기사 출력")
    lst.add_argument("--limit", type=int, default=20)

    # AI 단계 (--sync: 배치 대신 동기 호출. 기본은 Message Batches, 토큰 50% 할인)
    _SYNC_HELP = "배치 대신 동기 호출(즉시 결과·디버깅용, 할인 없음)"
    pre = sub.add_parser("prefilter", help="LLM 1차 관문 (keep/drop)")
    pre.add_argument("--days", type=int, help="최근 N일 게시 기사만 처리")
    pre.add_argument("--sync", action="store_true", help=_SYNC_HELP)
    ftx = sub.add_parser("fulltext", help="keep 기사 원문 본문 추출 (rank 품질↑, 무료)")
    ftx.add_argument("--days", type=int, help="최근 N일 게시 기사만 처리")
    ftx.add_argument("--since", help="이 날짜(YYYY-MM-DD) 이후 게시된 ACTIVE 대표 중 본문 없는 기사 재추출(재채점 없음)")
    ftx.add_argument("--until", help="--since와 함께: 이 날짜까지")
    ftx.add_argument("--min-score", type=int, dest="min_score", help="--since와 함께: 최소 점수(기본 ACTIVE 임계)")
    kpi = sub.add_parser("kpi", help="화면 품질 지표 기록·표(아카이브 기반, 무료)")
    kpi.add_argument("--from", dest="since", help="이 날짜 이후 아카이브 전부 소급 기록(기본: 최신 1일)")
    kpi.add_argument("--last", type=int, help="표에 보여 줄 최근 일수(기본 14)")
    rsl = sub.add_parser("resolve-links", help="채점된 기사 중 Google News 링크를 원문 URL로 해소(점수순·순차, 맥북)")
    rsl.add_argument("--days", type=int, help="최근 N일 게시 기사만 처리")
    rnk = sub.add_parser("rank",      help="AI 분석[영어] (score/summary_en/topics/kb_implication_en)")
    rnk.add_argument("--days", type=int, help="최근 N일 게시 기사만 처리")
    rnk.add_argument("--redo-days", type=int, dest="redo_days",
                     help="최근 N일 게시분의 노출(ACTIVE) 기사를 다시 채점(카테고리·주제국가 소급용, 비용 추가)")
    rnk.add_argument("--sync", action="store_true", help=_SYNC_HELP)
    exp = sub.add_parser("expand", help="모달용 긴 요약(expanded_summary, 노출 기사만·다출처 종합)")
    exp.add_argument("--redo-days", type=int, dest="redo_days",
                     help="최근 N일 게시분은 요약이 이미 있어도 재생성(프롬프트 변경 소급용, 비용 추가)")
    exp.add_argument("--sync", action="store_true", help=_SYNC_HELP)
    trn = sub.add_parser("translate", help="영어 기준본 → 한국어 번역 (표시분, 저비용)")
    trn.add_argument("--days", type=int, help="최근 N일만")
    trn.add_argument("--article-id", type=int, action="append",
                     help="지정한 기사 ID만 번역(여러 번 지정 가능)")
    trn.add_argument("--sync", action="store_true", help=_SYNC_HELP)
    rdd = sub.add_parser("dedup-repair", help="저장된 AI 중복그룹 소급 보정(오묶음 해제·대표 재선출, 기본 dry-run)")
    rdd.add_argument("--apply", action="store_true", help="백업 후 실제 반영")
    rdd.add_argument("--days", type=int, help="최근 N일 게시분이 포함된 그룹만 보정")
    rdd.add_argument("--rep-id", type=int, action="append",
                     help="지정 대표 ID의 그룹만 보정(여러 번 지정 가능, --days보다 우선)")
    rdd.add_argument("--threshold", type=float, help="겹침 가드 임계(기본 config.DEDUP_MIN_OVERLAP)")
    aded = sub.add_parser("ai-dedup", help="AI 근접중복 판정 (같은 사건 다른 표현 묶어 duplicate_of 마킹)")
    aded.add_argument("--days", type=int, default=3, help="최근 N일 노출후보만 (기본 3)")
    aded.add_argument("--sync", action="store_true", help=_SYNC_HELP)
    brf = sub.add_parser("brief", help="국가별 브리핑 생성")
    brf.add_argument("--type", default="weekly", help="브리핑 유형 (weekly|daily). daily=현지언론 상단 전일+당일 종합")
    brf.add_argument("--days", type=int, help="최근 N일 게시분만 (daily 기본 1=전일+당일)")
    brf.add_argument("--sync", action="store_true", help=_SYNC_HELP)
    sub.add_parser("tab-dedup", help="국가 탭에 함께 나가는 같은 사건 카드 접기(국가당 LLM 1콜)")
    sub.add_parser("highlights", help="오늘의 글로벌 핵심 생성(전 거점 횡단, LLM 1콜)")
    sub.add_parser("quiz", help="탑이슈 퀴즈 1문항 생성(daily_highlights 기반, LLM 1콜)")
    aip = sub.add_parser("ai",        help="prefilter → rank → brief → highlights → quiz 일괄")
    aip.add_argument("--days", type=int, help="최근 N일 게시 기사만 처리")
    aip.add_argument("--sync", action="store_true", help=_SYNC_HELP)
    exp = sub.add_parser("export", help="DB → data/export/*.json (UI 데이터)")
    exp.add_argument("--passed", action="store_true",
                     help="AI 점수 없이 필터 통과 기사로 export (Phase 1)")
    exp.add_argument("--hold", metavar="JSON", help="display_audit --hold-out 결과의 기사·브리핑을 빼고 export")
    rpb = sub.add_parser("repair-blocked", help="배포 차단 금액 불일치를 AI로 1회 재보정(display_audit --hold-out JSON)")
    rpb.add_argument("hold", metavar="JSON")
    sub.add_parser("admin",     help="관리자 페이지 데이터 생성 (data/export/admin.html)")

    bcast = sub.add_parser("broadcast", help="브리핑 → Telegram 채널 발송")
    bcast.add_argument("--date", help="발송 날짜 (YYYY-MM-DD). 미지정 시 최신 브리핑 날짜 사용")
    bcast.add_argument("--type", default="daily", help="브리핑 유형 (daily|weekly), 기본 daily")
    bcast.add_argument("--cc",   help="특정 거점만 발송 (예: JP)")
    bcast.add_argument("--dry-run", action="store_true", dest="dry_run", help="실제 발송 없이 메시지 미리보기")

    evl = sub.add_parser("eval", help="eval_set으로 프리필터/랭커 성능 측정")
    evl.add_argument("--mode", choices=["prefilter", "ranker"], default="prefilter",
                     help="평가 모드 (기본: prefilter)")
    evl.add_argument("--sync", action="store_true", help="배치 대신 동기 호출 (디버깅)")
    evl.add_argument("--threshold", type=int, default=55, help="[ranker] ACTIVE 임계값 (기본: 55)")
    evl.add_argument("--eval-file", metavar="PATH", default=None, dest="eval_file",
                     help="eval_set JSONL 경로 (기본: eval/eval_set.jsonl)")
    evl.add_argument("--rubric", choices=["old", "new", "both"], default="both",
                     help="[ranker] 루브릭 선택 (기본: both)")

    args = p.parse_args()
    check_stats.ENABLED = True   # 검증 건수 기록은 CLI 실행에서만(테스트가 data/를 건드리지 않게)
    {
        "init": cmd_init, "fetch": cmd_fetch, "filter": cmd_filter,
        "dedup": cmd_dedup, "korean-fi": cmd_korean_fi, "personnel": cmd_personnel,
        "backfill-country": cmd_backfill_country, "geo-guard": cmd_geo_guard,
        "run": cmd_run, "report": cmd_report, "quality": cmd_quality, "list": cmd_list, "kpi": cmd_kpi,
        "indicators": cmd_indicators, "indicators-history": cmd_indicators_history,
        "prefilter": cmd_prefilter, "fulltext": cmd_fulltext, "resolve-links": cmd_resolve_links, "rank": cmd_rank,
        "expand": cmd_expand, "ai-dedup": cmd_ai_dedup, "dedup-repair": cmd_dedup_repair,
        "translate": cmd_translate, "brief": cmd_brief, "highlights": cmd_highlights, "quiz": cmd_quiz, "tab-dedup": cmd_tab_dedup,
        "ai": cmd_ai, "export": cmd_export, "admin": cmd_admin,
        "broadcast": cmd_broadcast, "eval": cmd_eval, "repair-blocked": cmd_repair_blocked,
    }[args.cmd](args)


if __name__ == "__main__":
    main()
