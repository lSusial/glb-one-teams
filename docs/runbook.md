# 운영 런북 (공개 후)

## 매일 아침 확인 (5분)
1. 화면 상단에 '갱신 지연' 배너가 없는지 본다.
2. `tail -30 data/logs/$(ls -t data/logs | grep '^pipeline-' | head -1)` — `Deployment complete`, WAL 체크포인트 `(0, …)` 확인.
3. `.venv/bin/python main.py kpi --last 3` — 홈 핵심 건수, 반복%, 본문 확보율이 전일보다 크게 나빠지지 않았는지 본다.
4. 홈 Top Issues 제목을 훑는다(금액·날짜·국기).

## 특정 기사를 바로 내리기
1. 기사 원문 링크를 확인한다.
2. `data/logs/hold-$(date +%Y%m%d-%H%M%S).json` 파일을 만든다.
   `{"links": {"<원문 링크>": []}, "briefs": [], "messages": []}`
   직전 hold 파일에 있던 링크도 함께 넣는다(`--quick`은 가장 최근 파일 하나만 쓴다).
3. `./deploy_web.sh --quick`
4. 홈 핵심의 근거 기사였다면 `main.py highlights`·`quiz`를 다시 돌린 뒤 `./deploy_web.sh`.
   (보류는 그날 배포에만 적용된다. 다음 정기 실행에도 빼려면 다시 확인한다.)

## 새벽 실행이 실패했을 때
- 화면은 전날 것이 유지된다. macOS 알림과 `data/logs/pipeline-*.log` 끝부분을 본다.
- AI 단계 실패: `.venv/bin/python main.py ai --days 2` 후 `./deploy_web.sh`.
- 맥북이 잠들어 있었는지 확인한다(전원 연결, 자동 잠자기 해제).

## DB 복구
- 백업: `~/glb-backups/daily/news.db.daily-*` (`.backup`으로 만든 완전한 사본, iCloud 밖).
- 파이프라인이 돌지 않을 때, `data/news.db`와 `-wal`·`-shm`을 다른 이름으로 옮긴 뒤 백업을 `data/news.db`로 복사한다.
