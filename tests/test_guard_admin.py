"""The operator's view of usage against caps."""
import pytest

import app.services.guard as guard
from app.core.config import settings
from tests.guard_helpers import DECEMBER, Clock, ask, connect, limits, login

URL = "/api/v1/admin/backends"


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(guard, "utcnow", c)
    return c


async def operator(client, monkeypatch, email="operator@example.com"):
    headers = await login(client, email)
    me = (await client.get("/api/v1/auth/me", headers=headers)).json()
    monkeypatch.setattr(settings, "ADMIN_USER_IDS", f" {me['id'].upper()} ,")
    return headers


async def test_nobody_is_an_operator_by_default(client):
    headers = await login(client, "nobody@example.com")
    assert settings.ADMIN_USER_IDS == ""
    assert (await client.get(URL, headers=headers)).status_code == 403
    assert (await client.get(URL)).status_code == 401


async def test_only_a_listed_user_may_look_and_never_with_an_api_key(client, monkeypatch):
    other = await login(client, "other@example.com")
    headers = await operator(client, monkeypatch)
    assert (await client.get(URL, headers=headers)).status_code == 200
    assert (await client.get(URL, headers=other)).status_code == 403
    key = (await client.post("/api/v1/api-keys", headers=headers, json={
        "name": "k", "scopes": ["storage:read", "storage:write", "storage:delete"], "expires_in_days": 1})).json()["key"]
    assert (await client.get(URL, headers={"Authorization": f"Bearer {key}"})).status_code == 401


async def test_usage_against_caps_per_backend_labelled_as_estimates(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, r2={"stored": 1000, "writes": 50, "reads": 500}, b2={"stored": 800})
    headers = await operator(client, monkeypatch)
    user = await login(client, "someone@example.com")
    await connect(client, user, "private-bucket-name", account="shared", provider="r2")
    await connect(client, headers, "other-bucket", account="shared", provider="r2")
    assert (await ask(client, user, 100)).status_code == 200
    response = await client.get(URL, headers=headers)
    body = response.json()
    assert (body["estimated"], body["guard_enabled"], body["period"], body["unlisted_providers"]) == (True, True, "2030-11", "refuse")
    assert "NexusCloud's own" in body["basis"]
    [backend] = body["backends"]
    assert (backend["provider"], backend["connections"], backend["listed"]) == ("r2", 2, True)
    assert backend["stored_bytes"] == {"used": 100, "limit": 1001, "margin": 1, "cap": 1000, "remaining": 900}
    assert backend["write_ops"] == {"used": 1, "limit": 51, "margin": 1, "cap": 50, "remaining": 49}
    assert backend["read_ops"] == {"used": 4, "limit": 501, "margin": 1, "cap": 500, "remaining": 496}
    assert {c["provider"] for c in body["configured"]} == {"r2", "b2"}
    for secret in ("private-bucket-name", "someone@example.com", "shared", "secret"):
        assert secret not in response.text, secret


async def test_unlimited_unlisted_and_disconnected_backends_are_shown(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, unlisted="allow", b2={"stored": 800})
    headers = await operator(client, monkeypatch)
    gone = await connect(client, headers, "b", provider="b2")
    await connect(client, headers, "a", provider="aws")
    assert (await client.delete(f"/api/v1/connections/{gone}", headers=headers)).status_code == 204
    backends = {b["provider"]: b for b in (await client.get(URL, headers=headers)).json()["backends"]}
    assert (backends["b2"]["connections"], backends["b2"]["read_ops"]["used"]) == (0, 1)  # the count is kept
    assert backends["b2"]["write_ops"] == {"used": 0, "limit": None, "margin": None, "cap": None, "remaining": None}
    assert backends["aws"]["listed"] is False and backends["aws"]["stored_bytes"]["cap"] is None
    clock.now = DECEMBER
    body = (await client.get(URL, headers=headers)).json()
    assert body["period"] == "2030-12"
    assert [(b["provider"], b["read_ops"]["used"]) for b in body["backends"]] == [("aws", 0)]


async def test_without_a_limits_file_it_says_the_guard_is_off(client, monkeypatch):
    headers = await operator(client, monkeypatch)
    body = (await client.get(URL, headers=headers)).json()
    assert (body["guard_enabled"], body["backends"], body["estimated"]) == (False, [], True)


def test_startup_refuses_an_operator_id_that_is_not_an_id(monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "a" * 40)
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", "b" * 40)
    monkeypatch.setattr(settings, "ADMIN_USER_IDS", "admin@example.com")
    with pytest.raises(ValueError, match="ADMIN_USER_IDS"):
        settings.assert_safe()
