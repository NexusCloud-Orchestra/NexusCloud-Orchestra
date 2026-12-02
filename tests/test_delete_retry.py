"""Deleting must be safe to retry: success means the object is gone, anything else is said plainly."""
import uuid

import pytest
from sqlalchemy import select

import app.api.v1.routes.files as file_routes
import app.api.v1.routes.striped as striped_routes
from app.db.models import FileRecord, Quota
from app.services.providers import LocalProvider
from app.services.striping import CHUNK_BYTES
from tests.conftest import AWS_CONNECTION, enable_striping, signup


class Flaky(LocalProvider):
    """The local provider, with deletes that fail while `failures` is above zero."""

    failures = 0
    deletes = 0

    async def delete(self, connection, credentials, object_key, file_id):
        Flaky.deletes += 1
        if Flaky.failures:
            Flaky.failures -= 1
            raise RuntimeError("provider is down")
        await super().delete(connection, credentials, object_key, file_id)


@pytest.fixture
def flaky(monkeypatch):
    Flaky.failures = Flaky.deletes = 0
    monkeypatch.setattr(file_routes, "provider_for", lambda name: Flaky())
    monkeypatch.setattr(striped_routes, "provider_for", lambda name: Flaky())
    return Flaky


async def stored_file(client, email, content=b"stubborn"):
    token = (await signup(client, email))["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert (await client.post("/api/v1/connections", headers=headers, json=AWS_CONNECTION)).status_code == 201
    ticket = (await client.post("/api/v1/files/upload-request", headers=headers, json={
        "original_name": "a.bin", "size_bytes": len(content), "mime_type": "application/octet-stream"})).json()
    assert (await client.put(ticket["upload_url"], content=content)).status_code == 200
    assert (await client.post(f"/api/v1/files/confirm-upload/{ticket['file_id']}", headers=headers)).status_code == 200
    return headers, ticket["file_id"]


def objects(tmp_path):
    return sorted(path.name for path in (tmp_path / "storage").glob("*.bin"))


async def state(client, file_id):
    async with client.test_session_factory() as db:
        record = await db.get(FileRecord, uuid.UUID(file_id))
        quota = await db.scalar(select(Quota).where(Quota.user_id == record.user_id))
        return record.status, quota.used_bytes


@pytest.mark.asyncio
async def test_retry_after_a_502_removes_the_object(client, tmp_path, flaky):
    """The reported case: the first delete returns 502, the retry must not just say 'gone'."""
    headers, file_id = await stored_file(client, "retry@example.com")
    flaky.failures = 1
    first = await client.delete(f"/api/v1/files/{file_id}", headers=headers)
    assert first.status_code == 502, first.text
    assert objects(tmp_path) == [f"{file_id}.bin"]
    assert await state(client, file_id) == ("deleting", 8)
    retry = await client.delete(f"/api/v1/files/{file_id}", headers=headers)
    assert retry.status_code == 204, retry.text
    assert objects(tmp_path) == []
    assert await state(client, file_id) == ("deleted", 0)


@pytest.mark.asyncio
async def test_while_the_provider_stays_down_every_retry_says_so(client, tmp_path, flaky):
    headers, file_id = await stored_file(client, "down@example.com")
    flaky.failures = 3
    codes = [(await client.delete(f"/api/v1/files/{file_id}", headers=headers)).status_code for _ in range(3)]
    assert codes == [502, 502, 502]
    assert objects(tmp_path) == [f"{file_id}.bin"]
    assert await state(client, file_id) == ("deleting", 8)


@pytest.mark.asyncio
async def test_deleting_again_after_success_succeeds_without_charging_twice(client, tmp_path, flaky):
    headers, file_id = await stored_file(client, "twice@example.com")
    assert (await client.delete(f"/api/v1/files/{file_id}", headers=headers)).status_code == 204
    calls = flaky.deletes
    assert (await client.delete(f"/api/v1/files/{file_id}", headers=headers)).status_code == 204
    assert flaky.deletes == calls
    assert await state(client, file_id) == ("deleted", 0)


@pytest.mark.asyncio
async def test_unknown_foreign_and_never_uploaded_files_are_still_not_found(client, flaky):
    headers, file_id = await stored_file(client, "mine@example.com")
    other = {"Authorization": f"Bearer {(await signup(client, 'theirs@example.com'))['access_token']}"}
    assert (await client.delete(f"/api/v1/files/{uuid.uuid4()}", headers=headers)).status_code == 404
    assert (await client.delete(f"/api/v1/files/{file_id}", headers=other)).status_code == 404
    pending = (await client.post("/api/v1/files/upload-request", headers=headers, json={
        "original_name": "p", "size_bytes": 1, "mime_type": "text/plain"})).json()["file_id"]
    assert (await client.delete(f"/api/v1/files/{pending}", headers=headers)).status_code == 404
    assert (await client.delete(f"/api/v1/files/{file_id}", headers=headers)).status_code == 204
    assert (await client.delete(f"/api/v1/files/{file_id}", headers=other)).status_code == 404


@pytest.mark.asyncio
async def test_striped_delete_can_be_retried_too(client, tmp_path, flaky):
    token = (await signup(client, "stripes@example.com"))["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    await enable_striping(client, headers)
    for provider, extra in (("r2", {"account_id": "a" * 32}), ("b2", {})):
        response = await client.post("/api/v1/connections", headers=headers, json={
            "provider": provider, "display_name": provider, "bucket_name": "bucket", "region": "us-west-004",
            "credentials": {"aws_access_key_id": "x", "aws_secret_access_key": "y", **extra}})
        assert response.status_code == 201, response.text
    sizes = [CHUNK_BYTES, 5]
    ticket = await client.post("/api/v1/files/striped-upload-request", headers=headers, json={
        "original_name": "big.bin", "size_bytes": sum(sizes), "mime_type": "application/octet-stream",
        "chunks": [{"size_bytes": size, "sha256": "0" * 64} for size in sizes]})
    assert ticket.status_code == 200, ticket.text
    manifest = ticket.json()["file_id"]
    for index, size in enumerate(sizes):
        signed = (await client.get(f"/api/v1/files/striped/{manifest}/chunks/{index}/upload-url", headers=headers)).json()
        assert (await client.put(signed["url"], content=b"c" * size, headers=signed["required_headers"])).status_code == 200
    assert (await client.post(f"/api/v1/files/striped/{manifest}/confirm", headers=headers)).status_code == 200
    flaky.failures = 1
    assert (await client.delete(f"/api/v1/files/striped/{manifest}", headers=headers)).status_code == 502
    assert len(objects(tmp_path)) == 2
    retry = await client.delete(f"/api/v1/files/striped/{manifest}", headers=headers)
    assert retry.status_code == 204, retry.text
    assert objects(tmp_path) == []
    assert (await client.get("/api/v1/quota/summary", headers=headers)).json()["total_used_bytes"] == 0
    assert (await client.delete(f"/api/v1/files/striped/{manifest}", headers=headers)).status_code == 204


@pytest.mark.asyncio
async def test_a_cancelled_striped_upload_is_not_deletable_as_a_file(client, flaky):
    token = (await signup(client, "cancelled@example.com"))["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    await enable_striping(client, headers)
    for provider, extra in (("r2", {"account_id": "a" * 32}), ("b2", {})):
        await client.post("/api/v1/connections", headers=headers, json={
            "provider": provider, "display_name": provider, "bucket_name": "bucket", "region": "us-west-004",
            "credentials": {"aws_access_key_id": "x", "aws_secret_access_key": "y", **extra}})
    sizes = [CHUNK_BYTES, 5]
    manifest = (await client.post("/api/v1/files/striped-upload-request", headers=headers, json={
        "original_name": "big.bin", "size_bytes": sum(sizes), "mime_type": "application/octet-stream",
        "chunks": [{"size_bytes": size, "sha256": "0" * 64} for size in sizes]})).json()["file_id"]
    assert (await client.post(f"/api/v1/files/striped/{manifest}/cancel", headers=headers)).status_code == 204
    assert (await client.delete(f"/api/v1/files/striped/{manifest}", headers=headers)).status_code == 404
