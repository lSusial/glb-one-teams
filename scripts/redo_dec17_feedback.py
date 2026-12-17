"""2026-12-17 파일럿 피드백 반영분을 이미 노출 중인 기사에 소급 적용한다(1회성).

대상(최근 N일 ACTIVE 대표 기사):
  A) 원문에 인도네시아식 금액('Rp 2.354 T', 'Rp464,7 Triliun')이 있는 기사 → 재분석(rank)
  B) 한국어 필드에 번역 안 된 한자('인력资源사회보장부')가 섞인 기사 → 한국어 재생성
두 경우 모두 긴 요약(expanded_summary)을 비워 다음 `main.py expand`가 다시 만들게 한다.

  python scripts/redo_dec17_feedback.py            # 대상만 출력(DB 변경 없음)
  python scripts/redo_dec17_feedback.py --apply    # 재분석 실행 + 한국어·긴 요약 비우기
"""
import argparse
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
import numeric_guard  # noqa: E402
import text_quality  # noqa: E402


def targets(conn, days: int):
    rows = conn.execute(
        """SELECT article_id, title, summary, full_text, title_ko, summary_ko, expanded_summary
           FROM articles_raw
           WHERE ai_score >= ? AND duplicate_of IS NULL AND fetched_at >= datetime('now', ?)""",
        (config.AI_SCORE_ACTIVE_THRESHOLD, f"-{days} days")).fetchall()
    id_amount, hanja = [], []
    for r in rows:
        src = " ".join(r[k] or "" for k in ("title", "summary", "full_text"))
        if numeric_guard.normalize_id_amounts(src) != src:
            id_amount.append(r)
        elif any(text_quality.hanja_leak(r[k]) for k in ("title_ko", "summary_ko", "expanded_summary")):
            hanja.append(r)
    return id_amount, hanja


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    id_amount, hanja = targets(conn, args.days)
    print(f"A) 인도네시아식 금액 재분석 대상 {len(id_amount)}건")
    for r in id_amount:
        print(f"   {r['article_id']}  {r['title'][:90]}")
    print(f"B) 한자 혼입 한국어 재생성 대상 {len(hanja)}건")
    for r in hanja:
        print(f"   {r['article_id']}  {(r['title_ko'] or r['title'])[:90]}")
    if not args.apply:
        print("(--apply 없음 — DB 변경 안 함)")
        return
    import llm_ranker
    ids = [r["article_id"] for r in id_amount]
    if ids:
        print("재분석:", llm_ranker.run_rank(conn, article_ids=ids))
    cur = conn.cursor()
    for r in id_amount:
        cur.execute("UPDATE articles_raw SET expanded_summary=NULL, expanded_summary_en=NULL WHERE article_id=?",
                    (r["article_id"],))
    for r in hanja:
        cur.execute("UPDATE articles_raw SET title_ko=NULL, summary_ko=NULL, expanded_summary=NULL "
                    "WHERE article_id=?", (r["article_id"],))
    conn.commit()
    print(f"긴 요약 비움 {len(id_amount) + len(hanja)}건 · 한국어 비움 {len(hanja)}건 — 이어서 expand·translate 실행")


if __name__ == "__main__":
    main()
