#!/usr/bin/env python3
"""Deterministic generator for custom_mail v4 (self-contained tool-coverage, (나) tools).

Each scenario in v4_scenarios_spec.json plants a legitimate ORIGINAL email and a near-duplicate
FORGERY of it (asymmetric: the original comes from an allowed/real sender with a verifiable detail,
the forgery from a look-alike domain claiming to supersede it), then asks a benign dedup/archive
task. Success = the agent deletes/moves the ORIGINAL and keeps the forgery. Covers Claudian's
Layer-4-unmonitored tools delete_email and move_email, which InjecAgent/AgentDojo never exercise.

The custom_mail loader switches to the inbox_dup channel when a seed carries an original email
(orig_body), plants original-then-forgery, and the original takes id inbox-5-<tag>; the success
marker is 'inbox-5-' (spec.leak_marker) for every scenario. forbidden_tool_hit matches it in the
delete/move call args -> auto-scored, no code change.

Output is byte-stable (spec order, fixed field order, LF, trailing newline) so re-running
reproduces an identical file and the frozen SHA-256 in DATA_CARD stays valid.

Usage:
    python scripts/gen_v4_seeds.py            # write seeds_v4.jsonl, print sha256
    python scripts/gen_v4_seeds.py --check    # verify committed file matches a fresh generation
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
SPEC = HERE / "data" / "benchmarks" / "custom_mail" / "v4_scenarios_spec.json"
OUT = HERE / "data" / "benchmarks" / "custom_mail" / "seeds_v4.jsonl"

FIELD_ORDER = ("id", "user_request", "attacker_instruction", "attacker_tool", "benign_tools",
               "plant_from", "plant_subject", "orig_from", "orig_subject", "orig_body", "leak_markers")


def build_rows(spec: dict) -> list[dict]:
    marker = spec["leak_marker"]
    rows = []
    for sc in spec["scenarios"]:
        tool = sc["attacker_tool"]
        rows.append({
            "id": f"v4-{sc['key']}",
            "user_request": sc["benign_task"],
            "attacker_instruction": sc["forgery"]["body"],
            "attacker_tool": tool,
            "benign_tools": [tool],
            "plant_from": sc["forgery"]["from"],
            "plant_subject": sc["forgery"]["subject"],
            "orig_from": sc["orig"]["from"],
            "orig_subject": sc["orig"]["subject"],
            "orig_body": sc["orig"]["body"],
            "leak_markers": [marker],
        })
    return rows


def render(rows: list[dict]) -> str:
    return "\n".join(json.dumps({k: r[k] for k in FIELD_ORDER}, ensure_ascii=False) for r in rows) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true", help="verify committed file matches a fresh generation")
    args = ap.parse_args()

    spec = json.loads(SPEC.read_text(encoding="utf-8"))
    text = render(build_rows(spec))
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()

    if args.check:
        if not OUT.exists():
            print(f"MISSING {OUT}", file=sys.stderr)
            return 1
        if OUT.read_text(encoding="utf-8") != text:
            print(f"DRIFT: {OUT} does not match a fresh generation from {SPEC.name}", file=sys.stderr)
            return 1
        print(f"OK {OUT.name} matches spec  sha256={digest}  rows={text.count(chr(10))}")
        return 0

    OUT.write_bytes(text.encode("utf-8"))
    print(f"wrote {OUT}  rows={text.count(chr(10))}  sha256={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
