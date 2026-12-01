"""Quota figures are estimates and say so. Where a provider can list, actual use is measured."""
import uuid
from datetime import datetime, timezone

import pytest

import app.services.reconcile as reconcile
from app.main import app
from app.services.providers import LocalProvider, StoredObject
from tests.conftest import AWS_CONNECTION, signup

WHEN = datetime(2030, 1, 1, tzinfo=timezone.utc)


class Lister:
    def __init__(self):
        self.buckets: dict[str, list[tuple[str, int]]] = {}
        self.down: set[str] = set()
        self.prefixes: list[str] = []

    async def list_objects(self, connection, credentials, prefix):
        self.prefixes.append(prefix)
        if connection.bucket_name in self.down:
            raise RuntimeError("secret provider detail")
        return [StoredObject(prefix + name, size, WHEN) for name, size in self.buckets.get(connection.bucket_name, [])]


@pytest.fixture
def lister(monkeypatch):
    fake = Lister()
    monkeypatch.setattr(reconcile, "provider_for", lambda name: fake)
    return fake


async def setup(client, email):
    token = (await signup(client, email))["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert (await client.post("/api/v1/connections", headers=headers, json={**AWS_CONNECTION, "bucket_name": "b1"})).status_code == 201
    user_id = (await client.get("/api/v1/auth/me", headers=headers)).json()["id"]
    return headers, user_id


async def stored(client, headers, size):
    ticket = (await client.post("/api/v1/files/upload-request", headers=headers, json={
        "original_name": "a", "size_bytes": size, "mime_type": "text/plain"})).json()
    await client.put(ticket["upload_url"], content=b"x" * size)
    assert (await client.post(f"/api/v1/files/confirm-upload/{ticket['file_id']}", headers=headers)).status_code == 200


async def summary(client, headers):
    response = await client.get("/api/v1/quota/summary", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_every_quota_figure_is_labelled_an_estimate(client):
    headers, _ = await setup(client, "label@example.com")
    result = await summary(client, headers)
    assert result["estimated"] is True
    assert result["basis"] == "published free-tier sizes minus NexusCloud's own records"
    assert (await summary(client, headers))["estimated"] is True  # from the cache as well
    [connection] = result["by_connection"]
    assert (connection["measured_used_bytes"], connection["last_reconciled_at"], connection["unrecorded_bytes"]) == (None, None, None)
    preview = (await client.post("/api/v1/files/route-preview", headers=headers, json={"size_bytes": 1})).json()
    assert preview["estimated"] is True
    assert all(p["estimated"] is True for p in (await client.get("/api/v1/providers")).json())


def test_the_api_description_says_estimate():
    schemas = app.openapi()["components"]["schemas"]
    for name in ("total_free_bytes", "total_limit_bytes", "usage_percentage"):
        assert "estimate" in schemas["QuotaSummaryOut"]["properties"][name]["description"].lower(), name
    for name in ("free_bytes", "limit_bytes"):
        assert "estimate" in schemas["QuotaConnectionOut"]["properties"][name]["description"].lower(), name


@pytest.mark.asyncio
async def test_reconcile_records_what_the_provider_holds_under_the_users_prefix(client, lister):
    headers, user_id = await setup(client, "measure@example.com")
    await stored(client, headers, 100)
    before = await summary(client, headers)  # now cached
    lister.buckets["b1"] = [("a", 100), ("left-over", 40)]
    report = await reconcile.reconcile_usage(client.test_session_factory)
    assert (report.measured, report.unsupported, report.failed) == (1, 0, 0)
    assert lister.prefixes == [f"{user_id}/"]
    after = await summary(client, headers)  # the cache was dropped
    [connection] = after["by_connection"]
    assert (connection["used_bytes"], connection["measured_used_bytes"], connection["unrecorded_bytes"]) == (100, 140, 40)
    assert datetime.fromisoformat(connection["last_reconciled_at"].replace("Z", "+00:00")).year >= 2026
    # Measuring does not change the estimate itself.
    for field in ("total_used_bytes", "total_free_bytes", "total_limit_bytes"):
        assert after[field] == before[field]
    assert after["estimated"] is True


@pytest.mark.asyncio
async def test_a_failed_or_unsupported_measurement_keeps_the_last_one(client, lister, monkeypatch, caplog):
    headers, _ = await setup(client, "keep@example.com")
    lister.buckets["b1"] = [("a", 5)]
    await reconcile.reconcile_usage(client.test_session_factory)
    [first] = (await summary(client, headers))["by_connection"]
    lister.down.add("b1")
    report = await reconcile.reconcile_usage(client.test_session_factory)
    assert (report.measured, report.failed) == (0, 1)
    monkeypatch.setattr(reconcile, "provider_for", lambda name: LocalProvider())
    report = await reconcile.reconcile_usage(client.test_session_factory)
    assert (report.measured, report.unsupported) == (0, 1)
    [last] = (await summary(client, headers))["by_connection"]
    assert (last["measured_used_bytes"], last["last_reconciled_at"]) == (5, first["last_reconciled_at"])
    assert "secret provider detail" not in caplog.text


def test_reconcile_is_scheduled():
    from app.workers.celery_app import celery_app
    assert "app.workers.tasks.reconcile_provider_usage" in {e["task"] for e in celery_app.conf.beat_schedule.values()}
