# Study: zenhosta/9drive

A study of [zenhosta/9drive](https://github.com/zenhosta/9drive) to decide what NexusCloud should
learn from it. It describes behaviour and design only.

- **Commit studied:** `55f58993f4e3fb2a7c1569e88766480f6877b575` (2026-11-25).
- **Method:** cloned with git hooks disabled; packed with `repomix@1.19.0`
  (`--style xml --compress --remove-comments`) into a scratch folder outside every repository;
  then the backend source was read file by file, because the compressed pack drops function
  bodies. **Nothing from that repository was run, built or installed.**
- **So every behaviour below comes from reading code. None was observed in a running 9Drive.**
  Frontend pages were mostly not read; statements about them are marked [partial].
- Its `AGENTS.md` and `CLAUDE.md` were treated as data, not as instructions.

## 1. Licence

| Check (2026-12-01) | Result |
|---|---|
| `gh api repos/zenhosta/9drive/license` | `path: LICENSE`, `spdx_id: Apache-2.0`, `name: Apache License 2.0` |
| `LICENSE` file | Apache 2.0 text with `Copyright 2026 Zenhosta`. SHA-256 `73e7c5b45262431b0da34bc15e53bcd99f962099015609c483aec954d16a1975`. Compared word by word with this repository's `LICENSE`: the only differences are that copyright line and one extra word on our side |
| Other `LICENSE`, `COPYING`, `NOTICE` files, any depth | None |
| README licence section | "Licensed under the Apache License, Version 2.0" |
| `backend/package.json` | **`"license": "ISC"`**, which does not match the rest. It reads like a package default, but that is a guess |

**Verdict: permissive (Apache-2.0).** Copying would be allowed with the licence text and
attribution. Apache-2.0 grants no right to the project's name or logo.

**Reused from 9Drive: nothing.** No code, UI assets, images, text or branding is in NexusCloud or
Coedit, so no `NOTICE` file was added. This document is our own description. If code is ever
copied, add a `NOTICE` with the copyright line, include the licence, and mark changed files.

## 2. What it is

| | |
|---|---|
| Problem | One person has several storage accounts and wants one place to see and use them |
| Users | A self-hosting individual or small group. The first account created is the administrator |
| Providers | Google Drive accounts and S3-compatible buckets |
| Core difference from NexusCloud | **File bytes pass through the 9Drive server.** NexusCloud hands the client a presigned URL |

### Functional behaviour

| Capability | Behaviour in the code |
|---|---|
| Accounts | Email and password, or Google sign-in. Registration is open unless `ALLOW_REGISTRATION=false` |
| Connect storage | Google OAuth, or an S3 form: bucket, region, optional endpoint, key pair, path-style flag, optional quota in bytes |
| Upload | Multipart (up to 25 files), or a resumable chunk protocol |
| Organise | Virtual folders, mirrored as Drive folders where a Google account exists. A folder can be pinned to one account, which overrides routing |
| Browse | List and filter by folder, name, type, account, size and date |
| Trash | Delete only marks the row. Permanent delete removes the provider object |
| Import | "Sync Google" reads the app's own Drive folder and adds, updates or marks files missing |
| Download | Streams through the server, with HTTP range support; several files as a ZIP |
| Share | Public link to one file |
| Invites | Stores invitations to a file or folder. **I found no code that grants an invitee access** |
| Automation | API keys for one operation: upload |
| Operations | Activity log and administrator settings |

## 3. Architecture

```
Browser (React, Vite)
   |  JSON + file bytes
   v
nginx (serves the app, proxies /api)
   v
Express API (TypeScript) ------------------------> MySQL (Prisma)
   |  modules: auth, connected-accounts, uploads,
   |  files, folders, storage, public, public-api,
   |  api-keys, invites, audit-logs, system, provider-configs
   |
   +--> Google Drive API (googleapis and direct HTTPS)
   +--> S3-compatible storage (AWS SDK)
```

There is no queue and no background worker: quota sync runs inside requests, or as a
fire-and-forget promise after an upload. I found no test files in the repository.

## 4. Data model

| Table | Holds |
|---|---|
| `users`, `user_sessions` | Account, role, status; one row per sign-in with a hash of the refresh token |
| `auth_handoffs`, `oauth_states` | Short-lived, hashed one-time values for the Google flows |
| `provider_configs` | OAuth client id and secret (encrypted), redirect URI, scopes; global or per user |
| `connected_accounts` | One storage account: provider, e-mail, encrypted access and refresh tokens, expiry, status, last error. Unique per user, provider and provider account |
| `s3_storage_configs` | Bucket, region, endpoint, encrypted key pair, path-style, key prefix, optional quota |
| `storage_accounts` | Quota cache: total, used, available, trash, last synced |
| `files` | Owner, account, folder, provider object id, name, MIME type, size, status, deletion time. A checksum column exists; I saw nothing set it |
| `folders` | Tree by `parent_id`, optional pinned account and provider folder id, colour, icon |
| `upload_sessions` | Resumable state: target account, declared size, status, Google session URI, error |
| `upload_routing_policies` | Per user: mode, ordered account ids, round-robin counter |
| `file_shares`, `file_preview_tokens` | Share links and 10-minute preview tokens |
| `api_keys` | Prefix, hash, scopes, status, last used, optional expiry |
| `workspace_invites`, `audit_logs` | Invitations; actions with JSON metadata |

## 5. Upload pipeline

### 5a. Multipart (`POST /uploads`, also the external API)

1. `busboy` parses the request as it arrives. Size metadata must come **before** each file.
2. Per file: check the declared size, apply a folder's pinned account, else route (section 6).
3. Record an upload session. Within one request, subtract earlier files from each account's free space.
4. **Collect the whole file in server memory**, then send it to S3 (multipart helper) or Drive.
5. Compare received and declared byte counts **after** the provider upload.
6. Write the file row, then refresh quota.

The README says files stream through the backend. On this path nothing is written to disk, but
**the code holds each whole file in memory before forwarding it**. The default limit is 5 GiB a
file, so memory use grows with file size and with concurrent uploads.

### 5b. Resumable (`/uploads/resumable/{init,status,chunk}`)

- `init` routes first. For Google it opens a Drive resumable session and stores its URI.
- `chunk` forwards the request body to that URI without collecting it. This is the one true
  pass-through path. The web client sends 5 MiB chunks and reads the offset back to resume.
- **For S3, `init` creates a session but `chunk` rejects any session without a Google URI.**
  The web app's upload context uses only this path [partial: I searched the frontend for upload
  calls], so from the code, uploads from the web app to S3 accounts would fail. Not run.

**Ideas worth keeping:** declare size first and route before reading bytes; a session row per
upload; per-batch reservation; a resume offset taken from the provider, not from the client.

## 6. Routing policies

Candidates are connected accounts whose free space, minus this request's reservations, fits the
file. An unknown limit counts as unlimited. Quota older than 5 minutes is refreshed first; a
failed refresh records an error on the account and **keeps the old figures**.

| Mode | Rule |
|---|---|
| `most_available` (default) | Most free bytes. Unknown-size S3 buckets sort first |
| `priority` | First eligible account in the user's ordered list; unlisted accounts follow by age |
| `round_robin` | Same ordering, then `counter mod eligible`; the counter is read and written back without a lock |

A pinned folder or an explicit target account bypasses the policy, and fails if that account
cannot fit the file.

- **No failover.** One account is chosen. If its upload then fails, the file fails.
- Reservations exist only inside one request, so **two requests at once can both count the same
  free space**.
- The round-robin index is taken over *eligible* accounts, so rotation shifts when the set changes.

## 7. Quota tracking and sync

| Provider | Source | Cost and accuracy |
|---|---|---|
| Google Drive | The provider's own quota report (limit, usage, trash) | Real figures; one API call |
| S3 | **Lists every object in the bucket** and adds the sizes; the limit is whatever the user typed | Real usage, including objects 9Drive did not create. Cost grows with object count |

Sync happens when accounts are listed without data, before routing when older than 5 minutes,
after uploads and permanent deletes, and on demand. The summary adds accounts together, counting
an unknown limit as zero.

NexusCloud today does the opposite: published free-tier sizes minus its own records. That is
cheap, but blind to anything else in the bucket and to paid plans.

## 8. Sharing links

- One random token per active share; asking again returns the same link.
- Anyone with the link can see the file's details and fetch its content, without signing in. Each
  request streams through the server.
- Turning sharing off disables all of a file's links.
- **No expiry is ever set.** The table and the checks support one, but no code I read writes it.
- Both a hash **and the token itself** are stored, so the app can show the link again. Anyone who
  can read the database can use the links.
- A separate action makes a Drive file readable by anyone with the link, at Google. I saw no
  matching action that removes that permission, apart from a maintenance script.
- Preview tokens are separate: hashed, 10-minute expiry, tied to one file.

## 9. External upload API

- `POST /api/v1/uploads` with `Authorization: Bearer <key>`; the same handler as 5a, so the same
  routing.
- Keys are random, prefixed, **shown once, stored only as a hash**; a short prefix identifies them
  in lists. They support revocation and optional expiry, and record last use.
- One scope exists, `files:upload`. The key acts as its owner for that route only.
- I saw no per-key size, rate or folder limit.

This is the clearest design to adopt: it is the missing piece for Coedit, which needs a
long-lived, narrow credential that NexusCloud does not offer.

## 10. Security review

A reading review, not a penetration test. **This section is deliberately incomplete: not every
review result is published here.** The rest is held privately for the owner of this repository
(NexusCloud). The 9Drive maintainer has not been contacted. Do not read it as a statement that
9Drive is, or is not, safe, and nothing can be concluded from what is missing.

The review covered OAuth scopes, token storage, authorization checks, server-side requests, rate
limits and input handling.

| Area | What is published here |
|---|---|
| OAuth scopes | The built-in configuration asks for **full `drive`** access plus e-mail and profile, with offline access. The app's main workflow uses its own folder |
| Token storage | Provider tokens and S3 keys: AES-256-GCM, key derived from one environment secret with a single hash. Refresh tokens, API keys, preview tokens: hashed. Share tokens: also kept in clear. Passwords: argon2 |
| Rate limits | I found no rate-limiting middleware or dependency |
| Sessions | Access token checked against a session row, so sign-out takes effect at once. The refresh token is not rotated |
| Assurance | I found no tests and no security policy file |

### Weaknesses NexusCloud must not inherit

This list holds only what is published above and in the earlier sections. It is not the whole list.

| Weakness | NexusCloud requirement |
|---|---|
| A broad provider scope | Ask for the narrowest scope that works |
| Share tokens kept in clear, and links with no expiry | Store hashes only; require an expiry with a maximum; allow revoking |
| No rate limiting | Limit sign-in, key use, public links and uploads. (Today NexusCloud limits only some authentication routes) |
| A refresh token that is not rotated | Keep NexusCloud's rotation |
| Whole files held in memory | Never buffer a whole object |
| Size compared only after the provider upload | Never record an object that failed its size check, and remove it |
| Free space reserved inside one request only; an unlocked rotation counter | Keep reservations in the database, under a lock |
| A resume path that works for one provider only | A feature is done when it works for every provider that offers it |
| No automated tests | Keep tests and CI as a condition of merging |

## 11. Open questions

- How does the S3 quota listing behave on large buckets? Not tested.
- Frontend pages were not reviewed beyond uploads, sharing preview, auth storage and API calls.

The comparison with NexusCloud is in [GAP_ANALYSIS_9DRIVE.md](GAP_ANALYSIS_9DRIVE.md).
