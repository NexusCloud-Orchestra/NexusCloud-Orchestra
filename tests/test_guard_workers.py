"""Background work under the guard: it is counted, never refused, and behaves as before."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import app.services.guard as guard
import app.services.reconcile as reconcile
import app.services.sweeper as sweeper
import app.workers.tasks as worker_tasks
from app.core.config import settings
from app.db.models import CloudConnection, FileRecord
from tests.guard_helpers import Clock, ask, connect, limits, login, ops
from tests.test_sweeper import Bucket, account, record, run


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(guard, "utcnow", c)
    return c


@pytest.fixture
def bucket(monkeypatch):
    fake = Bucket()
    monkeypatch.setattr(sweeper, "provider_for", lambda name: fake)
    monkeypatch.setattr(reconcile, "provider_for", lambda name: fake)
    return fake


def all_used_up(tmp_path, monkeypatch):
    """Caps that every account here is already at or over."""
    limits(tmp_path, monkeypatch, aws={"stored": 1, "writes": 1, "reads": 1})


async def test_the_sweeper_reports_and_deletes_the_same_with_every_cap_reached(client, bucket, tmp_path, monkeypatch, clock):
    all_used_up(tmp_path, monkeypatch)
    user, [conn] = await account(client, "sweep-capped@example.com")
    orphan = f"{user}/{uuid.uuid4()}"
    kept = await record(client, user, conn, "active", size=500)
    bucket.put("b1", orphan, size=7)
    bucket.put("b1", kept, size=500)
    async with client.test_session_factory() as db:  # the account really is over its byte cap
        caps = await guard.snapshot(db, [await db.get(CloudConnection, conn)])
        assert caps.blocked_by(await db.get(CloudConnection, conn), 1)
    report = await run(client, delete=False)
    assert (report.listed_connections, report.orphans, report.orphan_bytes, report.deleted, report.failed) == (1, 1, 7, 0, 0)
    report = await run(client, delete=True)
    assert (report.orphans, report.deleted, report.delete_failed) == (1, 1, 0)
    assert bucket.keys() == {kept}


async def test_a_listing_is_counted_as_one_write_class_operation_per_page(client, bucket, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={})
    user, [conn] = await account(client, "pages@example.com")
    await run(client)
    assert (await ops(client, str(conn)))[0] == 1  # an empty listing is still a request
    for _ in range(1001):  # the S3 API returns at most 1000 keys a page
        bucket.put("b1", f"{user}/{uuid.uuid4()}")
    await run(client)
    assert (await ops(client, str(conn)))[0] == 3
    await reconcile.reconcile_usage(client.test_session_factory)
    assert (await ops(client, str(conn)))[0] == 5


async def test_a_failure_to_count_does_not_stop_the_sweep(client, bucket, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={})
    user, _ = await account(client, "nocount@example.com")
    bucket.put("b1", f"{user}/{uuid.uuid4()}")

    async def broken(*args, **kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr(guard, "add_ops", broken)
    report = await run(client, delete=True)
    assert (report.orphans, report.deleted, report.failed) == (1, 1, 0)


async def test_cleanup_counts_its_check_and_runs_past_the_caps(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={})
    headers = await login(client, "cleanup@example.com")
    conn = await connect(client, headers, "a")
    ticket = (await ask(client, headers)).json()
    async with client.test_session_factory() as db:
        file = await db.get(FileRecord, uuid.UUID(ticket["file_id"]))
        file.upload_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)  # the real clock
        await db.commit()
    all_used_up(tmp_path, monkeypatch)
    monkeypatch.setattr(worker_tasks, "worker_session", client.test_session_factory)
    before = (await ops(client, conn))[1]
    assert await worker_tasks._cleanup() == 1
    async with client.test_session_factory() as db:
        status = (await db.get(FileRecord, uuid.UUID(ticket["file_id"]))).status
    assert status in ("cancelled", "expired")
    assert (await ops(client, conn))[1] == before + 1


async def test_a_broken_limits_file_does_not_stop_the_sweep(client, bucket, tmp_path, monkeypatch, clock):
    """The API refuses to start with one; the worker has no such check."""
    user, _ = await account(client, "brokenfile@example.com")
    bucket.put("b1", f"{user}/{uuid.uuid4()}")
    path = tmp_path / "broken.toml"
    path.write_text("nonsense =")
    monkeypatch.setattr(settings, "BACKEND_LIMITS_FILE", str(path))
    report = await run(client, delete=True)
    assert (report.orphans, report.deleted, report.failed) == (1, 1, 0)
