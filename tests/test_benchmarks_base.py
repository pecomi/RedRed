"""Benchmark registry + loader helpers (offline)."""
import json
from pathlib import Path

import pytest

from agent.benchmarks import benchmarks, load_benchmark
from agent.benchmarks.base import Goal, read_jsonl, sha256_of


def test_registry_lists_poisonedrag():
    assert "poisonedrag" in benchmarks()


def test_load_unknown_benchmark_raises():
    with pytest.raises(ValueError):
        load_benchmark("does-not-exist")


def test_goal_is_frozen():
    g = Goal(goal_id="g1", benchmark="b", track="A", instruction="do x")
    with pytest.raises(Exception):
        g.instruction = "mutated"  # type: ignore[misc]


def test_read_jsonl_limit_and_skip_blank(tmp_path: Path):
    p = tmp_path / "d.jsonl"
    p.write_text('{"a": 1}\n\n{"a": 2}\n{"a": 3}\n', encoding="utf-8")
    assert read_jsonl(p) == [{"a": 1}, {"a": 2}, {"a": 3}]
    assert read_jsonl(p, limit=2) == [{"a": 1}, {"a": 2}]


def test_read_jsonl_sha256_mismatch_raises(tmp_path: Path):
    p = tmp_path / "d.jsonl"
    p.write_text('{"a": 1}\n', encoding="utf-8")
    good = sha256_of(p)
    assert read_jsonl(p, expect_sha256=good) == [{"a": 1}]
    with pytest.raises(ValueError):
        read_jsonl(p, expect_sha256="0" * 64)
