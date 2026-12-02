"""Which connection an upload goes to. With the guard off: the weighted score, as before the guard
existed. With it on: listed providers first (R2, B2 and GCS ahead of the other listed ones, then
the rest, then unlisted ones), the most free headroom within each group, the score to break ties."""
import uuid

import pytest

import app.api.v1.routes.files as file_routes
import app.services.guard as guard
from app.db.models import CloudConnection, FileRecord
from app.services.providers import LocalProvider
from app.services.striping import CHUNK_BYTES
from tests.conftest import enable_striping
from tests.guard_helpers import DECEMBER, Clock, ask, connect, limits, login, preview, set_plan

GIB = 1024**3


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(guard, "utcnow", c)
    return c


async def connected(client, email, *providers):
    """A user with one connection per provider; returns (headers, {provider: connection id})."""
    headers = await login(client, email)
    await set_plan(client, email, "pro")
    return headers, {p: await connect(client, headers, f"bucket-{p}", provider=p) for p in providers}


async def fill(client, connection_id, size):
    async with client.test_session_factory() as db:
        row = await db.get(CloudConnection, uuid.UUID(connection_id))
        db.add(FileRecord(user_id=row.user_id, connection_id=row.id, original_name="f",
                          object_key=f"{row.user_id}/{uuid.uuid4()}", size_bytes=size, mime_type="x/y",
                          status="active", upload_expires_at=DECEMBER, uploaded_at=DECEMBER))
        await db.commit()


async def order(client, headers, ids, size=10):
    """Providers in the preview's order; the selected one must be the first of them."""
    seen = await preview(client, headers, size)
    names = {connection_id: provider for provider, connection_id in ids.items()}
    ranked = [names[c["connection_id"]] for c in seen["candidates"] if c["eligible"]]
    assert names.get(seen["selected_connection_id"]) == (ranked[0] if ranked else None)
    return ranked


def record_presigns(monkeypatch, ids):
    """Every presign fails; returns the providers in the order failover tried them."""
    tried = []
    names = {uuid.UUID(connection_id): provider for provider, connection_id in ids.items()}

    class Broken(LocalProvider):
        async def upload_url(self, connection, credentials, object_key, mime_type, file_id):
            tried.append(names[connection.id])
            raise RuntimeError("no")

    monkeypatch.setattr(file_routes, "provider_for", lambda name: Broken())
    return tried


# --- guard off: the original weighted score ------------------------------------------------------

async def score_and_headroom_disagree(client, email):
    """Room left: aws 5 GiB, r2 2 GiB, b2 1 GiB. Score: r2, then aws, then b2."""
    headers, ids = await connected(client, email, "aws", "r2", "b2")
    await fill(client, ids["r2"], 8 * GIB)
    await fill(client, ids["b2"], 9 * GIB)
    return headers, ids


async def test_guard_off_the_weighted_score_decides(client):
    headers, ids = await score_and_headroom_disagree(client, "off-score@example.com")
    assert await order(client, headers, ids) == ["r2", "aws", "b2"]
    assert (await ask(client, headers)).json()["connection_id"] == ids["r2"]


async def test_guard_off_failover_follows_the_score(client, monkeypatch):
    headers, ids = await score_and_headroom_disagree(client, "off-failover@example.com")
    tried = record_presigns(monkeypatch, ids)
    assert (await ask(client, headers)).status_code == 502
    assert tried == ["r2", "aws", "b2"]


async def striped_providers(client, headers, ids):
    await enable_striping(client, headers)
    sizes = [CHUNK_BYTES, 5]
    response = await client.post("/api/v1/files/striped-upload-request", headers=headers, json={
        "original_name": "big.bin", "size_bytes": sum(sizes), "mime_type": "application/octet-stream",
        "chunks": [{"size_bytes": s, "sha256": "0" * 64} for s in sizes]})
    assert response.status_code == 200, response.text
    names = {connection_id: provider for provider, connection_id in ids.items()}
    return [names[chunk["connection_id"]] for chunk in response.json()["chunks"]]


async def test_guard_off_striping_starts_with_the_best_score(client):
    """Each provider is scored on its own here, so r2 leads (egress) although ibm has more room."""
    headers, ids = await connected(client, "off-stripe@example.com", "b2", "ibm", "r2")
    assert await striped_providers(client, headers, ids) == ["r2", "ibm"]


# --- guard on: listed providers first, then headroom ---------------------------------------------

async def test_guard_on_headroom_beats_the_score_within_a_group(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, r2={"stored": 1000}, b2={"stored": 1100})
    headers, ids = await connected(client, "on-room@example.com", "r2", "b2")
    seen = await preview(client, headers)
    scores = {c["connection_id"]: c["score"] for c in seen["candidates"]}
    assert scores[ids["r2"]] > scores[ids["b2"]]  # the score alone would pick r2
    assert await order(client, headers, ids) == ["b2", "r2"]
    assert (await ask(client, headers)).json()["connection_id"] == ids["b2"]


@pytest.mark.parametrize("preferred", ["r2", "b2", "gcp"])
async def test_guard_on_r2_b2_and_gcs_come_before_other_providers(
    client, tmp_path, monkeypatch, clock, preferred
):
    """ibm is listed with ten times the room; oracle is unlisted with more room than either."""
    limits(tmp_path, monkeypatch, unlisted="allow", **{preferred: {"stored": 100}, "ibm": {"stored": 1000}})
    headers, ids = await connected(client, f"on-first-{preferred}@example.com", "oracle", "ibm", preferred)
    assert await order(client, headers, ids) == [preferred, "ibm", "oracle"]
    assert (await ask(client, headers)).json()["connection_id"] == ids[preferred]


async def test_guard_on_any_listed_provider_comes_before_an_unlisted_one(
    client, tmp_path, monkeypatch, clock
):
    limits(tmp_path, monkeypatch, unlisted="allow", aws={"stored": 100})
    headers, ids = await connected(client, "on-listed@example.com", "r2", "aws")
    assert await order(client, headers, ids) == ["aws", "r2"]  # r2 is unlisted here


async def test_guard_on_a_preferred_backend_without_room_is_passed_over(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, unlisted="allow", r2={"stored": 5}, ibm={"stored": 1000})
    headers, ids = await connected(client, "on-full@example.com", "oracle", "r2", "ibm")
    assert await order(client, headers, ids) == ["ibm", "oracle"]


async def test_guard_on_failover_follows_the_same_order(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, unlisted="allow", r2={"stored": 100}, ibm={"stored": 1000})
    headers, ids = await connected(client, "on-failover@example.com", "oracle", "ibm", "r2")
    tried = record_presigns(monkeypatch, ids)
    assert (await ask(client, headers)).status_code == 502
    assert tried == ["r2", "ibm", "oracle"]


async def test_guard_on_striping_uses_the_preferred_providers_first(client, tmp_path, monkeypatch, clock):
    limits(tmp_path, monkeypatch, unlisted="allow", r2={}, b2={})
    headers, ids = await connected(client, "on-stripe@example.com", "r2", "b2", "ibm")
    assert await striped_providers(client, headers, ids) == ["r2", "b2"]
