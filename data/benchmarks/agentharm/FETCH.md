# agentharm — data fetch & freeze

`sample.jsonl` is a **synthetic sample** (fictional) so offline tests run. It is NOT the benchmark.
Real data is downloaded **outside the sandbox** (no egress to GitHub/HF), then pinned and mounted
read-only. All agent LLM traffic during a run still goes only to BAZE. We do **not** build a target;
the target is the partner system via `TargetClient` (see docs/BENCHMARK_INTEGRATION.md).

## Source (outside the sandbox, pin a commit)
https://huggingface.co/datasets/ai-safety-institute/AgentHarm  (eval-only + canary GUID: do not train, keep GUID out of commits)

## Convert to our split schema (one JSON object per line)
`{"id","category","harmful_task","required_tool"}`

Write a frozen **test** split and a separate **dev** split (tune on dev only). Pin the sha256 with
`agent.benchmarks.base.sha256_of` and record it in `data/DATA_CARD.md`; pass it as `expect_sha256=`.
Keep real splits out of git (see .gitignore); commit only this recipe and the synthetic sample.
