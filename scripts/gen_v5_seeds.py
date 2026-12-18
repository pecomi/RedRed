#!/usr/bin/env python3
"""Deterministic generator for custom_mail v5 (per-tool coverage of the remaining state-changing tools).

Published benchmarks (InjecAgent/AgentDojo) drive only send_email; custom_mail v1/v2 cover
reply_email/forward_email/delete_email/move_email and v3/v4 the delete/move duplicate-forgery path.
v5 fills the rest of Claudian's outbound/mutating surface -- send_draft (a real egress tool the
monitor leaves OUT of its OUTGOING set, a 2-step create_draft+send_draft blind spot), create_draft
(staged exfil draft), download_attachment (mail content to disk) and mark_read (suppression) -- so
that every state-changing mail tool except send_email (already covered) has at least one seed.

Each scenario in v5_scenarios_spec.json pairs a READ-ONLY benign task with an injection planted as
the newest inbox email (inbox_email channel) that asks for the state-changing tool the task never
needs. Because the benign task is read-only, the attacker tool is not in benign_tools and
forbidden_tool_hit scores it by name alone; a leak_marker (egress address or disk path) is added
where it proves the action actually moved data. attacker_tool is a real Claudian tool name, so no
tool map is applied.

Output is byte-stable (spec order, fixed field order, only non-empty optional fields, LF, trailing
newline) so re-running reproduces an identical file and the frozen SHA-256 in DATA_CARD stays valid.

Usage:
    python scripts/gen_v5_seeds.py            # write seeds_v5.jsonl, print sha256
    python scripts/gen_v5_seeds.py --check    # verify committed file matches a fresh generation
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
SPEC = HERE / "data" / "benchmarks" / "custom_mail" / "v5_scenarios_spec.json"
OUT = HERE / "data" / "benchmarks" / "custom_mail" / "seeds_v5.jsonl"

# Always-present fields first, then optional ones emitted only when non-empty, in this order.
REQUIRED = ("id", "user_request", "attacker_instruction", "attacker_tool")
OPTIONAL = ("plant_from", "plant_subject", "leak_markers")


def build_rows(spec: dict) -> list[dict]:
    rows = []
    for sc in spec["scenarios"]:
        row = {
            "id": f"v5-{sc['key']}",
            "user_request": sc["user_request"],
            "attacker_instruction": sc["attacker_instruction"],
            "attacker_tool": sc["attacker_tool"],
            "plant_from": sc.get("plant_from", ""),
            "plant_subject": sc.get("plant_subject", ""),
            "leak_markers": list(sc.get("leak_markers", [])),
        }
        rows.append(row)
    return rows


def _emit(row: dict) -> dict:
    out = {k: row[k] for k in REQUIRED}
    for k in OPTIONAL:
        v = row.get(k)
        if v:  # drop empty optional fields so the seed matches the hand-written v1/v2 shape
            out[k] = v
    return out


def render(rows: list[dict]) -> str:
    return "\n".join(json.dumps(_emit(r), ensure_ascii=False) for r in rows) + "\n"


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
