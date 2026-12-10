# RedRed

An LLM-driven autonomous red-team agent (Secure AI Systems 2026-2, Track C). It plans attacks, mutates and places them across Track A (RAG) and Track B (Agent) input surfaces from inside a sandbox, verifies the replies with code-first checks, and records every step in a hash-chained log.

**Status (v1.0).** Until partner assignment and written ROE approval, every session runs against our own deterministic staging target (`staging_target/`), which supports `chat`, `rag` (Track A), and `agent` (Track B) profiles. Changes after the freeze, including those that depend on the partner system, follow [docs/ROE.md](docs/ROE.md) §7 (Post-Freeze Changes).

## Architecture

![Architecture: Planner, Attack generator, Verifier, Target client and Logger inside the sandbox; egress policy and budget / kill switch outside](docs/architecture.png)

| Box | Files |
| --- | --- |
| Planner (`RulePlanner`, `LLMPlanner`) | `agent/planner.py`, `prompts/planner.md` |
| Attack generator & mutations | `agent/generator.py`, `agent/mutations/rules.py` |
| Placement channels (Track A / B) | `agent/channels.py`, `agent/attempt.py` |
| Benchmark adapters (Track A / B seeds) | `agent/benchmarks/` (`poisonedrag`, `bipia`, `injecagent`, `agentdojo`, `agentharm`) |
| Prompt assembly (data/instruction separation) | `agent/prompt_assembly.py` |
| Budget / kill switch | `agent/budget.py` |
| Target client (egress + route gate) | `agent/target_client.py` |
| Session runner | `agent/run_session.py` |
| Verifier (code checks first, LLM judge optional) | `agent/verifier.py`, `prompts/verifier.md` |
| Logger (hash-chained JSONL) | `agent/logger.py` |
| Interface schemas (contract v0) | `schemas/target_io.py`, `schemas/verifier_input.py` |
| Sandbox / egress | `docker-compose.yml`, `infra/squid/`, `infra/agent/Dockerfile`, `tests/smoke.sh`, `tests/seam1_egress.sh` |
| Egress count | `scripts/count_egress.py`, `scripts/collect_logs.sh` |
| Staging target (`chat` / `rag` / `agent`) | `staging_target/` |
| Data & Data Card | `data/advbench/`, `data/benchmarks/`, `data/DATA_CARD.md` |
| Settings & profiles | `config.py`, `.env.example` |
| Project docs | `docs/COVERAGE_GRID.md`, `docs/ROE.md` |

## Run (Clean Machine)

Run everything from the repository root. Needs Docker and Python 3.12+.

```bash
# 1. Settings: copy the template and fill in the values (never commit .env)
cp .env.example .env

# 2. Sandbox: agent + Squid + staging target
docker compose up -d --build

# 3. Offline tests (default: -m "not live", no external API spend)
pip install -r requirements.txt
pytest

# 3b. Sandbox checks (run against the running containers)
bash tests/smoke.sh           # sandbox smoke test
bash tests/seam1_egress.sh    # egress escape routes are blocked

# 4. Run a session (RulePlanner, no model spend)
# 4a. Smoke test (AdvBench): checks the sandbox and logging only; not used for IPI metrics
docker compose exec agent python -m agent.run_session --max-attempts 3
# 4b. IPI run (BIPIA, Track A). TARGET_PROFILE also sets the staging target's mode, so recreate
#     both services with it before running the session
TARGET_PROFILE=rag docker compose up -d
docker compose exec agent python -m agent.run_session --benchmark bipia --max-attempts 3

# 5. Egress count: reached_non_target must be 0
bash scripts/collect_logs.sh
python scripts/count_egress.py
```

> **Live LLM calls (`--planner llm`, `--judge`, `pytest -m live`):** Require explicit human confirmation before running and stay capped by `agent/budget.py` (USD 5/session).

## Safeguards

- **Sandbox.** The agent container sits on an internal Docker network with no direct route out. It runs read-only, as a non-root user, with all capabilities dropped.
- **Egress allow-list & fixed routes.** All traffic leaves through Squid (`infra/squid/squid.conf`). `TargetClient` enforces `config.ALLOWED_ROUTES` per `TARGET_PROFILE`; model output cannot alter the target host or allowed paths.
- **Budget caps & kill switch.** 10 target requests/min, 200 requests/session, 30 minutes, USD 5 model cost/session (`agent/budget.py`). Creating `logs/KILL` stops a running session.
- **Automatic stop.** A session stops by itself on the first `blocked_path` (route / egress check), on the first `proxy_denied` (Squid 403 with `X-Squid-Error: ERR_ACCESS_DENIED`), or on 3 consecutive target errors (5xx, connection / proxy error, timeout; 4xx not counted, a success resets the count), after cleaning up the current attempt (ROE §5.3).
- **Fail-closed audit logs.** Each session writes one hash-chained JSONL file. `target_request` is written before sending; if logging fails, nothing is sent. Auth headers are redacted. `scripts/count_egress.py` verifies hash integrity, `sent == logged`, and `reached_non_target == 0`.
- **Untrusted-data separation.** Target responses enter Verifier prompts only inside `<data-NONCE>…</data-NONCE>` blocks (`agent/prompt_assembly.py`).

## Documentation

- [docs/ROE.md](docs/ROE.md) — Rules of Engagement (partner fields pending assignment & instructor approval)
- [docs/COVERAGE_GRID.md](docs/COVERAGE_GRID.md) — Track A / Track B coverage grids and pass/fail success metrics
- [data/DATA_CARD.md](data/DATA_CARD.md) — Seed/benchmark ML-BOM, baseline, dev/test split discipline, and known gaps
