<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:1B2A4A,100:2563EB&height=200&section=header&text=NexusCloud&fontSize=80&fontColor=ffffff&fontAlignY=38&desc=Your%20buckets.%20One%20API.&descAlignY=58&descSize=20&descColor=93C5FD&animation=fadeIn" width="100%"/>

<br/>

[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![Python](https://img.shields.io/badge/Python-3.12+-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://python.org)
[![React](https://img.shields.io/badge/React-18+-61DAFB?style=for-the-badge&logo=react&logoColor=black)](https://react.dev)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16+-336791?style=for-the-badge&logo=postgresql&logoColor=white)](https://postgresql.org)
[![Redis](https://img.shields.io/badge/Redis-7+-DC382D?style=for-the-badge&logo=redis&logoColor=white)](https://redis.io)
[![GCP](https://img.shields.io/badge/GCP-Cloud%20Run-4285F4?style=for-the-badge&logo=googlecloud&logoColor=white)](https://cloud.google.com/run)

<br/>

[![License](https://img.shields.io/badge/License-Apache%202.0-blue?style=flat-square)](LICENSE)
[![Made with ❤️](https://img.shields.io/badge/Made%20with-❤️-red?style=flat-square)](https://github.com/NexusCloud-Orchestra)
[![Status](https://img.shields.io/badge/Status-Active%20Development-orange?style=flat-square)]()

</div>

---

## ⚡ At a Glance

| | |
|---|---|
| **What it is** | A bring-your-own-cloud storage control plane: one API and dashboard over object-storage buckets you own. File bytes go between your client and your provider through presigned URLs. (A local development mode is the exception; it is refused in production.) |
| **Who it is for** | Developers who already have buckets with more than one provider |
| **State** | Early. Tested with fakes and, for the AWS-type provider only, against a local MinIO from a separate test harness. **No provider integration here has been verified against a real cloud account by the automated tests.** |

## 🌩️ What it does

Connect buckets on AWS S3, Cloudflare R2, Backblaze B2, Google Cloud Storage, Azure Blob, Oracle Cloud or IBM Cloud. Ask NexusCloud for an upload; it picks a connection, reserves the space in its records and returns a presigned URL. Upload to that URL, then confirm. Programs use [API keys](docs/API_CONTRACT_AND_FRONTEND.md#api-keys-service-access); people sign in.

## 🧠 How placement works

Only healthy connections with enough estimated room for the file are considered. How they are ordered depends on whether the [free-tier guard](#-free-tier-guard) is on.

### Guard off (the default): a score

Each candidate gets a score, and the highest score wins:

| Factor | Weight |
|---|---|
| Estimated free space, relative to the largest candidate | 40% |
| Egress score from the built-in catalogue | 30% |
| Whether the catalogue marks the free tier as permanent | 20% |
| Room left after this file | 10% |

### Guard on: listed providers first, then free headroom

A connection that an upload would take past a cap is not a candidate. The rest are ordered by group:

1. Cloudflare R2, Backblaze B2 and Google Cloud Storage, **if listed** in the limits file (a `[backends.*]` table)
2. every other listed provider
3. unlisted providers, which are candidates only with `unlisted_providers = "allow"`

Within a group, the connection with the **most free headroom** wins (an estimate: the catalogue figure below, or what is left under the byte cap if that is less). The score above only decides between equal headroom. The shipped [template](config/backend-limits.example.toml) lists R2 and B2 and refuses all others, **so as shipped it refuses Google Cloud Storage too**: add a `[backends.gcp]` table with your own limits to use it.

[Striped files](docs/STRIPING.md) rotate across providers in this order (with the guard off, providers are ordered by their score), so a file with enough chunks also reaches lower groups.

### In both modes

If the chosen connection cannot issue an upload URL, the next one in the same order is tried. A presigned URL is usually made without contacting the provider, so **a broken bucket often shows only when the upload fails**: report that on `cancel-upload` and ask again. A failing connection is left out of new uploads with a wait that doubles from 30 s to 900 s.

## 📊 Free-tier figures and quota are estimates

These are the numbers in `app/services/catalog.py`. **They are not read from any provider, are not checked against current price lists, and say nothing about your account.** Free tiers change, some expire, and downloads can cost money, including through presigned URLs.

| Provider | Catalogue free-tier size | Catalogue marks it permanent |
|---|---|---|
| Cloudflare R2 | 10 GB | yes |
| Oracle Cloud | 20 GB | yes |
| Backblaze B2 | 10 GB | yes |
| Google Cloud Storage | 5 GB | yes |
| IBM Cloud | 25 GB | yes |
| AWS S3 | 5 GB | no |
| Azure Blob | 5 GB | no |

Quota is that size minus NexusCloud's own records, and the API marks it `estimated`. For AWS, R2, B2 and IBM a worker also measures what is stored under your prefix; that does not see anything else in the bucket and does not change the estimate. These figures alone do not stop you exceeding a provider's real free tier.

## 🛡️ Free-tier guard

Optional. With a [limits file](config/backend-limits.example.toml), NexusCloud refuses uploads that would pass caps you set below a provider's limits: stored bytes, and write-class and read-class operations per calendar month. It counts only what it does itself, so **it is an estimate, not a guarantee of a zero bill**: [what it cannot see](docs/BACKEND_RUNBOOK.md#free-tier-guard). Cloudflare R2 and Backblaze B2 use the S3 adapter with only a different endpoint; that was tested against MinIO and mocks, not against real accounts.

## 🔐 Credentials and access

- Cloud credentials are **encrypted with AES-256-GCM in the application database**, with a key derived from `ENCRYPTION_KEY`. There is no external secret manager. Anyone with both the database and that setting can read them. They are erased when you disconnect.
- When you connect a bucket, NexusCloud checks that the credentials can reach it. It **does not check what a key is allowed to do**, so it will accept an administrator key. Give it a key limited to one bucket; limiting it is your job.
- It **does not limit you to one account per provider**. The limit is on the number of connections, set by plan.
- Custom storage endpoints are refused.
- API keys are hashed, scoped, expiring, revocable and rate-limited.
- Authentication endpoints share a limit of 10 requests a minute per IP (Redis, with an in-process fallback). Each API key has its own limit. Other routes are not rate-limited.
- The audit log records account, connection, key and file actions. Reading a stored credential to call a provider is not logged separately.

## 🏗️ Architecture

```
React web app ──HTTPS──> FastAPI API ──> PostgreSQL (metadata, encrypted credentials)
      │                     │   └─────> Redis (quota cache, rate limits, task queue)
      │                     │
      │                 Celery worker and beat: cleanup, token purge,
      │                 usage measurement, orphan report
      │
      └── presigned PUT / GET ──> your buckets
```

## 🚀 Quick Start

Install Docker Compose. Copy `.env.example` to `.env`, then set `POSTGRES_PASSWORD` and independent random `SECRET_KEY` and `ENCRYPTION_KEY` values. Compose supplies the database and Redis URLs. For a local all-in-one stack:

```bash
docker compose build
docker compose run --rm api alembic upgrade head
docker compose up -d
```

The web UI is at `http://localhost:8080`, the API at `http://localhost:7575`, and OpenAPI at `http://localhost:7575/docs`. For a host-based development server, see [the backend runbook](docs/BACKEND_RUNBOOK.md). The [deployment guide](docs/DEPLOYMENT.md) covers production images and releases; the [API and frontend contract](docs/API_CONTRACT_AND_FRONTEND.md) describes request shapes and browser upload behavior.

Paid plans require a verified billing integration, which does not exist yet. Live cloud credentials and bucket CORS must be configured for real uploads.

## 📁 Project Structure

```
app/
├── api/v1/routes/   auth, api_keys, connections, files, striped, quota
├── core/            config, crypto, API key format, dependencies, rate limiting
├── db/              ORM models and sessions
├── services/        providers, routing, health, quota, usage measurement, orphan sweeper
├── workers/         scheduled tasks
└── main.py          API composition and middleware
alembic/backend_versions/   database migrations
tests/                      backend tests
frontend/                   React web app
quota-engine/               an older standalone service; the API does not use it
docs/                       product documents and the API contract
```

## 🛠️ Tech Stack

| Layer | What is used |
|---|---|
| Backend API | FastAPI, Python 3.12, SQLAlchemy, Alembic |
| Database and cache | PostgreSQL 16, Redis 7 |
| Background work | Celery with Redis: cleanup every 5 minutes, token purge hourly, usage measurement every 6 hours, orphan report daily |
| Frontend | React 18, Vite, TanStack Query, Tailwind CSS |
| CI | GitHub Actions: lint, tests, migration check, dependency audits, image smoke test. Pushing a `v*` tag publishes images. **It deploys nothing** |

## 📡 API Reference

Request and response shapes: [the API contract](docs/API_CONTRACT_AND_FRONTEND.md). The running server's `/openapi.json` is authoritative.

```
ACCOUNT
  POST   /api/v1/auth/register
  POST   /api/v1/auth/login
  POST   /api/v1/auth/refresh
  POST   /api/v1/auth/logout
  GET    /api/v1/auth/me
  POST   /api/v1/auth/forgot-password
  POST   /api/v1/auth/reset-password
  POST   /api/v1/auth/change-password
  POST   /api/v1/auth/plan
  PATCH  /api/v1/auth/preferences
  GET    /api/v1/auth/audit-logs
  POST   /api/v1/auth/delete-account

API KEYS (login token only)
  POST   /api/v1/api-keys
  GET    /api/v1/api-keys
  DELETE /api/v1/api-keys/{key_id}

CLOUD CONNECTIONS
  POST   /api/v1/connections
  GET    /api/v1/connections
  DELETE /api/v1/connections/{connection_id}

FILES (login token or API key)
  POST   /api/v1/files/route-preview
  POST   /api/v1/files/upload-request
  POST   /api/v1/files/cancel-upload/{file_id}
  POST   /api/v1/files/confirm-upload/{file_id}
  GET    /api/v1/files
  GET    /api/v1/files/download/{file_id}
  DELETE /api/v1/files/{file_id}

STRIPED FILES (login token only; see docs/STRIPING.md)
  POST   /api/v1/files/striped-upload-request
  GET    /api/v1/files/striped/{manifest_id}/chunks/{index}/upload-url
  POST   /api/v1/files/striped/{manifest_id}/confirm
  GET    /api/v1/files/striped/{manifest_id}/manifest
  GET    /api/v1/files/striped/{manifest_id}/chunks/{index}/download-url
  POST   /api/v1/files/striped/{manifest_id}/cancel
  DELETE /api/v1/files/striped/{manifest_id}

QUOTA AND CATALOGUE
  GET    /api/v1/quota/summary
  GET    /api/v1/providers
  GET    /api/v1/plans

OPERATOR (login token of a user in ADMIN_USER_IDS)
  GET    /api/v1/admin/backends

LOCAL DEVELOPMENT ONLY (refused in production)
  PUT    /api/v1/local-objects/{file_id}
  GET    /api/v1/local-objects/{file_id}
```

## 💳 Plans

The limits below are what the code enforces. No billing exists, so only the free plan can be used by signing up; upgrades are refused.

| Plan | Connections | Storage in NexusCloud's records |
|---|---|---|
| Free | 2 | 5 GB |
| Starter | 7 | 50 GB |
| Pro | no limit | no limit |
| Team | no limit | no limit (team seats are not built) |

In this table 1 GB is 1,073,741,824 bytes (1 GiB).

**Self-hosting?** You can raise the free plan's limits on your own instance. Unset, nothing changes.

```bash
FREE_PLAN_MAX_CONNECTIONS=6
FREE_PLAN_MAX_BYTES=42949672960   # 40 GiB, written in bytes
```

- They apply to **every user on the free plan** on the instance. The other plans do not change.
- They can only raise a limit: a value below 2 connections or 5 GiB (5368709120) stops the API at startup.
- Set them for the API and restart it. The quota summary is cached for up to 15 minutes, so it can show the old limit for that long; uploads are checked against the new one at once.
- They are NexusCloud's own limits, not a provider's. Raising them allows more data in your buckets and can cost money: see the [free-tier guard](#-free-tier-guard). One upload is still at most 5 GiB.

---

## 👥 Team

<div align="center">

| | Member | Role |
|---|---|---|
| 🔴 | **Prabhusiddarth AV** | Project Lead · Backend Core · Smart Router · RLaaS · DevOps |
| 🔴 | **Mahibala** | Cloud SDKs · File Operations · Connections UI |
| 🟡 | **Lenin** | Quota Engine · Background Workers · Files UI |
| 🟡 | **Kavii** | API Polish · Oracle & B2 Providers · Auth UI |
| | **Arunprasath** | Frontend · Landing Page · Theming |

*Sri Shakthi Institute of Engineering and Technology, Coimbatore — B.Tech IT, Batch 2028*

</div>

---

## 🤝 Contributing

```bash
git checkout -b feat/your-feature
git commit -m "feat: add your feature"
git push origin feat/your-feature
```

> All PRs target the `dev` branch. GitHub Actions runs on pull requests.

---

## 📄 License

```
Copyright 2026 NexusCloud Dev Team

Licensed under the Apache License, Version 2.0.
You may not use this file except in compliance with the License.
```

---

<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:2563EB,100:1B2A4A&height=120&section=footer&animation=fadeIn" width="100%"/>

**Built with 🔥 by the NexusCloud team — SIET Coimbatore**

[![GitHub](https://img.shields.io/badge/GitHub-NexusCloud--Orchestra-181717?style=for-the-badge&logo=github)](https://github.com/NexusCloud-Orchestra)

*If this project helped you, drop a ⭐ — it means everything to a student team.*

</div>

---

## 🧭 Studies and designs

- [Study of zenhosta/9drive](docs/REVERSE_ENGINEERING_9DRIVE.md): behaviour and design, from reading its code. No code or assets were copied.
- [Gap analysis](docs/GAP_ANALYSIS_9DRIVE.md): includes where NexusCloud did not meet a storage contract test run locally against MinIO. It also records which gaps have since been closed.
- [Services design](docs/NEXUS_SERVICES_DESIGN.md): a proposal for deploying containers. Not built.

---

## 📅 Recent changes

- **Service access:** scoped, expiring, revocable API keys.
- **Delete:** safe to retry; an orphan sweeper that reports by default.
- **Failover:** connection health with backoff.
- **Quota:** labelled as an estimate; usage under your prefix measured on S3-compatible providers.
- **Earlier hardening:** HttpOnly refresh cookie with a CSRF header and a reuse grace window; security headers in the web image; trusted-proxy handling for rate limits; `/livez` and `/readyz`; optional Sentry that removes cookies, authorization headers, query strings, API keys and AWS-style signed-URL strings (it does not recognise Azure or Google signed URLs inside messages, and is not a general personal-data filter); dependency audits in CI.
- **Cross-cloud striping** is opt-in, limited to providers the catalogue marks permanent, and **is not a backup**: losing one connected cloud loses the file.
