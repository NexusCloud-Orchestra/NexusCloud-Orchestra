"""A self-hosted instance may raise the free plan's limits. Unset, they are what they always were."""
import uuid

import pytest
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.db.models import CloudConnection, FileRecord, Quota, User
from tests.conftest import enable_striping, signup
from tests.guard_helpers import DECEMBER, ask, connect, login, preview

GIB = 1024**3


def raise_limits(monkeypatch, connections=6, storage=40 * GIB):
    monkeypatch.setattr(settings, "FREE_PLAN_MAX_CONNECTIONS", connections)
    monkeypatch.setattr(settings, "FREE_PLAN_MAX_BYTES", storage)


async def add_connection(client, headers, number, provider="ibm"):
    return await client.post("/api/v1/connections", headers=headers, json={
        "provider": provider, "display_name": f"c{number}", "bucket_name": f"bucket-{number}",
        "region": "us-south", "credentials": {"aws_access_key_id": f"k{number}", "aws_secret_access_key": "s"}})


async def stored(client, connection_id, size):
    """Record `size` bytes as already held, without uploading them."""
    async with client.test_session_factory() as db:
        row = await db.get(CloudConnection, uuid.UUID(connection_id))
        db.add(FileRecord(user_id=row.user_id, connection_id=row.id, original_name="f",
                          object_key=f"{row.user_id}/{uuid.uuid4()}", size_bytes=size, mime_type="x/y",
                          status="active", upload_expires_at=DECEMBER, uploaded_at=DECEMBER))
        quota = (await db.execute(Quota.__table__.select().where(Quota.user_id == row.user_id))).first()
        await db.execute(Quota.__table__.update().where(Quota.id == quota.id).values(used_bytes=quota.used_bytes + size))
        await db.commit()


async def free_plan(client, headers):
    return next(p for p in (await client.get("/api/v1/plans", headers=headers)).json() if p["name"] == "free")


def test_the_options_are_unset_by_default():
    fields = Settings.model_fields
    assert (fields["FREE_PLAN_MAX_CONNECTIONS"].default, fields["FREE_PLAN_MAX_BYTES"].default) == (None, None)


async def test_unset_the_free_plan_allows_two_connections_and_five_gib(client):
    headers = await login(client, "default-plan@example.com")
    assert [(await add_connection(client, headers, n)).status_code for n in range(3)] == [201, 201, 403]
    plan = await free_plan(client, headers)
    assert (plan["max_connections"], plan["max_bytes"]) == (2, 5 * GIB)
    seen = await preview(client, headers, 5 * GIB)
    assert seen["blocked_reason"] is None and seen["selected_connection_id"] is not None
    await stored(client, seen["selected_connection_id"], 1)
    assert (await preview(client, headers, 5 * GIB))["blocked_reason"] == "plan_limit"


async def test_raised_limits_allow_six_connections_and_no_seventh(client, monkeypatch):
    raise_limits(monkeypatch)
    headers = await login(client, "six@example.com")
    assert [(await add_connection(client, headers, n)).status_code for n in range(7)] == [201] * 6 + [403]


async def test_raised_limits_move_the_storage_limit_everywhere_it_applies(client, monkeypatch):
    raise_limits(monkeypatch)
    headers = await login(client, "forty@example.com")
    first = (await add_connection(client, headers, 0)).json()["id"]  # ibm: 25 GiB
    await add_connection(client, headers, 1)
    await stored(client, first, 21 * GIB)
    # 19 GiB of the plan's 40 are left: the second connection has 25
    assert (await ask(client, headers, 5 * GIB)).status_code == 200
    seen = await preview(client, headers, 5 * GIB)
    assert seen["blocked_reason"] is None and seen["selected_connection_id"] is not None
    plan = await free_plan(client, headers)
    assert (plan["max_connections"], plan["max_bytes"]) == (6, 40 * GIB)
    summary = (await client.get("/api/v1/quota/summary", headers=headers)).json()
    assert (summary["plan_limit_bytes"], summary["total_limit_bytes"]) == (40 * GIB, 40 * GIB)


async def test_the_raised_storage_limit_is_still_a_limit(client, monkeypatch):
    raise_limits(monkeypatch)
    headers = await login(client, "over-forty@example.com")
    first = (await add_connection(client, headers, 0)).json()["id"]
    await add_connection(client, headers, 1)
    await add_connection(client, headers, 2)
    await stored(client, first, 25 * GIB)
    await stored(client, first, 15 * GIB - 100)  # 40 GiB less 100 bytes
    assert (await ask(client, headers, 100)).status_code == 200
    refused = await ask(client, headers, 1)
    assert refused.status_code == 400, refused.text
    assert refused.json()["error"]["message"].startswith("Plan storage limit")
    assert (await preview(client, headers, 1))["blocked_reason"] == "plan_limit"


async def test_striped_uploads_use_the_raised_storage_limit(client, monkeypatch):
    headers = await login(client, "stripe-plan@example.com")
    first = (await add_connection(client, headers, 0)).json()["id"]
    await connect(client, headers, "r2-bucket", provider="r2")
    await enable_striping(client, headers)
    await stored(client, first, 5 * GIB)
    sizes = [16 * 1024**2, 5]
    body = {"original_name": "big.bin", "size_bytes": sum(sizes), "mime_type": "application/octet-stream",
            "chunks": [{"size_bytes": s, "sha256": "0" * 64} for s in sizes]}
    refused = await client.post("/api/v1/files/striped-upload-request", headers=headers, json=body)
    assert refused.status_code == 400 and refused.json()["error"]["message"] == "Plan storage limit exceeded"
    raise_limits(monkeypatch)
    accepted = await client.post("/api/v1/files/striped-upload-request", headers=headers, json=body)
    assert accepted.status_code == 200, accepted.text


async def test_going_back_to_free_checks_the_raised_limits(client, monkeypatch):
    raise_limits(monkeypatch, connections=3)
    headers = await login(client, "downgrade@example.com")
    async with client.test_session_factory() as db:
        user = (await db.execute(User.__table__.select().where(User.email == "downgrade@example.com"))).first()
        await db.execute(User.__table__.update().where(User.id == user.id).values(plan="pro"))
        await db.commit()
    for number in range(4):
        assert (await add_connection(client, headers, number)).status_code == 201
    assert (await client.post("/api/v1/auth/plan", headers=headers, json={"plan": "free"})).status_code == 409
    raise_limits(monkeypatch, connections=4)
    assert (await client.post("/api/v1/auth/plan", headers=headers, json={"plan": "free"})).status_code == 200


async def test_other_plans_do_not_change(client, monkeypatch):
    raise_limits(monkeypatch)
    tokens = await signup(client, "others@example.com")
    plans = (await client.get("/api/v1/plans", headers={"Authorization": f"Bearer {tokens['access_token']}"})).json()
    seen = {p["name"]: (p["max_connections"], p["max_bytes"]) for p in plans}
    assert (seen["starter"], seen["pro"]) == ((7, 50 * GIB), (None, None))


def make(**values):
    return Settings(_env_file=None, SECRET_KEY="a" * 40, ENCRYPTION_KEY="b" * 40, **values)


def test_an_empty_value_means_unset():
    """.env.example lists both with nothing after the =."""
    empty = make(FREE_PLAN_MAX_CONNECTIONS="", FREE_PLAN_MAX_BYTES="")
    assert (empty.FREE_PLAN_MAX_CONNECTIONS, empty.FREE_PLAN_MAX_BYTES) == (None, None)
    empty.assert_safe()


def test_accepted_values_pass_the_startup_check():
    make(FREE_PLAN_MAX_CONNECTIONS="6", FREE_PLAN_MAX_BYTES=str(40 * GIB)).assert_safe()
    make(FREE_PLAN_MAX_CONNECTIONS="2", FREE_PLAN_MAX_BYTES=str(5 * GIB)).assert_safe()


@pytest.mark.parametrize("name,value", [
    ("FREE_PLAN_MAX_CONNECTIONS", "1"), ("FREE_PLAN_MAX_CONNECTIONS", "0"), ("FREE_PLAN_MAX_CONNECTIONS", "-1"),
    ("FREE_PLAN_MAX_BYTES", "40"),  # someone meaning GiB
    ("FREE_PLAN_MAX_BYTES", str(5 * GIB - 1)), ("FREE_PLAN_MAX_BYTES", "-1"),
])
def test_a_value_below_the_normal_limit_stops_startup(name, value):
    with pytest.raises(ValueError, match=name):
        make(**{name: value}).assert_safe()


@pytest.mark.parametrize("name,value", [("FREE_PLAN_MAX_CONNECTIONS", "six"), ("FREE_PLAN_MAX_BYTES", "40GiB")])
def test_a_value_that_is_not_a_whole_number_is_refused(name, value):
    with pytest.raises(ValidationError, match=name):
        make(**{name: value})
