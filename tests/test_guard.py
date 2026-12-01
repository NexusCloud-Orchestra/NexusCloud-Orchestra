"""The free-tier guard: no admitted write passes a cap."""
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.api.v1.routes.files as file_routes
import app.services.guard as guard
import app.services.health as health
from app.core.config import settings
from app.db.models import BackendUsage, CloudConnection, FileRecord
from app.db.session import get_db
from app.main import app
from app.services.providers import LocalProvider
from app.services.striping import CHUNK_BYTES
from tests.conftest import enable_striping
from tests.guard_helpers import (
    DECEMBER, NOVEMBER, Clock, ask, connect, finish, limits, login, ops, preview, set_plan,
)


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(guard, "utcnow", c)
    return c


def refused(response, *words):
    assert response.status_code == 400, response.text
    message = response.json()["error"]["message"]
    for word in ("Free-tier guard", "estimate", *words):
        assert word in message, message


# --- the boundary of each cap ------------------------------------------------------------------

async def test_stored_bytes_may_reach_the_cap_and_not_pass_it(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={"stored": 100})
    headers = await login(client, "bytes@example.com")
    await connect(client, headers, "a")
    refused(await ask(client, headers, 101), "stored bytes")
    assert (await ask(client, headers, 99)).status_code == 200  # a reservation counts at once
    assert (await ask(client, headers, 1)).status_code == 200
    refused(await ask(client, headers, 1), "stored bytes")


async def test_write_operations_may_reach_the_cap_and_not_pass_it(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={"writes": 2})
    headers = await login(client, "writes@example.com")
    conn = await connect(client, headers, "a")
    assert [(await ask(client, headers)).status_code for _ in range(2)] == [200, 200]
    refused(await ask(client, headers), "monthly write operations")
    assert (await ops(client, conn))[0] == 2


async def test_an_upload_needs_room_for_the_two_reads_that_confirm_it(client, tmp_path, monkeypatch, clock):
    # Connecting spends one read (HeadBucket). 1 + 2 + 2 = 5 reads.
    limits(tmp_path, monkeypatch, aws={"reads": 5})
    headers = await login(client, "reads@example.com")
    conn = await connect(client, headers, "a")
    assert (await ops(client, conn)) == (0, 1)
    first = (await ask(client, headers)).json()
    assert (await ops(client, conn)) == (1, 3)
    assert (await finish(client, headers, first)).status_code == 200
    assert (await ops(client, conn)) == (1, 3)  # the confirm was paid for at admission
    assert (await ask(client, headers)).status_code == 200
    refused(await ask(client, headers), "monthly read operations")
    assert (await ops(client, conn))[1] == 5


async def test_one_read_short_of_a_whole_upload_is_refused(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={"reads": 2})
    headers = await login(client, "short@example.com")
    conn = await connect(client, headers, "a")
    refused(await ask(client, headers), "monthly read operations")
    assert await ops(client, conn) == (0, 1)


async def test_a_refused_upload_reserves_and_counts_nothing(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={"stored": 5})
    headers = await login(client, "nothing@example.com")
    conn = await connect(client, headers, "a")
    refused(await ask(client, headers, 6), "stored bytes")
    async with client.test_session_factory() as db:
        assert await db.scalar(select(func.count()).select_from(FileRecord)) == 0
    assert await ops(client, conn) == (0, 1)


# --- what frees room ---------------------------------------------------------------------------

async def test_delete_frees_bytes_but_not_operations(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={"stored": 10, "writes": 2})
    headers = await login(client, "free@example.com")
    conn = await connect(client, headers, "a")
    ticket = (await ask(client, headers, 10)).json()
    assert (await finish(client, headers, ticket)).status_code == 200
    refused(await ask(client, headers, 1), "stored bytes")
    assert (await client.delete(f"/api/v1/files/{ticket['file_id']}", headers=headers)).status_code == 204
    assert (await ask(client, headers, 10)).status_code == 200
    assert (await ops(client, conn))[0] == 2


async def test_a_cancelled_upload_keeps_its_bytes_until_cleanup_removes_it(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={"stored": 10})
    headers = await login(client, "cancel@example.com")
    await connect(client, headers, "a")
    ticket = (await ask(client, headers, 10)).json()
    assert (await client.post(f"/api/v1/files/cancel-upload/{ticket['file_id']}", headers=headers)).status_code == 204
    refused(await ask(client, headers, 1), "stored bytes")  # the signed PUT may still write


async def test_measured_bytes_the_records_do_not_explain_count_too(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={"stored": 100})
    headers = await login(client, "measured@example.com")
    conn = await connect(client, headers, "a")
    async with client.test_session_factory() as db:
        row = await db.get(CloudConnection, uuid.UUID(conn))
        row.measured_used_bytes, row.measured_recorded_bytes = 70, 10
        await db.commit()
    refused(await ask(client, headers, 41), "stored bytes")
    assert (await ask(client, headers, 40)).status_code == 200


# --- one account, one set of counters -----------------------------------------------------------

async def test_reconnecting_does_not_reset_the_counters(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={"writes": 1})
    headers = await login(client, "again@example.com")
    old = await connect(client, headers, "a", account="same")
    ticket = (await ask(client, headers)).json()
    assert (await finish(client, headers, ticket)).status_code == 200
    assert (await client.delete(f"/api/v1/files/{ticket['file_id']}", headers=headers)).status_code == 204
    assert (await client.delete(f"/api/v1/connections/{old}", headers=headers)).status_code == 204
    await connect(client, headers, "a", account="same")
    refused(await ask(client, headers), "monthly write operations")


async def test_two_users_of_one_account_share_its_caps(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={"stored": 100})
    one, two = await login(client, "one@example.com"), await login(client, "two@example.com")
    await connect(client, one, "a", account="shared")
    await connect(client, two, "b", account="shared")
    assert (await ask(client, one, 60)).status_code == 200
    refused(await ask(client, two, 41), "stored bytes")
    assert (await ask(client, two, 40)).status_code == 200


async def test_a_connection_made_before_the_guard_still_counts(client, tmp_path, monkeypatch, clock):
    headers = await login(client, "before@example.com")
    conn = await connect(client, headers, "a")  # no guard yet
    assert (await ask(client, headers, 90)).status_code == 200
    async with client.test_session_factory() as db:
        assert (await db.get(CloudConnection, uuid.UUID(conn))).backend_key is None
        assert await db.scalar(select(func.count()).select_from(BackendUsage)) == 0
    limits(tmp_path, monkeypatch, aws={"stored": 100})
    refused(await ask(client, headers, 11), "stored bytes")


# --- persistence and the month ------------------------------------------------------------------

async def test_counters_survive_a_restart(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={"writes": 2})
    headers = await login(client, "restart@example.com")
    conn = await connect(client, headers, "a")
    assert [(await ask(client, headers)).status_code for _ in range(2)] == [200, 200]
    # A restarted server has a new engine and has read nothing yet.
    url = client.test_session_factory.kw["bind"].url
    await client.test_session_factory.kw["bind"].dispose()
    guard._load_once.cache_clear()
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def restarted():
        async with factory() as db:
            yield db

    app.dependency_overrides[get_db] = restarted
    try:
        refused(await ask(client, headers), "monthly write operations")
        client.test_session_factory = factory
        assert (await ops(client, conn))[0] == 2
    finally:
        await engine.dispose()


async def test_operation_counts_start_again_with_the_calendar_month(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={"writes": 1, "stored": 25})
    headers = await login(client, "month@example.com")
    conn = await connect(client, headers, "a")
    assert (await ask(client, headers)).status_code == 200
    refused(await ask(client, headers), "monthly write operations")
    clock.now = DECEMBER  # one second later, a new month in UTC
    assert (await ask(client, headers)).status_code == 200
    assert (await ops(client, conn, DECEMBER)) == (1, 2)
    assert (await ops(client, conn, NOVEMBER))[0] == 1  # last month is kept
    refused(await ask(client, headers), "monthly write operations")
    limits(tmp_path, monkeypatch, aws={"stored": 25})
    refused(await ask(client, headers), "stored bytes")  # bytes held do not reset


def test_the_period_is_the_utc_calendar_month():
    from datetime import datetime, timedelta, timezone
    ist = timezone(timedelta(hours=5, minutes=30))
    assert guard.period(datetime(2030, 12, 1, 3, 0, tzinfo=ist)) == "2030-11"
    assert guard.period(DECEMBER) == "2030-12"


# --- operations that are counted but never refused ----------------------------------------------

async def test_downloads_confirms_and_deletes_work_past_the_read_cap(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={"reads": 3, "writes": 1})
    headers = await login(client, "reading@example.com")
    conn = await connect(client, headers, "a")
    ticket = (await ask(client, headers)).json()
    assert (await finish(client, headers, ticket)).status_code == 200
    for _ in range(2):
        assert (await client.get(f"/api/v1/files/download/{ticket['file_id']}", headers=headers)).status_code == 200
    assert await ops(client, conn) == (1, 5)  # past the cap of 3 + nothing refused
    assert (await client.delete(f"/api/v1/files/{ticket['file_id']}", headers=headers)).status_code == 204
    assert await ops(client, conn) == (1, 5)  # a delete is not counted


async def test_a_confirm_that_finds_nothing_is_counted(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={})
    headers = await login(client, "early@example.com")
    conn = await connect(client, headers, "a")
    ticket = (await ask(client, headers)).json()
    before = (await ops(client, conn))[1]
    response = await client.post(f"/api/v1/files/confirm-upload/{ticket['file_id']}", headers=headers)
    assert response.status_code == 409
    assert (await ops(client, conn))[1] == before + 1


async def test_the_check_after_a_cancel_is_counted(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={})
    headers = await login(client, "checked@example.com")
    conn = await connect(client, headers, "a")
    ticket = (await ask(client, headers)).json()
    before = (await ops(client, conn))[1]
    assert (await client.post(f"/api/v1/files/cancel-upload/{ticket['file_id']}", headers=headers)).status_code == 204
    assert (await ops(client, conn))[1] == before + 1


# --- failover and placement ---------------------------------------------------------------------

async def two(client, email, **providers):
    headers = await login(client, email)
    ids = {name: await connect(client, headers, name, provider=provider) for name, provider in providers.items()}
    return headers, ids


async def test_a_capped_backend_is_passed_over_and_is_not_marked_unhealthy(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, r2={"stored": 1000, "writes": 1}, b2={"stored": 500})
    headers, ids = await two(client, "capped@example.com", first="r2", second="b2")
    assert (await ask(client, headers)).json()["connection_id"] == ids["first"]  # more room
    seen = await preview(client, headers)
    assert seen["selected_connection_id"] == ids["second"]
    capped = next(c for c in seen["candidates"] if c["connection_id"] == ids["first"])
    assert (capped["eligible"], capped["healthy"], capped["score"]) == (False, True, None)
    assert (await ask(client, headers)).json()["connection_id"] == ids["second"]
    async with client.test_session_factory() as db:
        row = await db.get(CloudConnection, uuid.UUID(ids["first"]))
    assert (row.failure_count, row.unhealthy_until) == (0, None)


async def test_when_every_backend_is_capped_the_answer_names_the_caps(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, r2={"stored": 5}, b2={"stored": 500, "writes": 0 + 1})
    headers, ids = await two(client, "allcapped@example.com", first="r2", second="b2")
    assert (await ask(client, headers)).status_code == 200  # b2 takes the only write
    refused(await ask(client, headers), "stored bytes", "monthly write operations")
    seen = await preview(client, headers)
    assert (seen["blocked_reason"], seen["selected_connection_id"]) == ("free_tier_cap", None)


async def test_capped_plus_unhealthy_is_a_503_only_if_waiting_would_help(client, tmp_path, monkeypatch, clock):
    health_clock = Clock()
    monkeypatch.setattr(health, "utcnow", health_clock)
    limits(tmp_path, monkeypatch, r2={"stored": 1000}, b2={"stored": 5})
    headers, ids = await two(client, "mixed@example.com", first="r2", second="b2")
    async with client.test_session_factory() as db:
        await health.record_failure(db, uuid.UUID(ids["first"]), "upload_rejected")
    response = await ask(client, headers, 10)  # r2 can take it later
    assert response.status_code == 503 and "retry-after" in response.headers
    limits(tmp_path, monkeypatch, r2={"stored": 5}, b2={"stored": 5})
    refused(await ask(client, headers, 10), "stored bytes")  # waiting would not help


async def test_a_failed_presign_charges_nothing_and_falls_to_the_next(client, tmp_path, monkeypatch, clock):
    class Broken(LocalProvider):
        async def upload_url(self, connection, credentials, object_key, mime_type, file_id):
            if connection.bucket_name == "first":
                raise RuntimeError("no")
            return await super().upload_url(connection, credentials, object_key, mime_type, file_id)

    monkeypatch.setattr(file_routes, "provider_for", lambda name: Broken())
    limits(tmp_path, monkeypatch, r2={"stored": 1000}, b2={"stored": 500})
    headers, ids = await two(client, "presign-guard@example.com", first="r2", second="b2")
    response = await ask(client, headers)
    assert response.json()["connection_id"] == ids["second"]
    assert await ops(client, ids["first"]) == (0, 1)
    assert await ops(client, ids["second"]) == (1, 3)


async def test_failover_never_lands_on_a_capped_backend(client, tmp_path, monkeypatch, clock):
    class Broken(LocalProvider):
        async def upload_url(self, connection, credentials, object_key, mime_type, file_id):
            if connection.bucket_name == "first":
                raise RuntimeError("no")
            return await super().upload_url(connection, credentials, object_key, mime_type, file_id)

    monkeypatch.setattr(file_routes, "provider_for", lambda name: Broken())
    limits(tmp_path, monkeypatch, r2={"stored": 1000}, b2={"stored": 5})
    headers, ids = await two(client, "nowhere@example.com", first="r2", second="b2")
    assert (await ask(client, headers)).status_code == 502
    assert await ops(client, ids["second"]) == (0, 1)


async def test_the_most_free_headroom_wins_over_the_old_score(client):
    """Without a guard too. AWS is not permanent and has egress cost, but has the most room left."""
    headers, ids = await two(client, "room-wins@example.com", cheap="r2", roomy="aws")
    async with client.test_session_factory() as db:
        row = await db.get(CloudConnection, uuid.UUID(ids["cheap"]))
        db.add(FileRecord(user_id=row.user_id, connection_id=row.id, original_name="f", object_key=f"{row.user_id}/{uuid.uuid4()}",
                          size_bytes=8 * 1024**3, mime_type="x/y", status="active",
                          upload_expires_at=DECEMBER, uploaded_at=DECEMBER))
        await db.commit()
    await set_plan(client, "room-wins@example.com", "pro")
    seen = await preview(client, headers)  # r2 has 2 GiB left, aws 5 GiB
    assert seen["selected_connection_id"] == ids["roomy"]
    assert [c["connection_id"] for c in seen["candidates"]] == [ids["roomy"], ids["cheap"]]
    assert (await ask(client, headers)).json()["connection_id"] == ids["roomy"]


async def test_headroom_is_what_is_left_under_the_cap(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, r2={"stored": 100}, b2={"stored": 300})
    headers, ids = await two(client, "undercap@example.com", first="r2", second="b2")
    seen = await preview(client, headers)
    assert seen["selected_connection_id"] == ids["second"]
    assert {c["connection_id"]: c["free_bytes"] for c in seen["candidates"]} == {ids["first"]: 100, ids["second"]: 300}
    assert (await ask(client, headers, 250)).json()["connection_id"] == ids["second"]
    assert (await ask(client, headers, 10)).json()["connection_id"] == ids["first"]  # 100 against 50


@pytest.mark.parametrize(("unlisted", "status"), [("refuse", 400), ("allow", 200)])
async def test_a_provider_missing_from_the_file(client, tmp_path, monkeypatch, clock, unlisted, status):
    limits(tmp_path, monkeypatch, unlisted=unlisted, r2={"stored": 100})
    headers = await login(client, "unlisted@example.com")
    await connect(client, headers, "a", provider="aws")
    response = await ask(client, headers)
    assert response.status_code == status, response.text
    if status == 400:
        refused(response, "not listed")


async def test_the_quota_summary_shows_no_more_room_than_the_caps_leave(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, aws={"stored": 100})
    headers = await login(client, "summary@example.com")
    await connect(client, headers, "a", account="same")
    await connect(client, headers, "b", account="same")
    assert (await ask(client, headers, 30)).status_code == 200
    summary = (await client.get("/api/v1/quota/summary", headers=headers)).json()
    assert summary["estimated"] is True
    assert [c["free_bytes"] for c in summary["by_connection"]] == [70, 70]
    assert summary["total_free_bytes"] == 70  # one account: its room is counted once


async def test_without_a_limits_file_nothing_is_counted(client):
    headers = await login(client, "off@example.com")
    await connect(client, headers, "a")
    ticket = (await ask(client, headers)).json()
    assert (await finish(client, headers, ticket)).status_code == 200
    assert (await client.get(f"/api/v1/files/download/{ticket['file_id']}", headers=headers)).status_code == 200
    async with client.test_session_factory() as db:
        assert await db.scalar(select(func.count()).select_from(BackendUsage)) == 0
    assert settings.BACKEND_LIMITS_FILE == ""


# --- striped files ------------------------------------------------------------------------------

async def striped(client, headers):
    sizes = [CHUNK_BYTES, 5]
    return await client.post("/api/v1/files/striped-upload-request", headers=headers, json={
        "original_name": "big.bin", "size_bytes": sum(sizes), "mime_type": "application/octet-stream",
        "chunks": [{"size_bytes": s, "sha256": "0" * 64} for s in sizes]})


async def test_striping_is_refused_when_its_chunks_would_pass_a_cap(client, tmp_path, monkeypatch, clock):
    headers, ids = await two(client, "stripe-cap@example.com", first="r2", second="b2")
    await enable_striping(client, headers)
    limits(tmp_path, monkeypatch, r2={"stored": CHUNK_BYTES - 1}, b2={"stored": CHUNK_BYTES - 1})
    refused(await striped(client, headers), "stored bytes")
    limits(tmp_path, monkeypatch, r2={"stored": 10 * CHUNK_BYTES}, b2={"stored": 4})
    refused(await striped(client, headers))
    limits(tmp_path, monkeypatch, r2={"stored": 10 * CHUNK_BYTES}, b2={"stored": 5})
    assert (await striped(client, headers)).status_code == 200


async def test_two_connections_to_one_account_cannot_stripe_past_its_cap(client, tmp_path, monkeypatch, clock):
    headers = await login(client, "stripe-same@example.com")
    await set_plan(client, "stripe-same@example.com", "pro")
    for bucket in ("a", "b"):
        await connect(client, headers, bucket, account="shared-r2", provider="r2")
    await connect(client, headers, "c", provider="b2")
    await enable_striping(client, headers)
    limits(tmp_path, monkeypatch, r2={"stored": CHUNK_BYTES}, b2={"stored": 5})
    sizes = [CHUNK_BYTES, CHUNK_BYTES, 5]
    response = await client.post("/api/v1/files/striped-upload-request", headers=headers, json={
        "original_name": "big.bin", "size_bytes": sum(sizes), "mime_type": "application/octet-stream",
        "chunks": [{"size_bytes": s, "sha256": "0" * 64} for s in sizes]})
    refused(response, "stored bytes")


async def test_each_chunk_url_is_a_write_and_stops_at_the_cap(client, tmp_path, monkeypatch, clock):
    headers, ids = await two(client, "stripe-urls@example.com", first="r2", second="b2")
    await enable_striping(client, headers)
    limits(tmp_path, monkeypatch, r2={"writes": 1}, b2={"writes": 1})
    session = (await striped(client, headers)).json()
    url = f"/api/v1/files/striped/{session['file_id']}/chunks/0/upload-url"
    assert (await client.get(url, headers=headers)).status_code == 200
    owner = session["chunks"][0]["connection_id"]
    assert (await ops(client, owner))[0] == 1
    refused(await client.get(url, headers=headers), "monthly write operations")
    assert (await ops(client, owner))[0] == 1


async def test_a_failed_striped_confirm_and_a_chunk_download_are_counted(client, tmp_path, monkeypatch, clock):
    headers, ids = await two(client, "stripe-count@example.com", first="r2", second="b2")
    await enable_striping(client, headers)
    limits(tmp_path, monkeypatch, r2={}, b2={})
    session = (await striped(client, headers)).json()
    base = f"/api/v1/files/striped/{session['file_id']}"
    owners = [chunk["connection_id"] for chunk in session["chunks"]]
    before = [(await ops(client, owner))[1] for owner in owners]
    assert (await client.post(f"{base}/confirm", headers=headers)).status_code == 409  # nothing uploaded
    assert [(await ops(client, owner))[1] for owner in owners] == [count + 2 for count in before]
    for index, size in enumerate((CHUNK_BYTES, 5)):
        url = (await client.get(f"{base}/chunks/{index}/upload-url", headers=headers)).json()["url"]
        assert (await client.put(url, content=b"x" * size, headers={"Content-Type": "application/octet-stream"})).status_code == 200
    paid = [(await ops(client, owner))[1] for owner in owners]
    assert (await client.post(f"{base}/confirm", headers=headers)).status_code == 200
    assert [(await ops(client, owner))[1] for owner in owners] == paid
    assert (await client.get(f"{base}/chunks/0/download-url", headers=headers)).status_code == 200
    assert (await ops(client, owners[0]))[1] == paid[0] + 1
