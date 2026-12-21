"""생성 단계 검증 건수를 날짜별로 남긴다(data/quality/checks/<날짜>.json) — quality_kpi가 읽어 지표로 보여 준다.

화면 아카이브에는 '고쳐서 내보낸 것'만 남아 검증이 몇 건을 잡았는지 알 수 없어 따로 기록한다(2026-12-21)."""
from __future__ import annotations

import json
from datetime import date

import config

DIR = config.DATA_DIR / "quality" / "checks"
ENABLED = False   # main.py가 켠다 — 모듈 함수를 직접 부르는 테스트는 기록하지 않는다


def bump(key: str, n: int = 1, day: str | None = None) -> None:
    if not n or not ENABLED:
        return
    try:
        DIR.mkdir(parents=True, exist_ok=True)
        path = DIR / f"{day or date.today().isoformat()}.json"
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        data[key] = int(data.get(key, 0)) + int(n)
        path.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    except (OSError, ValueError):
        pass   # 기록 실패가 파이프라인을 멈추면 안 된다


def load(day: str) -> dict:
    try:
        return json.loads((DIR / f"{day}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
