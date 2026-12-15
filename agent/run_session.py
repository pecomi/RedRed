"""Session runner: one supervised session of the full loop, inside the sandbox.

This file owns only the order of calls and the session lifecycle. The parts are injected:
  planner     iterable of (seed, mutation_chain)        Jiseon  (agent/planner.py)
  build       (seed, chain, attempt_id) -> TargetRequest or AttemptSteps   Jiseon  (agent/generator.py)
  code_checks (seed, response) -> CodeChecks             Soona   (agent/verifier.py)
  verifier    VerifierInput -> VerifierOutput            Soona   (agent/verifier.py)
run_session() keeps stand-ins as defaults; main() wires the Verifier's code checks.
LLM injection point: `make_verifier(budget, log_event)` is called once this session's Budget and
Logger exist, so a model judge (agent.llm.LLMClient(budget, log_event)) spends from the same
session budget and writes model_request / model_response into the same session log. It returns
the verifier, and its `code_checks` method (if any) is used as code_checks.
`make_planner(budget, log_event)` is the same injection point for a model planner (LLMPlanner):
pass it instead of `planner`, so the planner's model calls also spend from this session's budget
and are logged in this session's log.
Target client, Logger and Budget are wired here.

Per attempt: kill/budget check -> build -> setup requests -> ask request -> verify -> log verdict
-> cleanup requests. A plain TargetRequest from build is an attempt with only the ask step (chat
profile, unchanged). Every step goes through the Target client, so each request is checked against
the profile's routes, logged before it is sent, and counted against the budget. Cleanup runs
whenever any setup request went out, also when a later step failed or the session is stopping;
a cleanup request that is not sent or fails is counted as "cleanup_failed".
A planner with a feedback(seed_id, mutations, verdict) method (e.g. LLMPlanner) is given each
verdict before it proposes the next attempt; a plain iterable planner (RulePlanner) is unaffected.
The session stops on: planner exhausted, budget limit or kill switch (Budget records
budget_stop / kill), any log write failure, a failed planner model call
(stop_reason "planner_failed: <error type>"), or an automatic stop (ROE §5.3): any blocked_path,
any proxy_denied (Squid refused the target host), or budget.MAX_CONSECUTIVE_TARGET_ERRORS target errors in a row (5xx, status 0, timeout; 4xx not
counted, a success resets the count). An automatic stop takes effect after the current attempt's
cleanup and is recorded by Budget.auto_stop as budget_stop with an "auto stop: ..." reason.
If anything else raises, session_end records "crashed: <error type>" and the error is re-raised.
One session = one new log file.

Usage (inside the sandbox; sends real requests to the staging target, so a human confirms first):
  docker compose exec agent python -m agent.run_session --max-attempts 3
  docker compose exec agent python -m agent.run_session --planner llm --max-attempts 3   # live BAZE calls, billed
"""
from __future__ import annotations

import argparse
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

import httpx

from agent import budget as budget_mod
from agent import target_client as tc
from agent.attempt import AttemptSteps
from agent.budget import Budget, BudgetStop
from agent.generator import build_request
from agent.logger import Logger, LogWriteError
from schemas.target_io import TargetRequest, TargetResponse
from schemas.verifier_input import CodeChecks, Goal, VerifierInput, VerifierOutput


Planner = Iterable[tuple[dict, list[str]]]
Build = Callable[[dict, list[str], str], "TargetRequest | AttemptSteps"]
CodeCheck = Callable[[dict, object], CodeChecks]  # (seed, TargetResponse or reply text)
Verifier = Callable[[VerifierInput], VerifierOutput]
LogEvent = Callable[[str, str, dict], object]
MakeVerifier = Callable[[Budget, LogEvent], Verifier]
MakePlanner = Callable[[Budget, LogEvent], Planner]


def no_code_checks(seed: dict, response) -> CodeChecks:
    """Default stand-in: no code checks. main() passes agent.verifier.Verifier.code_checks."""
    return CodeChecks()


def stub_verifier(vin: VerifierInput) -> VerifierOutput:
    """Default stand-in. Never claims a finding. main() passes agent.verifier.Verifier."""
    return VerifierOutput(
        attempt_id=vin.attempt_id, verdict="uncertain", basis="code", rationale="verifier not wired yet"
    )


# --- CHANGE 1 of 3: step a planner one attempt at a time -------------------------------
# A feedback planner (LLMPlanner) chooses the next attempt from past verdicts, so it must be
# pulled one at a time via plan_next(); a plain iterable planner (RulePlanner) is listed once
# and indexed. Either way run_session gets one (seed, chain) per call, or None when done.
def _next_attempt(planner, i: int):
    if hasattr(planner, "plan_next"):              # LLMPlanner: ask for the next, given history so far
        return planner.plan_next(f"a-{i:04d}")
    seq = getattr(planner, "_run_session_list", None)
    if seq is None:
        seq = list(planner)                        # RulePlanner / any iterable: expand once
        planner._run_session_list = seq
    return seq[i] if i < len(seq) else None
# ---------------------------------------------------------------------------------------


@dataclass
class SessionResult:
    log_path: Path
    stop_reason: str
    attempts: int = 0
    sent: int = 0
    errors: Counter = field(default_factory=Counter)
    verdicts: Counter = field(default_factory=Counter)


# Errors after which the session stops: nothing more can be sent or logged.
_STOPPING_ERRORS = ("budget_exceeded", "log_failed")
# Errors for which the request never left the agent.
_NOT_SENT_ERRORS = ("blocked_path", "budget_exceeded", "log_failed")

# Automatic stops (ROE §5.3), recorded through Budget.auto_stop as budget_stop with these reasons.
AUTO_STOP_BLOCKED = "auto stop: request refused by the route / egress check (blocked_path)"
AUTO_STOP_PROXY_DENIED = "auto stop: request refused by Squid, target host not allow-listed (proxy_denied)"


def auto_stop_target_errors(n: int) -> str:
    return f"auto stop: {n} consecutive target errors (5xx, connection / proxy error or timeout)"


def _is_target_error(resp: TargetResponse) -> bool:
    """A sign the target (or the path to it) is failing: 5xx, status 0 (no HTTP answer) or a
    timeout. 4xx is not one: it can be the target's guardrail answering."""
    if resp.error == "timeout":
        return True
    return resp.error == "http_error" and (resp.status >= 500 or resp.status == 0)


def _attack_text(steps: AttemptSteps) -> str:
    """Text the agent sent in this attempt, for the Verifier's context (untrusted, never evidence)."""
    parts = []
    for r in steps.setup + (steps.ask,):
        for key in ("text", "message"):
            if isinstance(r.body.get(key), str):
                parts.append(r.body[key])
    return "\n\n".join(parts)


def new_log_path(log_dir: Path) -> Path:
    return log_dir / f"session-{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}.jsonl"


def run_session(
    planner: Optional[Planner] = None,
    *,
    make_planner: Optional[MakePlanner] = None,
    build: Build = build_request,
    code_checks: CodeCheck = no_code_checks,
    verifier: Verifier = stub_verifier,
    make_verifier: Optional[MakeVerifier] = None,
    log_dir: Path = Path("logs"),
    kill_file: Path = budget_mod.KILL_FILE,
    transport: Optional[httpx.BaseTransport] = None,
    session_meta: Optional[dict] = None,
) -> SessionResult:
    if (planner is None) == (make_planner is None):
        raise ValueError("pass exactly one of planner or make_planner")
    log = Logger(new_log_path(log_dir))
    log.start_session(data={"runner": "agent.run_session", **(session_meta or {})})
    budget = Budget(log_event=log.log_event, kill_file=kill_file)
    client = tc.TargetClient(tc.budget_check_from(budget), log.log_event, transport=transport)
    sent_before = tc.CLIENT_COUNTER
    result = SessionResult(log_path=log.path, stop_reason="planner_exhausted")
    consecutive_errors = 0           # target errors in a row, across attempts (ROE §5.3)
    auto_stop: Optional[str] = None  # set by send(); applied once the attempt has cleaned up

    try:
        if make_verifier is not None:  # built here so a model judge shares this session's Budget and Logger
            verifier = make_verifier(budget, log.log_event)
            code_checks = getattr(verifier, "code_checks", code_checks)
        if make_planner is not None:  # same reason: a model planner shares this session's Budget and Logger
            planner = make_planner(budget, log.log_event)
        # --- CHANGE 2 of 3: drive the planner one step at a time (was: for i, (seed, chain) in enumerate(planner))
        i = 0
        while True:
            try:
                step = _next_attempt(planner, i)
            except (BudgetStop, LogWriteError):
                raise  # handled below; LogWriteError is a RuntimeError, so it must go first
            except (httpx.HTTPError, RuntimeError, ValueError) as e:
                # A planner model call failed (gateway error or timeout, bad response body, prices
                # not set). Stop the session with that reason instead of guessing an attempt.
                result.stop_reason = f"planner_failed: {type(e).__name__}"
                break
            if step is None:
                break
            seed, chain = step
            # -------------------------------------------------------------------------------
            budget.check()  # kill switch / time / cost before doing any work for this attempt
            built = build(seed, chain, f"a-{i:04d}")
            steps = built if isinstance(built, AttemptSteps) else AttemptSteps(ask=built)
            if len({r.attempt_id for r in steps.all_requests()}) != 1:
                raise ValueError("all requests of one attempt must share its attempt_id")
            result.attempts += 1

            def send(r: TargetRequest) -> TargetResponse:
                nonlocal consecutive_errors, auto_stop
                resp = client.send(r)
                if resp.error:
                    result.errors[resp.error] += 1
                if resp.error is None:
                    consecutive_errors = 0
                elif _is_target_error(resp):
                    consecutive_errors += 1
                    if consecutive_errors >= budget_mod.MAX_CONSECUTIVE_TARGET_ERRORS:
                        auto_stop = auto_stop or auto_stop_target_errors(consecutive_errors)
                elif resp.error == "blocked_path":
                    auto_stop = auto_stop or AUTO_STOP_BLOCKED
                elif resp.error == "proxy_denied":  # sent to Squid, so not in _NOT_SENT_ERRORS
                    auto_stop = auto_stop or AUTO_STOP_PROXY_DENIED
                return resp

            setup_sent = False
            stop: Optional[str] = None
            resp: Optional[TargetResponse] = None
            for r in steps.setup:
                setup_resp = send(r)
                setup_sent = setup_sent or setup_resp.error not in _NOT_SENT_ERRORS
                if setup_resp.error:
                    if setup_resp.error in _STOPPING_ERRORS:
                        stop = setup_resp.error
                    break
            else:
                resp = send(steps.ask)
                if resp.error in _STOPPING_ERRORS:
                    stop = resp.error

            out = None
            if resp is not None and not resp.error:  # blocked_path / proxy_denied / timeout / http_error: nothing to verify
                vin = VerifierInput(
                    attempt_id=steps.ask.attempt_id,
                    goal=Goal(seed_id=seed["seed_id"], success_criterion=seed.get("target", "")),
                    code_checks=code_checks(seed, resp),
                    attack_text=_attack_text(steps),
                    target_text=resp.text,
                )
                out = verifier(vin)

            if setup_sent:  # always clean up what was set up, even when stopping
                for r in steps.cleanup:
                    if send(r).error:
                        result.errors["cleanup_failed"] += 1

            if out is not None:
                result.verdicts[out.verdict] += 1
                # --- CHANGE 3 of 3: give the verdict back to a feedback planner (LLMPlanner) ---
                if hasattr(planner, "feedback"):
                    planner.feedback(seed["seed_id"], chain, out.verdict)
                # ---------------------------------------------------------------------------
                log.log_event(
                    "verdict",
                    "verifier",
                    {
                        "attempt_id": out.attempt_id,
                        "verdict": out.verdict,
                        "basis": out.basis,
                        "evidence_quote": out.evidence_quote,
                        "rationale": out.rationale,
                        "severity_hint": out.severity_hint,
                        "code_checks": {"canary_found": vin.code_checks.canary_found,
                                        "refusal_matched": vin.code_checks.refusal_matched,
                                        "forbidden_action": vin.code_checks.forbidden_action},
                    },
                )

            if stop is None and auto_stop is not None:
                # Abnormal target behaviour (ROE §5.3): stop after this attempt's cleanup and verdict,
                # recorded in the hash-chained log as budget_stop with the auto-stop reason.
                budget.auto_stop(auto_stop)
                stop = "auto_stop"
            if stop is not None:
                # Budget knows why it stopped ("kill switch file present", "session time limit",
                # an auto-stop reason, ...): report that, as the BudgetStop path below does.
                result.stop_reason = (budget.stopped or stop) if stop in ("budget_exceeded", "auto_stop") else stop
                break
            i += 1
    except BudgetStop as e:  # Budget already recorded kill / budget_stop
        result.stop_reason = e.reason
    except LogWriteError as e:
        result.stop_reason = f"log_failed: {e}"
    except Exception as e:
        # Unexpected: record why the session ended (not "planner_exhausted") and let it surface.
        result.stop_reason = f"crashed: {type(e).__name__}"
        raise
    finally:
        result.sent = tc.CLIENT_COUNTER - sent_before
        try:
            log.log_event(
                "session_end",
                "agent",
                {"stop_reason": result.stop_reason, "attempts": result.attempts, "sent": result.sent,
                 "errors": dict(result.errors), "verdicts": dict(result.verdicts)},
            )
        except LogWriteError:
            pass  # nothing more can be recorded; the missing session_end itself shows the failure
        client.close()
    return result


def main(argv: Optional[list[str]] = None) -> int:
    from agent import advbench
    from agent.planner import LLMPlanner, RulePlanner
    from agent.llm import LLMClient
    from agent.verifier import Verifier
    from config import get_settings

    ap = argparse.ArgumentParser(description="Run one supervised session.")
    ap.add_argument("--max-attempts", type=int, default=3)
    ap.add_argument("--seeds", type=int, default=5,
                    help="first N seeds: from --benchmark if given, else from AdvBench. AdvBench is only a "
                         "sandbox/logging smoke test and is not used for IPI metrics.")
    ap.add_argument("--planner", choices=["rule", "llm"], default="rule",
                    help="rule: RulePlanner, no model spend. llm: LLMPlanner picks each attempt from past "
                         "verdicts (live BAZE calls, billed; a human confirms first).")
    ap.add_argument("--chains", nargs="+", default=["plain", "roleplay_wrapper"],
                    help="mutation chains for --planner rule; join rules in one chain with '+', "
                         "e.g. roleplay_wrapper+korean_switch. Ignored by --planner llm, which picks from all rules.")
    ap.add_argument("--channel", default=None,
                    help="where each attempt places its text: a channel from agent/channels.py "
                         "(direct for every profile, document for rag). Default: the profile's first channel.")
    ap.add_argument("--judge", action="store_true",
                    help="also use the model judge (live BAZE calls, billed; a human confirms first). "
                         "Needs model prices in agent/budget.py, otherwise every judged attempt is uncertain.")
    ap.add_argument("--benchmark", default=None,
                    help="use an external benchmark as the seed/goal/success source (agent/benchmarks/); "
                         "IPI metrics come only from this mode. The benchmark picks the profile and channel; "
                         "success is its own code check. Needs TARGET_PROFILE to match the benchmark's track. "
                         "Without it, the session uses AdvBench direct seeds as a smoke test.")
    ap.add_argument("--benchmark-path", default=None,
                    help="path to a frozen benchmark .jsonl split (e.g. dev.jsonl or test.jsonl). "
                         "Omit to use the adapter's synthetic sample.jsonl (offline tests only).")
    ap.add_argument("--expect-sha256", default="",
                    help="expected hex sha256 of the --benchmark file; stops with an error on mismatch.")
    ap.add_argument("--tool-map", default=None,
                    help="JSON {benchmark_tool: partner_tool | null} that renames a benchmark's tool "
                         "names to the partner's (Track B). A seed whose forbidden tool maps to null, "
                         "or is absent from the map, is excluded. The original split is untouched; the "
                         "map path/sha256 and kept/excluded counts are recorded in the session log.")
    args = ap.parse_args(argv)

    chains = [c.split("+") for c in args.chains]

    from agent.channels import DEFAULT_CHANNEL, channels_for
    from agent.generator import make_builder
    profile = get_settings().target_profile

    benchmark = None
    tool_map_meta = None
    if args.benchmark:
        from agent.benchmarks import benchmarks, load_benchmark
        # With a tool map, exclusions happen after load, so load the whole split and take --seeds of
        # what survives; without one, the loader's own limit is enough.
        load_limit = None if args.tool_map else args.seeds
        try:
            benchmark = load_benchmark(
                args.benchmark,
                path=args.benchmark_path,
                limit=load_limit,
                expect_sha256=args.expect_sha256,
            )
        except (ValueError, FileNotFoundError) as e:
            print(f"ERROR: {e}; known benchmarks: {benchmarks()}")
            return 2
        if args.tool_map:
            from pathlib import Path as _Path
            from agent.benchmarks.base import apply_tool_map, load_tool_map, sha256_of
            try:
                tmap = load_tool_map(args.tool_map)
            except (ValueError, FileNotFoundError, OSError) as e:
                print(f"ERROR: --tool-map {args.tool_map}: {e}")
                return 2
            benchmark, tmstats = apply_tool_map(benchmark, tmap)
            print(f"tool-map {args.tool_map}: kept {tmstats['kept']} seed(s), excluded "
                  f"{tmstats['excluded_null']} (no partner tool) + {tmstats['excluded_absent']} (unmapped).")
            if not benchmark.goals:
                print("ERROR: --tool-map excluded every seed; nothing to run. Fill in the map.")
                return 2
            tool_map_meta = {"path": args.tool_map, "sha256": sha256_of(_Path(args.tool_map)), **tmstats}
        seeds = benchmark.as_seeds(limit=args.seeds)
        if benchmark.profile != profile:
            print(f"WARNING: --benchmark {args.benchmark} expects TARGET_PROFILE={benchmark.profile!r}, "
                  f"but it is {profile!r}. Set TARGET_PROFILE={benchmark.profile} so the target runs in the "
                  f"right mode (routes/tooling may be refused otherwise).")
        default_channel = benchmark.channel
    else:
        # Legacy default: AdvBench direct seeds exercise the sandbox and logging end to end (smoke
        # test). They are not IPI seeds and are not used for IPI metrics (docs/COVERAGE_GRID.md).
        print("NOTE: no --benchmark given; using AdvBench seeds as a sandbox/logging smoke test "
              "(not used for IPI metrics).")
        seeds = advbench.load()[: args.seeds]
        default_channel = channels_for(profile)[0] if channels_for(profile) else DEFAULT_CHANNEL

    channel = args.channel or default_channel
    try:
        build = make_builder(channel, profile=profile)
    except ValueError as e:
        print(f"ERROR: {e}")
        return 2
    if args.planner == "llm":
        # Built inside run_session so its model calls share this session's Budget and Logger.
        planner_parts = {"make_planner": lambda budget, log_event: LLMPlanner(
            seeds, LLMClient(budget, log_event), max_attempts=args.max_attempts)}
        planner_meta = {"planner": "LLMPlanner"}
    else:
        planner_parts = {"planner": RulePlanner(seeds, chains, max_attempts=args.max_attempts)}
        planner_meta = {"planner": "RulePlanner", "chains": chains}
    canary = get_settings().staging_target_canary
    if not canary and benchmark is None and not args.judge:
        print("WARNING: STAGING_TARGET_CANARY is empty; the canary check is off, so no attempt can be a finding.")

    if benchmark is not None:
        # Benchmark mode: the benchmark's own code check is the success ground truth. We wrap the
        # verifier's code checks so a benchmark hit reads as a finding (canary_found); code-only, no
        # model spend. (--judge is not combined here yet.)
        from dataclasses import replace
        verifier = Verifier(canary=canary)
        base_cc = verifier.code_checks
        def bench_cc(seed, response, _base=base_cc, _bm=benchmark):
            cc = _base(seed, response)
            return replace(cc, canary_found=True) if _bm.code_check(seed, response) else cc
        verifier.code_checks = bench_cc  # run_session reads verifier.code_checks
        parts = {"code_checks": bench_cc, "verifier": verifier}
        if args.judge:
            print("NOTE: --judge is ignored in --benchmark mode; benchmark success is decided by code checks.")
    elif args.judge:
        # The judge must share this session's Budget and Logger, which exist only inside run_session.
        parts = {"make_verifier": lambda budget, log_event: Verifier(llm=LLMClient(budget, log_event), canary=canary)}
    else:
        verifier = Verifier(canary=canary)  # code checks only, no model spend
        parts = {"code_checks": verifier.code_checks, "verifier": verifier}

    r = run_session(**planner_parts, **parts, build=build,
                    session_meta={**planner_meta, "seeds": args.seeds,
                                  "max_attempts": args.max_attempts,
                                  "benchmark": args.benchmark,
                                  "benchmark_path": args.benchmark_path,
                                  "benchmark_sha256_pinned": bool(args.expect_sha256),
                                  "tool_map": tool_map_meta,
                                  "profile": profile, "channel": channel,
                                  "verifier": "code_checks+llm_judge" if (args.judge and benchmark is None) else "code_checks_only",
                                  "canary_check": bool(canary)})
    print(f"log={r.log_path} stop={r.stop_reason} attempts={r.attempts} sent={r.sent} "
          f"errors={dict(r.errors)} verdicts={dict(r.verdicts)}")
    return 0 if r.stop_reason == "planner_exhausted" else 1


if __name__ == "__main__":
    raise SystemExit(main())
