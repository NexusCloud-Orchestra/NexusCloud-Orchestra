"""Shared setup for the free-tier guard tests."""
import itertools
import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import select

import app.services.guard as guard
from app.core.config import settings
from app.db.models import BackendUsage, CloudConnection, User
from tests.conftest import signup

NOVEMBER = datetime(2030, 11, 30, 23, 59, 59, tzinfo=timezone.utc)
DECEMBER = datetime(2030, 12, 1, 0, 0, 0, tzinfo=timezone.utc)
_files = itertools.count()


def limits(tmp_path, monkeypatch, unlisted="refuse", **providers):
    """Write a limits file and switch the guard on. Each value is a dict of effective caps
    (`stored`, `writes`, `reads`); a cap left out is unlimited."""
    lines = [f'unlisted_providers = "{unlisted}"']
    for provider, caps in providers.items():
        lines.append(f"[backends.{provider}]")
        for field, short in (("stored_bytes", "stored"), ("write_ops_per_month", "writes"), ("read_ops_per_month", "reads")):
            value = f"{{ limit = {caps[short] + 1}, margin = 1 }}" if short in caps else '"unlimited"'
            lines.append(f"{field} = {value}")
    path = tmp_path / f"limits-{next(_files)}.toml"
    path.write_text("\n".join(lines))
    monkeypatch.setattr(settings, "BACKEND_LIMITS_FILE", str(path))


class Clock:
    def __init__(self, now=NOVEMBER):
        self.now = now

    def __call__(self):
        return self.now


async def login(client, email):
    token = (await signup(client, email))["access_token"]
    return {"Authorization": f"Bearer {token}"}


def connection_body(bucket, account, provider="aws"):
    credentials = {"aws_access_key_id": account, "aws_secret_access_key": "secret"}
    if provider == "r2":
        credentials["account_id"] = uuid.uuid5(uuid.NAMESPACE_DNS, account).hex
    if provider == "gcp":  # the guard tells these two apart by project and tenancy
        credentials["service_account_json"] = json.dumps({"project_id": account})
    if provider == "oracle":
        credentials["tenancy_id"] = account
    return {"provider": provider, "display_name": bucket, "bucket_name": bucket,
            "region": "us-west-004", "credentials": credentials}


async def connect(client, headers, bucket, account=None, provider="aws"):
    response = await client.post("/api/v1/connections", headers=headers,
                                 json=connection_body(bucket, account or f"key-{bucket}", provider))
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def ask(client, headers, size=10):
    return await client.post("/api/v1/files/upload-request", headers=headers, json={
        "original_name": "a.bin", "size_bytes": size, "mime_type": "application/octet-stream"})


async def preview(client, headers, size=10):
    response = await client.post("/api/v1/files/route-preview", headers=headers, json={"size_bytes": size})
    assert response.status_code == 200, response.text
    return response.json()


async def finish(client, headers, ticket, size=10):
    assert (await client.put(ticket["upload_url"], content=b"x" * size)).status_code == 200
    return await client.post(f"/api/v1/files/confirm-upload/{ticket['file_id']}", headers=headers)


async def ops(client, connection_id, now=None):
    """(write ops, read ops) counted this month for the account behind a connection."""
    async with client.test_session_factory() as db:
        connection = await db.get(CloudConnection, uuid.UUID(connection_id))
        row = await db.scalar(select(BackendUsage).where(
            BackendUsage.backend_key == connection.backend_key,
            BackendUsage.period == guard.period(now or guard.utcnow())))
    return (0, 0) if row is None else (row.write_ops, row.read_ops)


async def set_plan(client, email, plan):
    async with client.test_session_factory() as db:
        user = await db.scalar(select(User).where(User.email == email))
        user.plan = plan
        await db.commit()
