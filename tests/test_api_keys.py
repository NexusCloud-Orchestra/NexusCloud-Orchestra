"""Service access: scoped, expiring, revocable API keys.

Keys are made at run time; no key literal appears here.
"""
import hashlib
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select, text

from app.core.observability import scrub_event
from app.db.models import ApiKey, AuditLog
from app.main import app
from tests.conftest import AWS_CONNECTION, signup

ALL = ["storage:read", "storage:write", "storage:delete"]
KEY_FORMAT = re.compile(r"^nct_[0-9a-f]{64}$")


def bearer(value):
    return {"Authorization": f"Bearer {value}"}


async def login(client, email):
    return bearer((await signup(client, email))["access_token"])


async def make_key(client, headers, scopes=ALL, **extra):
    body = {"name": "ci", "scopes": scopes, "expires_in_days": 30, **extra}
    response = await client.post("/api/v1/api-keys", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def upload(client, headers, content=b"hello"):
    ticket = await client.post("/api/v1/files/upload-request", headers=headers, json={
        "original_name": "a.txt", "size_bytes": len(content), "mime_type": "text/plain"})
    assert ticket.status_code == 200, ticket.text
    assert (await client.put(ticket.json()["upload_url"], content=content)).status_code == 200
    done = await client.post(f"/api/v1/files/confirm-upload/{ticket.json()['file_id']}", headers=headers)
    assert done.status_code == 200, done.text
    return ticket.json()["file_id"]


async def rows(client, model):
    async with client.test_session_factory() as db:
        return (await db.scalars(select(model))).all()


@pytest.mark.asyncio
async def test_key_is_shown_once_and_only_its_hash_is_stored(client):
    jwt_headers = await login(client, "owner@example.com")
    created = await make_key(client, jwt_headers)
    key = created["key"]
    assert KEY_FORMAT.match(key)
    assert created["prefix"] == key[:12]
    listed = (await client.get("/api/v1/api-keys", headers=jwt_headers)).json()
    assert [item["id"] for item in listed] == [created["id"]]
    assert "key" not in listed[0] and "key_hash" not in listed[0]
    assert key not in str(listed)
    [row] = await rows(client, ApiKey)
    assert row.key_hash == hashlib.sha256(key.encode()).hexdigest()
    async with client.test_session_factory() as db:
        raw = (await db.execute(text("SELECT * FROM api_keys"))).all()
        audit = (await db.execute(text("SELECT * FROM audit_logs"))).all()
    secret = key.removeprefix("nct_")
    assert secret not in str(raw) and secret not in str(audit)


@pytest.mark.asyncio
async def test_a_key_does_the_whole_storage_flow(client):
    jwt_headers = await login(client, "flow@example.com")
    assert (await client.post("/api/v1/connections", headers=jwt_headers, json=AWS_CONNECTION)).status_code == 201
    key = bearer((await make_key(client, jwt_headers))["key"])
    preview = await client.post("/api/v1/files/route-preview", headers=key, json={"size_bytes": 5})
    assert preview.status_code == 200, preview.text
    file_id = await upload(client, key)
    assert [f["id"] for f in (await client.get("/api/v1/files", headers=key)).json()] == [file_id]
    assert (await client.get("/api/v1/quota/summary", headers=key)).json()["total_used_bytes"] == 5
    assert (await client.get(f"/api/v1/files/download/{file_id}", headers=key)).status_code == 200
    assert (await client.delete(f"/api/v1/files/{file_id}", headers=key)).status_code == 204


# method, path, JSON body, the scope it needs
STORAGE_ROUTES = [
    ("GET", "/api/v1/files", None, "storage:read"),
    ("GET", "/api/v1/files/download/{id}", None, "storage:read"),
    ("GET", "/api/v1/quota/summary", None, "storage:read"),
    ("POST", "/api/v1/files/route-preview", {"size_bytes": 1}, "storage:read"),
    ("POST", "/api/v1/files/upload-request", {"original_name": "a", "size_bytes": 1, "mime_type": "text/plain"}, "storage:write"),
    ("POST", "/api/v1/files/confirm-upload/{id}", None, "storage:write"),
    ("POST", "/api/v1/files/cancel-upload/{id}", None, "storage:write"),
    ("DELETE", "/api/v1/files/{id}", None, "storage:delete"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "body", "needed"), STORAGE_ROUTES)
async def test_each_storage_route_needs_its_own_scope(client, method, path, body, needed):
    jwt_headers = await login(client, "scope@example.com")
    others = [scope for scope in ALL if scope != needed]
    key = (await make_key(client, jwt_headers, scopes=others))["key"]
    response = await client.request(method, path.format(id=uuid.uuid4()), headers=bearer(key), json=body)
    assert response.status_code == 403, response.text
    assert needed in response.json()["error"]["message"]
    allowed = (await make_key(client, jwt_headers, scopes=[needed]))["key"]
    response = await client.request(method, path.format(id=uuid.uuid4()), headers=bearer(allowed), json=body)
    assert response.status_code not in (401, 403), response.text


# Routes that take no bearer credential at all.
PUBLIC = {
    "/", "/livez", "/readyz", "/health", "/api/v1/providers", "/api/v1/plans",
    "/api/v1/local-objects/{file_id}", "/api/v1/auth/register", "/api/v1/auth/login",
    "/api/v1/auth/refresh", "/api/v1/auth/forgot-password", "/api/v1/auth/reset-password",
}


@pytest.mark.asyncio
async def test_a_key_with_every_scope_reaches_no_other_route(client):
    """A new route is either listed here as public or storage, or it must refuse keys."""
    jwt_headers = await login(client, "reach@example.com")
    key = (await make_key(client, jwt_headers))["key"]
    storage = {(method, path.replace("{id}", "{file_id}")) for method, path, _, _ in STORAGE_ROUTES}
    checked = set()
    for route in app.routes:
        if not isinstance(route, APIRoute) or route.path in PUBLIC:
            continue
        for method in route.methods:
            if (method, route.path) in storage:
                continue
            path = re.sub(r"\{index\}", "0", route.path)
            path = re.sub(r"\{[a-z_]+\}", str(uuid.uuid4()), path)
            response = await client.request(method, path, headers=bearer(key), json={})
            assert response.status_code == 401, f"{method} {route.path}: {response.status_code}"
            checked.add((method, route.path))
    assert ("POST", "/api/v1/api-keys") in checked  # a key cannot make a key
    assert ("DELETE", "/api/v1/api-keys/{key_id}") in checked
    assert ("POST", "/api/v1/connections") in checked
    assert ("POST", "/api/v1/auth/delete-account") in checked


@pytest.mark.asyncio
async def test_expired_revoked_and_unknown_keys_are_refused_alike(client):
    jwt_headers = await login(client, "dead@example.com")
    expired = await make_key(client, jwt_headers)
    revoked = await make_key(client, jwt_headers)
    for made in (expired, revoked):
        assert (await client.get("/api/v1/files", headers=bearer(made["key"]))).status_code == 200
    async with client.test_session_factory() as db:
        row = await db.get(ApiKey, uuid.UUID(expired["id"]))
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await db.commit()
    assert (await client.delete(f"/api/v1/api-keys/{revoked['id']}", headers=jwt_headers)).status_code == 204
    assert (await client.delete(f"/api/v1/api-keys/{revoked['id']}", headers=jwt_headers)).status_code == 204
    unknown = "nct_" + uuid.uuid4().hex + uuid.uuid4().hex
    answers = []
    for value in (expired["key"], revoked["key"], unknown, "nct_short"):
        response = await client.get("/api/v1/files", headers=bearer(value))
        answers.append((response.status_code, response.json()["error"]["message"]))
    assert set(answers) == {(401, "Invalid or expired token")}


@pytest.mark.asyncio
async def test_one_user_cannot_revoke_or_use_anothers_key(client):
    one = await login(client, "k1@example.com")
    two = await login(client, "k2@example.com")
    assert (await client.post("/api/v1/connections", headers=one, json=AWS_CONNECTION)).status_code == 201
    file_id = await upload(client, one)
    made = await make_key(client, one)
    assert (await client.delete(f"/api/v1/api-keys/{made['id']}", headers=two)).status_code == 404
    assert (await client.get("/api/v1/api-keys", headers=two)).json() == []
    theirs = bearer((await make_key(client, two))["key"])
    assert (await client.get("/api/v1/files", headers=theirs)).json() == []
    assert (await client.get(f"/api/v1/files/download/{file_id}", headers=theirs)).status_code == 404
    assert (await client.delete(f"/api/v1/files/{file_id}", headers=theirs)).status_code == 404


@pytest.mark.asyncio
async def test_expiry_is_required_and_capped_and_scopes_are_checked(client):
    jwt_headers = await login(client, "rules@example.com")
    good = {"name": "x", "scopes": ["storage:read"], "expires_in_days": 365}
    for change in ({"expires_in_days": None}, {"expires_in_days": 0}, {"expires_in_days": 366},
                   {"scopes": []}, {"scopes": ["admin"]}, {"name": ""}, {"rate_limit_per_minute": 0},
                   {"rate_limit_per_minute": 100000}):
        response = await client.post("/api/v1/api-keys", headers=jwt_headers, json={**good, **change})
        assert response.status_code == 422, (change, response.status_code)
    assert (await client.post("/api/v1/api-keys", headers=jwt_headers,
                              json={"name": "x", "scopes": ["storage:read"]})).status_code == 422
    made = await make_key(client, jwt_headers, expires_in_days=1, scopes=["storage:read", "storage:read"])
    assert made["scopes"] == ["storage:read"]
    left = datetime.fromisoformat(made["expires_at"]).replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)
    assert timedelta(hours=23) < left <= timedelta(days=1)


@pytest.mark.asyncio
async def test_active_keys_per_user_are_limited(client, monkeypatch):
    monkeypatch.setattr("app.api.v1.routes.api_keys.MAX_ACTIVE_KEYS", 2)
    jwt_headers = await login(client, "many@example.com")
    first = await make_key(client, jwt_headers)
    await make_key(client, jwt_headers)
    body = {"name": "x", "scopes": ["storage:read"], "expires_in_days": 1}
    assert (await client.post("/api/v1/api-keys", headers=jwt_headers, json=body)).status_code == 409
    await client.delete(f"/api/v1/api-keys/{first['id']}", headers=jwt_headers)
    assert (await client.post("/api/v1/api-keys", headers=jwt_headers, json=body)).status_code == 201


@pytest.mark.asyncio
async def test_each_key_has_its_own_rate_limit(client):
    jwt_headers = await login(client, "rate@example.com")
    slow = bearer((await make_key(client, jwt_headers, rate_limit_per_minute=3))["key"])
    other = bearer((await make_key(client, jwt_headers))["key"])
    codes = [(await client.get("/api/v1/files", headers=slow)).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    limited = await client.get("/api/v1/files", headers=slow)
    assert limited.headers["retry-after"] == "60"
    assert limited.json()["error"]["code"] == "rate_limited"
    assert (await client.get("/api/v1/files", headers=other)).status_code == 200
    assert (await client.get("/api/v1/files", headers=jwt_headers)).status_code == 200


@pytest.mark.asyncio
async def test_last_used_is_recorded(client):
    jwt_headers = await login(client, "used@example.com")
    made = await make_key(client, jwt_headers)
    assert made["last_used_at"] is None
    before = datetime.now(timezone.utc) - timedelta(seconds=1)
    await client.get("/api/v1/files", headers=bearer(made["key"]))
    [listed] = (await client.get("/api/v1/api-keys", headers=jwt_headers)).json()
    used = datetime.fromisoformat(listed["last_used_at"]).replace(tzinfo=timezone.utc)
    assert before <= used <= datetime.now(timezone.utc) + timedelta(seconds=1)


@pytest.mark.asyncio
async def test_audit_names_the_key_for_changes_actions_and_denials(client):
    jwt_headers = await login(client, "audit@example.com")
    assert (await client.post("/api/v1/connections", headers=jwt_headers, json=AWS_CONNECTION)).status_code == 201
    made = await make_key(client, jwt_headers)
    narrow = await make_key(client, jwt_headers, scopes=["storage:read"])
    file_id = await upload(client, bearer(made["key"]))
    assert (await client.delete(f"/api/v1/files/{file_id}", headers=bearer(narrow["key"]))).status_code == 403
    await client.delete(f"/api/v1/api-keys/{made['id']}", headers=jwt_headers)
    log = await rows(client, AuditLog)
    by_action = {entry.action: entry for entry in log}
    assert by_action["API_KEY_CREATE"].api_key_id is None
    assert by_action["API_KEY_REVOKE"].resource_id == made["id"]
    assert str(by_action["UPLOAD"].api_key_id) == made["id"]
    assert str(by_action["API_KEY_SCOPE_DENIED"].api_key_id) == narrow["id"]
    assert by_action["LOGIN"].api_key_id is None
    shown = (await client.get("/api/v1/auth/audit-logs", headers=jwt_headers)).json()
    assert made["id"] in {entry["api_key_id"] for entry in shown}


@pytest.mark.asyncio
async def test_keys_never_appear_in_logs_or_error_reports(client, caplog):
    caplog.set_level(logging.DEBUG)
    jwt_headers = await login(client, "quiet@example.com")
    assert (await client.post("/api/v1/connections", headers=jwt_headers, json=AWS_CONNECTION)).status_code == 201
    made = await make_key(client, jwt_headers, scopes=["storage:read", "storage:write"], rate_limit_per_minute=5)
    key = made["key"]
    file_id = await upload(client, bearer(key))
    await client.delete(f"/api/v1/files/{file_id}", headers=bearer(key))  # 403
    for _ in range(6):
        await client.get("/api/v1/files", headers=bearer(key))  # ends in 429
    await client.get("/api/v1/auth/me", headers=bearer(key))  # 401
    await client.delete(f"/api/v1/api-keys/{made['id']}", headers=jwt_headers)
    await client.get("/api/v1/files", headers=bearer(key))  # revoked
    secret = key.removeprefix("nct_")
    messages = " ".join(f"{record.getMessage()} {record.__dict__}" for record in caplog.records)
    assert caplog.records and secret not in messages and secret not in caplog.text
    event = {"message": f"boom {key}", "extra": {"seen": [f"Bearer {key}"]},
             "request": {"headers": {"Authorization": f"Bearer {key}"}}}
    assert secret not in str(scrub_event(event, {}))


@pytest.mark.asyncio
async def test_a_key_in_the_query_string_is_not_accepted(client):
    jwt_headers = await login(client, "query@example.com")
    key = (await make_key(client, jwt_headers))["key"]
    for name in ("token", "api_key", "access_token"):
        assert (await client.get(f"/api/v1/files?{name}={key}")).status_code == 401


@pytest.mark.asyncio
async def test_password_reset_revokes_keys_and_account_deletion_removes_them(client, monkeypatch):
    jwt_headers = await login(client, "recover@example.com")
    key = (await make_key(client, jwt_headers))["key"]
    import app.api.v1.routes.auth as auth_routes
    sent = {}
    monkeypatch.setattr(auth_routes.settings, "SMTP_HOST", "smtp.invalid")
    monkeypatch.setattr(auth_routes, "send_reset_email", lambda email, token: sent.update(token=token))
    await client.post("/api/v1/auth/forgot-password", json={"email": "recover@example.com"})
    assert (await client.post("/api/v1/auth/reset-password", json={
        "email": "recover@example.com", "token": sent["token"], "new_password": "AnotherPassword123!"})).status_code == 200
    assert (await client.get("/api/v1/files", headers=bearer(key))).status_code == 401
    fresh = (await client.post("/api/v1/auth/login", json={
        "email": "recover@example.com", "password": "AnotherPassword123!"})).json()
    headers = bearer(fresh["access_token"])
    await make_key(client, headers)
    assert (await client.post("/api/v1/auth/delete-account", headers=headers,
                              json={"password": "AnotherPassword123!"})).status_code == 204
    assert await rows(client, ApiKey) == []


@pytest.mark.asyncio
async def test_login_tokens_still_work_as_before(client):
    jwt_headers = await login(client, "both@example.com")
    assert (await client.get("/api/v1/files", headers=jwt_headers)).status_code == 200
    assert (await client.get("/api/v1/auth/me", headers=jwt_headers)).status_code == 200
    assert (await client.get("/api/v1/files", headers=bearer("not-a-token"))).status_code == 401
    assert (await client.get("/api/v1/files")).status_code == 401
