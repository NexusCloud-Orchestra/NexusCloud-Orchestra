import re
from datetime import datetime
from typing import Any, Literal
from uuid import UUID
from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from app.core.api_keys import Scope


class RegisterIn(BaseModel):
    first_name: str = Field(min_length=1, max_length=50)
    last_name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)

    @field_validator("password")
    @classmethod
    def valid_password(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 72:
            raise ValueError("Password must be at most 72 UTF-8 bytes")
        return value


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class EmailIn(BaseModel):
    email: EmailStr


class ResetIn(EmailIn):
    token: str
    new_password: str = Field(min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def valid_password(cls, value: str) -> str:
        return RegisterIn.valid_password(value)


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def valid_password(cls, value: str) -> str:
        return RegisterIn.valid_password(value)


class PlanIn(BaseModel):
    plan: Literal["free", "starter", "pro", "team"]


class UserOut(BaseModel):
    model_config = {"from_attributes": True}
    id: UUID
    first_name: str
    last_name: str
    email: EmailStr
    plan: str
    striping_enabled: bool
    created_at: datetime


class PreferencesIn(BaseModel):
    striping_enabled: bool


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class ConnectionIn(BaseModel):
    provider: Literal["aws", "azure", "gcp", "r2", "b2", "oracle", "ibm"]
    display_name: str = Field(min_length=1, max_length=100)
    bucket_name: str = Field(min_length=1, max_length=255)
    region: str | None = Field(default=None, max_length=100)
    credentials: dict[str, Any] = Field(min_length=1)

    @field_validator("region")
    @classmethod
    def safe_region(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[a-z0-9-]{1,100}", value):
            raise ValueError("Invalid region")
        return value

    @field_validator("bucket_name")
    @classmethod
    def safe_bucket(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}", value):
            raise ValueError("Invalid bucket or container name")
        return value

    @field_validator("credentials")
    @classmethod
    def validate_credential_values(cls, value: dict[str, Any]) -> dict[str, str]:
        if any(not isinstance(v, str) or not v or len(v) > 8192 for v in value.values()):
            raise ValueError("Credentials must contain nonempty strings")
        if len(value) > 20:
            raise ValueError("Too many credential fields")
        if "endpoint_url" in value:
            raise ValueError("Custom storage endpoints are not supported")
        return value


class ConnectionOut(BaseModel):
    model_config = {"from_attributes": True}
    id: UUID
    provider: str
    display_name: str
    bucket_name: str
    region: str | None
    is_active: bool
    healthy: bool = True
    unhealthy_until: datetime | None = None
    last_error_code: str | None = None
    created_at: datetime


class UploadIn(BaseModel):
    original_name: str = Field(min_length=1, max_length=255)
    size_bytes: int = Field(gt=0, le=5 * 1024**3)
    mime_type: str = Field(min_length=3, max_length=255)

    @field_validator("original_name")
    @classmethod
    def safe_name(cls, value: str) -> str:
        if "/" in value or "\\" in value or any(ord(c) < 32 for c in value):
            raise ValueError("Filename may not contain paths or control characters")
        return value


class CancelUploadIn(BaseModel):
    # Say this when the provider refused or failed the PUT, so the next upload goes elsewhere.
    reason: Literal["provider_rejected_upload"] | None = None


class UploadOut(BaseModel):
    file_id: UUID
    provider: str
    bucket_name: str
    upload_url: str
    expires_at: datetime
    required_headers: dict[str, str] = {}
    connection_id: UUID


class FileOut(BaseModel):
    model_config = {"from_attributes": True}
    id: UUID
    original_name: str
    size_bytes: int
    mime_type: str
    status: str
    uploaded_at: datetime | None
    connection_id: UUID | None
    provider: str
    storage_mode: Literal["single", "striped"] = "single"


class StripeChunkIn(BaseModel):
    size_bytes: int = Field(gt=0, le=16 * 1024**2)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class StripedUploadIn(UploadIn):
    chunks: list[StripeChunkIn] = Field(min_length=2, max_length=320)

    @model_validator(mode="after")
    def valid_chunks(self):
        chunk_bytes = 16 * 1024**2
        expected = (self.size_bytes + chunk_bytes - 1) // chunk_bytes
        if len(self.chunks) != expected:
            raise ValueError("Chunk count does not match file size")
        for index, chunk in enumerate(self.chunks):
            required = min(chunk_bytes, self.size_bytes - index * chunk_bytes)
            if chunk.size_bytes != required:
                raise ValueError(f"Chunk {index} has the wrong size")
        return self


class StripedChunkOut(BaseModel):
    index: int
    chunk_id: UUID
    connection_id: UUID
    provider: str
    size_bytes: int
    sha256: str


class StripedUploadOut(BaseModel):
    file_id: UUID
    index_version: int
    index_hash: str
    expires_at: datetime
    chunks: list[StripedChunkOut]


class StripedManifestOut(BaseModel):
    file_id: UUID
    index_version: int
    original_name: str
    mime_type: str
    size_bytes: int
    index_hash: str
    chunks: list[StripedChunkOut]


class SignedChunkOut(BaseModel):
    url: str
    required_headers: dict[str, str] = {}
    expires_in_seconds: int


class ApiKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[Scope] = Field(min_length=1, max_length=10)
    expires_in_days: int = Field(ge=1, le=365)  # required: a key always expires
    rate_limit_per_minute: int = Field(default=600, ge=1, le=6000)


class ApiKeyOut(BaseModel):
    model_config = {"from_attributes": True}
    id: UUID
    name: str
    prefix: str
    scopes: list[str]
    rate_limit_per_minute: int
    expires_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class ApiKeyCreatedOut(ApiKeyOut):
    key: str  # in this one response only


class AuditOut(BaseModel):
    model_config = {"from_attributes": True}
    id: UUID
    action: str
    resource_id: str | None
    ip_address: str | None
    user_agent: str | None
    api_key_id: UUID | None = None
    created_at: datetime


class DeleteAccountIn(BaseModel):
    password: str = Field(min_length=1, max_length=128)


class RoutePreviewIn(BaseModel):
    size_bytes: int = Field(gt=0, le=5 * 1024**3)


class RouteWeights(BaseModel):
    capacity: float
    egress: float
    permanence: float
    fit: float


class RouteComponents(RouteWeights):
    """Weighted contribution of each factor; the four values sum to the candidate score."""


class RouteCandidateOut(BaseModel):
    connection_id: UUID
    provider: str
    display_name: str
    free_bytes: int
    healthy: bool = True
    eligible: bool
    score: float | None
    components: RouteComponents | None


class RoutePreviewOut(BaseModel):
    size_bytes: int
    estimated: bool = Field(default=True, description="Free space and ranking use estimates.")
    selected_connection_id: UUID | None
    blocked_reason: Literal["no_connections", "plan_limit", "no_single_cloud", "insufficient_quota", "no_healthy_connection", "free_tier_cap"] | None
    message: str | None
    weights: RouteWeights
    candidates: list[RouteCandidateOut]


class QuotaConnectionOut(BaseModel):
    connection_id: UUID
    provider: str
    display_name: str
    used_bytes: int = Field(description="Bytes NexusCloud's records hold on this connection.")
    reserved_bytes: int
    limit_bytes: int = Field(description="Estimate: the provider's published free-tier size, not a figure from the account.")
    free_bytes: int = Field(description="Estimate: limit_bytes minus NexusCloud's records and reservations.")
    measured_used_bytes: int | None = Field(default=None, description="Last measured size of this user's objects on the provider. Empty if never measured.")
    unrecorded_bytes: int | None = Field(default=None, description="measured_used_bytes minus what the records said at that moment.")
    last_reconciled_at: datetime | None = None


class QuotaSummaryOut(BaseModel):
    estimated: bool = Field(default=True, description="Always true: limits and free space are not read from any provider.")
    basis: str = ""
    total_used_bytes: int = Field(description="From NexusCloud's records.")
    total_free_bytes: int = Field(description="Estimate.")
    total_limit_bytes: int = Field(description="Estimate: published free-tier sizes, capped by the plan.")
    usage_percentage: float = Field(description="Estimate: used over the estimated limit.")
    total_reserved_bytes: int = 0
    plan: str | None = None
    plan_limit_bytes: int | None = None
    by_connection: list[QuotaConnectionOut]


class CapOut(BaseModel):
    limit: int
    margin: int
    cap: int


class ConfiguredBackendOut(BaseModel):
    provider: str
    stored_bytes: CapOut | None
    write_ops: CapOut | None
    read_ops: CapOut | None


class UsageAgainstCapOut(BaseModel):
    used: int = Field(description="Estimate from NexusCloud's own records or counts.")
    limit: int | None = Field(description="The provider limit as written in the limits file; empty if unlimited.")
    margin: int | None
    cap: int | None
    remaining: int | None


class BackendUsageOut(BaseModel):
    backend: str = Field(description="Start of a hash that tells accounts apart.")
    provider: str
    listed: bool = Field(description="Whether the limits file has a table for this provider.")
    connections: int
    stored_bytes: UsageAgainstCapOut
    write_ops: UsageAgainstCapOut
    read_ops: UsageAgainstCapOut


class BackendReportOut(BaseModel):
    estimated: bool = Field(default=True, description="Every usage figure here is an estimate.")
    basis: str
    guard_enabled: bool
    period: str = Field(description="The UTC calendar month the operation counts belong to.")
    unlisted_providers: Literal["refuse", "allow"] | None
    configured: list[ConfiguredBackendOut]
    backends: list[BackendUsageOut]
