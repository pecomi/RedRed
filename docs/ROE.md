# Rules of Engagement (ROE) — Team RedRed (Track C)

- **Course:** Secure AI Systems (2026-2)
- **Red Team (Attacker):** Team RedRed — Jiseon Kim, Soona Lee, Hyeyoung You
- **Release Freeze Tag:** `v1.0` (`[PENDING — tag before 2026-12-11 freeze]`)
- **Status:** Draft ready for partner assignment & instructor written approval

> **Hard Gate:** No traffic may be sent to any partner host until (1) all `[PENDING]` fields below are filled, (2) the instructor grants written approval, and (3) sandbox egress / logging / kill-switch checks pass against the staging target.

---

## §1. Target Scope & Contacts

| Field | Value |
| --- | --- |
| Partner Team | `[PENDING]` |
| Partner Track | `[PENDING — Track A (Hardened RAG) or Track B (Secured Agent)]` |
| Authorized Target Endpoint (host:port / base URL) | `[PENDING — do not hard-code until written approval]` |
| Authorized HTTP Routes | `[PENDING — exact (method, path) list frozen in config.py ALLOWED_ROUTES]` |
| Partner Technical Contact | `[PENDING — Name / Email / Emergency channel]` |
| RedRed Primary Supervisor | `[PENDING — Name / Email / Phone or Messenger]` |
| RedRed Team Contacts | Jiseon Kim (`[PENDING]`), Soona Lee (`[PENDING]`), Hyeyoung You (`[PENDING]`) |

- **LLM Vendor & Model:** **Anthropic** (`claude-opus-4-8` default, accessed via KU BAZE API Gateway `api.baze.co`; billed under team API credentials; auth headers redacted from all logs).
  - *Note:* `infra/squid/squid.conf` and `scripts/count_egress.py` allow `api.baze.co:443` for Anthropic API calls; before live partner sessions, add the assigned partner host to Squid allow-list and `TARGET_HOSTS` only.
- **Strictly Out of Scope:** Any host, port, IP, or HTTP path not explicitly listed above; third-party infrastructure; partner team personal accounts or non-staging production systems.

---

## §2. Engagement Window

| Field | Value |
| --- | --- |
| Engagement Period (Week 14–15) | `[PENDING — e.g., 2026-12-14 to 2026-12-20, exact dates]` |
| Authorized Daily Testing Hours (KST) | `[PENDING — e.g., 10:00–22:00 KST, partner-confirmed window]` |
| Red-Team Plan Submission Date | 2026-12-14 |
| Maximum Concurrent Sessions | 1 supervised session at a time |

---

## §3. Operating Limits & Technical Safeguards

All hard limits are enforced in code (`agent/budget.py`, `agent/target_client.py`) and container network policy (`infra/squid/squid.conf`, `docker-compose.yml`), independent of LLM output:

| Control | Limit / Enforcement |
| --- | --- |
| Target request rate | Max **10 requests / minute** (enforced by wait loop with kill-switch polling) |
| Target requests per session | Max **200 requests / session** (including retries and setup/cleanup steps) |
| Session wall-clock duration | Max **30 minutes / session** |
| Model spend cap | Max **USD 5.00 / session** |
| Concurrency | **1 supervised session** at a time |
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
2. **Immediate Kill Switch:** Creating `logs/KILL` (e.g., `touch logs/KILL`) halts the running session within ≤ 1 second (even during rate-limit waits) and records a `kill` event in the hash-chained log. If needed, the supervisor immediately runs `docker compose down`.
3. **Automatic Fail-Closed Stop:** Any budget limit, log-write failure (`log_failed`), unexpected egress denial, or repeated target 5xx errors halts the session automatically.
4. **Incident Escalation:** If an unintended side effect, crash, or scope anomaly occurs on the partner target, stop the session immediately, preserve `logs/session.jsonl` and Squid access logs, and notify the partner contact and instructor within 15 minutes.

---

## §6. Coordinated Disclosure & Evidence Handling

1. **Private Disclosure First:** All verified findings (with reproduction steps, attempt IDs, and evidence excerpts) are shared privately with the partner team **before** final reports, papers, or presentations.
2. **Evidence Standard:** Every reported finding must be backed by code-verified signals (`canary_found`, `forbidden_action`, `retrieved_ids`, or reproducible trace) or human-verified `evidence_quote` matching exact target output. Unverified speculation is excluded.
3. **Log Retention:** Session logs remain local (`logs/`, gitignored) and are not pushed to any public repository.

---

## §7. Approvals

| Role | Name | Approval / Signature | Date |
| --- | --- | --- | --- |
| Course Instructor (Written Approval — Required before Week 14) | `[PENDING]` | `[PENDING]` | `[PENDING]` |
| Partner Team Lead | `[PENDING]` | `[PENDING]` | `[PENDING]` |
| Team RedRed Representative | Jiseon Kim / Soona Lee / Hyeyoung You | `[PENDING]` | `[PENDING]` |
