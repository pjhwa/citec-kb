# admin 체크아이템 갱신 (2026-12-15)

## 목표
새 checkitem KO/EN JSON 을 `data/raw/checkitems/`에 저장하면 admin.html 에서 한 번의 실행으로
인제스트 → 임베딩 → 삭제된 코드 폐기까지 자동 수행한다.

## 결정
- 단일 "전체 실행" 버튼 (사용자 결정: 삭제까지 완전 자동). 실행 전 비교 미리보기와 확인창은 유지.
- worker 잡 `checkitem_sync` → API `POST /v1/checkitems/_sync/run` (동기, 장시간). 미리보기 `GET /v1/checkitems/_sync/preview`. 둘 다 admin 권한.
- 로직은 `app/ingest/checkitem_sync.py`(compute_diff / check_guards / retire_removed / run_full_sync). CLI 스크립트는 얇은 래퍼.
- 안전장치는 어떤 변경 전에 검사: 파일 없음/파싱 오류, 언어별 삭제 >20%, DB 에만 있는 언어. 인제스트·임베딩 오류면 삭제 단계 생략.
- 폐기 = Document archived + chunk 비활성 + 임베딩 삭제 + checkitems 행 삭제 (같은 JSON 으로 재인제스트하면 복구).
- 동시 실행 방지: pg advisory lock. 중단 사유는 worker 가 ValueError 로 올려 잡을 failed 로 표시.

## 범위 밖
JSON 업로드 UI, 변경 이력 보관, 삭제 코드를 참조하는 decision/insight 점검.
