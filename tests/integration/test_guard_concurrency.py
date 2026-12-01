"""Concurrent writes against one cap. Needs PostgreSQL: SQLite would serialise them anyway."""
import asyncio

import pytest
from sqlalchemy import func, select

from app.core.ratelimit import limiter
from app.db.models import FileRecord
from tests.guard_helpers import ask, connect, limits, login, ops


@pytest.fixture(autouse=True)
def many_signups(monkeypatch):
    """These tests make more users a minute than the sign-up rate limit allows."""
    async def unlimited(*args, **kwargs):
        return None

    monkeypatch.setattr(limiter, "check", unlimited)


@pytest.mark.postgres
@pytest.mark.parametrize(("caps", "admitted"), [({"stored": 70}, 7), ({"writes": 5}, 5), ({"reads": 20}, 6)])
async def test_many_users_of_one_account_cannot_pass_a_cap_together(client, tmp_path, monkeypatch, caps, admitted):
    # Each user locks only their own row, so only the backend's lock stands between them.
    limits(tmp_path, monkeypatch, aws=caps)
    people = []
    for index in range(8):
        headers = await login(client, f"crowd{index}@example.com")
        conn = await connect(client, headers, f"bucket-{index}", account="one-account")
        people.append(headers)
    # 8 connects spend 8 reads, leaving 12 of 20: six uploads at 2 reads each.
    results = await asyncio.gather(*(ask(client, headers, 10) for headers in people for _ in range(2)))
    statuses = sorted(r.status_code for r in results)
    assert statuses == [200] * admitted + [400] * (16 - admitted), statuses
    writes, reads = await ops(client, conn)
    async with client.test_session_factory() as db:
        stored = await db.scalar(select(func.sum(FileRecord.size_bytes)))
    assert (writes, stored) == (admitted, admitted * 10)
    assert reads == 8 + 2 * admitted


@pytest.mark.postgres
async def test_users_with_the_same_two_backends_do_not_deadlock(client, tmp_path, monkeypatch):
    limits(tmp_path, monkeypatch, aws={"writes": 10})
    people = []
    for index in range(6):
        headers = await login(client, f"pair{index}@example.com")
        order = ("east", "west") if index % 2 else ("west", "east")
        for account in order:
            await connect(client, headers, f"{account}-{index}", account=account)
        people.append(headers)
    results = await asyncio.gather(*(ask(client, headers, 10) for headers in people for _ in range(5)))
    statuses = sorted(r.status_code for r in results)
    assert statuses == [200] * 20 + [400] * 10, statuses  # 10 writes on each of two accounts
