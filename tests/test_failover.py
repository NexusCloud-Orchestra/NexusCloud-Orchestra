"""Failover: route by the policy among healthy connections, and learn which ones are failing."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import app.api.v1.routes.files as file_routes
import app.services.health as health
from app.core.config import settings
from app.db.models import CloudConnection
from app.services.providers import LocalProvider
from app.services.striping import CHUNK_BYTES
from tests.conftest import AWS_CONNECTION, enable_striping, signup

START = datetime(2030, 1, 1, tzinfo=timezone.utc)


class Faults(LocalProvider):
    """The local provider, failing the named operations for the named buckets."""

    broken: dict[str, set[str]] = {}

    def _maybe(self, operation, connection):
        if operation in self.broken.get(connection.bucket_name, set()):
            raise RuntimeError("secret provider detail https://example.invalid/?sig=abc")

    async def verify_connection(self, connection, credentials):
        self._maybe("check", connection)

    async def upload_url(self, connection, credentials, object_key, mime_type, file_id):
        self._maybe("presign", connection)
        return await super().upload_url(connection, credentials, object_key, mime_type, file_id)

    async def download_url(self, connection, credentials, object_key, file_id):
        self._maybe("download", connection)
        return await super().download_url(connection, credentials, object_key, file_id)

    async def exists(self, connection, credentials, object_key, file_id):
        self._maybe("exists", connection)
        return await super().exists(connection, credentials, object_key, file_id)

    async def delete(self, connection, credentials, object_key, file_id):
        self._maybe("delete", connection)
        await super().delete(connection, credentials, object_key, file_id)


class Clock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def faults(monkeypatch):
    Faults.broken = {}
    monkeypatch.setattr(file_routes, "provider_for", lambda name: Faults())
    return Faults


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(health, "utcnow", c)
    return c


async def two(client, email):
    """A user with two connections; returns (headers, {id: bucket}, preferred id, other id)."""
    token = (await signup(client, email))["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    buckets = {}
    for bucket in ("bucket-a", "bucket-b"):
        response = await client.post("/api/v1/connections", headers=headers, json={**AWS_CONNECTION, "bucket_name": bucket})
        assert response.status_code == 201, response.text
        buckets[response.json()["id"]] = bucket
    preferred = (await preview(client, headers))["selected_connection_id"]
    other = next(i for i in buckets if i != preferred)
    return headers, buckets, preferred, other


async def preview(client, headers, size=10):
    response = await client.post("/api/v1/files/route-preview", headers=headers, json={"size_bytes": size})
    assert response.status_code == 200, response.text
    return response.json()


async def ask(client, headers, size=10):
    return await client.post("/api/v1/files/upload-request", headers=headers, json={
        "original_name": "a.bin", "size_bytes": size, "mime_type": "application/octet-stream"})


async def row(client, connection_id):
    async with client.test_session_factory() as db:
        return await db.get(CloudConnection, uuid.UUID(connection_id))


async def finish(client, headers, ticket, size=10):
    assert (await client.put(ticket["upload_url"], content=b"x" * size)).status_code == 200
    return await client.post(f"/api/v1/files/confirm-upload/{ticket['file_id']}", headers=headers)


async def cancel(client, headers, file_id, **kwargs):
    response = await client.post(f"/api/v1/files/cancel-upload/{file_id}", headers=headers, **kwargs)
    assert response.status_code == 204, response.text


REJECTED = {"json": {"reason": "provider_rejected_upload"}}


@pytest.mark.asyncio
async def test_a_failed_presign_falls_to_the_next_connection_in_the_same_request(client, faults, clock):
    headers, buckets, preferred, other = await two(client, "presign@example.com")
    faults.broken = {buckets[preferred]: {"presign"}}
    response = await ask(client, headers)
    assert response.status_code == 200, response.text
    assert response.json()["connection_id"] == other
    assert (await finish(client, headers, response.json())).status_code == 200
    broken = await row(client, preferred)
    assert (broken.failure_count, broken.last_error_code) == (1, "presign_failed")
    assert (await preview(client, headers))["selected_connection_id"] == other


@pytest.mark.asyncio
async def test_when_every_presign_fails_the_answer_is_502_and_nothing_is_reserved(client, faults, clock):
    headers, buckets, _, _ = await two(client, "allfail@example.com")
    faults.broken = {name: {"presign"} for name in buckets.values()}
    response = await ask(client, headers)
    assert response.status_code == 502
    assert "secret" not in response.text
    assert (await client.get("/api/v1/quota/summary", headers=headers)).json()["total_reserved_bytes"] == 0
    assert [(await row(client, i)).failure_count for i in buckets] == [1, 1]


@pytest.mark.asyncio
async def test_a_reported_rejected_upload_moves_the_next_one_elsewhere(client, faults, clock):
    headers, buckets, preferred, other = await two(client, "reported@example.com")
    first = (await ask(client, headers)).json()
    assert first["connection_id"] == preferred
    await cancel(client, headers, first["file_id"], **REJECTED)
    second = (await ask(client, headers)).json()
    assert second["connection_id"] == other
    assert (await row(client, preferred)).last_error_code == "upload_rejected"


@pytest.mark.asyncio
async def test_a_plain_cancel_checks_the_connection_itself(client, faults, clock):
    headers, buckets, preferred, other = await two(client, "plain@example.com")
    healthy = (await ask(client, headers)).json()
    await cancel(client, headers, healthy["file_id"])
    assert (await row(client, preferred)).failure_count == 0
    faults.broken = {buckets[preferred]: {"check"}}  # e.g. the bucket is gone; presigning still works
    bad = (await ask(client, headers)).json()
    assert bad["connection_id"] == preferred
    await cancel(client, headers, bad["file_id"])
    assert (await row(client, preferred)).last_error_code == "check_failed"
    assert (await ask(client, headers)).json()["connection_id"] == other


@pytest.mark.asyncio
async def test_an_unknown_cancel_reason_is_refused(client, faults, clock):
    headers, *_ = await two(client, "reason@example.com")
    ticket = (await ask(client, headers)).json()
    response = await client.post(f"/api/v1/files/cancel-upload/{ticket['file_id']}", headers=headers, json={"reason": "meh"})
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_health_is_visible_and_unhealthy_connections_are_not_candidates(client, faults, clock):
    headers, buckets, preferred, other = await two(client, "visible@example.com")
    ticket = (await ask(client, headers)).json()
    await cancel(client, headers, ticket["file_id"], **REJECTED)
    listed = {c["id"]: c for c in (await client.get("/api/v1/connections", headers=headers)).json()}
    assert listed[preferred]["healthy"] is False and listed[other]["healthy"] is True
    assert listed[preferred]["last_error_code"] == "upload_rejected"
    assert listed[preferred]["unhealthy_until"] is not None
    candidates = {c["connection_id"]: c for c in (await preview(client, headers))["candidates"]}
    assert (candidates[preferred]["healthy"], candidates[preferred]["eligible"]) == (False, False)
    assert (candidates[other]["healthy"], candidates[other]["eligible"]) == (True, True)


@pytest.mark.asyncio
async def test_backoff_doubles_is_capped_and_ends(client, faults, clock):
    headers, buckets, preferred, other = await two(client, "backoff@example.com")
    waits = []
    for _ in range(8):
        assert (await preview(client, headers))["selected_connection_id"] == preferred  # eligible again
        ticket = (await ask(client, headers)).json()
        await cancel(client, headers, ticket["file_id"], **REJECTED)
        until = (await row(client, preferred)).unhealthy_until
        wait = (until.replace(tzinfo=timezone.utc) - clock.now).total_seconds()
        waits.append(int(wait))
        clock.advance(wait - 1)
        assert (await preview(client, headers))["selected_connection_id"] == other
        clock.advance(2)
    assert settings.CONNECTION_BACKOFF_SECONDS == 30 and settings.CONNECTION_BACKOFF_MAX_SECONDS == 900
    assert waits == [30, 60, 120, 240, 480, 900, 900, 900]


@pytest.mark.asyncio
async def test_failures_inside_one_backoff_window_count_once(client, faults, clock):
    headers, buckets, preferred, other = await two(client, "burst@example.com")
    tickets = [(await ask(client, headers)).json() for _ in range(4)]
    for ticket in tickets:
        await cancel(client, headers, ticket["file_id"], **REJECTED)
    assert (await row(client, preferred)).failure_count == 1


@pytest.mark.asyncio
async def test_a_confirmed_upload_clears_the_record(client, faults, clock):
    headers, buckets, preferred, other = await two(client, "heal@example.com")
    ticket = (await ask(client, headers)).json()
    await cancel(client, headers, ticket["file_id"], **REJECTED)
    clock.advance(31)
    again = (await ask(client, headers)).json()
    assert again["connection_id"] == preferred
    assert (await finish(client, headers, again)).status_code == 200
    healed = await row(client, preferred)
    assert (healed.failure_count, healed.unhealthy_until, healed.last_error_code) == (0, None, None)


@pytest.mark.asyncio
async def test_no_healthy_connection_is_a_503_that_says_when_to_retry(client, faults, clock):
    headers, buckets, *_ = await two(client, "none@example.com")
    for _ in range(2):
        ticket = (await ask(client, headers)).json()
        await cancel(client, headers, ticket["file_id"], **REJECTED)
    response = await ask(client, headers)
    assert response.status_code == 503, response.text
    assert response.headers["retry-after"] == "30"
    seen = await preview(client, headers)
    assert (seen["blocked_reason"], seen["selected_connection_id"]) == ("no_healthy_connection", None)
    clock.advance(31)
    assert (await ask(client, headers)).status_code == 200


@pytest.mark.asyncio
async def test_lack_of_room_is_still_a_400_not_a_health_problem(client, faults, clock):
    headers, *_ = await two(client, "room@example.com")
    response = await ask(client, headers, size=5 * 1024**3)
    assert response.status_code == 200, response.text  # exactly the free-tier size fits
    response = await ask(client, headers, size=5 * 1024**3)
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_provider_errors_during_confirm_download_and_delete_mark_the_connection(client, faults, clock):
    headers, buckets, preferred, other = await two(client, "calls@example.com")
    ticket = (await ask(client, headers)).json()
    pending = await client.post(f"/api/v1/files/confirm-upload/{ticket['file_id']}", headers=headers)
    assert pending.status_code == 409  # not uploaded yet: not the provider's fault
    assert (await row(client, preferred)).failure_count == 0
    assert (await client.put(ticket["upload_url"], content=b"x" * 10)).status_code == 200
    for operation, code, method, path in (
        ("exists", "verify_failed", "POST", "/api/v1/files/confirm-upload/{id}"),
    ):
        faults.broken = {buckets[preferred]: {operation}}
        assert (await client.request(method, path.format(id=ticket["file_id"]), headers=headers)).status_code == 502
        assert (await row(client, preferred)).last_error_code == code
    faults.broken = {}
    assert (await client.post(f"/api/v1/files/confirm-upload/{ticket['file_id']}", headers=headers)).status_code == 200
    faults.broken = {buckets[preferred]: {"download"}}
    assert (await client.get(f"/api/v1/files/download/{ticket['file_id']}", headers=headers)).status_code == 502
    assert (await row(client, preferred)).last_error_code == "download_url_failed"
    faults.broken = {}
    # An unhealthy connection still serves and deletes what it already holds.
    assert (await client.get(f"/api/v1/files/download/{ticket['file_id']}", headers=headers)).status_code == 200
    clock.advance(31)
    faults.broken = {buckets[preferred]: {"delete"}}
    assert (await client.delete(f"/api/v1/files/{ticket['file_id']}", headers=headers)).status_code == 502
    assert (await row(client, preferred)).last_error_code == "delete_failed"
    faults.broken = {}
    assert (await client.delete(f"/api/v1/files/{ticket['file_id']}", headers=headers)).status_code == 204


@pytest.mark.asyncio
async def test_striping_places_nothing_on_an_unhealthy_connection(client, clock):
    token = (await signup(client, "stripe-health@example.com"))["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    await enable_striping(client, headers)
    ids = {}
    for provider, extra in (("r2", {"account_id": "a" * 32}), ("b2", {})):
        response = await client.post("/api/v1/connections", headers=headers, json={
            "provider": provider, "display_name": provider, "bucket_name": "bucket", "region": "us-west-004",
            "credentials": {"aws_access_key_id": "x", "aws_secret_access_key": "y", **extra}})
        ids[provider] = response.json()["id"]
    async with client.test_session_factory() as db:
        await health.record_failure(db, uuid.UUID(ids["r2"]), "upload_rejected")
    sizes = [CHUNK_BYTES, 5]
    response = await client.post("/api/v1/files/striped-upload-request", headers=headers, json={
        "original_name": "big.bin", "size_bytes": sum(sizes), "mime_type": "application/octet-stream",
        "chunks": [{"size_bytes": s, "sha256": "0" * 64} for s in sizes]})
    assert response.status_code == 400, response.text
