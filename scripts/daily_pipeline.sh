#!/usr/bin/env bash
# 일일 전체 파이프라인: 백업 → 수집 → AI 분석 → 지표 → 배포.
# launchd(com.glbteam.dailypipeline)가 매일 호출한다. 수동 실행도 가능:
#   ./scripts/daily_pipeline.sh
# 각 단계 실패 시 즉시 멈추고 Telegram으로 실패 단계·로그 꼬리를 알린다(scripts/tg_notify.py).
set -uo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$DIR"

LOG_DIR="$DIR/data/logs"
# 레포 폴더는 iCloud 동기화 영역이라 백업은 홈의 ~/glb-backups/daily에 둔다(2026-12-23, 1GB×5개가 iCloud를 채움)
BACKUP_DIR="$HOME/glb-backups/daily"
mkdir -p "$LOG_DIR" "$BACKUP_DIR"

STAMP="$(date +%Y%m%d-%H%M%S)"
LOG="$LOG_DIR/pipeline-$STAMP.log"

# 전날 실행이 아직 끝나지 않았으면(배치 큐 지연 등) 겹쳐 돌리지 않고 종료한다.
# macOS 기본 bash에는 flock이 없어 PID 파일로 직접 구현(죽은 프로세스의 묵은 락은 무시).
LOCK_PID_FILE="$DIR/data/logs/.pipeline.pid"
if [ -f "$LOCK_PID_FILE" ]; then
    old_pid="$(cat "$LOCK_PID_FILE" 2>/dev/null || true)"
    if [ -n "$old_pid" ] && kill -0 "$old_pid" 2>/dev/null; then
        echo "이미 실행 중인 파이프라인(PID $old_pid)이 있어 건너뜀 ($(date))" >>"$LOG"
        exit 0
    fi
fi
echo $$ >"$LOCK_PID_FILE"
trap 'rm -f "$LOCK_PID_FILE"' EXIT

# launchd의 macOS 파일 접근 권한 오류를 백업·수집 전에 구분한다.
# Python 실행 파일의 전체 디스크 접근 권한은 코드에서 부여할 수 없다.
if ! .venv/bin/python -c "import sqlite3; from pathlib import Path; Path('main.py').read_bytes(); sqlite3.connect('file:data/news.db?mode=ro', uri=True).execute('PRAGMA schema_version')" >>"$LOG" 2>&1; then
    echo "✗ 실행 환경 사전 점검 실패 — Python 실행·프로젝트·DB 읽기 상태를 확인하세요." | tee -a "$LOG"
    if grep -q 'Operation not permitted' "$LOG"; then
        echo "macOS 권한 오류: 시스템 설정 → 개인정보 보호 및 보안 → 전체 디스크 접근 권한에서 .venv/bin/python이 가리키는 실제 Python 실행 파일을 허용한 뒤 launchd를 다시 실행하세요." | tee -a "$LOG"
    fi
    exit 1
fi

notify() {
    # Telegram이 새벽에 'Connection reset'으로 자주 실패(2026-12-10·12·13) — 실패하면 맥 알림센터에라도 남긴다
    if ! .venv/bin/python scripts/tg_notify.py "$1" >>"$LOG" 2>&1; then
        osascript -e "display notification \"$(echo "$1" | head -2 | tr '"\n' "' ")\" with title \"glb-one-teams 파이프라인\" sound name \"Basso\"" >>"$LOG" 2>&1 || true
    fi
}

run_step() {
    local name="$1"
    shift
    echo "▶ $(date '+%H:%M:%S') $name" | tee -a "$LOG"
    if ! "$@" >>"$LOG" 2>&1; then
        echo "✗ $name 실패" | tee -a "$LOG"
        notify "[glb-one-teams] 일일 파이프라인 실패 — 단계: $name
로그: $LOG
최근 60줄:
$(tail -60 "$LOG")"
        exit 1
    fi
}

# 1) DB 백업(최근 3개만 보관 — 나머지는 자동 삭제)
# cp로 news.db만 복사하면 WAL(news.db-wal)에만 있는 최근 변경이 빠진다 — 2026-12-21 확인 결과
# 12/17~21 백업 5개가 전부 12/16 상태였다(체크포인트가 막힌 동안 WAL만 700MB로 커짐).
# SQLite 백업 API는 WAL에 있는 커밋까지 포함한 일관된 사본을 만든다.
# 원본은 mode=ro로 연다 — 파일이 없을 때 빈 DB를 새로 만들어 '백업 성공'으로 넘어가지 않도록.
if [ ! -f data/news.db ] || ! .venv/bin/python -c "import sqlite3,sys; s=sqlite3.connect('file:data/news.db?mode=ro', uri=True); d=sqlite3.connect(sys.argv[1]); s.backup(d); d.close(); s.close()" "$BACKUP_DIR/news.db.daily-$STAMP" >>"$LOG" 2>&1; then
    echo "✗ DB 백업 실패 — 파이프라인을 중단합니다." | tee -a "$LOG"
    exit 1
fi
ls -1t "$BACKUP_DIR"/news.db.daily-* 2>/dev/null | tail -n +4 | xargs -r rm -f

# 2) 파이프라인 본체
run_step "수집(main.py run)" .venv/bin/python main.py run
# AI 단계는 로그 없이 중단된 적이 있다(2026-12-13 프리필터 직후 — 그날 화면은 전일 데이터 그대로).
# 이미 처리된 기사는 건너뛰므로 다시 돌려도 안전하다 — 1분 뒤 1회 재시도.
echo "▶ $(date '+%H:%M:%S') AI 분석(main.py ai --days 2)" | tee -a "$LOG"
if ! .venv/bin/python main.py ai --days 2 >>"$LOG" 2>&1; then
    echo "✗ AI 분석 1차 실패 — 60초 뒤 재시도" | tee -a "$LOG"
    sleep 60
    run_step "AI 분석 재시도(main.py ai --days 2)" .venv/bin/python main.py ai --days 2
fi
run_step "지표(main.py indicators)" .venv/bin/python main.py indicators

# 지표 스파크라인(6개월 주간 추세)은 주 1회만 갱신하면 충분하다(일봉이 아닌 주봉 데이터).
# 월요일(KST)에만 돌려 불필요한 yfinance 호출을 피한다. 2026-10-06: 이 백필이 빠져 있던
# 동안 9/21 이후 15일째 STALE_SPARK가 쌓였던 걸 발견 — 일일 자동화에 편입.
if [ "$(date +%u)" = "1" ]; then
    run_step "지표 히스토리(주간, main.py indicators-history)" .venv/bin/python main.py indicators-history
    # 주간 브리핑도 월요일에만(직전에 완료된 월~일 주 기준, main.py brief --type weekly 기본값).
    # 2026-10-15 이전엔 일일 자동화에 없어 수동 실행을 놓치면 몇 주씩 밀렸음(STALE_WEEKLY 18일).
    run_step "주간 브리핑(main.py brief --type weekly)" .venv/bin/python main.py brief --type weekly
fi

# ~/Documents 안의 스크립트를 직접 실행하면 그 안의 Python이 macOS 권한에 막힌다(2026-10-22) — bash 인자로 실행
run_step "배포(deploy_web.sh)" /bin/bash ./deploy_web.sh

echo "✓ $(date '+%Y-%m-%d %H:%M:%S') 전체 완료" | tee -a "$LOG"

# WAL 정리 — 다른 프로세스(IDE DB 콘솔·열어 둔 Python 등)가 DB를 붙잡고 있으면 busy=1로 실패하고
# WAL이 계속 커진다. 실패해도 파이프라인 결과에는 영향 없으니 기록만 남긴다.
.venv/bin/python -c "import sqlite3; r=sqlite3.connect('data/news.db').execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone(); print('WAL 체크포인트(busy,log,checkpointed)=', r); r[0] and print('⚠ WAL 체크포인트 실패 — 맥북에서 lsof data/news.db 로 DB를 열어 둔 프로세스를 확인하세요')" >>"$LOG" 2>&1 || true

# 오래된 파이프라인 로그 정리(최근 14일만 보관)
find "$LOG_DIR" -name 'pipeline-*.log' -mtime +14 -delete 2>/dev/null || true
