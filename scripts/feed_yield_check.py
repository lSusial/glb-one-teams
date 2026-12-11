"""새 피드를 sources.yaml에 넣기 전 수율 점검 — DB에 쓰지 않는다.

collector.fetch_feed(실제 수집과 같은 요청·파싱)로 가져와
keyword_filter(실제 관련성 게이트)를 돌린 결과만 출력한다.

사용 (맥북 — Google News는 맥북에서만 열림):
    .venv/bin/python scripts/feed_yield_check.py vi URL [URL ...]
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import collector        # noqa: E402
import keyword_filter   # noqa: E402

lang, urls = sys.argv[1], sys.argv[2:]
since = datetime.now(timezone.utc) - timedelta(days=1)

for url in urls:
    res, rows = collector.fetch_feed(0, 0, url)
    if res.error:
        print(f"✗ {url}\n   {res.error}")
        continue
    recent = [r for r in rows if datetime.fromisoformat(r[5]) >= since]
    passed = [r for r in recent
              if keyword_filter._apply_keyword_filter(r[2], r[4], lang)[0] == "passed"]
    print(f"● {url}\n   수집 {len(rows)} · 최근24h {len(recent)} · 필터통과 {len(passed)}")
    for r in passed[:5]:
        print(f"     - {r[2][:100]}")
