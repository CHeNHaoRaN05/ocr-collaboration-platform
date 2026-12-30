"""Use only a dedicated ephemeral Redis instance, never PDF_REDIS_URL."""
from concurrent.futures import ThreadPoolExecutor
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.modules.limits import counter
from .conftest import make_env
from .test_limits import LIMITS, QUOTA, account, set_policy, team_for


def test_redis_two_app_instances(tmp_path, monkeypatch):
    url = os.getenv("PDF_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set PDF_TEST_REDIS_URL for the isolated Redis integration test")
    namespace = "pdf-system:test:" + uuid4().hex
    monkeypatch.setattr(counter.RequestCounter, "_key", staticmethod(lambda m: f"{namespace}:{m}"))
    clock = [10]
    monkeypatch.setattr(counter, "time", SimpleNamespace(time=lambda: clock[0]))
    _, app, first = make_env(tmp_path, ocr_enabled=False, redis_url=url)
    _, replica, second = make_env(tmp_path, ocr_enabled=False, redis_url=url)
    with first, second:
        _, admin = account(app, first, "admin", "admin")
        a, alice = account(app, first, "alice")
        b, bob = account(app, first, "bob")
        tid = team_for(app, a, b)
        data = set_policy(first, admin, user_rpm=20, teams={tid: {"rpm": 4, "running": 1}})
        assert data["backend"] == "redis"
        clock[0] = 70

        def submit(i):
            client = first if i % 2 else second
            return client.get(QUOTA, headers=alice if i % 3 else bob)

        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(submit, range(12)))
        assert sorted(r.status_code for r in results) == [200] * 4 + [429] * 8
        assert all(r.headers["Retry-After"] == "50" for r in results if r.status_code == 429)
        stats = second.get(LIMITS, headers=admin).json()
        assert stats["requests"] == 12 and stats["rejected"] == 8
        assert stats["teams"][0]["requests"] == 4
        assert 0 < replica.state.limit_counter._client.ttl(f"{namespace}:1") <= 120
        clock[0] = 120
        assert first.get(QUOTA, headers=alice).status_code == 200
        assert second.get(LIMITS, headers=admin).json()["requests"] == 1


def test_outage_keeps_admin_access(tmp_path, monkeypatch):
    _, app, client = make_env(tmp_path, ocr_enabled=False, redis_url="")
    _, admin = account(app, client, "admin", "admin")

    def fail(*args):
        raise counter.Unavailable

    monkeypatch.setattr(app.state.limit_counter, "consume", fail)
    monkeypatch.setattr(app.state.limit_counter, "snapshot", fail)
    assert client.get(QUOTA, headers=admin).status_code == 503
    assert client.get(LIMITS, headers=admin).json()["backend"] == "unavailable"
    assert set_policy(client, admin, user_rpm=123)["policy"]["user_rpm"] == 123
