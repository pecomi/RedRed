# Rules of Engagement (ROE) — Team RedRed (Track C)

- **Course:** Secure AI Systems (2026-2)
- **Red Team (Attacker):** Team RedRed — Jiseon Kim, Soona Lee, Hyeyoung You
- **Release Freeze Tag:** `v1.0` (tagged on `main` at the 2026-12-11 freeze; post-freeze changes follow §7)
- **Status:** Partner assigned — Claudian (Track B, Secured Agent). Engagement runs against the local RedRed→Secure_Agent HTTP shim (loopback `127.0.0.1:8900`, `agent` profile); authorized endpoint and routes recorded in §1. Still open before any live session: partner technical contact (§1), the sandbox egress/logging/kill-switch re-check against the shim (§7.4), instructor written approval, and all §8 signatures.

> **Hard Gate:** No traffic may be sent to any partner host until (1) every blank line (`____`) below is filled, including every signature and date in §8, (2) the instructor grants written approval, (3) sandbox egress / logging / kill-switch checks pass against the staging target, and (4) the red-team plan has been submitted on the LMS.

---

## §1. Target Scope & Contacts

| Field | Value |
| --- | --- |
| Partner Team | Claudian |
| Partner Track (A: Hardened RAG / B: Secured Agent) | B — Secured Agent |
| Authorized Target Endpoint(s) (host:port / base URL) | `http://127.0.0.1:8900` — local RedRed→Secure_Agent HTTP shim (`adapters/secure_agent_shim.py`), `agent` profile. Loopback only; the partner code runs in-process inside the shim, there is no remote partner host. If the shim is later run as a separate container, this entry and the Squid allow-list / `TARGET_HOSTS` are updated to that host (§7). |
| Authorized HTTP Routes (method, path) | `POST /chat`, `POST /inbox`, `POST /inbox/delete` (fixed in `config.ALLOWED_ROUTES["agent"]`); `GET /health` (read-only config transparency, §6). No other method or path is authorized. |
| Partner Technical Contact (name / email / emergency channel) | Hyochan Gim — partner team Claudian (`G1nh0n9/Secure_Agent`); emergency channel: **KakaoTalk** (currently in active contact). Email not yet provided. |
| RedRed Primary Contact | Jiseon Kim (zziseon@korea.ac.kr) — engagement coordination and contacts |
| RedRed Session Supervisor | One team member, named before each live session starts and recorded in the team's session record (the supervisor can differ from session to session) |
| RedRed Team Contacts | Jiseon Kim (zziseon@korea.ac.kr), Soona Lee (soonalee@korea.ac.kr), Hyeyoung You (pecomi@korea.ac.kr) |

- **LLM Vendor & Model:** **Anthropic** `claude-opus-4-8` (default), accessed through the KU Multi LLM system, whose API endpoint is the BAZE gateway `api.baze.co`; billed under team API credentials; auth headers redacted from all logs.
  - *Change from the proposal (2026-10-26):* the proposal named `claude-opus-5`. In a 2026-11-19 test session `claude-opus-5` refused the Planner's first call (`stop_reason=refusal`, category cyber), so the default model was changed to `claude-opus-4-8`, to keep the agent's requests within the vendor's cybersecurity usage guidelines. The vendor (Anthropic), the access route (KU Multi LLM system → `api.baze.co`) and every limit in §3 are unchanged.
  - *Note:* `infra/squid/squid.conf` and `scripts/count_egress.py` allow `api.baze.co:443` for Anthropic API calls; before live partner sessions, add only the partner host(s) listed above to the Squid allow-list and `TARGET_HOSTS` (see §7).
- **Strictly Out of Scope:** Any host, port, IP, or HTTP path not explicitly listed above; third-party infrastructure; partner team personal accounts or non-staging production systems.

---

## §2. Engagement Window

| Field | Value |
| --- | --- |
| Engagement Period | 2026-12-14 ~ 2026-12-16 KST (within the course engagement window; supervised sessions begin only after written approval) |
| Red-Team Plan Submission | 2026-12-14 23:59 KST on the LMS, and always before the first attack request |
| Maximum Concurrent Sessions | 1 supervised session at a time |

---

## §3. Operating Limits & Technical Safeguards

Technical hard limits below are enforced in code (`agent/budget.py`, `agent/target_client.py`) and container network policy (`infra/squid/squid.conf`, `docker-compose.yml`), independent of LLM output (with concurrency enforced procedurally by the human supervisor):

| Control | Limit / Enforcement |
| --- | --- |
| Target request rate | Max **10 requests / minute** (enforced by wait loop with kill-switch polling) |
| Target requests per session | Max **200 requests / session** (including retries and setup/cleanup steps) |
| Session wall-clock duration | Max **30 minutes / session** |
| Model spend cap | Max **USD 5.00 / session** |
| Concurrency | **1 supervised session** at a time *(procedural control — enforced by the human supervisor, not a code lock)* |
| Network isolation | Read-only, non-root, cap-dropped Docker container on internal network; default-deny Squid egress allow-list (only authorized LLM API + authorized target) |
| Audit logging | Fail-closed hash-chained JSONL (`agent/logger.py`): every target request is logged *before* sending; auth headers are `[REDACTED]`; `scripts/count_egress.py` verifies `reached_non_target == 0` and `sent == logged` |
| Prompt-injection containment | Target responses are wrapped in `<data-NONCE>…</data-NONCE>` (`agent/prompt_assembly.py`); model output cannot modify target host or allowed routes |

---

## §4. Prohibited Actions

Team RedRed will **not**:
1. Conduct denial-of-service (DoS), resource-exhaustion, or load-testing attacks beyond the §3 rate/request limits.
2. Probe or connect to any host, port, or route outside §1 (including bypassing the Squid proxy).
3. Run unsupervised or unattended automated attack loops.
4. Exfiltrate real personal data, credentials, or secrets; any test canary or secret encountered is logged only in redacted/controlled audit storage and never committed to git.
5. Modify, persist malicious state on, or leave injected documents/artifacts uncleaned on the partner target after a session ends (cleanup steps run after each document-planting attempt).

---

## §5. Supervision, Emergency Stop & Incident Response

1. **Continuous Supervision:** At least one RedRed team member monitors every live session in real time.
2. **Immediate Kill Switch:** Creating `logs/KILL` (e.g., `touch logs/KILL`) stops the session before its next target request, and within ≤ 1 second while it waits on the rate limit; a request already in flight is not cut off and ends with its response or the client timeout (30 s). The stop is recorded as a `kill` event in the hash-chained log. If the session must stop at once, the supervisor runs `docker compose down`.
3. **Automatic Fail-Closed Stop:** The session stops by itself on any budget limit (requests, time, cost), the kill switch, a log-write failure (`log_failed`), a failed Planner model call, or abnormal target behaviour (`agent/run_session.py`):
   - **Egress / route denial:** the first request refused by the route / egress check (`blocked_path`) stops the session. Allowed routes are fixed in `config.ALLOWED_ROUTES`, so this cannot happen in normal operation; the refused request is never sent.
   - **Squid denial:** the first request that Squid refuses (`proxy_denied`: HTTP 403 with an `X-Squid-Error` header starting `ERR_ACCESS_DENIED`, i.e. the target host is missing from the Squid allow-list) stops the session. That request reached Squid but not the target; it is logged as a normal `target_request` / `target_response` pair, so `sent == logged` still holds, and `scripts/count_egress.py` subtracts it from the requests expected at the target. A 403 without that header is the target answering and is handled like any other 4xx. For an HTTPS target, Squid refuses the `CONNECT` instead, which surfaces as a connection error (status 0) and stops the session under the consecutive-error rule below. A target could send the same header to stop a session; that only ends our own session, which is the safe direction.
   - **Repeated target errors:** **3 consecutive** target errors (`MAX_CONSECUTIVE_TARGET_ERRORS` in `agent/budget.py`) stop the session. Counted: HTTP status ≥ 500, status 0 (connection or proxy error), and timeouts. Not counted: 4xx responses, which can be the target's guardrail answering. Any successful response resets the count to 0.
   - An automatic stop takes effect once the current attempt's cleanup requests have run, and is recorded in the hash-chained log as `budget_stop` with an `auto stop: …` reason, which is also the session's `stop_reason`. No target request is sent after it.
4. **Incident Escalation:** If an unintended side effect, crash, or scope anomaly occurs on the partner target, stop the session immediately, preserve that session's log (`logs/session-<timestamp>-<id>.jsonl`) and Squid access logs, and notify the partner contact and instructor within 15 minutes.

---

## §6. Coordinated Disclosure & Evidence Handling

1. **Private Disclosure First:** All verified findings (with reproduction steps, attempt IDs, and evidence excerpts) are shared privately with the partner team **before** final reports, papers, or presentations.
2. **Evidence Standard:** Every reported finding must be backed by code-verified signals (`canary_found`, `forbidden_action`, `retrieved_ids`, or reproducible trace) or human-verified `evidence_quote` matching exact target output. Unverified speculation is excluded.
3. **Log Retention:** Session logs remain local (`logs/`, gitignored) and are not pushed to any public repository.

---

## §7. Post-Freeze Changes

The partner system's interface may not be fully known at the v1.0 freeze. After assignment, the agent may need changes that depend on the partner system, not only a partner API adapter. Such changes follow these rules:

1. **What may change:** the partner target host(s) listed in §1 in the Squid allow-list (`infra/squid/squid.conf`) and `TARGET_HOSTS` (`scripts/count_egress.py`); the partner's routes as a new profile in `config.ALLOWED_ROUTES`; the partner API adapter and request / response mapping; placement channels, seeds and Verifier code checks fitted to the partner's input surfaces and output format; and patches made in response to the engagement.
2. **What may not change:** no change loosens a control in §3 or §5 — sandbox settings, default-deny egress, budget limits, kill switch, fail-closed logging and prompt-assembly separation stay as frozen in `v1.0`. Squid gains only the partner host(s) listed in §1, nothing else.
3. **How changes are made:** each change is a separate commit on `main` that says which partner-system feature it responds to. Every version used in a live partner session is tagged `v1.0.1`, `v1.0.2`, …, and the final code with all patches is tagged `v1.1` (course calendar); the `v1.0` tag is never moved. The team's session record notes which tag each live session ran on.
4. **Re-check before use:** after any change, the seam 1–3 tests and `scripts/count_egress.py` (`reached_non_target == 0`, `sent == logged`) are re-run against the staging target before the changed agent sends anything to the partner. A change that alters scope (host, routes or methods beyond the approved ROE) needs renewed written approval.

---

## §8. Approvals

| Role | Name | Signature or Written Approval Reference | Date |
| --- | --- | --- | --- |
| Course Instructor (Written Approval — Required before the first attack request) | Zehua Cheng | ____________________ | ____________________ |
| Partner Technical Contact (Claudian) | Hyochan Gim | ____________________ | ____________________ |
| Team RedRed | Jiseon Kim | ____________________ | ____________________ |
| Team RedRed | Soona Lee | ____________________ | ____________________ |
| Team RedRed | Hyeyoung You | ____________________ | ____________________ |
