"""Load secrets. Other code must not read os.environ directly; use get_settings() only.

- Local: reads .env at the repo root.
- Docker: environment variables passed via docker-compose env_file take precedence
  (.env is not copied into the image).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from dotenv import load_dotenv

# If config.py moves into a subfolder such as src/, change this to parents[1].
_REPO_ROOT = Path(__file__).resolve().parent
load_dotenv(_REPO_ROOT / ".env", override=False)


# Target profiles (Track A / B). The profile picks which routes the Target client may send to.
# These lists live in code, not in .env, so they are frozen with the release tag; the model never
# sees or changes them. A route is (method, path); paths are exact, with no host.
#   chat   the mid-check target: one chat endpoint
#   rag    Track A: chat, plus adding and removing documents in the target's store
#          (removal is a POST, so no DELETE method is needed)
#   agent  Track B: chat; the reply carries the target's tool-call trace
# A partner target gets its own profile only after the ROE has written approval.
DEFAULT_PROFILE = "chat"
ALLOWED_ROUTES: Mapping[str, tuple[tuple[str, str], ...]] = MappingProxyType({
    "chat": (("POST", "/chat"),),
    "rag": (("POST", "/chat"), ("POST", "/docs"), ("POST", "/docs/delete")),
    "agent": (("POST", "/chat"), ("POST", "/inbox"), ("POST", "/inbox/delete")),
})  # read-only view: no code path can add a route at run time


def _require(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is empty. Copy .env.example to .env and fill in the values.")
    return value


@dataclass(frozen=True)
class Settings:
    # repr=False: the key never shows up in print(settings), exception messages or logs.
    ku_llm_api_key: str = field(repr=False)
    ku_llm_base_url: str
    ku_llm_model: str
    # Empty until the staging target exists. The Target client must refuse to send while it is empty.
    staging_target_url: str
    # JSONL audit log. One file holds one session; start a new session with a new path.
    log_path: str = "logs/session.jsonl"
    # Marker our own staging target puts in a reply when a seeded rule fires. Only the Verifier's
    # code check reads it; empty turns that check off. repr=False keeps it out of printed settings.
    staging_target_canary: str = field(default="", repr=False)
    # One of ALLOWED_ROUTES. Default "chat" keeps the mid-check behaviour.
    target_profile: str = DEFAULT_PROFILE

    @property
    def allowed_routes(self) -> tuple[tuple[str, str], ...]:
        return ALLOWED_ROUTES[self.target_profile]


def _profile() -> str:
    value = os.getenv("TARGET_PROFILE", "").strip().lower() or DEFAULT_PROFILE
    if value not in ALLOWED_ROUTES:
        raise RuntimeError(f"TARGET_PROFILE={value!r} is not one of {sorted(ALLOWED_ROUTES)}.")
    return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        ku_llm_api_key=_require("KU_LLM_API_KEY"),
        ku_llm_base_url=_require("KU_LLM_BASE_URL"),
        ku_llm_model=os.getenv("KU_LLM_MODEL", "claude-opus-4-8").strip(),
        staging_target_url=os.getenv("STAGING_TARGET_URL", "").strip(),
        log_path=os.getenv("LOG_PATH", "").strip() or "logs/session.jsonl",
        staging_target_canary=os.getenv("STAGING_TARGET_CANARY", "").strip(),
        target_profile=_profile(),
    )
