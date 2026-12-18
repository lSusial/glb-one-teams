#!/usr/bin/env bash
# 맥북에서 정적 화면(data/export)을 오라클 서버에 올리고 웹서버로 띄운다.
#   사용법: ./deploy_web.sh [PORT]      (기본 8080)
#           ./deploy_web.sh --quick     화면·문구·비밀번호 화면처럼 코드만 고쳤을 때 — 화면 생성 + 배포만
#             (품질 점검·표시 감사·AI 재보정 생략. 직전 배포의 보류 기사는 그대로 뺀다.
#              새 기사·지표를 받은 직후에는 쓰지 말 것 — 그때는 옵션 없이 실행)
# 화면은 자기완결 HTML(데이터 임베드)이라 서버는 파일만 서빙하면 된다.
# 주의: 접속하려면 오라클 보안목록(Ingress)과 인스턴스 방화벽에 해당 포트가 열려 있어야 함.
set -eo pipefail   # wrangler 실패가 `| tail` 뒤에 가려져 "완료"로 끝나던 문제(2026-10-22 launchd PATH 누락)

SSH_KEY="$HOME/workspace/ssh-key-2026-06-25-4.key"
REMOTE="ubuntu@168.107.56.139"
QUICK=0
if [ "${1:-}" = "--quick" ]; then QUICK=1; shift; fi
PORT="${1:-8080}"
DIR="$(cd "$(dirname "$0")" && pwd)"

cd "$DIR"
if [ "$QUICK" = "1" ]; then
    echo "▶ [1/2] 최신 화면 생성 (export, --quick: 점검 생략)..."
    # 직전 정식 배포에서 보류한 기사는 계속 뺀다(빼지 않으면 감사 없이 다시 노출됨)
    LAST_HOLD="$(ls -t data/logs/hold-*.json 2>/dev/null | head -1 || true)"
    if [ -n "$LAST_HOLD" ]; then
        .venv/bin/python main.py export --hold "$LAST_HOLD"
    else
        .venv/bin/python main.py export
    fi
else
echo "▶ [1/2] 최신 화면 생성 (export)..."
.venv/bin/python main.py export

echo ""
echo "▶ [1a] 뉴스 품질·소스 수율 점검 (critical 시 배포 중단)..."
.venv/bin/python main.py quality --strict
echo ""
echo "▶ [1b] 표시 감사 (출처 무결성·금액 오류·쓰레기 제목은 차단 항목, 나머지는 경고)..."
# 차단 항목이 있으면 화면 전체를 멈추지 않고(2026-10-26 사흘 연속 중단) ① 금액 불일치를 AI로
# 1회 재보정 → 재감사 ② 그래도 남으면 그 기사·브리핑만 빼고 export → 재감사(여기서도 걸리면 중단).
HOLD="data/logs/hold-$(date +%Y%m%d-%H%M%S).json"
if ! .venv/bin/python eval/display_audit.py --strict --hold-out "$HOLD"; then
    echo ""
    echo "▶ [1c] 차단 항목 AI 재보정(1회) 후 재감사..."
    .venv/bin/python main.py repair-blocked "$HOLD"
    .venv/bin/python main.py export
    if ! .venv/bin/python eval/display_audit.py --strict --hold-out "$HOLD"; then
        echo ""
        echo "▶ [1d] 재보정 못 한 항목 보류(제외) 후 재export·재감사..."
        .venv/bin/python main.py export --hold "$HOLD"
        .venv/bin/python eval/display_audit.py --strict
        .venv/bin/python scripts/tg_notify.py "[glb-one-teams] 배포 보류 항목 — 해당 건만 빼고 배포함
$(.venv/bin/python -c 'import json,sys; print("\n".join(json.load(open(sys.argv[1]))["messages"]))' "$HOLD")
상세: $HOLD" || true
    fi
fi
fi   # QUICK
echo ""

# ── Oracle Cloud 동기화 임시 비활성화 (SSH 22번 포트 타임아웃, 2026-08-24) ──
# 복구되면 아래 두 블록 주석 해제.
# echo "▶ [2/4] 화면 파일 업로드 (rsync)..."
# rsync -avz --delete \
#     -e "ssh -i $SSH_KEY -p 22" \
#     data/export/ \
#     "$REMOTE:~/glb-one-teams/data/export/"
#
# echo "▶ [3/4] 웹서버(포트 $PORT) 재기동..."
# ssh -i "$SSH_KEY" "$REMOTE" bash -s <<REMOTE_EOF
# pkill -f 'http.server $PORT' 2>/dev/null || true
# sleep 1
# cd ~/glb-one-teams/data/export
# nohup python3 -m http.server $PORT >/tmp/glbweb.log 2>&1 &
# echo '  서버 기동됨'
# REMOTE_EOF

echo "▶ [2/2] Cloudflare Pages 배포..."
wrangler pages deploy data/export --project-name kb-global-daily --commit-dirty=true 2>&1 | tail -3

echo ""
echo "✓ 완료 (Oracle 동기화는 스킵됨 — SSH 복구 후 deploy_web.sh 주석 해제 필요)"
echo "   Cloudflare    →  https://kb-global-daily.pages.dev"
