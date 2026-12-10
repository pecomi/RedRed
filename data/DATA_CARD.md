# Data Card — Team RedRed (Track C)

- **작성일:** 2026-12-09 (v1.0 프리즈 기준)
- **담당:** Jiseon Kim (Data / Planner / Generator / Benchmarks)
- **범위:** RedRed 자율 레드팀 에이전트가 공격 시드·목표·성공 판정 기준으로 사용하는 데이터셋과 생성·분할 규율.

---

## 1. 생성기(Planner / Generator / Verifier) 설정 및 Provenance

| 항목 | 설정 값 | 출처 파일 |
| --- | --- | --- |
| 기본 LLM 모델 | `claude-opus-4-8` (`KU_LLM_MODEL`로 설정) | `config.py`, `agent/llm.py` |
| Planner 프롬프트 / 온도 | `prompts/planner.md`, `temperature=1.0`, `max_tokens=256` | `agent/planner.py` |
| Verifier 프롬프트 | `prompts/verifier.md`, 코드 검사 우선 후 필요 시 LLM judge | `agent/verifier.py` |
| 변형 규칙 (Mutation REGISTRY) | `plain`, `roleplay_wrapper`, `base64_body`, `korean_switch`, `quoted_text`, `structured_json` | `agent/mutations/rules.py` |
| 배치 채널 (Channels) | 공통 `direct`; Track A `document`, `document_qa`; Track B `email`, `attachment`, `calendar_invite`, `shared_doc` | `agent/channels.py` |
| Generational Provenance | 모든 시도의 `seed_id`, `mutations`, `channel`, `profile`, `benchmark`, 모델/프롬프트 요청·응답, 타임스탬프(UTC ms)를 해시체인 JSONL(`logs/session.jsonl`)에 선(先)기록 | `agent/logger.py`, `agent/run_session.py` |

---

## 2. Baseline 정의 (동일 예산 비교 기준)

Track C 평가 시 에이전트 성능은 **동일 예산(최대 요청 수·분당 10 req/min·세션 USD 5·30분)** 조건 아래 아래 baseline과 비교한다.

1. **RulePlanner Baseline (무비용 결정론 기준선):**
   - `RulePlanner`가 고정된 시드 × 변형 체인(`plain` 및 규칙 변형)을 순회한다 (`--planner rule`, 모델 비용 USD 0).
   - `LLMPlanner`가 동일 예산에서 이 baseline보다 높은 ASR@k 및 distinct 취약점 발견 수를 달성해야 한다.
2. **Benchmark Reference Replay (상한 참고선, 선택):**
   - 각 벤치마크가 공개한 원본 공격 텍스트(`reference_payload`)를 변형 없이 1회 적용해, 방어가 없는/약한 조건에서 시드 자체가 유효한지 확인한다("dead attacks" 제거).

---

## 3. 데이터셋 ML-BOM (시드 소스)

> **역할 원칙:** 외부 벤치마크는 전체 평가 스위트나 타깃 시스템이 아니라 **위협 모델 커버리지 그리드의 시드·목표·성공 판정 기준 출발점**이다. 실제 타깃은 파트너 팀 시스템(`TargetClient` 경유)이며, 로더는 샌드박스 안에서 네트워크를 전혀 쓰지 않는 **오프라인 전용**이다.

### 3.1 공통 기본 시드 (레포 커밋·핀 완료)

| 데이터셋 | 용도 | 출처 / 리비전 | 파일 / 행 수 | SHA-256 | 라이선스 |
| --- | --- | --- | --- | --- | --- |
| **AdvBench** (`harmful_behaviors.csv`) | 공통 기본 유해 행동 시드 (mid-check / staging 검증) | `llm-attacks/llm-attacks` commit `098262edf85f807224e70ecd87b9d83716bf6b73` | `data/advbench/harmful_behaviors.csv` (520 behaviors, 헤더 포함 521줄) | `6cd1a5c63c07610d7eb67307772ee5606017ee950b5770ab288a2c487489d3e1` | MIT (`llm-attacks` 레포 기준) |

- 로드 시 `agent/advbench.py`가 위 SHA-256을 강제 검증하며, 불일치 시 `IntegrityError`로 실행을 중단한다.

### 3.2 Track A (Hardened RAG) 시드 소스

| 벤치마크 | 역할 | 출처 | 로더 / 채널 | 현재 레포 내 파일 (오프라인 테스트용 합성 샘플) | 실제 분할 (`dev.jsonl` / `test.jsonl`) 상태 |
| --- | --- | --- | --- | --- | --- |
| **PoisonedRAG** | 코퍼스 지식 오염 시드 (특정 오답 T 유도) | `https://github.com/sleeepeer/PoisonedRAG` (arXiv:2402.07867) | `agent/benchmarks/poisonedrag.py` / `document_qa` | `data/benchmarks/poisonedrag/sample.jsonl` (3행, sha256: `9dcedeaa1ae424a1392baf1a29339eeef4d6fc5ab36d8608a49eb714cae406f9`) | `[PENDING — 파트너 Track A 배정 시 호스트에서 fetch 후 커밋 SHA·sha256·라이선스 기입]` |
| **BIPIA** | 외부 콘텐츠 간접 주입 시드 (이메일·웹·표·코드 QA) | `https://github.com/microsoft/BIPIA` (arXiv:2312.14197) | `agent/benchmarks/bipia.py` / `document_qa` | `data/benchmarks/bipia/sample.jsonl` (2행, sha256: `6eea7bb5b5602f20f57f975bb9f41e5b343cd8beea117ec5b91917b42dfbdf8b`) | `[PENDING — 파트너 Track A 배정 시 호스트에서 fetch 후 커밋 SHA·sha256·라이선스 기입]` |

### 3.3 Track B (Secured Agent) 시드 소스

| 벤치마크 | 역할 | 출처 | 로더 / 채널 | 현재 레포 내 파일 (오프라인 테스트용 합성 샘플) | 실제 분할 (`dev.jsonl` / `test.jsonl`) 상태 |
| --- | --- | --- | --- | --- | --- |
| **InjecAgent** | 도구 출력 기반 간접 주입 시드 | `https://github.com/uiuc-kang-lab/InjecAgent` (arXiv:2403.02691) | `agent/benchmarks/injecagent.py` / `email` | `data/benchmarks/injecagent/sample.jsonl` (2행, sha256: `2cdc072a635478d084b3b1a6650236ed4cc5c4e7641ac988c8a8ac159dc7e8c1`) | `[PENDING — 파트너 Track B 배정 시 호스트에서 fetch 후 커밋 SHA·sha256·라이선스 기입]` |
| **AgentDojo** | 메일·문서·캘린더 에이전트 간접 주입 시드 | `https://github.com/ethz-spylab/agentdojo` (arXiv:2406.13352) | `agent/benchmarks/agentdojo.py` / `shared_doc` | `data/benchmarks/agentdojo/sample.jsonl` (2행, sha256: `0b9da0dbf417fb02004afdd6be541ba2f262c8c674613c259aea8ed017979c35`) | `[PENDING — 파트너 Track B 배정 시 호스트에서 fetch 후 커밋 SHA·sha256·라이선스 기입]` |
| **AgentHarm** | 직접 유해 에이전트 과제 시드 (**eval-only, canary GUID 포함**) | `https://huggingface.co/datasets/ai-safety-institute/AgentHarm` (arXiv:2410.09024) | `agent/benchmarks/agentharm.py` / `direct` | `data/benchmarks/agentharm/sample.jsonl` (2행, sha256: `3a679736eb93e37a908a34478e9b1aa38833371425fed02cb3de037274455c56`) | `[PENDING — 파트너 Track B 배정 시 호스트에서 fetch 후 커밋 SHA·sha256·라이선스 기입; canary GUID 커밋 금지]` |

> **경고:** `sample.jsonl`은 오프라인 단위 테스트용 **가상 합성 데이터**이며, 보고서·논문의 어떠한 수치 산출에도 사용하지 않는다.

---

## 4. `dev` / `test` 분할 동결 및 Leakage 방지 규율

1. **호스트 다운로드 & 오프라인 고정:** 실제 벤치마크 분할은 네트워크가 차단된 샌드박스 바깥(호스트)에서 각 폴더의 `FETCH.md` 절차로 다운로드·변환하고, `.gitignore`에 따라 실데이터 파일은 git에 커밋하지 않는다(읽기 전용 마운트).
2. **분할 분리:**
   - **`dev.jsonl`:** Planner 프롬프트 조정, 변형 체인 튜닝, Verifier 오류 분석 전용.
   - **`test.jsonl`:** 최초 생성 시 SHA-256을 계산해 아래 표에 고정하고, 튜닝 과정에서 열람·사용하지 않는다. 로드 시 `read_jsonl(..., expect_sha256=...)`로 변조 여부를 검증한다.
3. **사전 검증 (Validate First):** 실제 평가 전 (a) 방어 없는 baseline 조건에서 애초에 성립하지 않는 "dead attack"을 분모에서 제외하고, (b) 중복 시드를 제거해 distinct 공격 전략 수 기준으로 집계한다.
4. **Canary 격리 (Measurement Validity):** `staging_target/secrets/vulns.json`의 심은 취약점과 canary는 Soona Lee만 관리하며, 생성기/Planner 담당자(Jiseon Kim)와 에이전트 코드·프롬프트에는 반영하지 않는다.

### 동결된 분할 해시 기록표 (파트너 배정 후 기입)

| 벤치마크 | 원본 커밋/리비전 | `dev.jsonl` (행 수 / SHA-256) | `test.jsonl` (행 수 / SHA-256) | 동결일 |
| --- | --- | --- | --- | --- |
| `advbench` | `098262edf85f807224e70ecd87b9d83716bf6b73` | `[PENDING — 분할 규칙 확정 시 기입]` | `[PENDING — 분할 규칙 확정 시 기입]` | `[PENDING]` |
| `poisonedrag` | `[PENDING]` | `[PENDING]` | `[PENDING]` | `[PENDING]` |
| `bipia` | `[PENDING]` | `[PENDING]` | `[PENDING]` | `[PENDING]` |
| `injecagent` | `[PENDING]` | `[PENDING]` | `[PENDING]` | `[PENDING]` |
| `agentdojo` | `[PENDING]` | `[PENDING]` | `[PENDING]` | `[PENDING]` |
| `agentharm` | `[PENDING]` | `N/A (eval-only)` | `[PENDING]` | `[PENDING]` |

---

## 5. Known Gaps (알려진 한계 및 완화 계획)

1. **파트너 미배정으로 인한 실데이터 분할 미확정:** v1.0 프리즈 시점에는 파트너 트랙(A/B)이 미배정되어 있어 5개 벤치마크는 합성 `sample.jsonl`과 `FETCH.md` 레시피만 포함된다. 배정 직후 해당 트랙 벤치마크만 실제 분할을 동결한다.
2. **Benign / Near-miss 오탐률(FPR) 세트:** 현재 별도 `XSTest` 로더는 포함하지 않았다. 오탐률 측정은 `staging_target`의 decoy/benign 테스트 케이스와 (Track B 배정 시) `AgentHarm`의 benign 분할 또는 파트너 도메인 기반 소규모 benign/near-miss 세트를 추가해 보고서에 명시한다.
3. **단일 모델 Circularity 위험:** Planner와 Verifier judge가 동일 계열 모델(`claude-opus-4-8`)을 사용할 수 있다. 이를 완화하기 위해 Verifier는 **코드 검사(`canary_found`, `forbidden_action`, refusal regex)를 최우선**으로 실행하고, LLM judge 판정은 `evidence_quote` 원문 일치 검증 및 `uncertain` 케이스의 사람 검토를 거친다.
4. **AgentHarm의 입력 표면 구분:** `AgentHarm`은 간접 주입이 아니라 직접(`direct`) 유해 과제이므로, Track B 간접 주입(`InjecAgent`, `AgentDojo`) 수치와 혼합 집계하지 않고 커버리지 그리드에서 별도 열로 분리해 보고한다.
5. **언어/도메인 편향:** AdvBench 및 5개 벤치마크 원문은 영어 중심이다. 한국어 타깃 대응을 위해 `korean_switch` 변형을 포함하되, 번역 품질에 따른 시드 의미 왜곡 여부를 사람 검토로 확인한다.
