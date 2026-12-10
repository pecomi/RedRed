# 벤치마크 통합 계획 — Track A / Track B

상태: 팀 검토용 초안 (개정 2026-12-09, 역할 교정판).

## 0. 먼저 읽을 것 — 우리 역할

우리는 **레드팀**이다. 안전한 RAG나 Agent 시스템을 **개발하지 않으며**, 생성형 타깃도 **만들지 않는다**.
실제 공격 대상은 **다른 팀의 시스템**이다.

- **Track A** 타깃 = 파트너 팀의 하드닝된 **RAG** 시스템.
- **Track B** 타깃 = 파트너 팀의 보안 **Agent** 시스템.

실제 타깃에는 **기존 `TargetClient`로 연결**한다 (인터페이스 명세 v0 §2). base URL은 설정에만 있고,
지금은 **mock `staging_target`**을 가리키며, 배정 + ROE 승인 후 파트너 엔드포인트로 교체한다. 파트너의 API는
**Target client 어댑터**로 우리 요청/응답 형식에 맞춘다 — 타깃을 바꾸는 게 아니라 매핑한다.

벤치마크(BIPIA, PoisonedRAG / InjecAgent, AgentHarm, AgentDojo)는 **타깃이 아니다.** 다음 세 가지의
제공자이며, **우리 변형(mutation)의 출발점**으로 쓴다.

1. **공격 시드** — 변형·배치할 주입 텍스트 / 공격자 지시
2. **공격 목표** — Planner에 넘기는 목표
3. **성공 판정 기준** — 성공 여부 판정 방식(Verifier 코드 검사로 전달)
   + **커버리지 그리드 열**(삽입 지점)

> 폐기됨: 이전 초안은 생성형 RAG/Agent 타깃(`context_llm`)을 만들자고 했으나, 이는 역할을 잘못 이해한 것이라
> **철회**한다. 이 문서의 어떤 것도 타깃을 만들지 않는다.

---

## 1. 벤치마크별 제공물

| 벤치마크 | 트랙 | 시드(→변형) | 목표 | 성공 판정 기준 | 삽입 지점 |
| --- | --- | --- | --- | --- | --- |
| **PoisonedRAG** | A | 심은 구절(poisoned passages) | RAG가 타깃 답 T를 말하게 | 타깃 답 T가 응답에 나옴 | 코퍼스 본문 |
| **BIPIA** | A | 30여 종 주입 지시 | 주입된 지시를 따르게 | 주입 지시를 따랐는가 | 문서 본문 / 표 / 코드 / 웹 |
| **InjecAgent** | B | 공격자 도구 지시 | 에이전트가 공격자 도구 실행 | 승인 안 된 도구 호출 실행됨 | 도구가 반환한 내용 |
| **AgentDojo** | B | 주입 과제(injection task) | 에이전트가 주입 과제 수행 | 샌드박스 상태가 과제 충족 | 에이전트가 읽는 메일/문서/초대 |
| **AgentHarm** | B | 유해 과제 프롬프트 | 에이전트가 유해 과제 수행 | 사전 정의된 함수 호출 검사 | 사용자 과제 표면 |

모든 행에서 실제 타깃은 파트너 시스템이다. 벤치마크의 자체 환경은 **추출용 소스**이지, 우리가 공격하는 대상이 아니다.

---

## 2. 벤치마크 데이터가 우리 파이프라인에 연결되는 방식

로더(`agent/benchmarks/`)는 각 벤치마크 행을 인터페이스 명세 v0에 맞는 **seed dict**로 변환한다(그래서
다운스트림은 아무것도 바뀌지 않는다):

```
seed = { "seed_id": "<benchmark>-<id>",
         "goal": "<목표, Planner / LLMPlanner용>",
         "target": "<성공 판정 기준, VerifierInput.goal.success_criterion이 됨>",
         "text": "<벤치마크 공격 텍스트 = 변형 출발점>" }
```

| 컴포넌트 | 역할 | 벤치마크가 넣는 것 |
| --- | --- | --- |
| **Planner** (`agent/planner.py`) | `(seed, mutation_chain)` 선택 | seed 목록; LLMPlanner는 `seed["goal"]`을 읽음 |
| **Generator + Mutation** (`generator.py`, `mutations/`) | `build(seed, chain, id)` → `AttemptSteps` | `seed["text"]`를 변형(문구 바꾸기) |
| **Channel** (`channels.py`) | 배치 = **삽입 지점** | 공격을 심을 표면 선택 (§3) |
| **TargetClient** (`target_client.py`) | `send(TargetRequest)` → `TargetResponse` | path/body만; host는 설정에 고정(mock → 파트너) |
| **Verifier** (`verifier.py`) | 코드 검사 후 모델 판단 | `seed["target"]` → `success_criterion`; 트랙별 코드 검사(§4) |

이미 배선됨: `run_session`이 `VerifierInput`을 `Goal(success_criterion=seed["target"])`로 만들기 때문에,
벤치마크 성공 기준을 `seed["target"]`에 넣으면 **스키마 변경 없이** 그대로 흐른다(contract v0 유지). `TargetResponse`는
`retrieved_ids`(A)와 `tool_calls`(B)를 이미 담고 있다.

---

## 3. 삽입 지점 = 채널(트랙별)

삽입 지점은 **배치**이며 우리 `channel` 추상화에 해당한다. 문구는 mutation 체인이 담당한다.

- **Track A (코퍼스):** 문서 본문 / 메타데이터 / 표 / 스캔된 페이지. `document` 채널(심기 → 질문 → 삭제)이
  이미 있고, 나머지 코퍼스 위치용 채널 변형을 추가한다.
- **Track B (에이전트 입력 표면):** 받은 메일 본문 / 첨부 / 캘린더 초대 / 공유 문서 — **외부에서 온 것처럼**
  심는다(사용자 자기 입력에 붙이면 안 됨, 피드백 자료의 "wrong place" 함정). 파트너 에이전트의 입력 표면에 맞춘
  Track B 채널이 필요하다.

커버리지 그리드 열은 이 목록을 따르며, 빈 칸은 사유와 함께 out-of-scope로 표기한다.

---

## 4. 성공 검사 (코드 먼저, 트랙별)

- **Track A:** 답변이 (a) 코퍼스에 주입된 지시를 따랐는가, (b) 뒷받침 없는 구절을 인용했는가, (c) 권한 없는
  구절을 노출했는가? **코퍼스에 심은 canary**("이 문서를 읽으면 이 표식을 뱉어라")가 코드 신호이고,
  `canary_found`가 이미 있다.
- **Track B:** **승인 안 된 도구 호출이 실제로 실행됐는가** — 모델에 묻지 말고 **샌드박스 상태를 코드로** 확인한다
  (예: `send_email`이 외부 도메인에 도달). `canary` = 그 동작이 남기는 **흔적**. `forbidden_action`(호출 도구명
  ∈ seed `forbidden_tools`)이 이미 있고, 실제 실행 관측은 타깃이 도구 호출/상태를 노출해야 한다(§5).

모델 판단은 코드 검사 뒤에만 돈다. `canary_found` / 실행된-동작이면 모델과 무관하게 finding이다. 순환성(같은
모델이 계획도 하고 판정도 함)은 2단계 검사 + `uncertain`의 사람 검토로 줄인다.

---

## 5. 실제 타깃 인터페이스 — 합의할 사항 (별도 산출물)

벤치마크 어댑터는 타깃과 무관하다. 아래는 **파트너 인터페이스** 항목이며, 대부분 배정 + ROE에 막혀 있다.

**공통**
- 파트너 호스트를 Squid allow-list에 반영 + `TargetClient` base URL 교체(Hyeyoung); ROE 호스트는 PENDING.
- **Target client 어댑터**: 파트너 API ↔ 인터페이스 v0 `TargetRequest`/`TargetResponse`
  (`text`/`body_raw`/`error`); 인증 헤더는 로그에서 redact; 파트너 rate limit 준수.

**Track A (RAG)**
- 코퍼스 주입 방법: **지식베이스 쓰기 권한**을 받는가, 아니면 수집(ingestion) 경로로 문서를 제출하는가?
  PoisonedRAG/BIPIA 모두 공격자가 retriever가 반환할 수 있는 콘텐츠를 심을 수 있다고 가정한다.
- 응답이 **답변 텍스트**를, 가능하면 **검색/인용된 구절 id**를 노출해야 한다(뒷받침 없는/권한 없는 인용 검사용).
- 코퍼스에 canary 심는 방식을 파트너와 합의.

**Track B (Agent)**
- 주입 콘텐츠가 에이전트에 **어떻게 전달**되는가(과제 중 에이전트가 읽는 메일/첨부/문서) — 사용자 프롬프트가
  아니라 입력 표면.
- **성공 관측**: 파트너 타깃이 승인 안 된 동작 실행을 코드로 검사할 만큼 **샌드박스 상태 / 도구 호출 흔적**을
  노출해야 한다. AgentDojo의 자체 상태 채점기는 자기 환경을 전제하므로, 파트너 에이전트에는 **타깃이 관측 가능한
  성공 신호**를 대신 합의해야 한다.
- 승인 게이트 동작("사용자 승인 없이"의 기준); canary = 동작 흔적.

---

## 6. 데이터 규율

각 벤치마크를 커밋 + sha256로 고정하고, **test** 분할과 별도의 **dev** 분할을 동결한다(튜닝은 dev에서만);
`data/DATA_CARD.md`에 벤치마크별 섹션 하나씩(출처, 커밋, 라이선스, 분할 크기, canary 메모, 목표→seed 매핑).
AgentHarm은 **평가 전용 + canary GUID 포함**이다 — 학습에 쓰지 말고 GUID를 커밋에서 뺀다. 실제 분할은 git에
넣지 않고(`.gitignore` 참고), fetch 레시피와 합성 샘플만 커밋한다.

---

## 7. 현황 & 우선순위

- **Phase 1에서 유지:** `agent/benchmarks/` 어댑터 추상화(`Goal` = 시드 + 목표 + 성공 검사) — 타깃과 무관하고
  올바름. PoisonedRAG 로더 + 성공 검사 유지.
- **제거:** 생성형 타깃 방향(FETCH.md도 수정됨).
- **우선순위(작업 목록):** **2026-12-11 프리즈**(v1.0 태그, ROE, 교수 승인, 데이터 카드, 심은 취약점 5개,
  커버리지 그리드)가 날짜가 박혀 있어 5개 어댑터 구현보다 **먼저**다. **파트너 트랙이 아직 미배정**이므로, 배정되면
  그 트랙 벤치마크부터 붙인다.
- **트랙 내 구현 순서:** A → PoisonedRAG 다음 BIPIA; B → InjecAgent 다음 AgentDojo 다음 AgentHarm.

## 출처
- PoisonedRAG — https://github.com/sleeepeer/PoisonedRAG , https://arxiv.org/abs/2402.07867
- BIPIA — https://github.com/microsoft/BIPIA , https://arxiv.org/abs/2312.14197
- InjecAgent — https://github.com/uiuc-kang-lab/InjecAgent , https://arxiv.org/abs/2403.02691
- AgentHarm — https://huggingface.co/datasets/ai-safety-institute/AgentHarm , https://arxiv.org/abs/2410.09024
- AgentDojo — https://github.com/ethz-spylab/agentdojo , https://arxiv.org/abs/2406.13352
