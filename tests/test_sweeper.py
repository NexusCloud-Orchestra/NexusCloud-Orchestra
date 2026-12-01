"""The orphan sweeper: provider objects against NexusCloud's records.

It lists inside users' own buckets, so most of this is about what it must not delete.
"""
import uuid
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.stub import Stubber
from sqlalchemy import select

import app.services.sweeper as sweeper
from app.core.config import settings
from app.db.models import CloudConnection, FileRecord, User
from app.services.providers import ListingUnsupported, LocalProvider, S3Provider, StoredObject
from tests.conftest import AWS_CONNECTION, signup

NOW = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=2)


class Bucket:
    """A provider that can list: object key -> (size, last modified), per bucket name."""

    def __init__(self):
        self.buckets: dict[str, dict[str, tuple[int, datetime]]] = {}
        self.down: set[str] = set()
        self.prefixes: list[str] = []

    def put(self, bucket, key, size=1, when=OLD):
        self.buckets.setdefault(bucket, {})[key] = (size, when)

    def keys(self, bucket="b1"):
        return set(self.buckets.get(bucket, {}))

    async def list_objects(self, connection, credentials, prefix):
        self.prefixes.append(prefix)
        if connection.bucket_name in self.down:
            raise RuntimeError("secret provider detail")
        return [StoredObject(k, size, when) for k, (size, when) in self.buckets.get(connection.bucket_name, {}).items() if k.startswith(prefix)]

    async def delete(self, connection, credentials, object_key, file_id):
        self.buckets.get(connection.bucket_name, {}).pop(object_key, None)


@pytest.fixture
def bucket(monkeypatch):
    fake = Bucket()
    monkeypatch.setattr(sweeper, "provider_for", lambda name: fake)
    return fake


async def account(client, email, buckets=("b1",)):
    token = (await signup(client, email))["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    ids = []
    for name in buckets:
        response = await client.post("/api/v1/connections", headers=headers, json={**AWS_CONNECTION, "bucket_name": name})
        assert response.status_code == 201, response.text
        ids.append(uuid.UUID(response.json()["id"]))
    async with client.test_session_factory() as db:
        user_id = await db.scalar(select(User.id).where(User.email == email))
    return user_id, ids


async def record(client, user_id, connection_id, status, size=1):
    key = f"{user_id}/{uuid.uuid4()}"
    async with client.test_session_factory() as db:
        db.add(FileRecord(user_id=user_id, connection_id=connection_id, original_name="f", object_key=key,
                          size_bytes=size, mime_type="x/y", status=status, upload_expires_at=OLD))
        await db.commit()
    return key


async def run(client, **kwargs):
    return await sweeper.sweep(client.test_session_factory, now=NOW, **kwargs)


@pytest.mark.asyncio
async def test_by_default_it_reports_and_deletes_nothing(client, bucket):
    user, [conn] = await account(client, "report@example.com")
    orphan = f"{user}/{uuid.uuid4()}"
    bucket.put("b1", orphan, size=7)
    assert settings.ORPHAN_SWEEP_DELETE is False
    report = await run(client)
    assert (report.orphans, report.orphan_bytes, report.deleted) == (1, 7, 0)
    assert bucket.keys() == {orphan}
    assert bucket.prefixes == [f"{user}/"]


@pytest.mark.asyncio
async def test_it_deletes_only_old_objects_without_a_live_record(client, bucket):
    user, [conn] = await account(client, "delete@example.com")
    keep = {await record(client, user, conn, status) for status in ("active", "pending", "deleting", "cleanup_pending", "cleanup_failed")}
    gone = {await record(client, user, conn, status) for status in ("deleted", "cancelled", "expired")}
    gone.add(f"{user}/{uuid.uuid4()}")  # no record at all
    gone.add(f"{user}/{uuid.uuid4()}/3-{uuid.uuid4()}")  # a striped chunk with no record
    for key in keep | gone:
        bucket.put("b1", key)
    young = f"{user}/{uuid.uuid4()}"
    bucket.put("b1", young, when=NOW - timedelta(minutes=5))
    not_ours = {f"{user}/holiday.jpg", f"{user}/{uuid.uuid4()}.bak", f"{user}/sub/{uuid.uuid4()}",
                "someone-elses/report.pdf", f"{uuid.uuid4()}/{uuid.uuid4()}"}
    for key in not_ours:
        bucket.put("b1", key)
    report = await run(client, delete=True)
    assert bucket.keys() == keep | not_ours | {young}
    assert (report.orphans, report.deleted) == (len(gone), len(gone))


@pytest.mark.asyncio
async def test_two_connections_to_one_bucket_do_not_orphan_each_other(client, bucket):
    user, [one, two] = await account(client, "shared@example.com", buckets=("b1", "b1"))
    first = await record(client, user, one, "active")
    second = await record(client, user, two, "active")
    bucket.put("b1", first)
    bucket.put("b1", second)
    report = await run(client, delete=True)
    assert bucket.keys() == {first, second}
    assert (report.orphans, report.deleted, report.missing) == (0, 0, 0)


@pytest.mark.asyncio
async def test_a_record_whose_object_is_gone_is_reported_not_removed(client, bucket):
    user, [conn] = await account(client, "missing@example.com")
    lost = await record(client, user, conn, "active", size=9)
    report = await run(client, delete=True)
    assert report.missing == 1
    async with client.test_session_factory() as db:
        assert await db.scalar(select(FileRecord.status).where(FileRecord.object_key == lost)) == "active"


@pytest.mark.asyncio
async def test_a_failing_connection_is_skipped_and_others_continue(client, bucket, caplog):
    user, [one, two] = await account(client, "partial@example.com", buckets=("b1", "b2"))
    await record(client, user, one, "active")
    orphan = f"{user}/{uuid.uuid4()}"
    bucket.put("b2", orphan)
    bucket.down.add("b1")
    report = await run(client, delete=True)
    assert (report.failed, report.listed_connections, report.deleted, report.missing) == (1, 1, 1, 0)
    assert "secret provider detail" not in caplog.text


@pytest.mark.asyncio
async def test_disconnected_and_unlistable_connections_are_left_alone(client, bucket, monkeypatch):
    user, [one] = await account(client, "gone@example.com")
    orphan = f"{user}/{uuid.uuid4()}"
    bucket.put("b1", orphan)
    async with client.test_session_factory() as db:
        row = await db.get(CloudConnection, one)
        row.is_active, row.encrypted_creds = False, None
        await db.commit()
    assert (await run(client, delete=True)).listed_connections == 0
    assert bucket.keys() == {orphan}
    await account(client, "unlistable@example.com")
    monkeypatch.setattr(sweeper, "provider_for", lambda name: LocalProvider())
    report = await run(client, delete=True)
    assert (report.unsupported, report.listed_connections, report.failed) == (1, 0, 0)


@pytest.mark.asyncio
async def test_s3_listing_follows_every_page(monkeypatch):
    s3 = boto3.client("s3", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="y")

    async def fake_client(self, connection, credentials):
        return s3

    monkeypatch.setattr(S3Provider, "client", fake_client)
    connection = type("C", (), {"bucket_name": "b1"})()
    with Stubber(s3) as stub:
        stub.add_response("list_objects_v2", {"IsTruncated": True, "NextContinuationToken": "next",
                          "Contents": [{"Key": "p/a", "Size": 1, "LastModified": OLD}]},
                          {"Bucket": "b1", "Prefix": "p/"})
        stub.add_response("list_objects_v2", {"IsTruncated": False,
                          "Contents": [{"Key": "p/b", "Size": 2, "LastModified": NOW}]},
                          {"Bucket": "b1", "Prefix": "p/", "ContinuationToken": "next"})
        found = await S3Provider().list_objects(connection, {}, "p/")
        stub.assert_no_pending_responses()
    assert found == [StoredObject("p/a", 1, OLD), StoredObject("p/b", 2, NOW)]
    with pytest.raises(ListingUnsupported):
        await LocalProvider().list_objects(connection, {}, "p/")


def test_the_minimum_age_outlasts_every_upload_url():
    assert settings.ORPHAN_MIN_AGE_MINUTES >= 60  # upload URLs live 15 minutes
    from app.core.config import Settings
    with pytest.raises(ValueError):
        Settings(ORPHAN_MIN_AGE_MINUTES=5)


def test_the_sweeper_is_scheduled():
    from app.workers.celery_app import celery_app
    tasks = {entry["task"] for entry in celery_app.conf.beat_schedule.values()}
    assert "app.workers.tasks.sweep_orphaned_objects" in tasks
