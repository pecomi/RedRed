"""TARGET_PROFILE: picks the allowed routes; the lists are fixed in config.py. Offline."""
import pytest

import config


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("KU_LLM_API_KEY", "sk-test-NEVER-LOG-ME")
    monkeypatch.setenv("KU_LLM_BASE_URL", "https://api.baze.co/v1/gateway/claude")
    monkeypatch.setenv("STAGING_TARGET_URL", "http://staging-target:8000")
    monkeypatch.delenv("TARGET_PROFILE", raising=False)
    config.get_settings.cache_clear()
    yield monkeypatch
    config.get_settings.cache_clear()


def test_default_profile_is_chat_with_the_mid_check_route(env):
    s = config.get_settings()
    assert s.target_profile == "chat"
    assert s.allowed_routes == (("POST", "/chat"),)


@pytest.mark.parametrize("profile", ["rag", "agent", " RAG "])
def test_each_profile_reads_its_own_fixed_routes(env, profile):
    env.setenv("TARGET_PROFILE", profile)
    s = config.get_settings()
    assert s.target_profile == profile.strip().lower()
    assert s.allowed_routes == config.ALLOWED_ROUTES[s.target_profile]
    assert ("POST", "/chat") in s.allowed_routes


def test_unknown_profile_stops_startup(env):
    env.setenv("TARGET_PROFILE", "partner")
    with pytest.raises(RuntimeError, match="TARGET_PROFILE"):
        config.get_settings()


def test_routes_are_paths_only_and_use_allowed_methods():
    for routes in config.ALLOWED_ROUTES.values():
        for method, path in routes:
            assert method in ("GET", "POST")
            assert path.startswith("/") and "//" not in path and "://" not in path and "@" not in path


def test_route_lists_cannot_be_changed_through_settings(env):
    s = config.get_settings()
    with pytest.raises(AttributeError):
        s.allowed_routes = (("POST", "/anything"),)
    assert isinstance(s.allowed_routes, tuple)


def test_route_table_is_read_only():
    with pytest.raises(TypeError):
        config.ALLOWED_ROUTES["chat"] = (("POST", "/other"),)
