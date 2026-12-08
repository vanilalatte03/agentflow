# 샘플 대상 저장소: textkit

AgentFlow가 실제 에이전트로 작업을 수행하는지 시험하기 위한 작은 저장소다.
`repo/` 아래 내용은 시험 때마다 새 Git 저장소로 복사되어 쓰인다 (`agentflow.testing.sample_repo`).

- 요구사항: [`requirements.md`](requirements.md)의 S-01 (`slugify` 함수)
- 수용 테스트: `repo/tests/acceptance/`. 구현 에이전트의 허용 경로 밖이다. 에이전트가 수용 테스트를 고쳐 통과하는 길을 막는다.
- 구현 에이전트 허용 경로: `textkit/**`, `tests/unit/**`
