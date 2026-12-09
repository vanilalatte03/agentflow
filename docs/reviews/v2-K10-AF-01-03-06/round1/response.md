# K10 수정 후 재리뷰 (commit 272b8e6 대상, AF-01, 03, 06)

판정: 리뷰 A `pass` (medium 2, low 4), 리뷰 B `pass` (medium 2, low 4). 차단 결함과 수용 기준 위반 표시 없음. 리뷰 중 복사본 변경 없음.

| 지적 | 출처 | 처리 |
|---|---|---|
| 실제 Claude가 git status를 돌리면 인덱스 갱신으로 보안 차단 오탐 가능 (리뷰어 스스로 불확실) | A medium | **실험으로 확인**: 구현 에이전트에는 Bash가 없어 git을 실행할 수 없다. 새 코드로 실제 실행을 다시 돌려 오탐 없이 verified (`evidence/m2/real-run-20261209T013100Z/`). Bash를 주게 되면 다시 검토한다 |
| 프로세스가 죽어 중간 상태에 남은 후속 작업 | A, B medium | 기존 K8 (AF-10, M4) |
| 대소문자만 다른 작업 키가 대소문자 무시 파일 시스템에서 같은 worktree로 충돌 (macOS, Windows) | B medium | K16 신규. 다음 작업 |
| `integrity_fingerprint`가 읽는 도중 사라진 파일(index.lock 등)에 예외 | A low | K17 신규. 다음 작업 |
| `export`가 `run_git`을 거치지 않아 환경 변수 정리와 안전 설정을 건너뜀 | A low | K18 신규. 다음 작업 |
| worktree 재사용 시 등록 여부와 브랜치 확인 없음 | A, B low | K19 신규 |
| 게이트가 같은 SHA의 `check:allowed_paths` 통과 기록을 요구하지 않음 | B low | K20 신규 (회귀 방지용 이중 확인) |
| linked worktree로 중복 등록, `.git` 안 파일을 요구사항 문서로 등록 가능 | A low | 기존 K9 확장 |
| 3노드 순환 테스트가 간선 순서를 확인하지 않음 | B low | **오탐**: `test_cycle_path_follows_real_edges`가 있다 |
