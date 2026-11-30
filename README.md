<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:1B2A4A,100:2563EB&height=200&section=header&text=NexusCloud&fontSize=80&fontColor=ffffff&fontAlignY=38&desc=One%20Platform.%20Every%20Cloud.%20Zero%20Waste.&descAlignY=58&descSize=20&descColor=93C5FD&animation=fadeIn" width="100%"/>

<br/>

[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![Python](https://img.shields.io/badge/Python-3.12+-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://python.org)
[![React](https://img.shields.io/badge/React-18+-61DAFB?style=for-the-badge&logo=react&logoColor=black)](https://react.dev)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16+-336791?style=for-the-badge&logo=postgresql&logoColor=white)](https://postgresql.org)
[![Redis](https://img.shields.io/badge/Redis-7+-DC382D?style=for-the-badge&logo=redis&logoColor=white)](https://redis.io)
[![GCP](https://img.shields.io/badge/GCP-Cloud%20Run-4285F4?style=for-the-badge&logo=googlecloud&logoColor=white)](https://cloud.google.com/run)

<br/>

[![License](https://img.shields.io/badge/License-Apache%202.0-blue?style=flat-square)](LICENSE)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen?style=flat-square)](CONTRIBUTING.md)
[![Made with ❤️](https://img.shields.io/badge/Made%20with-❤️-red?style=flat-square)](https://github.com/nexuscloud-dev)
[![Status](https://img.shields.io/badge/Status-Active%20Development-orange?style=flat-square)]()

</div>

---

<div align="center">

```
╔═══════════════════════════════════════════════════════════════╗
║                                                               ║
║   Your AWS + GCP + Azure + R2 + Oracle + B2 — unified.       ║
║   Smart-routed. Zero egress. One API. One dashboard.          ║
║                                                               ║
╚═══════════════════════════════════════════════════════════════╝
```

</div>

---

## ⚡ At a Glance (Above the Fold)

| Pillar | Principle | Details |
|---|---|---|
| **01 · What It Is** | **BYOC Multi-Cloud Storage Mesh** | An open orchestration control plane unifying your AWS S3, Google Cloud Storage, Azure Blob, Cloudflare R2, Backblaze B2, Oracle OCI, and IBM Cloud buckets into a single storage pool. NexusCloud **never stores or proxies your bytes** (Zero Data Touch); all transfers use direct client-to-cloud presigned URLs. |
| **02 · Who It Is For** | **Engineers, DevOps & Data Teams** | Developers, infrastructure leads, and organizations who own cloud credentials and want to pool existing buckets, unify multi-cloud quotas, slash egress fees, and eliminate proprietary vendor lock-in with a single API (`/api/v1/files/upload`). |
| **03 · Why It Matters** | **Zero Lock-In & Zero-Egress Economics** | Unlocks **70+ GB of permanently free cloud storage** sitting idle across providers. An automated 4-factor deterministic placement engine routes uploads to optimal zero-egress providers (e.g. Cloudflare R2, Backblaze B2) to prevent provider quota blowouts while preserving 100% data sovereignty. |
| **04 · What To Do Next** | **Connect Bucket → Route First File** | 1. **Connect a Cloud**: Link your first S3, GCS, R2, or B2 bucket in under 60 seconds with AES-256-GCM encrypted credentials.<br/>2. **Orchestrate Storage**: Run a placement route preview (`POST /api/v1/files/route-preview`) or upload a file directly into the unified mesh. |

---

## 🌩️ What is NexusCloud?

**NexusCloud** is a **Bring-Your-Own-Cloud (BYOC)** multi-cloud storage orchestration platform. Connect your existing cloud accounts — AWS S3, Google Cloud Storage, Azure Blob, Cloudflare R2, Backblaze B2, Oracle Cloud, IBM Cloud — and interact with all of them through a **single unified API and dashboard**.

> You already have **70+ GB of permanently free storage** sitting idle across your cloud accounts. NexusCloud makes it one virtual disk.

---

## ⚡ The Problem We Solve

```
Without NexusCloud                    With NexusCloud
─────────────────────                 ───────────────────────────
aws s3 cp file.txt s3://bucket        POST /api/v1/files/upload
gcloud storage cp file.txt gs://b     → Smart Router picks best cloud
az storage blob upload ...            → File goes directly to your cloud
rclone copy file.txt r2:bucket        → One endpoint. Always.

5 CLIs. 5 credential sets.            One API. Zero friction.
5 consoles. Manual cost tracking.     Auto-routed to cheapest provider.
```

---

## 🧠 How the Smart Router Works

```
                    ┌─────────────────────────────┐
                    │       Upload Request         │
                    │  filename: video.mp4         │
                    │  size: 4.2 GB                │
                    └──────────────┬──────────────┘
                                   │
                    ┌──────────────▼──────────────┐
                    │        Smart Router          │
                    │                             │
                    │  Score each connected cloud: │
                    │  ┌─────────────────────────┐│
                    │  │ Free Quota Left   40%   ││
                    │  │ Egress Cost       30%   ││
                    │  │ Tier Permanence   20%   ││
                    │  │ File-to-Quota Fit 10%   ││
                    │  └─────────────────────────┘│
                    └──────────────┬──────────────┘
                                   │
          ┌────────────┬───────────┼───────────┬────────────┐
          │            │           │           │            │
       ┌──▼──┐      ┌──▼──┐    ┌──▼──┐    ┌──▼──┐      ┌──▼──┐
       │ R2  │      │ GCP │    │ AWS │    │ B2  │      │ OCI │
       │ ⭐  │      │     │    │     │    │ ⭐  │      │ ⭐  │
       │$0/GB│      │$.12 │    │$.09 │    │$0/GB│      │$0/GB│
       └─────┘      └─────┘    └─────┘    └─────┘      └─────┘
          ▲
          │ Selected — 9.8 GB free, zero egress
```

---

## 🆓 Free Tier Pool Per User

| Provider | Always-Free Storage | Egress Cost | Expires? |
|---|---|---|---|
| ☁️ Cloudflare R2 | **10 GB** | **$0.00/GB** | Never |
| 🟠 Oracle Cloud | **20 GB** | **$0.00/GB** | Never |
| 🔵 Backblaze B2 | **10 GB** | **$0.00/GB** (via CF) | Never |
| 🟢 GCP Cloud Storage | **5 GB** | $0.12/GB | Never |
| 🔵 IBM Cloud | **25 GB** | Partial | Never |
| 🟡 AWS S3 | 5 GB | $0.09/GB | 12 months |
| 🔷 Azure Blob | 5 GB | $0.087/GB | 12 months |
| | **Total: 70+ GB** | **Near zero** | **Permanent** |

---

## 🏗️ Architecture

```
┌─────────────────────────────────────────────────────────┐
│                   PRESENTATION LAYER                    │
│          React 18 + Vite + TanStack Query               │
│              Hosted on Cloudflare Pages                 │
└───────────────────────┬─────────────────────────────────┘
                        │  HTTPS
┌───────────────────────▼─────────────────────────────────┐
│               ORCHESTRATION CORE (FastAPI)              │
│                   GCP Cloud Run                         │
│                                                         │
│  ┌──────────┐  ┌──────────────┐  ┌───────────────────┐ │
│  │   Auth   │  │ Smart Router │  │   Quota Engine    │ │
│  │  Service │  │  (Core IP)   │  │  (Redis cached)   │ │
│  └──────────┘  └──────────────┘  └───────────────────┘ │
│                                                         │
│  ┌─────────────────────┐  ┌──────────────────────────┐ │
│  │  Presigned URL Svc  │  │    Metadata Service      │ │
│  │  (zero data touch)  │  │    (PostgreSQL)          │ │
│  └─────────────────────┘  └──────────────────────────┘ │
└───────────────────────┬─────────────────────────────────┘
                        │
┌───────────────────────▼─────────────────────────────────┐
│                  PERSISTENCE LAYER                      │
│  PostgreSQL (metadata) │ Redis (quota cache) │ Vault    │
└─────────────────────────────────────────────────────────┘
                        │
          ┌─────────────┼──────────────┐
          │             │              │
    ┌─────▼────┐  ┌─────▼────┐  ┌────▼─────┐
    │ User's   │  │ User's   │  │ User's   │  ...
    │  AWS S3  │  │   GCP    │  │    R2    │
    └──────────┘  └──────────┘  └──────────┘
         YOUR DATA STAYS IN YOUR CLOUDS
```

> **Key insight:** Files travel directly between the user and their cloud via presigned URLs. NexusCloud never stores, proxies, or touches file content. Our infrastructure cost is nearly fixed regardless of users' storage volume.

---

## 🔐 Rate limiting

Authentication endpoints share a Redis-backed fixed-window limit of 10 requests per minute per IP, with a process-local fallback during Redis outages. The separate RLaaS service described in the original product plan is not wired into this backend.

---

## 🚀 Quick Start

Install Docker Compose. Copy `.env.example` to `.env`, then set `POSTGRES_PASSWORD` and independent random `SECRET_KEY` and `ENCRYPTION_KEY` values. Compose supplies the database and Redis URLs. For a local all-in-one stack:

```bash
docker compose build
docker compose run --rm api alembic upgrade head
docker compose up -d
```

The web UI is at `http://localhost:8080`, the API at `http://localhost:7575`, and OpenAPI at `http://localhost:7575/docs`. For a host-based development server, see [the backend runbook](docs/BACKEND_RUNBOOK.md). The [deployment guide](docs/DEPLOYMENT.md) covers production images and releases; the [API and frontend contract](docs/API_CONTRACT_AND_FRONTEND.md) describes request shapes and browser upload behavior.

Paid plans require a verified billing integration before users can upgrade. Provider capacity is estimated from published free tiers, and live cloud credentials and bucket CORS must be configured for real uploads.

---

## 📁 Project Structure

```
nexuscloud/
├── app/
│   ├── api/v1/routes/
│   │   ├── auth.py          # Account and token endpoints
│   │   ├── connections.py   # Cloud connection endpoints
│   │   ├── files.py         # File metadata endpoints
│   │   └── quota.py         # Aggregated quota endpoint
│   ├── core/                # Config, crypto, dependencies, rate limiting
│   ├── db/                  # Async persistence and ORM models
│   ├── services/            # Provider strategies, routing, quota and auth
│   ├── workers/             # Expired-upload cleanup
│   └── main.py              # API composition and middleware
├── alembic/backend_versions/ # New backend migration lineage
├── tests/test_backend.py    # In-process integration tests
├── docs/                    # Product documents and frontend contract
├── .env.example
├── docker-compose.yml
├── Dockerfile
└── README.md
```

---

## 🛠️ Tech Stack

<div align="center">

| Layer | Technology | Reason |
|---|---|---|
| **Backend API** | FastAPI 0.115+ | Async-first, auto OpenAPI docs, 2-3x faster than Django |
| **Language** | Python 3.12 | Best multi-cloud SDK coverage (boto3, GCS, Azure) |
| **Database** | PostgreSQL 16 | ACID compliance, UUID, JSONB for metadata |
| **Cache** | Redis 7 | Sub-ms quota reads, Celery broker, rate limit state |
| **Secrets** | HashiCorp Vault | AES-256-GCM, audit log on every credential access |
| **Frontend** | React 18 + Vite | Fast HMR, TanStack Query, Tailwind CSS |
| **Hosting** | GCP Cloud Run | Scale to zero, $0 idle cost, author-proven stack |
| **Frontend CDN** | Cloudflare Pages | Free, global, instant deploys |
| **CI/CD** | GitHub Actions | Auto test + deploy on push to main |
| **Rate Limiting** | RLaaS (Java 21) | Custom-built, 5 algorithms, Maven published |
| **Task Queue** | Celery + Redis | Nightly quota polling, background sync |

</div>

---

## 📡 API Reference

```
AUTH
  POST   /api/v1/auth/register     Create account
  POST   /api/v1/auth/login        Get JWT tokens
  POST   /api/v1/auth/refresh      Rotate access token
  GET    /api/v1/auth/me           Current user info

CLOUD CONNECTIONS
  POST   /api/v1/connections       Connect a cloud account
  GET    /api/v1/connections       List connected accounts + quota
  DELETE /api/v1/connections/{id}  Disconnect + wipe credentials

FILES
  POST   /api/v1/files/upload          Get smart-routed presigned upload URL
  POST   /api/v1/files/{id}/confirm    Confirm upload success
  GET    /api/v1/files                 List files (paginated)
  GET    /api/v1/files/{id}            Get presigned download URL
  DELETE /api/v1/files/{id}            Delete from cloud + metadata

QUOTA
  GET    /api/v1/quota/summary     Unified free pool across all providers
```

---

## 💰 Pricing

| Tier | Price | Clouds | Storage Managed |
|---|---|---|---|
| **Free** | ₹0/mo | 2 connections | 5 GB |
| **Starter** | ₹249/mo | All 7 providers | 50 GB |
| **Pro** | ₹749/mo | Unlimited | Unlimited + file splitting |
| **Team** | ₹2,499/mo | Unlimited | Unlimited + 10 seats |

> Infrastructure cost: ~₹1,000/month fixed. At 200 paying users: **97% gross margin**.

---

## ⚖️ Legal & Compliance

NexusCloud operates as a **software orchestration layer** — not a cloud reseller.

- ✅ Users connect **their own** cloud accounts
- ✅ Data stays in **user-owned** infrastructure
- ✅ NexusCloud never touches file content (presigned URL architecture)
- ✅ Legally identical to rclone, MultCloud, odrive — all ToS-compliant
- ✅ Credentials encrypted AES-256-GCM in HashiCorp Vault
- ✅ Scoped IAM only — no admin keys ever accepted
- ✅ One account per provider enforced — no free-tier multiplication

---

## 👥 Team

<div align="center">

| | Member | Role |
|---|---|---|
| 🔴 | **Prabhusiddarth AV** | Project Lead · Backend Core · Smart Router · RLaaS · DevOps |
| 🔴 | **Mahibala** | Cloud SDKs · File Operations · Connections UI |
| 🟡 | **Lenin** | Quota Engine · Background Workers · Files UI |
| 🟡 | **Kavii** | API Polish · Oracle & B2 Providers · Auth UI |

*Sri Shakthi Institute of Engineering and Technology, Coimbatore — B.Tech IT, Batch 2028*

</div>

---

## 🤝 Contributing

```bash
# Fork the repo
# Create your feature branch
git checkout -b feat/your-feature

# Commit your changes
git commit -m "feat: add your feature"

# Push and open a PR to dev branch
git push origin feat/your-feature
```

> All PRs must target the `dev` branch. GitHub Actions will run tests automatically.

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

[![GitHub](https://img.shields.io/badge/GitHub-nexuscloud--dev-181717?style=for-the-badge&logo=github)](https://github.com/nexuscloud-dev)

*If this project helped you, drop a ⭐ — it means everything to a student team.*

</div>

---

## 🧭 Studies and designs

- [Study of zenhosta/9drive](docs/REVERSE_ENGINEERING_9DRIVE.md): behaviour and design, from reading its code. No code or assets were copied.
- [Gap analysis](docs/GAP_ANALYSIS_9DRIVE.md): includes where NexusCloud did not meet a storage contract test run locally against MinIO. Parts of this README that the code does not yet match are listed there.
- [Services design](docs/NEXUS_SERVICES_DESIGN.md): a proposal for deploying containers. Not built.

---

## 📅 Recent Updates / Changes Done So Far

We are actively hardening the infrastructure and preparing for a secure, stable production release. Here is a summary of the recent work completed across the stack:

### Security & Hardening (Phase 0)
- **Dependency & Build Security:** Locked Python runtime and frontend dependencies. Cleared frontend production dependency advisories by upgrading to React Router v7. Dependency audits are now integrated into the CI pipeline.
- **Robust Access Controls:** Implemented HTTP-Only, Strict, and Secure cookies for refresh tokens. Added CSRF headers (`X-NC-CSRF: 1`) on sensitive routes and instituted a 30-second refresh-token reuse grace window to support simultaneous tab reloads securely.
- **Security Headers & CSP:** Introduced Nginx configuration templates to enforce strict Content Security Policy (`CSP`), `X-Content-Type-Options: nosniff`, and `X-Frame-Options: DENY` on every response, mitigating XSS and clickjacking risks.
- **Rate Limiting Guardrails:** Addressed proxy IP spoofing risks to ensure untrusted `X-Forwarded-For` headers cannot bypass rate limits. Rate limiting now uniformly protects sensitive endpoints like `/change-password` and `/delete-account`.
- **Sentry Integration & Data Scrubbing:** Added `/livez` and `/readyz` probes. Integrated Sentry with a custom `scrub_event` function that proactively redacts PII, cookies, authorization headers, and signed URL tokens before telemetry transmission.

### Cross-Cloud Striping (Phase 12)
- **Opt-in Storage Striping:** Cross-cloud striping is now an opt-in feature restricted to permanent-tier providers (e.g., Cloudflare R2, Backblaze B2, Oracle, IBM). It requires at least two distinct provider types.
- **Transparent Labelling:** Files utilizing striping display a "Not backed up" badge in the UI, informing users that losing any single connected cloud will result in the loss of the file.
- **Version 2 Common Index:** Rolled out deterministic SHA-256 chunking (v2 index) committing to both content and BYOC placement, maintaining backwards read compatibility for v1 legacy files.
- **Streamed Chunk Downloads:** Enabled incremental, verified downloads directly to browser file-save streams where supported, gracefully falling back to memory-capped transfers otherwise.

### Test Automation & CI Refactoring
- **Integration Tests:** Completed robust backend test suites running against a real PostgreSQL instance to validate concurrency and `SELECT ... FOR UPDATE` row locks.
- **E2E Smoke Tests Relocated:** The end-to-end integration flow script has been refactored and moved from `tests/test_flow.py` to `scripts/e2e_smoke.py`, clarifying its purpose as a manual smoke script rather than a standard pytest test.
- **Lifecycle & Cleanup:** The backend now safely defers quota release and credentials purge during upload cancellation to avoid orphaned cloud objects, supported by an hourly worker purging expired tokens.
