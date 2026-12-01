"""The R2 and B2 adapters, and the API with the guard on, against a real S3 server: MinIO.

The one thing changed is the adapter's endpoint. This shows the code speaks S3 correctly to
MinIO; it does not show how R2 or B2 behave. Skipped unless TEST_S3_ENDPOINT,
TEST_S3_ACCESS_KEY and TEST_S3_SECRET_KEY point at a local, disposable MinIO.
"""
import os
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit

import boto3
import httpx
import pytest
from botocore.config import Config
from botocore.exceptions import ClientError

import app.services.sweeper as sweeper
from app.core.config import settings
from app.services.client_cache import provider_clients
from app.services.providers import B2Provider, R2Provider
from tests.guard_helpers import limits, login, ops

ENDPOINT = os.environ.get("TEST_S3_ENDPOINT", "")
pytestmark = pytest.mark.skipif(not ENDPOINT, reason="TEST_S3_ENDPOINT not set (a local MinIO)")
REGIONS = {"r2": "auto", "b2": "us-west-004"}
ADAPTERS = {"r2": R2Provider, "b2": B2Provider}


def credentials(name):
    made = {"aws_access_key_id": os.environ["TEST_S3_ACCESS_KEY"],
            "aws_secret_access_key": os.environ["TEST_S3_SECRET_KEY"]}
    if name == "r2":
        made["account_id"] = "0" * 32
    return made


@pytest.fixture
def minio(monkeypatch):
    assert urlsplit(ENDPOINT).hostname in ("127.0.0.1", "localhost"), "only a local MinIO"
    for cls in ADAPTERS.values():
        monkeypatch.setattr(cls, "endpoint", lambda self, connection, creds: ENDPOINT)
    provider_clients.clear()
    made = []
    admin = boto3.client("s3", endpoint_url=ENDPOINT, region_name="us-east-1", config=Config(signature_version="s3v4"),
                         aws_access_key_id=os.environ["TEST_S3_ACCESS_KEY"],
                         aws_secret_access_key=os.environ["TEST_S3_SECRET_KEY"])

    def bucket():
        name = f"guard-{uuid.uuid4().hex[:20]}"
        admin.create_bucket(Bucket=name)
        made.append(name)
        return name

    yield SimpleNamespace(bucket=bucket, admin=admin)
    for name in made:
        for item in admin.list_objects_v2(Bucket=name).get("Contents", []):
            admin.delete_object(Bucket=name, Key=item["Key"])
        admin.delete_bucket(Bucket=name)
    provider_clients.clear()


async def send(url, headers, body):
    async with httpx.AsyncClient(timeout=30) as http:
        return await http.put(url, headers=headers, content=body)


async def fetch(url):
    async with httpx.AsyncClient(timeout=30) as http:
        return await http.get(url)


@pytest.mark.parametrize("name", ADAPTERS)
async def test_every_operation_works_against_minio(minio, name):
    adapter, creds = ADAPTERS[name](), credentials(name)
    where = SimpleNamespace(id=uuid.uuid4(), region=REGIONS[name], bucket_name=minio.bucket())
    await adapter.verify_connection(where, creds)
    with pytest.raises(ClientError):
        await adapter.verify_connection(SimpleNamespace(id=where.id, region=where.region, bucket_name="guard-absent"), creds)
    body = os.urandom(70_000)
    url, headers = await adapter.upload_url(where, creds, "owner/one", "application/octet-stream", None)
    assert await adapter.exists(where, creds, "owner/one", None) is False
    assert (await send(url, headers, body)).status_code == 200
    assert await adapter.exists(where, creds, "owner/one", None) is True
    assert await adapter.size(where, creds, "owner/one", None) == len(body)
    assert [(i.key, i.size) for i in await adapter.list_objects(where, creds, "owner/")] == [("owner/one", len(body))]
    assert (await fetch(await adapter.download_url(where, creds, "owner/one", None))).content == body
    await adapter.delete(where, creds, "owner/one", None)
    await adapter.delete(where, creds, "owner/one", None)  # repeating is not an error
    assert await adapter.list_objects(where, creds, "owner/") == []


async def test_the_api_with_the_guard_fills_one_backend_then_the_other(client, minio, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "LOCAL_STORAGE_ENABLED", False)  # the real S3 adapters
    limits(tmp_path, monkeypatch, r2={"stored": 3000, "writes": 100, "reads": 1000}, b2={"stored": 2000})
    headers = await login(client, "minio@example.com")
    ids = {}
    for name in ("r2", "b2"):
        response = await client.post("/api/v1/connections", headers=headers, json={
            "provider": name, "display_name": name, "bucket_name": minio.bucket(), "region": REGIONS[name],
            "credentials": credentials(name)})
        assert response.status_code == 201, response.text
        ids[name] = response.json()["id"]

    async def upload(size):
        response = await client.post("/api/v1/files/upload-request", headers=headers, json={
            "original_name": "f.bin", "size_bytes": size, "mime_type": "application/octet-stream"})
        if response.status_code != 200:
            return response
        ticket, body = response.json(), os.urandom(size)
        assert (await send(ticket["upload_url"], ticket["required_headers"], body)).status_code == 200
        confirmed = await client.post(f"/api/v1/files/confirm-upload/{ticket['file_id']}", headers=headers)
        assert confirmed.status_code == 200, confirmed.text
        link = (await client.get(f"/api/v1/files/download/{ticket['file_id']}", headers=headers)).json()["download_url"]
        assert (await fetch(link)).content == body
        return response

    placed = []
    for _ in range(5):
        placed.append((await upload(1000)).json()["connection_id"])
    # Headroom 3000/2000, 2000/2000, ... : never more on either than its cap holds.
    assert (placed.count(ids["r2"]), placed.count(ids["b2"])) == (3, 2)
    over = await upload(1)
    assert over.status_code == 400 and "stored bytes" in over.json()["error"]["message"]
    assert await ops(client, ids["r2"]) == (3, 1 + 3 * 2 + 3)  # connect, 3 uploads, 3 downloads

    # The sweeper, against MinIO with every byte cap reached: it still finds and removes an orphan.
    files = (await client.get("/api/v1/files", headers=headers)).json()
    me = (await client.get("/api/v1/auth/me", headers=headers)).json()["id"]
    async with client.test_session_factory() as db:
        from app.db.models import CloudConnection
        bucket_name = (await db.get(CloudConnection, uuid.UUID(ids["r2"]))).bucket_name
    orphan = f"{me}/{uuid.uuid4()}"
    minio.admin.put_object(Bucket=bucket_name, Key=orphan, Body=b"left over")
    report = await sweeper.sweep(client.test_session_factory,
                                 now=datetime.now(timezone.utc) + timedelta(days=1), delete=True)
    assert (report.listed_connections, report.orphans, report.deleted, report.missing, report.failed) == (2, 1, 1, 0, 0)
    for file in files:
        assert (await client.delete(f"/api/v1/files/{file['id']}", headers=headers)).status_code == 204
    assert (await upload(1)).status_code == 200  # room again
