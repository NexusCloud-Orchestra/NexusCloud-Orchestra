"""API key format. A key is `nct_` and 64 hex characters (256 random bits).

It is shown once. Only its SHA-256 is stored: with that much randomness a slow password hash adds
nothing, and the hash is what the key is looked up by.
"""
import re
import secrets
from typing import Literal, get_args

KEY_PREFIX = "nct_"
_FORMAT = re.compile(r"^nct_[0-9a-f]{64}$")
SHOWN_CHARS = 12  # enough to tell keys apart in a list

Scope = Literal["storage:read", "storage:write", "storage:delete"]
SCOPES: tuple[str, ...] = get_args(Scope)


def new_key() -> str:
    return KEY_PREFIX + secrets.token_hex(32)


def well_formed(value: str) -> bool:
    return _FORMAT.fullmatch(value) is not None
