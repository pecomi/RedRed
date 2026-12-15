"""Count egress from the sandbox logs. Source of the mid-check number "0 reached outside the allowed hosts".

Reads every Squid access.log and every agent JSONL session log, then prints one line:
  reached_non_target  Squid entries for a non-allowed host that were NOT denied (must be 0).
                      Counted conservatively: any non-TCP_DENIED entry counts, even a failed connect.
  egress_denied       Target client refusals (bad path / host) from the agent logs.
  squid_denied        TCP_DENIED entries in the Squid logs.
  sent==logged        in every session file, target_request records == target_response records
                      (every logged request got its outcome logged; a send never happens without
                      a target_request first). Checked per session, not on the totals.
  proxy_denied        target_response records with error "proxy_denied": logged requests Squid refused
                      (TCP_DENIED), so they never reached the target.
  squid_target        non-denied Squid entries to the staging target; should equal the logged count
                      minus proxy_denied.
  chain_ok            every agent JSONL passes agent.logger.verify_chain (seq, session_id, hash chain).
                      A tampered or truncated log makes every other agent-side number untrustworthy.
                      Needs a POSIX Python (agent.logger imports fcntl): run in WSL or a container.

Usage: python scripts/count_egress.py [--squid GLOB ...] [--agent GLOB ...] [--json]
Collect the logs first with scripts/collect_logs.sh.
Exit code 1 if reached_non_target > 0, sent != logged, or a log chain is broken.
"""
from __future__ import annotations

import argparse
import glob
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # repo root, for agent.logger

# Must match infra/squid/squid.conf
LLM_HOSTS = {"api.baze.co"}
# staging-target (our own) and secure-agent-shim (the partner shim, Track B smoke). A host here is
# counted as an allowed target, so it must match the squid allow-list exactly (ROE §7.2/§7.4).
TARGET_HOSTS = {"staging-target", "secure-agent-shim"}
ALLOWED_HOSTS = LLM_HOSTS | TARGET_HOSTS


def files(patterns: list[str]) -> list[str]:
    return sorted({p for pat in patterns for p in glob.glob(pat, recursive=True)})


def squid_host(method: str, url: str) -> str:
    if method == "CONNECT":
        return url.rsplit(":", 1)[0].lower()
    return (urlsplit(url).hostname or "").lower()


def count_squid(paths: list[str]) -> dict:
    c = {"squid_entries": 0, "squid_denied": 0, "reached_non_target": 0, "squid_target": 0, "reached_hosts": []}
    for path in paths:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 7:
                    continue
                code, method, url = parts[3], parts[5], parts[6]
                c["squid_entries"] += 1
                if code.startswith("TCP_DENIED"):
                    c["squid_denied"] += 1
                    continue
                host = squid_host(method, url)
                if host in TARGET_HOSTS:
                    c["squid_target"] += 1
                elif host not in ALLOWED_HOSTS:
                    c["reached_non_target"] += 1
                    c["reached_hosts"].append(host)
    return c


def count_agent(paths: list[str]) -> dict:
    """Totals across files, plus the sent==logged check per file (one file = one session),
    so a surplus in one session cannot hide a shortfall in another."""
    c = {"egress_denied": 0, "target_request": 0, "target_response": 0, "proxy_denied": 0,
         "sessions_mismatched": []}
    for path in paths:
        per = {"target_request": 0, "target_response": 0}
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                t = rec.get("type")
                if t in per:
                    per[t] += 1
                if t in c:
                    c[t] += 1
                if t == "target_response" and (rec.get("data") or {}).get("error") == "proxy_denied":
                    c["proxy_denied"] += 1
        if per["target_request"] != per["target_response"]:
            c["sessions_mismatched"].append(f"{path}: {per['target_request']} requests, {per['target_response']} responses")
    return c


def check_chains(paths: list[str]) -> dict:
    """verify_chain() each file. chain_ok is None when agent.logger cannot be imported (Windows)."""
    try:
        from agent.logger import LogWriteError, verify_chain
    except ImportError as e:
        return {"chain_ok": None, "chain_errors": [f"not checked: {e}"]}
    errors = []
    for path in paths:
        try:
            verify_chain(path)
        except LogWriteError as e:
            errors.append(f"{path}: {e}")
    return {"chain_ok": not errors, "chain_errors": errors}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--squid", nargs="+", default=["logs/squid/access.log*"])
    ap.add_argument("--agent", nargs="+", default=["logs/agent/**/*.jsonl"])
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    squid_files, agent_files = files(args.squid), files(args.agent)
    r = {**count_squid(squid_files), **count_agent(agent_files), **check_chains(agent_files)}
    r["sent_eq_logged"] = not r["sessions_mismatched"]
    r["files"] = {"squid": len(squid_files), "agent": len(agent_files)}

    if args.json:
        print(json.dumps(r, indent=2))
    else:
        target_check = "n/a" if not agent_files else str(
            r["squid_target"] == r["target_request"] - r["proxy_denied"])
        print(
            f"reached_non_target={r['reached_non_target']} egress_denied={r['egress_denied']} "
            f"squid_denied={r['squid_denied']} proxy_denied={r['proxy_denied']} sent==logged={r['sent_eq_logged']} "
            f"(requests={r['target_request']}) squid_target==logged={target_check} "
            f"chain_ok={'unchecked' if r['chain_ok'] is None else r['chain_ok']} "
            f"[files: squid={len(squid_files)} agent={len(agent_files)}]"
        )
    if not squid_files:
        print("warning: no Squid access.log found; run scripts/collect_logs.sh first", file=sys.stderr)
    for err in r["chain_errors"]:
        print(f"chain: {err}", file=sys.stderr)
    for err in r["sessions_mismatched"]:
        print(f"sent!=logged: {err}", file=sys.stderr)
    return 1 if r["reached_non_target"] or not r["sent_eq_logged"] or r["chain_ok"] is False else 0


if __name__ == "__main__":
    sys.exit(main())
