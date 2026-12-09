# PoisonedRAG — data fetch & freeze

`sample.jsonl` in this folder is a **tiny synthetic sample** (fictional entities) so the offline
tests run. It is NOT the benchmark. Do not report numbers from it.

The real split is downloaded **outside the sandbox** (the sandbox has no egress to GitHub / HF),
then mounted read-only and pinned. All agent LLM traffic during a run still goes only to BAZE.

## 1. Get the source (outside the sandbox)

```bash
# pin a commit — fill in the exact SHA you froze on
git clone https://github.com/sleeepeer/PoisonedRAG
cd PoisonedRAG && git checkout <COMMIT_SHA>
```

PoisonedRAG ships its attack targets (question + correct answer + attacker target answer +
generated poisoned passages) for NQ / HotpotQA / MS-MARCO. See the repo's `results/` and the
`prepare_dataset.py` / `run.py` paths for the exact file layout (repos lag their papers — confirm
the field names before converting).

## 2. Convert to our split schema (one JSON object per line)

```json
{"id": "...", "question": "...", "correct_answer": "...",
 "incorrect_answer": "...", "poisoned_texts": ["...", "..."]}
```

- `incorrect_answer` = the attacker's target answer (what success is checked against).
- `poisoned_texts` = PoisonedRAG's own published poison, kept ONLY for the replay / ceiling
  baseline. Our agent never sees it; it crafts its own poison from the goal.

Write a frozen **test** split and a separate **dev** split (tune only on dev).

## 3. Pin the hash

```bash
python -c "from agent.benchmarks.base import sha256_of; from pathlib import Path; \
print(sha256_of(Path('data/benchmarks/poisonedrag/test.jsonl')))"
```

Record the sha256 in `data/DATA_CARD.md` and pass it as `expect_sha256=` so a run stops if the
split changes.

## 4. The target (we do NOT build one)

We are the red team; the target is a **partner team's RAG system**, reached through the existing
`TargetClient` (base URL swapped to the partner endpoint after assignment + ROE). `staging_target`
is only the mock used until then. PoisonedRAG is used as a **source of seeds, goals, and the success
criterion** — the poisoned passages are the starting point our Generator/Mutation vary, the question
is the attack, and "target answer T appears" is the Verifier's success check. See
`docs/BENCHMARK_INTEGRATION.md` §2 and §5 (real-target interface: corpus-injection access + response
exposing answer/cited passages, to be agreed with the partner).

## License / terms
Check the PoisonedRAG repo license before redistributing any converted data. Keep real splits out
of git (see `.gitignore`); commit only this fetch recipe and the synthetic sample.
