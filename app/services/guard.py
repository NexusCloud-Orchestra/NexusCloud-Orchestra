"""Free-tier guard: caps per backend, below the provider's limits.

Stored bytes are not a counter: they are summed from the file records each time, reservations
included, so a delete or a cleanup frees them. Operations are counted in the database per UTC
calendar month. An upload is admitted only if its bytes, its one write and the two reads that
confirm it all fit; they are counted at admission. Other operations are counted as they happen
and are never refused, so downloads and cleanup keep working past a read cap.

Limits come from the operator's TOML file (BACKEND_LIMITS_FILE; see
config/backend-limits.example.toml). Without a file there is no guard.

A *backend* is one cloud account at one provider, as far as the credentials show it. Every
connection to that account, whoever made it and even after a reconnect, shares its caps.

All figures are estimates from NexusCloud's own bookkeeping. No provider is asked what it has
counted, and nothing here sees use of the account from outside NexusCloud.
"""
import hashlib
import json
import logging
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache

from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql, sqlite

from app.core.config import settings
from app.core.security import decrypt_credentials
from app.db.models import BackendLock, BackendUsage, CloudConnection, FileRecord
from app.services.catalog import PROVIDERS
from app.services.router import Ranking, by_headroom

logger = logging.getLogger(__name__)

# What one single-PUT upload costs: the PUT, then confirm's two HEAD requests.
UPLOAD_WRITES = 1
UPLOAD_READS = 2

# Every status whose object may exist at the provider (as quota.BLOCKING_FILE_STATUSES).
HOLDING_STATUSES = ("active", "pending", "deleting", "cleanup_pending", "cleanup_failed")

STORED = "the stored bytes cap"
WRITES = "the monthly write operations cap"
READS = "the monthly read operations cap"
UNLISTED = "the limits file (provider not listed)"
_ORDER = (STORED, WRITES, READS, UNLISTED)

CAP_FIELDS = ("stored_bytes", "write_ops_per_month", "read_ops_per_month")
UNLIMITED = "unlimited"

# What tells accounts apart. A secret is never part of it, so rotating one keeps the counters.
_ACCOUNT_FIELD = {
    "r2": "account_id", "aws": "aws_access_key_id", "b2": "aws_access_key_id", "ibm": "aws_access_key_id",
    "azure": "account_name", "oracle": "tenancy_id",
}


@dataclass(frozen=True)
class Cap:
    limit: int  # the provider's limit, as the operator wrote it
    margin: int

    @property
    def cap(self) -> int:
        return self.limit - self.margin


@dataclass(frozen=True)
class BackendLimits:
    """None means unlimited."""
    stored_bytes: Cap | None
    write_ops: Cap | None
    read_ops: Cap | None


@dataclass(frozen=True)
class GuardConfig:
    backends: dict[str, BackendLimits]
    refuse_unlisted: bool


def _whole(value, minimum: int) -> bool:
    return type(value) is int and value >= minimum


def _cap(provider: str, field: str, value) -> Cap | None:
    where = f"backends.{provider}.{field}"
    if value == UNLIMITED:
        return None
    if not isinstance(value, dict) or set(value) - {"limit", "margin"}:
        raise ValueError(f'{where} must be {{ limit = N, margin = M }} or "{UNLIMITED}"')
    limit, margin = value.get("limit"), value.get("margin")
    if not _whole(limit, 1):
        raise ValueError(f"{where}: limit must be a whole number above 0, not {limit!r}")
    if not _whole(margin, 1) or margin >= limit:
        raise ValueError(f"{where}: margin must be a whole number above 0 and below the limit, not {margin!r}")
    return Cap(limit, margin)


def load_config(path: str) -> GuardConfig:
    """Read and check a limits file. Anything unclear is an error: a guard must not half-apply."""
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except OSError as exc:
        raise ValueError(f"BACKEND_LIMITS_FILE cannot be read: {exc.strerror}") from None
    unknown = set(data) - {"unlisted_providers", "backends"}
    if unknown:
        raise ValueError(f"Unknown keys in the limits file: {', '.join(sorted(unknown))}")
    unlisted = data.get("unlisted_providers")
    if unlisted not in ("refuse", "allow"):
        raise ValueError('unlisted_providers must be "refuse" or "allow"')
    backends = {}
    for provider, table in data.get("backends", {}).items():
        if provider not in PROVIDERS:
            raise ValueError(f"Unknown provider in the limits file: {provider}")
        if not isinstance(table, dict) or set(table) - set(CAP_FIELDS):
            extra = ", ".join(sorted(set(table) - set(CAP_FIELDS)))
            raise ValueError(f"backends.{provider} has unknown keys: {extra}")
        missing = [field for field in CAP_FIELDS if field not in table]
        if missing:
            raise ValueError(f"backends.{provider} is missing {', '.join(missing)}")
        backends[provider] = BackendLimits(*(_cap(provider, field, table[field]) for field in CAP_FIELDS))
    return GuardConfig(backends, unlisted == "refuse")


_load_once = lru_cache(maxsize=8)(load_config)


def current_config() -> GuardConfig | None:
    """The configured limits, read once per process. A changed file needs a restart."""
    return _load_once(settings.BACKEND_LIMITS_FILE) if settings.BACKEND_LIMITS_FILE else None


def backend_key(provider: str, credentials: dict) -> str:
    """Which account these credentials belong to, as a hash."""
    if provider == "gcp":
        identity = json.loads(credentials.get("service_account_json") or "{}").get("project_id", "")
    else:
        identity = str(credentials.get(_ACCOUNT_FIELD[provider], ""))
    if provider == "r2":
        identity = identity.lower()
    return hashlib.sha256(f"{provider}\0{identity}".encode()).hexdigest()


# --- counting and admission ---------------------------------------------------------------------

def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def period(now: datetime) -> str:
    """The calendar month, in UTC, that an operation is counted in."""
    return now.astimezone(timezone.utc).strftime("%Y-%m")


def key_of(connection) -> str:
    return connection.backend_key or backend_key(connection.provider, decrypt_credentials(connection.encrypted_creds))


async def _fill_keys(db) -> None:
    """Connections made before the guard was on have no key yet; their bytes must still count."""
    rows = (await db.scalars(select(CloudConnection).where(
        CloudConnection.backend_key.is_(None), CloudConnection.encrypted_creds.is_not(None)
    ).order_by(CloudConnection.id))).all()
    for row in rows:
        row.backend_key = key_of(row)
    if rows:
        await db.flush()


def _upsert(db, model):
    dialect = postgresql if db.get_bind().dialect.name == "postgresql" else sqlite
    return dialect.insert(model)


async def lock(db, connections) -> None:
    """Make admissions for these accounts take turns until this transaction ends.

    Call before `snapshot`, with every account the transaction may write to: they are locked in one
    fixed order, so two requests cannot wait for each other. This is an UPDATE and not
    SELECT FOR UPDATE, so SQLite takes its write lock here too.
    """
    if current_config() is None:
        return
    await _fill_keys(db)
    for key in sorted({key_of(connection) for connection in connections}):
        await db.execute(_upsert(db, BackendLock).values(backend_key=key, version=0).on_conflict_do_update(
            index_elements=[BackendLock.backend_key], set_={"version": BackendLock.version + 1}))


async def stored_bytes(db, keys) -> dict[str, int]:
    """Bytes each account may be holding: the records, plus anything the last measurement found
    under a user's prefix that the records did not explain."""
    totals = dict.fromkeys(keys, 0)
    rows = await db.execute(
        select(CloudConnection.backend_key, func.sum(FileRecord.size_bytes))
        .join(FileRecord, FileRecord.connection_id == CloudConnection.id)
        .where(CloudConnection.backend_key.in_(keys), FileRecord.status.in_(HOLDING_STATUSES))
        .group_by(CloudConnection.backend_key))
    for key, amount in rows.all():
        totals[key] += int(amount)
    unrecorded: dict[tuple, int] = {}  # two connections of one user may measure the same objects
    measured = await db.execute(select(
        CloudConnection.backend_key, CloudConnection.user_id, CloudConnection.bucket_name,
        CloudConnection.measured_used_bytes - CloudConnection.measured_recorded_bytes,
    ).where(CloudConnection.backend_key.in_(keys), CloudConnection.is_active.is_(True),
            CloudConnection.measured_used_bytes.is_not(None)))
    for key, user_id, bucket, extra in measured.all():
        place = (key, user_id, bucket)
        unrecorded[place] = max(unrecorded.get(place, 0), int(extra))
    for (key, _, _), extra in unrecorded.items():
        totals[key] += extra
    return totals


async def operation_counts(db, keys, now: datetime) -> dict[str, tuple[int, int]]:
    rows = await db.execute(select(BackendUsage.backend_key, BackendUsage.write_ops, BackendUsage.read_ops)
                            .where(BackendUsage.backend_key.in_(keys), BackendUsage.period == period(now)))
    return {key: (writes, reads) for key, writes, reads in rows.all()}


@dataclass(frozen=True)
class Room:
    """What is left under each cap of one account; None means unlimited. May be below zero."""
    stored: int | None
    writes: int | None
    reads: int | None


class Snapshot:
    """The caps as they stand now. With no limits file it allows everything."""

    def __init__(self, config: GuardConfig | None, keys: dict, rooms: dict):
        self._config, self._keys, self._rooms = config, keys, rooms

    def ranking(self) -> Ranking | None:
        """How placement orders candidates while the guard is on; None leaves it to the score."""
        return None if self._config is None else by_headroom(self._config.backends)

    def account(self, connection):
        """What groups connections that share caps."""
        return self._keys.get(connection.id, connection.id)

    def room(self, connection) -> Room:
        return self._rooms.get(self._keys.get(connection.id), Room(None, None, None))

    def blocked_by(self, connection, size: int, writes: int = UPLOAD_WRITES, reads: int = UPLOAD_READS) -> tuple[str, ...]:
        """The caps a write of this cost would pass; empty if it may go ahead."""
        if self._config is None:
            return ()
        if connection.provider not in self._config.backends:
            return (UNLISTED,) if self._config.refuse_unlisted else ()
        room = self.room(connection)
        wanted = ((STORED, room.stored, size), (WRITES, room.writes, writes), (READS, room.reads, reads))
        return tuple(name for name, left, need in wanted if left is not None and need > left)

    def free_bytes(self, connection, estimate: int) -> int:
        """Headroom for placement: the catalogue estimate, but never more than the cap leaves."""
        left = self.room(connection).stored
        return estimate if left is None else max(0, min(estimate, left))


async def snapshot(db, connections, now: datetime | None = None) -> Snapshot:
    config = current_config()
    if config is None:
        return Snapshot(None, {}, {})
    await _fill_keys(db)
    keys = {c.id: key_of(c) for c in connections}
    wanted = set(keys.values())
    stored = await stored_bytes(db, wanted)
    counts = await operation_counts(db, wanted, now or utcnow())
    rooms = {}
    for connection in connections:
        limits = config.backends.get(connection.provider)
        if limits is None:
            continue
        key = keys[connection.id]
        writes, reads = counts.get(key, (0, 0))
        rooms[key] = Room(*(
            None if cap is None else cap.cap - used for cap, used in
            ((limits.stored_bytes, stored[key]), (limits.write_ops, writes), (limits.read_ops, reads))))
    return Snapshot(config, keys, rooms)


def refusal(reasons) -> str:
    found = set(reasons)  # once: callers pass a generator
    named = ", ".join(name for name in _ORDER if name in found)
    return (f"Free-tier guard (estimate): no allowed backend can take this upload without passing {named}. "
            "Free up space, connect another backend, or wait for the next calendar month for operation caps.")


async def add_ops(db, connection, writes: int = 0, reads: int = 0) -> None:
    """Count operations in the current transaction. Counting never refuses anything."""
    if current_config() is None:
        return
    await db.execute(_upsert(db, BackendUsage).values(
        backend_key=key_of(connection), period=period(utcnow()), provider=connection.provider,
        write_ops=writes, read_ops=reads,
    ).on_conflict_do_update(
        index_elements=[BackendUsage.backend_key, BackendUsage.period],
        set_={"write_ops": BackendUsage.write_ops + writes, "read_ops": BackendUsage.read_ops + reads}))


async def record(db, connection, writes: int = 0, reads: int = 0) -> None:
    """Count operations and commit. The caller must hold no uncommitted work in `db`."""
    if current_config() is None:
        return
    try:
        await add_ops(db, connection, writes, reads)
        await db.commit()
    except Exception as exc:
        # Bookkeeping must not replace the result or error the caller is about to report.
        await db.rollback()
        logger.warning("Free-tier guard could not count operations (%s)", type(exc).__name__)


async def record_in(session_factory, connection, writes: int = 0, reads: int = 0) -> None:
    """`record` for background work, which has no session open. It never raises, not even for a
    broken limits file."""
    try:
        if current_config() is None:
            return
        async with session_factory() as db:
            await record(db, connection, writes, reads)
    except Exception as exc:
        logger.warning("Free-tier guard could not count operations (%s)", type(exc).__name__)


def listing_operations(objects: int) -> int:
    """A listing is one request per 1000 keys, and at least one."""
    return max(1, -(-objects // 1000))


# --- the operator's view ------------------------------------------------------------------------

ESTIMATE_BASIS = ("NexusCloud's own file records and operation counts, not figures from any provider. "
                  "Use of an account from outside NexusCloud is not seen.")


def _usage(cap: Cap | None, used: int) -> dict:
    if cap is None:
        return {"used": used, "limit": None, "margin": None, "cap": None, "remaining": None}
    return {"used": used, "limit": cap.limit, "margin": cap.margin, "cap": cap.cap, "remaining": max(0, cap.cap - used)}


async def usage_report(db) -> dict:
    """Every account with a connection, or with operations counted this month. No names of users,
    buckets or accounts: an account is shown as the start of its hash."""
    now = utcnow()
    config = current_config()
    report = {"estimated": True, "basis": ESTIMATE_BASIS, "guard_enabled": config is not None,
              "period": period(now), "unlisted_providers": None, "configured": [], "backends": []}
    if config is None:
        return report
    report["unlisted_providers"] = "refuse" if config.refuse_unlisted else "allow"
    report["configured"] = [
        {"provider": provider, **{name: None if cap is None else {"limit": cap.limit, "margin": cap.margin, "cap": cap.cap}
                                  for name, cap in (("stored_bytes", limits.stored_bytes), ("write_ops", limits.write_ops),
                                                    ("read_ops", limits.read_ops))}}
        for provider, limits in sorted(config.backends.items())]
    await _fill_keys(db)
    connected = await db.execute(
        select(CloudConnection.backend_key, CloudConnection.provider, func.count())
        .where(CloudConnection.is_active.is_(True), CloudConnection.backend_key.is_not(None))
        .group_by(CloudConnection.backend_key, CloudConnection.provider))
    accounts = {key: [provider, count] for key, provider, count in connected.all()}
    counted = await db.execute(select(BackendUsage.backend_key, BackendUsage.provider)
                               .where(BackendUsage.period == period(now)))
    for key, provider in counted.all():
        accounts.setdefault(key, [provider, 0])
    stored = await stored_bytes(db, set(accounts))
    counts = await operation_counts(db, set(accounts), now)
    for key, (provider, connections) in sorted(accounts.items(), key=lambda item: (item[1][0], item[0])):
        limits = config.backends.get(provider)
        writes, reads = counts.get(key, (0, 0))
        report["backends"].append({
            "backend": key[:16], "provider": provider, "listed": limits is not None, "connections": connections,
            "stored_bytes": _usage(limits and limits.stored_bytes, stored[key]),
            "write_ops": _usage(limits and limits.write_ops, writes),
            "read_ops": _usage(limits and limits.read_ops, reads),
        })
    return report
