# Gap analysis: NexusCloud and 9Drive

Sources: NexusCloud `dev` at `e0a8ead`; [REVERSE_ENGINEERING_9DRIVE.md](REVERSE_ENGINEERING_9DRIVE.md)
(from reading code); and a contract test of NexusCloud running locally with MinIO, written in
Coedit (branch `nexus-integration`, `docs/NEXUSCLOUD_CONTRACT.md`).

| Area | NexusCloud has | Adopt from the study (as an idea, our own code) | Do not adopt |
|---|---|---|---|
| Data path | Presigned URLs, direct to the cloud; size checked at confirm | Nothing | Proxying bytes through the API, or holding files in memory |
| Machine access | **API keys** (added on `nexus-hardening`): hashed, shown once, scoped, expiring, revocable, rate-limited, audited | A per-key size limit | One unlimited key scope without limits |
| Sharing | **None**; download URL fixed at 3600 s | Share records with revoke and a list of active links | Links with no expiry; tokens stored in clear; making the cloud object public |
| Routing | One weighted score; no retry | A user-selectable policy (priority order, round-robin) and a pinned destination | An unlocked counter; per-request-only reservations (ours are in the database) |
| Failover | **Added on `nexus-hardening`:** unhealthy connections are skipped, with backoff | Nothing: 9Drive has none either | |
| Quota | **Estimate**, now labelled as one; on `nexus-hardening` a worker also measures the user's own prefix on S3-compatible providers | A last error per connection for the measurement; a user-set limit for paid buckets | Listing a whole bucket inside a request; counting unknown limits as unlimited |
| Providers | 7 object-storage providers | Nothing now. A generic S3-compatible type would be a separate design with its own security review | |
| Google Drive | None | Only if wanted: narrowest scope (`drive.file` is the first to try) | Full `drive` scope |
| Organising | Flat file list | Folders; trash with restore | |
| Import | None | Optional "import existing objects" per connection | |
| Resume | One presigned PUT | Resumable or multipart upload, offset taken from the provider | A resume path that works for one provider only |
| Activity | Audit log and an endpoint for it | Nothing | |
| Tests | Backend and Postgres concurrency tests, CI | Nothing: I found no tests in 9Drive | |
| **Service hosting** | None | **9Drive does not cover it at all.** See [NEXUS_SERVICES_DESIGN.md](NEXUS_SERVICES_DESIGN.md) | |

## What the contract test found in NexusCloud

17 of 21 cases passed against the real service. The four that failed:

| Case | What happened | Fix to consider |
|---|---|---|
| Empty file | Refused (`size_bytes` must be above 0). The client refuses before calling | Allow zero bytes |
| Short-lived share link | Cannot be asked for: the download URL lasts 3600 s | An `expires_in` parameter with a maximum, then real share records |
| Retry of a failed delete | While the provider was down, delete returned 502. The retry got 404, which a client reads as "already gone", **but the object was still there** and still counted in quota. One manual cleanup pass removed it (scheduled every 5 minutes) | **Fixed on `nexus-hardening`:** DELETE on a `deleting` file retries; 204 means gone. A report-only orphan sweeper was added |
| Next provider when one is broken | The router chose a connection whose bucket was gone, issued a URL anyway, and the PUT got 404. Nothing tried the healthy connection, and a new request has no way to exclude the broken one | **Added on `nexus-hardening`:** connection health with backoff; the next upload goes to a healthy connection once the failure is seen or reported |

## Also noticed while reading NexusCloud

| Observation | Why it matters |
|---|---|
| README says "one account per provider enforced"; I saw no such check in the connection route or models | Claim to fix or build |
| README says "Scoped IAM only, no admin keys ever accepted"; the connection check only tests that the bucket is reachable | Same |
| README says credentials are in HashiCorp Vault; the code encrypts them into the database and I saw no Vault client | Same |
| README's file routes (`/files/upload`, `/files/{id}/confirm`) differ from the code (`/files/upload-request`, `/files/confirm-upload/{id}`) | Misleads integrators |

## Suggested order

1. ~~Service credentials (scoped API keys).~~ Added on `nexus-hardening`.
2. ~~The delete-retry answer.~~ Fixed on `nexus-hardening`.
3. ~~Connection health and failover.~~ Added on `nexus-hardening`.
4. Share records with a chosen, capped expiry.
5. README corrections.
