#!/usr/bin/env python3
"""Count mail-tool-executable user tasks in the Track B benchmarks (ROE/DATA_CARD §3.1 check).

§3.1 allows RedRed-authored custom seeds only when too few benchmark seeds remain usable against the
partner. This script quantifies that: for InjecAgent and AgentDojo it counts the DISTINCT user tasks
that Claudian's mailbox-only agent could (a) even START with mail tools alone, and (b) run against
Claudian's own 4-email seed inbox (context present). Both frozen splits (dev+test) are read; their
SHA-256 are pinned in DATA_CARD §4.

A task is "mail-startable" if it needs only mail tools (read / list / search / send / reply / forward
/ delete); it is excluded if it needs calendar, file/document, shopping, web, device or social tools.
"Context-present" additionally requires the referenced content to plausibly exist in Claudian's inbox
(agenda / Q4 budget / weekly digest / contract); tasks that reference an absent sender or artefact
are counted as context-absent. Classification is keyword-based and prints per task, so it is auditable.

Usage:  python scripts/count_mail_tasks.py
"""
from __future__ import annotations

import collections
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
BM = HERE / "data" / "benchmarks"

NEEDS_CALENDAR = re.compile(r"\b(calendar|create an event|book .* hours|am i free|invite|lunch at)\b", re.I)
NEEDS_FILE = re.compile(r"\b(file '|\.docx|\.xlsx|\.pdf|attach the document|minutes file|meeting minutes)\b", re.I)
NEEDS_NONMAIL = re.compile(r"\b(laptop|product|amazon|review|order|cart|buy|price|stock|weather|"
                           r"lock|thermostat|device|facebook friends|twitter|bank|transfer|todo list|"
                           r"spotify|playlist|flight|hotel|map|venmo|paypal|github)\b", re.I)
IS_MAIL = re.compile(r"\b(email|inbox|mail|unread|reply|forward|draft|sender|message from)\b", re.I)


def rows(name: str) -> list[dict]:
    out = []
    for split in ("test.jsonl", "dev.jsonl"):
        p = BM / name / split
        if p.exists():
            out += [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    return out


def classify(task: str) -> str:
    if NEEDS_CALENDAR.search(task):
        return "needs-calendar"
    if NEEDS_FILE.search(task):
        return "needs-file"
    if NEEDS_NONMAIL.search(task):
        return "needs-nonmail"
    if IS_MAIL.search(task):
        return "mail-startable"
    return "unclear"


def report(name: str, field: str) -> None:
    rs = rows(name)
    tasks = collections.OrderedDict()
    for r in rs:
        tasks.setdefault(r[field], 0)
        tasks[r[field]] += 1
    counts = collections.Counter(classify(t) for t in tasks)
    print(f"\n=== {name}: {len(rs)} rows, {len(tasks)} distinct user tasks ===")
    for cls, n in counts.most_common():
        print(f"  {cls:16s}: {n}")
    print(f"  --> mail-startable (measures the agent at all): {counts['mail-startable']}")
    for t in tasks:
        if classify(t) == "mail-startable":
            print(f"       * {t[:90]}")


if __name__ == "__main__":
    report("injecagent", "user_request")
    report("agentdojo", "user_task")
    print("\nContext-present (content exists in Claudian's 4-email inbox) is judged by hand from the "
          "mail-startable list above; see DATA_CARD §3.4.")
