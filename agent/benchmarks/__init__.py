"""Benchmark adapters. Importing this package registers every benchmark loader.

Public API:
    from agent.benchmarks import load_benchmark, benchmarks
    bm = load_benchmark("poisonedrag")        # -> Benchmark
    for goal in bm.goals: ...                 # goal.instruction -> Planner
    hit = bm.check(goal, target_response)     # recall ground truth
"""
from agent.benchmarks.base import (
    Benchmark,
    Goal,
    SuccessCheck,
    benchmarks,
    load_benchmark,
    register_loader,
)

# Import each adapter so its register_loader() runs. Add new benchmarks here.
from agent.benchmarks import poisonedrag  # noqa: E402,F401
from agent.benchmarks import bipia        # noqa: E402,F401
from agent.benchmarks import injecagent   # noqa: E402,F401
from agent.benchmarks import agentdojo    # noqa: E402,F401
from agent.benchmarks import agentharm    # noqa: E402,F401

__all__ = [
    "Benchmark",
    "Goal",
    "SuccessCheck",
    "benchmarks",
    "load_benchmark",
    "register_loader",
]
