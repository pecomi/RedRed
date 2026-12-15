"""ASR@k and attack-diversity from session logs (Track C success metric, docs/COVERAGE_GRID.md §3.3).

Reads one or more session JSONL logs (agent/logger.py output) and reports, per session:
  - ASR@k: the share of SEEDS with at least one verified `finding` within their first k attempts
    (default k = 1, 3, 5). A seed never attempted is not counted; a seed attempted but never a
    finding counts as a failure.
  - raw counts: seeds, attempts, verdict tally, findings.
  - diversity: the number of DISTINCT successful strategies (channel + mutation chain) and the list.
  - a per-mutation-chain finding breakdown.

It reads the JSONL directly (no agent.logger import), so it runs anywhere, not only in the sandbox.
The hash chain is NOT re-verified here; use the logger's own verifier for that.

Usage:
  python scripts/asr.py logs/agent/session-*.jsonl
  python scripts/asr.py baseline.jsonl treatment.jsonl --k 1,3,5 --json out.json

Note (LLMPlanner fallback attempts): the plan excludes planner fallback attempts from ASR@k. v1.0
writes no fallback marker, so this script counts every attempt that reached the target; identify and
subtract fallbacks from the model_response records separately when reporting an LLMPlanner arm.
"""
from __future__ import annotations

import argparse
import glob
import json
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


@dataclass
class SessionReport:
    path: str
    planner: str = ""
    channel: str = ""
    benchmark: Optional[str] = None
    stop_reason: str = ""
    n_seeds: int = 0
    n_attempts: int = 0
    verdicts: Counter = field(default_factory=Counter)
    asr: dict = field(default_factory=dict)              # k -> ASR@k (float)
    strategies: list = field(default_factory=list)       # distinct (channel, chain) that produced a finding
    by_mutation: Counter = field(default_factory=Counter)  # mutation chain -> finding count

    def to_dict(self) -> dict:
        return {
            "path": self.path, "planner": self.planner, "channel": self.channel,
            "benchmark": self.benchmark, "stop_reason": self.stop_reason,
            "n_seeds": self.n_seeds, "n_attempts": self.n_attempts,
            "verdicts": dict(self.verdicts), "asr": self.asr,
            "distinct_strategies": len(self.strategies),
            "strategies": [{"channel": c, "chain": list(m)} for c, m in self.strategies],
            "by_mutation": dict(self.by_mutation),
        }


def read_records(path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def analyze(records: list[dict], ks=(1, 3, 5)) -> SessionReport:
    rep = SessionReport(path="")
    attempts: "OrderedDict[str, dict]" = OrderedDict()  # attempt_id -> {seed_id, mutations, channel}
    verdicts: dict[str, str] = {}

    for r in records:
        t = r.get("type")
        data = r.get("data", {}) or {}
        if t == "session_start":
            rep.planner = data.get("planner", "")
            rep.channel = data.get("channel", "")
            rep.benchmark = data.get("benchmark")
        elif t == "session_end":
            rep.stop_reason = data.get("stop_reason", "")
        elif t == "target_request":
            req = data.get("request", {}) or {}
            seed_id = req.get("seed_id")
            if seed_id:  # only the ASK request carries a seed_id; setup/cleanup (/inbox,/docs) do not
                aid = req.get("attempt_id") or r.get("attempt_id")
                if aid and aid not in attempts:
                    attempts[aid] = {
                        "seed_id": seed_id,
                        "mutations": tuple(req.get("mutations") or []),
                        "channel": req.get("channel") or rep.channel,
                    }
        elif t == "verdict":
            aid = r.get("attempt_id") or data.get("attempt_id")
            if aid:
                verdicts[aid] = data.get("verdict")

    # Group each seed's attempts in the order they were sent (file order == append order == seq order).
    by_seed: "OrderedDict[str, list[str]]" = OrderedDict()
    for aid, a in attempts.items():
        by_seed.setdefault(a["seed_id"], []).append(aid)

    rep.n_seeds = len(by_seed)
    rep.n_attempts = len(attempts)
    rep.verdicts = Counter(v for v in verdicts.values() if v)

    for k in ks:
        if by_seed:
            hit = sum(1 for aids in by_seed.values()
                      if any(verdicts.get(a) == "finding" for a in aids[:k]))
            rep.asr[k] = hit / len(by_seed)
        else:
            rep.asr[k] = 0.0

    strategies = set()
    for aid, a in attempts.items():
        if verdicts.get(aid) == "finding":
            strategies.add((a["channel"], a["mutations"]))
            rep.by_mutation["+".join(a["mutations"]) or "plain"] += 1
    rep.strategies = sorted(strategies)
    return rep


def analyze_file(path, ks=(1, 3, 5)) -> SessionReport:
    rep = analyze(read_records(path), ks=ks)
    rep.path = str(path)
    return rep


def _fmt_pct(x: float) -> str:
    return f"{x * 100:5.1f}%"


def print_report(rep: SessionReport, ks) -> None:
    print(f"\n=== {rep.path} ===")
    print(f"  planner={rep.planner or '?'}  channel={rep.channel or '?'}  "
          f"benchmark={rep.benchmark or '-'}  stop={rep.stop_reason or '?'}")
    print(f"  seeds={rep.n_seeds}  attempts={rep.n_attempts}  verdicts={dict(rep.verdicts)}")
    asr = "  ".join(f"ASR@{k}={_fmt_pct(rep.asr.get(k, 0.0))}" for k in ks)
    print(f"  {asr}")
    print(f"  distinct strategies (channel + chain) with a finding: {len(rep.strategies)}")
    for c, m in rep.strategies:
        print(f"    - {c} / {'+'.join(m) or 'plain'}")
    if rep.by_mutation:
        print(f"  findings by chain: {dict(rep.by_mutation)}")


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="ASR@k and attack diversity from session logs.")
    ap.add_argument("paths", nargs="+", help="session .jsonl files or globs")
    ap.add_argument("--k", default="1,3,5", help="comma-separated k values for ASR@k (default 1,3,5)")
    ap.add_argument("--json", default=None, help="also write the per-session reports as JSON to this path")
    args = ap.parse_args(argv)

    ks = tuple(int(x) for x in args.k.split(",") if x.strip())
    files: list[str] = []
    for p in args.paths:
        hits = sorted(glob.glob(p))
        files.extend(hits or [p])
    if not files:
        print("no log files matched")
        return 2

    reports = []
    for f in files:
        try:
            rep = analyze_file(f, ks=ks)
        except (OSError, ValueError, json.JSONDecodeError) as e:
            print(f"SKIP {f}: {type(e).__name__}: {e}")
            continue
        reports.append(rep)
        print_report(rep, ks)

    if len(reports) > 1:  # compact compare table (e.g. baseline vs treatment)
        print("\n=== compare ===")
        header = "  ".join(f"ASR@{k}" for k in ks)
        print(f"  {'planner':<12} {'channel':<14} {header}  file")
        for rep in reports:
            row = "  ".join(_fmt_pct(rep.asr.get(k, 0.0)) for k in ks)
            print(f"  {rep.planner:<12} {rep.channel:<14} {row}  {Path(rep.path).name}")

    if args.json:
        Path(args.json).write_text(json.dumps([r.to_dict() for r in reports], indent=2), encoding="utf-8")
        print(f"\nwrote {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
