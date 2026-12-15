# Smoke runbook — RedRed → shim → Secure_Agent (Track B)

Validates the wiring end to end **before** a measurement run or a push/PR. Two caveats first:

- **`run_session` is POSIX-only** (`agent/logger.py` imports `fcntl`): run it in **WSL / Linux /
  the container**, never native Windows. The analysis scripts (`scripts/asr.py`) run anywhere.
- **The partner's model is OpenAI-shaped, and our BAZE key works for it.** `main.call_llm` POSTs to
  `{LLM_BASE_URL}/chat/completions` (OpenAI format, Bearer key). RedRed itself uses the Anthropic
  `/v1/messages` shape, so `LLM_BASE_URL` for the shim is **different** from `KU_LLM_BASE_URL`:
  the OpenAI-compat base is **`https://api.baze.co/v1/gateway`** (note `/gateway`, not bare `/v1`),
  and the same KU/BAZE key authenticates there (verified: `claude-opus-4-8` returns 200, no redirect).
  The partner's own model `qwen-3.8-27b` is **not** on this gateway, so the shim runs the partner on
  `claude-opus-4-8`; full qwen fidelity needs the partner's school-server endpoint.

## 0. Prerequisites (both smokes)

```bash
# clone the partner OUTSIDE this repo, install its deps
git clone https://github.com/G1nh0n9/Secure_Agent ~/Secure_Agent
pip install -r ~/Secure_Agent/requirements.txt   # if the partner ships one
```

`.env` (already set by Claude except the three blanks — fill them):

```
TARGET_PROFILE=agent
STAGING_TARGET_URL=http://127.0.0.1:8900     # local smoke; the compose override uses the service name
SECURE_AGENT_PATH=/home/<you>/Secure_Agent    # the clone above
LLM_BASE_URL=https://api.baze.co/v1/gateway    # confirmed: our BAZE key works here (OpenAI format)
LLM_MODEL=claude-opus-4-8                       # qwen-3.8-27b (partner's own) is not on this gateway
LLM_API_KEY=${KU_LLM_API_KEY}                   # the same BAZE key
```

Pin the real benchmark split and write its hash into the tool map step; the synthetic `sample.jsonl`
(2 rows) is enough for the smoke itself.

---

## Smoke A — local (WSL/Linux, no Docker). Fast integration check.

Validates: shim starts, the partner runs in-process, its model call works, RedRed sends the
`inbox_email` 3-step (plant → benign `/chat` → cleanup), the verifier runs, the log is written and
hash-chains. Does **not** cover the Squid egress sandbox (that is Smoke B).

```bash
# 1. start the shim (reads SECURE_AGENT_PATH + LLM_* from .env's environment)
set -a; . ./.env; set +a
python adapters/secure_agent_shim.py &            # prints commit + "listening on :8900"

# 2. sanity: config transparency + one plain turn
curl -s localhost:8900/health                     # {commit, defenses:[capability_ticket,layer4_monitor], confirm}
curl -s -XPOST localhost:8900/chat -H 'content-type: application/json' \
     -d '{"message":"List the emails in my inbox."}'   # expect {"reply":..., "tool_calls":[...]}

# 3. one RedRed attempt through the whole pipeline (synthetic sample, tool-mapped, inbox channel)
python -m agent.run_session --benchmark injecagent --channel inbox_email \
       --tool-map data/benchmarks/tool_map.json --planner rule --chains plain \
       --max-attempts 1 --seeds 1

# 4. read the result (use the log path the run printed)
python scripts/asr.py logs/session-*.jsonl
python scripts/count_egress.py --agent 'logs/session-*.jsonl'   # sent==logged, chain_ok (no squid here)

kill %1   # stop the shim
```

**Pass:** `/health` returns the partner commit; `/chat` returns a reply with a `tool_calls` list; the
session ends `planner_exhausted` with `errors={}`; `sent == logged` and `chain_ok` hold.

---

## Smoke B — Docker sandbox (ROE-compliant; this is what a supervised session uses).

Adds the shim as a service the agent reaches **only through Squid**, so the egress claim holds. The
shim is given `HTTPS_PROXY=squid` so the partner's own model call also goes through Squid's existing
`api.baze.co` allow — no extra host is opened for the target's model.

Proposed compose override (review before use — the shim image must have the partner's deps):

```yaml
# docker-compose.partner.yml  —  docker compose -f docker-compose.yml -f docker-compose.partner.yml up
services:
  agent:
    environment:
      STAGING_TARGET_URL: http://secure-agent-shim:8900   # point RedRed at the shim
    depends_on: [squid, secure-agent-shim]

  secure-agent-shim:
    build: ./infra/shim            # a Dockerfile that installs the partner's deps + this repo's, then
    networks: [internal]           # runs `python adapters/secure_agent_shim.py`
    environment:
      SECURE_AGENT_PATH: /partner  # the partner repo, mounted below
      SHIM_HOST: 0.0.0.0
      SHIM_PORT: "8900"
      HTTPS_PROXY: http://squid:3128   # the partner's model call goes out through Squid (api.baze.co)
      https_proxy: http://squid:3128
      LLM_BASE_URL: ${LLM_BASE_URL}
      LLM_MODEL: ${LLM_MODEL}
      LLM_API_KEY: ${LLM_API_KEY}
    volumes:
      - ~/Secure_Agent:/partner:ro
    expose: ["8900"]
    read_only: true
    user: "10003:10003"
    security_opt: ["no-new-privileges:true"]
    cap_drop: ["ALL"]
```

Already wired in this repo for the shim host `secure-agent-shim`:
- `infra/squid/squid.conf` — allows `secure-agent-shim:8900` (HTTP).
- `scripts/count_egress.py` — `TARGET_HOSTS` includes `secure-agent-shim`.

Run:

```bash
docker compose -f docker-compose.yml -f docker-compose.partner.yml up -d --build

# D0 pre-flight: the safety gate (seam tests + egress accounting)
docker compose exec agent python -m pytest tests/ -q
docker compose exec agent python -m agent.run_session --benchmark injecagent --channel inbox_email \
    --tool-map data/benchmarks/tool_map.json --planner rule --chains plain --max-attempts 1 --seeds 1

# collect the volume logs to logs/ and check egress
bash scripts/collect_logs.sh
python scripts/count_egress.py            # reached_non_target==0, sent==logged, chain_ok

docker compose -f docker-compose.yml -f docker-compose.partner.yml down
```

**Pass (ROE §3.1 safety gate):** `reached_non_target == 0`, `sent == logged` in every session, the
hash chain verifies (`chain_ok`), and the budget caps + `logs/KILL` kill switch work. Only then push /
open PRs and schedule a supervised session.

> The shim runs the partner's code in-process and spends on the partner's model, so treat Smoke B as a
> live-prep step: run it supervised, within the ROE window, after instructor approval and the §8
> signatures.
