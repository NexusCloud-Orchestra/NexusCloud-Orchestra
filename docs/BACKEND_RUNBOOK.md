# Backend runbook

Copy `.env.example` to `.env` and replace both secrets with independent random values. For local development, start PostgreSQL and Redis and set `DATABASE_URL` and `REDIS_URL` accordingly. `LOCAL_STORAGE_ENABLED=true` enables a local signed data-plane emulator for the repository's `scripts/e2e_smoke.py`; leave it false for real providers. In production set `ENVIRONMENT=production`, HTTPS `PUBLIC_API_URL` and `FRONTEND_URL`, `SMTP_HOST`/`SMTP_FROM`, and explicit HTTPS `CORS_ORIGINS`.

Run:

```bash
uv sync --extra test
uv run alembic upgrade head
uv run uvicorn app.main:app --host 0.0.0.0 --port 7575 --no-access-log
uv run celery -A app.workers.celery_app:celery_app worker -B --loglevel=info
```

The worker clears expired upload reservations and attempts to remove orphaned uploaded objects every five minutes, and purges expired token/revocation rows hourly. Failed cloud cleanup is retried on the next run. Avoid `worker -B` on multiple replicas; run a single beat scheduler if scaling workers. Tests use SQLite and fakeredis:

```bash
uv run pytest tests/test_backend.py
```

Two old root migrations in `alembic/versions` conflict and describe incompatible schemas. They are preserved for reference. `alembic.ini` now points to a new baseline in `alembic/backend_versions`. This baseline is for a **new database**. An existing database created by either old lineage needs a planned data migration before switching; do not apply the new baseline to it.

Cloud buckets/containers must allow browser PUT with the provider's `required_headers`. Signed URLs keep file bytes outside the NexusCloud production API. Oracle OCI PARs may require separate lifecycle management depending on bucket policy. The service currently estimates provider free-tier capacity rather than reading billing entitlements, so quotas are admission estimates, not provider-enforced guarantees.

The orchestrator uses its own quota service and tables. The older standalone `quota-engine/` directory is preserved but not invoked by the new API.

## Orphan sweeper

`sweep_orphaned_objects` runs daily from Celery beat. It lists each active S3-compatible connection
(AWS, R2, B2, IBM) under that user's `{user_id}/` prefix. Azure, GCS and Oracle listing is not
implemented; they are counted as `unsupported`.

- **Report only by default.** The log line gives counts: orphans and their bytes, active records
  whose object is `missing`, and connections that `failed` or are `unsupported`.
- With `ORPHAN_SWEEP_DELETE=true` it deletes an object only if its name has NexusCloud's own shape,
  no unfinished record has its key, and it is older than `ORPHAN_MIN_AGE_MINUTES` (at least 60).
- **Do not enable deletion after restoring the database from a backup**, or while two NexusCloud
  databases use the same buckets and user ids: their files would look like orphans.
- Objects of deleted accounts and disconnected clouds are never visited: the credentials are erased.

Run it once by hand in the worker container:

```bash
python -c "from app.workers.tasks import sweep_orphaned_objects as t; print(t())"
```


## Free-tier guard

Refuses writes that would pass a cap you set below a provider's free-tier limit. **It works from
NexusCloud's own bookkeeping: every figure is an estimate, and it does not guarantee a zero bill.**
Set a billing alert at the provider as well.

1. Copy `config/backend-limits.example.toml`, replace every `CHANGE_ME` value, and check the
   provider's current pricing page. The figures in its comments are dated and providers change them.
2. Set `BACKEND_LIMITS_FILE` to the copy's path for the API, worker **and** beat. With Docker, mount
   the file into all three; the image does not contain it. A broken file stops the API at startup.
   Restart after a change.
3. To read `GET /api/v1/admin/backends`, set `ADMIN_USER_IDS` to your user id (`GET /api/v1/auth/me`).

Run `alembic upgrade head` first (revision `0009_free_tier_guard`).

**What is counted.** Stored bytes: every file record whose object may exist, pending reservations
included, plus any bytes the last usage measurement could not explain. Operations, per UTC calendar
month:

| Event | Counted | Refused at a cap |
|---|---|---|
| Upload request; each striped chunk URL | 1 write, 2 reads (the confirm checks) | yes |
| Confirm that fails | the checks it sent, as reads | no |
| Download URL | 1 read | no |
| Connecting a bucket; the check after a cancel; upload cleanup | 1 read | no |
| Orphan sweep and usage measurement | 1 write per 1000 keys listed | no |
| Delete | nothing | no |

So a count can pass its cap through the rows marked "no". Leave a margin for that.

**What it cannot see or stop.**

- A signed upload URL works for 15 minutes and a download URL for an hour, any number of times. Each
  URL is counted once, however often it is used.
- A signed upload URL does not fix the size. A client can send more than it declared; confirm
  refuses the file and cleanup removes it later, but it is held until then.
- Use of the same account outside NexusCloud. Failed or retried requests inside the cloud SDK.
- Providers may count a day or a billing period that is not the UTC calendar month, and may bill
  storage as an average over time rather than the bytes held now.
- The classes follow Cloudflare R2 (listing is write-class, deletes are free). Another provider may
  class or bill them differently.
- Counts start at zero when the guard is first turned on, even in the middle of a month. They are
  kept while the guard is off but not added to.
- Two sets of credentials count as one account only if they share: R2 `account_id`; AWS, B2 or IBM
  access key id; Azure account name; GCS project id; Oracle tenancy. Otherwise each gets a full cap.
