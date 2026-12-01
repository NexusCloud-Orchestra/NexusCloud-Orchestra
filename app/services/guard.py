"""Free-tier guard: caps per backend, below the provider's limits.

Limits come from the operator's TOML file (BACKEND_LIMITS_FILE; see
config/backend-limits.example.toml). Without a file there is no guard.

A *backend* is one cloud account at one provider, as far as the credentials show it. Every
connection to that account, whoever made it and even after a reconnect, shares its caps.

All figures are estimates from NexusCloud's own bookkeeping. No provider is asked what it has
counted, and nothing here sees use of the account from outside NexusCloud.
"""
import hashlib
import json
import tomllib
from dataclasses import dataclass
from functools import lru_cache

from app.core.config import settings
from app.services.catalog import PROVIDERS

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
        identity = json.loads(credentials["service_account_json"]).get("project_id", "")
    else:
        identity = str(credentials.get(_ACCOUNT_FIELD[provider], ""))
    if provider == "r2":
        identity = identity.lower()
    return hashlib.sha256(f"{provider}\0{identity}".encode()).hexdigest()
