"""영→한 의미 대조 검증 (2026-12-21).

금액 검증(numeric_guard)은 숫자·단위만 본다. "U.S. trade deficit with South Korea"를
"한국의 대미 무역적자"로 옮긴 주어 반전(12/20·21 홈 1~2번), 결정일 12/18을 "12월 19일"로 쓴 날짜 오류처럼
뜻이 뒤집힌 번역은 어떤 검사도 못 잡았다. 영문 기준본과 한국어를 짝지어 LLM 한 번에 대조하고,
고친 한국어는 금액·외국 문자 검사를 다시 통과할 때만 쓴다.
"""
from __future__ import annotations

import logging

import numeric_guard
import text_quality

log = logging.getLogger("semantic_check")

_SYSTEM = (
    "You are a bilingual news editor checking English→Korean translations for MEANING errors only. "
    "For each numbered pair, compare KO against EN. Flag a pair only if KO states something different from EN: "
    "reversed actor/target or direction (who did what to whom; which country has the deficit or surplus — "
    "e.g. 'U.S. trade deficit with South Korea' means 한국의 대미 무역흑자/미국의 대한 무역적자, never "
    "한국의 대미 무역적자; rise vs fall; buy vs sell; hike vs cut), a wrong date, period or year, a wrong "
    "number or unit, a wrong country, company or institution, or a claim that is not in EN. "
    "Ignore style, word order, natural Korean phrasing, abbreviations and minor omissions. When in doubt, ok=true. "
    "If after checking you find KO consistent with EN, the answer is ok=true — never return ok=false with an "
    "issue that says there is no real error. "
    "For a flagged pair, give error_type (one of: actor, direction, date, number, entity, unsupported) and write "
    "fixed_ko: a corrected Korean version with the same length and style that keeps every number and currency "
    "exactly as in EN. Output ONLY JSON: "
    '{"results": [{"id": "<id>", "ok": true} or {"id": "<id>", "ok": false, "error_type": "<type>", '
    '"issue": "<short reason>", "fixed_ko": "<corrected Korean>"}]} with one result per pair.'
)

# 오류 유형 없이 ok=false를 내거나, 고친 문장이 원문과 같으면 '문제없음'으로 본다 —
# 12/21 첫 실행에서 3건 모두 "no real error"라고 쓰면서 ok=false, fixed_ko=원문 그대로였다.
_ERROR_TYPES = {"actor", "direction", "date", "number", "entity", "unsupported"}


def _same(a: str, b: str) -> bool:
    return " ".join(a.split()) == " ".join(b.split())


def _valid_fix(en: str, fixed: str) -> bool:
    return bool(fixed) and not numeric_guard.amount_mismatch(en, fixed) and not text_quality.foreign_script(fixed)


def check_pairs(provider, pairs: list[dict]) -> dict:
    """pairs: [{"id", "en", "ko"}] → {id: {"ok": bool, "issue": str, "fixed": str | None}}.

    응답이 없거나 형식이 틀리면 해당 id는 결과에 없다(= 검증 못 함, 호출부는 그대로 둔다)."""
    pairs = [p for p in pairs if str(p.get("en") or "").strip() and str(p.get("ko") or "").strip()]
    if not pairs:
        return {}
    user = "\n\n".join(f"[{p['id']}]\nEN: {p['en']}\nKO: {p['ko']}" for p in pairs)
    try:
        data = provider.complete_json(_SYSTEM, user, max_tokens=8000) or {}
    except Exception as e:  # noqa: BLE001 — 검증 실패가 생성 결과를 막지 않는다
        log.warning("의미 대조 검증 호출 실패(건너뜀): %r", e)
        return {}
    by_id = {str(p["id"]): p for p in pairs}
    out: dict[str, dict] = {}
    results = data.get("results") if isinstance(data, dict) else None
    for r in results or []:
        if not isinstance(r, dict) or str(r.get("id")) not in by_id:
            continue
        pid = str(r["id"])
        if r.get("ok") is True:
            out[pid] = {"ok": True, "issue": "", "fixed": None}
            continue
        if r.get("ok") is not False:
            continue
        fixed = str(r.get("fixed_ko") or "").strip()
        if (str(r.get("error_type") or "").strip().lower() not in _ERROR_TYPES
                or (fixed and _same(fixed, str(by_id[pid]["ko"])))):
            log.info("의미 대조: 오류 유형 없음·수정안=원문 → 문제없음으로 처리(id=%s): %s",
                     pid, str(r.get("issue") or "")[:120])
            out[pid] = {"ok": True, "issue": "", "fixed": None}
            continue
        out[pid] = {"ok": False, "issue": str(r.get("issue") or "")[:200],
                    "fixed": fixed if _valid_fix(by_id[pid]["en"], fixed) else None}
    return out
