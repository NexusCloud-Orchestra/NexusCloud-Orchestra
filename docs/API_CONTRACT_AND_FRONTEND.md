# NexusCloud API contract and frontend handoff

This file is the implementation contract for the Kimi frontend agent. Source requirements: `context.md`, `PRD.md`, and `BRD.md`. The running backend's OpenAPI document at `/openapi.json` is authoritative for field-level validation.

## Environment and conventions

- API origin: `http://localhost:7575` in development. Base path: `/api/v1`. Production requires HTTPS.
- JSON endpoints use `Content-Type: application/json`. Authenticated endpoints use `Authorization: Bearer <access_token>`.
- IDs are UUID strings. Timestamps are ISO 8601 UTC. Byte counts are integers; use 1 GiB = 1,073,741,824 bytes for display.
- Responses carry `X-Request-ID`. CORS is allowed only for configured origins.
- Error shape: `{"error":{"code":"conflict","message":"...","request_id":"...","details":[{"field":"body.email","message":"..."}]}}`. `details` appears only for validation errors.
- Handle 400, 401, 403, 404, 409, 411, 413, 422, 429 and 502. JSON writes require `Content-Length` and are limited to 64 KiB. On 429 respect `Retry-After`.
- Never log or retain cloud credentials beyond the connection form submission. Never send bearer tokens to a cloud upload/download URL.

## Authentication and account

| Method | Path | Request | Success |
|---|---|---|---|
| POST | `/auth/register` | `{first_name,last_name,email,password}` | 201 `User` |
| POST | `/auth/login` | `{email,password}` | 200 `Tokens`; sets the `nc_refresh` cookie |
| POST | `/auth/refresh` | No body (send `{}`); `nc_refresh` cookie and header `X-NC-CSRF: 1` required | 200 `Tokens` and a rotated cookie (old refresh token immediately invalid); 403 `csrf_required` without the header; 401 if invalid or reused |
| POST | `/auth/logout` | Bearer access token | 204; all refresh sessions revoked, access tokens invalidated, cookie cleared |
| GET | `/auth/me` | Bearer | 200 `User` |
| POST | `/auth/forgot-password` | `{email}` | 200 generic message for existing/nonexisting email |
| POST | `/auth/reset-password` | `{email,token,new_password}` | 200 message |
| POST | `/auth/change-password` | Bearer + `{current_password,new_password}` | 200; sign in again |
| POST | `/auth/plan` | Bearer + `{plan}` | 200 `User`; downgrades checked; paid upgrades currently return 403 until billing is integrated |
| GET | `/auth/audit-logs` | Bearer | 200 array of `AuditLog`, newest first, max 100 |
| POST | `/auth/delete-account` | Bearer + `{password}` | 204; 400 wrong password; 409 while any file is `active`, `pending`, `deleting`, `cleanup_pending` or `cleanup_failed`. Erases profile, connections, encrypted credentials, file metadata, sessions and audit log |

`User`: `{id,first_name,last_name,email,plan,created_at}`. Plans: `free`, `starter`, `pro`, `team`. Password minimum is 8 characters and maximum is 72 UTF-8 bytes. `Tokens`: `{access_token,token_type:"bearer",expires_in}`. The refresh token is never in a JSON body: it travels only in the `nc_refresh` cookie (HttpOnly, SameSite=Strict, Path=`/api/v1/auth`). Access expires in 15 minutes (use `expires_in`, in seconds, rather than hard-coding it), refresh in 7 days. Keep the access token in memory only; after a page reload restore the session with `POST /auth/refresh`. Browser requests must use `credentials: "include"`, and the SPA and API must be same-site (for example `localhost` for both) for the Strict cookie to be sent; CORS allows credentials and the `X-NC-CSRF` header for configured origins. Serialize refresh across tabs (Web Locks `nc-refresh`) because every refresh rotates the token. On a 401, perform a single coordinated refresh attempt and retry the original request once; otherwise clear auth and navigate to login. Do not put access or refresh tokens in URLs or web storage.

`AuditLog`: `{id,action,resource_id,ip_address,user_agent,api_key_id,created_at}`. The reset URL sent by email should navigate to `/reset-password?token=...&email=...`. Password recovery needs SMTP configuration on the backend; if SMTP is not configured in development, the generic endpoint response still appears but no mail is sent.

## API keys (service access)

For programs that cannot sign in as a person. Send a key exactly like a token: `Authorization: Bearer nct_…`. Keys are accepted in that header only.

| Method | Path | Request | Success |
|---|---|---|---|
| POST | `/api-keys` | Login token + `{name,scopes,expires_in_days,rate_limit_per_minute?}` | 201 `ApiKey` plus `key`, **returned this once**; 409 at 20 active keys |
| GET | `/api-keys` | Login token | 200 `ApiKey[]`, newest first, revoked and expired included; never the key |
| DELETE | `/api-keys/{id}` | Login token | 204 (also if already revoked); 404 if not yours |

`ApiKey`: `{id,name,prefix,scopes,rate_limit_per_minute,expires_at,last_used_at,revoked_at,created_at}`. `expires_in_days` is required, 1 to 365. `rate_limit_per_minute` is 1 to 6000, default 600, counted per key in fixed one-minute windows (429 with `Retry-After: 60`). `last_used_at` is accurate to about a minute.

| Scope | Allows |
|---|---|
| `storage:read` | `GET /files`, `GET /files/download/{id}`, `GET /quota/summary`, `POST /files/route-preview` |
| `storage:write` | `POST /files/upload-request`, `confirm-upload`, `cancel-upload` |
| `storage:delete` | `DELETE /files/{id}` |

Everything else, including connections, account routes, key management and the striped-file routes, takes a login token only and answers 401 to a key. A key without the needed scope gets 403. Unknown, expired and revoked keys all get the same 401. Only a SHA-256 of each key is stored. `AuditLog` entries carry `api_key_id` when a key did the action; key creation, revocation and scope denials are logged. **A password reset revokes all of the account's keys. A password change and logout do not.**

## Provider connections

| Method | Path | Request | Success |
|---|---|---|---|
| GET | `/providers` | none | 200 catalog array |
| GET | `/plans` | none | 200 plan catalog array |
| POST | `/connections` | Bearer + `ConnectionCreate` | 201 `Connection` |
| GET | `/connections` | Bearer | 200 `Connection[]` (active only) |
| DELETE | `/connections/{id}` | Bearer | 204; 409 while any file on it is `active`, `pending`, `deleting`, `cleanup_pending` or `cleanup_failed` |

`ConnectionCreate`:

```json
{
  "provider": "aws",
  "display_name": "Personal S3",
  "bucket_name": "my-bucket",
  "region": "us-east-1",
  "credentials": {
    "aws_access_key_id": "...",
    "aws_secret_access_key": "..."
  }
}
```

`Connection`: `{id,provider,display_name,bucket_name,region,is_active,healthy,unhealthy_until,last_error_code,created_at}`. Credentials are never returned. Provider values: `aws`, `azure`, `gcp`, `r2`, `b2`, `oracle`, `ibm`. Credential forms:

| Provider | `credentials` keys | `region` |
|---|---|---|
| AWS S3 | `aws_access_key_id`, `aws_secret_access_key` | AWS region, e.g. `us-east-1` |
| Cloudflare R2 | `aws_access_key_id`, `aws_secret_access_key`, `account_id` (32 hex characters) | optional |
| Backblaze B2 | `aws_access_key_id`, `aws_secret_access_key` | required B2 S3 region |
| IBM COS | `aws_access_key_id`, `aws_secret_access_key` | required IBM COS region |
| Azure Blob | `account_name`, `account_key` | optional; bucket name is container |
| GCP GCS | `service_account_json` (JSON string) | optional |
| Oracle OCI | `tenancy_id`, `user_id`, `fingerprint`, `private_key`, `namespace` | required OCI region |

The backend does not accept custom endpoints. Connection creation checks provider bucket access in real-cloud mode. Show the provider's free-tier estimate as an estimate, since the API does not query each provider's billing/actual remaining free tier. Free users may connect 2 clouds. Starter permits 7. A failed connection or a 502 means the user may need to check credentials, bucket access, region and CORS configuration.

## Files and storage

| Method | Path | Request | Success |
|---|---|---|---|
| POST | `/files/route-preview` | Bearer + `{size_bytes}` | 200 `RoutePreview` (read-only; reserves nothing, issues no URL) |
| POST | `/files/upload-request` | Bearer + `{original_name,size_bytes,mime_type}` | 200 `UploadTicket` |
| POST | `/files/confirm-upload/{file_id}` | Bearer | 200 `File` |
| POST | `/files/cancel-upload/{file_id}` | Bearer; optional `{reason:"provider_rejected_upload"}` | 204; releases a pending reservation; 409 if not pending |
| GET | `/files` | Bearer | 200 `File[]` (active only) |
| GET | `/files/download/{file_id}` | Bearer | 200 `{download_url,expires_in_seconds:3600}` |
| DELETE | `/files/{file_id}` | Bearer | 204 once the object is gone (also on a repeat); 502 while it may still exist, safe to retry; 404 if unknown, not yours or never uploaded |
| GET | `/quota/summary` | Bearer | 200 `QuotaSummary` |

`UploadTicket`: `{file_id,provider,bucket_name,upload_url,expires_at,required_headers,connection_id}`. Upload URL expires in at most 15 minutes. `File`: `{id,original_name,size_bytes,mime_type,status,uploaded_at,connection_id,provider}`.

`RoutePreview`: `{size_bytes,selected_connection_id,blocked_reason,message,weights:{capacity,egress,permanence,fit},candidates:[{connection_id,provider,display_name,free_bytes,healthy,eligible,score,components}]}`. It runs the same placement code as `upload-request` against current usage. `blocked_reason` is `null` or one of `no_connections`, `plan_limit`, `no_single_cloud`, `insufficient_quota`, `no_healthy_connection`, `free_tier_cap`; `message` is then the exact text `upload-request` would return, with HTTP 400, or 503 and `Retry-After` for `no_healthy_connection`. For `free_tier_cap` (see [Free-tier guard](#free-tier-guard)) the message names the caps. Candidates are ranked by `free_bytes`, the headroom estimate; `score` orders only equal headroom (ineligible last). `components` are the weighted contributions and sum to `score`; they are `null` for ineligible candidates. A later `upload-request` can choose differently if usage changes in between. Upload request accepts a file from 1 byte through 5 GiB; filenames cannot contain path separators or control characters.

Upload flow:

1. Call `POST /files/upload-request` with the browser file's name, exact byte length and MIME type. If `file.type` is empty, use `application/octet-stream`.
2. Use `XMLHttpRequest` to `PUT` the actual file bytes directly to `upload_url`, applying every `required_headers` entry exactly. Track progress via `xhr.upload.onprogress`. Do **not** add the NexusCloud bearer token. Configure CORS on the destination cloud bucket/container to allow the frontend origin, `PUT` and required headers. The URL may be on an entirely different host.
3. Only after a successful 2xx PUT, call `POST /files/confirm-upload/{file_id}`. On 409, the object has not appeared, its size differs, or the ticket expired. Request a new ticket if it expired.
   If the PUT fails, the user aborts, or confirmation returns 409, call `POST /files/cancel-upload/{file_id}` so the reservation is released immediately instead of after the 15-minute expiry sweep. Do not cancel after a transient confirmation failure (network/502); retry confirmation instead.
4. Refresh `/files` and `/quota/summary` after confirmation or deletion.

For download, call `/files/download/{id}` and navigate to or fetch `download_url` immediately. It expires in at most 60 minutes. Avoid persisting signed URLs. Failed confirmation should leave the file out of the active list; the backend releases its pending reservation after expiry cleanup.

`QuotaSummary` example:

```json
{
  "total_used_bytes": 120,
  "total_free_bytes": 5368709000,
  "total_limit_bytes": 5368709120,
  "usage_percentage": 0,
  "by_connection": [{
    "connection_id": "UUID",
    "provider": "aws",
    "display_name": "Personal S3",
    "used_bytes": 120,
    "reserved_bytes": 0,
    "limit_bytes": 5368709120,
    "free_bytes": 5368709000
  }]
}
```

`QuotaSummary` also carries `total_reserved_bytes` (pending upload reservations), `plan` and `plan_limit_bytes` (`null` when the plan has no byte cap).

**Every limit and free-space figure is an estimate.** The reply says so: `estimated: true` and `basis`. `route-preview` and `/providers` carry `estimated: true` too. Where the provider code can list (AWS, R2, B2, IBM), a worker task every 6 hours adds up the objects under the user's own prefix. Each `by_connection` entry then has `measured_used_bytes`, `unrecorded_bytes` (measured minus recorded at that moment) and `last_reconciled_at`; all three are `null` before the first measurement and for Azure, GCS and Oracle. A failed measurement keeps the earlier one, so read the timestamp. The measurement does not change the estimate: it cannot see other data in the bucket, and no provider reports the rest of a free tier.

The connection capacity figures are provider free-tier estimates, not live cloud billing balances. Pending uploads reserve capacity. A plan may lower the total usable limit below the sum of connected clouds.

### Failover and connection health

Uploads go to a **healthy** connection with enough estimated room. With the free-tier guard off, the highest score wins. With it on, only connections within every cap can be chosen: listed R2, B2 and GCS come first, then other listed providers, then unlisted ones (only if the limits file allows them); within a group the most free headroom wins and the score breaks ties. `route-preview` lists candidates in that order, so with the guard on a candidate can rank above one with a higher `score`. If the chosen connection cannot issue an upload URL, the next is tried in the same request.

A presigned URL is made without contacting the provider, so NexusCloud often learns of a broken bucket only afterwards. **If the PUT fails, call `cancel-upload` with `{"reason":"provider_rejected_upload"}` and ask for a new upload**: the failed connection is then left out. A cancel without a reason makes NexusCloud check the connection itself (5 s limit); that check does not catch a fault that affects only writing.

A connection is also marked when a confirm, download-URL or delete call to its provider fails. It is left out of new uploads for 30 s, then 60, 120 and so on up to 900 s, and is then tried again. Only a confirmed upload clears the count. Downloads and deletes are never blocked by it. With one connection, a single failure therefore means 503 for new uploads until the wait ends. Striped uploads skip unhealthy connections but do not mark them.

## Free-tier guard

Off unless the operator sets `BACKEND_LIMITS_FILE` ([template](../config/backend-limits.example.toml), [runbook](BACKEND_RUNBOOK.md#free-tier-guard)). **All of its figures are estimates.** When on:

- An upload is refused with HTTP 400, `Free-tier guard (estimate): …` and the caps by name, if no allowed connection can take its bytes, one write-class operation and two read-class operations without passing a cap. A capped connection is skipped like any other that cannot hold the file; it is not marked unhealthy. A striped upload is checked as a whole, and each chunk upload URL is checked again (400).
- `free_bytes` in `route-preview` and `quota/summary` is never more than the caps leave.
- Downloads and deletes are never refused.

| Method | Path | Request | Success |
|---|---|---|---|
| GET | `/admin/backends` | Login token of a user listed in `ADMIN_USER_IDS` | 200 `BackendReport`: usage against caps per backend for the current UTC month; 403 for anyone else; 401 for an API key |

`BackendReport`: `{estimated:true,basis,guard_enabled,period,unlisted_providers,configured[],backends[]}`. Each backend is `{backend,provider,listed,connections,stored_bytes,write_ops,read_ops}`, and each of the last three is `{used,limit,margin,cap,remaining}` (the last four are `null` for unlimited). It names no user, bucket or account.

## Frontend pages and behaviors

Use the PRD dual-shell design: public shell for Landing, Login, Register, Forgot Password, Reset Password; authenticated shell with responsive sidebar and top navbar. The following can be built against the current backend:

| Page | Implement against API |
|---|---|
| Landing | Product overview, provider catalog, pricing from `/providers` and `/plans`, login/register CTAs |
| Dashboard | `GET /auth/me`, `/quota/summary`, `/files` recent items, `/auth/audit-logs` activity |
| Files | Drag/drop and browse, XHR PUT progress, active file table, download, delete and errors |
| Clouds / Connect Cloud | Provider cards, credential wizard, connection list, safe disconnect action |
| Storage | Quota donut and per-connection capacity breakdown |
| Subscription | Plan catalog and current plan; explain that paid upgrades are unavailable until billing is wired |
| Settings / Profile | Profile display, password change and sign-in again, account deletion |
| Smart Routing | `POST /files/route-preview` decision, ranking and per-factor score components |
| Account Security | Login/activity history via audit logs, logout; label unsupported controls clearly |
| Help | Static setup/CORS and credential guides, links to service health |

Do not invent live analytics, bandwidth benchmarks, AI insights, 2FA, session management, team membership, file splitting, paid checkout or billing status. They appear as later-phase ideas in the PRD but have no API contract yet. Hide or label them as unavailable; never show fake values.

## Health and development

`GET /livez` is a dependency-free liveness probe; `GET /readyz` checks the database (`SELECT 1`) and Redis (`PING`) and returns 503 `Dependency unavailable` if either fails. `GET /health` remains as an alias of `/readyz`; `/redis-health` has been removed. `/docs` provides interactive OpenAPI. With `LOCAL_STORAGE_ENABLED=true` in development only, provider connections use signed `/api/v1/local-objects/{id}` URLs so the full flow can run without real cloud credentials. This local data route must remain disabled in production and does not represent the Zero Data Touch production architecture.
