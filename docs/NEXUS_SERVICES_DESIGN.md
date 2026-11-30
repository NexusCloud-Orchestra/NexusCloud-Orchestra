# NexusCloud Services: design

**Status: a proposal. Nothing here is built, and no cloud command in this file has been run.**
No cloud resource was created and no cloud credential was used to write it.

NexusCloud today places files. "Services" would let it run a container on infrastructure the
user owns. The study of 9Drive offers nothing here: it does not host services.

## 1. The resource

| Object | Fields | Notes |
|---|---|---|
| `DeployTarget` | id, owner, `kind` (`local_docker`, `gcp_cloud_run`), config (project, region, runtime service account), credential reference, status | Plays the part `CloudConnection` plays for storage |
| `Service` | id, owner, target, `name`, desired state (`running`, `stopped`, `deleted`) | Name unique per owner and target |
| `Revision` | id, service, **image pinned by digest**, port, env (non-secret), secret references, CPU, memory, max instances, concurrency, request timeout | Never edited; a change is a new revision |
| `Operation` | id, service, verb, status, error code, timestamps, idempotency key | Every change is asynchronous and recorded |
| Observed state | `pending`, `running`, `stopped`, `failed`, `missing`, `unknown` | Read from the target. **Never inferred from the desired state** |

Rules:

- Deploy, stop and delete store the intent first, then act, like file deletion today.
- **A request reports success only when the target confirms it.** A retry of an unfinished delete
  must say it is unfinished. (The storage contract test found file delete getting this wrong:
  a retry answers "not found" while the object still exists.)
- NexusCloud only touches resources carrying its own ownership label.
- If the target cannot be reached, the state is `unknown`, not `stopped` or `missing`.

API sketch: `POST /targets`, `POST /services`, `POST /services/{id}/revisions` (deploy),
`GET /services`, `GET /services/{id}`, `GET /services/{id}/logs?since=&limit=`,
`POST /services/{id}/stop`, `POST /services/{id}/start`, `DELETE /services/{id}`,
`GET /operations/{id}`.

## 2. Where services run (BYOC)

| Target | For | Position |
|---|---|---|
| `local_docker` | Development and tests | First. Refused when `ENVIRONMENT=production`, like local storage |
| `gcp_cloud_run` in the **user's own project** | First real target | Second. The user pays Google directly |
| AWS, Azure, others | Later | Only after the target interface has survived two implementations |
| A user's VM or Kubernetes | Later | Needs an agent and its own threat model |
| **Shared hosting run by NexusCloud** | Not planned | See section 3 |

Target interface: `validate`, `deploy(revision)`, `observe(service)`, `list()`, `logs(...)`,
`stop`, `start`, `delete`. Each returns a named error (`PermissionDenied`, `Unavailable`,
`QuotaExceeded`, `Unsupported`, `NotFound`), the same families as the storage contract.

## 3. Isolation if deployments are ever shared

**Recommendation: do not run different tenants' containers on a shared Docker daemon.** Containers
share a kernel, and anyone who can talk to the daemon is effectively root on the host. Shared
hosting is a different product with its own security, abuse and legal work. If it is ever built,
these are the minimum:

| Concern | Minimum |
|---|---|
| Tenant boundary | A sandbox stronger than a plain container (for example gVisor or a microVM). Prefer one cloud project per tenant, so IAM, quota, logs and billing are separated by the provider |
| Network between tenants | No route from one tenant to another; no shared network namespace |
| Resource limits | CPU, memory, process count, disk, file descriptors, request size, concurrency, instances, run time. Required, with ceilings the tenant cannot raise |
| Secrets | Held in a secret manager, per tenant. NexusCloud stores references. Injected at run time into that revision only. Never in images, env listings, logs or operation errors. No API reads a value back |
| Egress | Deny by default. Always block cloud metadata (`169.254.169.254` and its IPv6 and DNS names), loopback, link-local and private ranges, and the control plane. Allow-list the rest per service; resolve and check at connect time |
| Control plane | The workload has no credential for NexusCloud, its database, or another tenant. The runtime identity has no roles by default |
| Images | Digest-pinned, from allowed registries, size limit; scan and signature policy before public hosting |
| Abuse | Quotas per account, anomaly alerts, a kill switch per tenant, an acceptable-use policy and a contact for reports |

In the user's own Cloud Run project, isolation between *users* comes from separate projects. The
risks that remain are NexusCloud's own: whose credential it uses, and what it can do with it.

## 4. Threat model

**Assets:** the deploy credential; the user's cloud bill; service secrets; logs; the images that
run; NexusCloud's database and encryption key; other tenants.

**Actors:** an outside attacker; a malicious NexusCloud user; a malicious or compromised image; a
compromised NexusCloud API or worker; an insider.

| # | Threat | Mitigation | What remains |
|---|---|---|---|
| T1 | Deploy credential stolen from the database | Store no service account keys: use short-lived impersonation or workload identity federation | A compromised running control plane can still use it |
| T2 | NexusCloud used to take over the whole cloud project | Custom role (section 6); `actAs` on one runtime account only; a dedicated project | It can still deploy any image as that account |
| T3 | Deployed image attacks the cloud project | Runtime account with no roles; never the default compute service account | Network reach from the service |
| T4 | Cross-tenant access through the API (guessed ids) | Every query filtered by owner; 404 for others; tests like the storage contract's intruder case | Bugs in new routes |
| T5 | SSRF through image, registry or target settings | Registry allow-list; no user-supplied API endpoints; address checks on anything fetched | Redirects inside provider APIs |
| T6 | Runaway cost: loops, traffic, crypto-mining | Section 5 | **Budget alerts do not stop spending** |
| T7 | Secrets leak through logs, errors or the UI | References only; fixed error codes; redaction; log access is per owner | An image that prints its own secrets |
| T8 | Local target: container escapes or abuses the Docker socket | Dev only; separate runner process; the API never gets the socket; the runner builds the whole container spec itself | Anyone who controls the runner is root on that machine |
| T9 | Acting on resources NexusCloud did not create | Ownership label checked before update or delete | Someone adding the label by hand. **IAM does not enforce the label**, hence the dedicated project |
| T10 | Public exposure by accident | Private by default; making a service public is a separate action that the deploy role cannot perform | The user doing it in the console |
| T11 | Replayed or doubled requests | Idempotency keys; one active operation per service | |
| T12 | No trail | Audit log of who, what, target, revision digest, outcome | |

## 5. Cost controls

- Defaults: min instances 0, **max instances 1**, 1 CPU, 512 MiB, request timeout 60 s. Raising them
  is explicit, with a per-account ceiling.
- A per-account limit on services and revisions.
- Show the configuration that drives cost before deploying. Do not show a price NexusCloud cannot
  verify.
- Require a project budget with alerts, and say in the UI that **an alert is not a cap**.
- `stop` and `delete` must work even when the account is over quota.
- Tests delete what they create and then list to prove nothing is left.
- Stored images and logs can cost money after a service is gone; list them in the teardown.

## 6. Thin vertical slice

### Slice A: local Docker target

A `local-runner` process, separate from the API, with the only access to Docker. It accepts a
revision (digest-pinned image, port, limits) and builds the container spec itself: non-root user,
all capabilities dropped, `no-new-privileges`, read-only root with a small tmpfs, memory, CPU and
process limits, no host mounts, no privileged mode, no host network, ownership labels, port
published on `127.0.0.1` only.

**Egress:** a Docker `--internal` network blocks outbound traffic but also does not publish ports,
so deny-by-default egress needs a small ingress proxy or host firewall rules. Slice A may allow
egress only if it says so plainly in the UI and the runner stays development-only.

| Test | Passes when |
|---|---|
| A1 deploy | A pinned test image reaches `running` and answers on its loopback port |
| A2 tag refused | An image given by tag only is rejected |
| A3 list | Only this user's services appear; another user gets 404 for each id |
| A4 logs | A line the image prints is returned; `limit` and `since` work; another user cannot read it |
| A5 stop and start | After stop the port is closed and state is `stopped`; start restores it |
| A6 delete | No container with the label remains; a second delete succeeds only if nothing remains |
| A7 failed image | A crashing image ends as `failed` with a stable error code |
| A8 runner down | Calls return `Unavailable`; state shows `unknown`; nothing reports success |
| A9 hardening | Inspecting the container shows every setting listed above |
| A10 foreign container | An unlabelled container is never listed, stopped or removed |
| A11 production | With `ENVIRONMENT=production`, the local target is refused at startup |

### Slice B: your own Cloud Run project

Same API, target `gcp_cloud_run`: deploy, list, logs, stop, delete. **It needs your explicit
go-ahead before any command below is run or any code calls Google.**

| Test | Passes when |
|---|---|
| B1 deploy | The public sample image deploys, private, with the limits from section 5 |
| B2 private | A request without an identity token is refused |
| B3 list and observe | The service appears with its real state and image digest |
| B4 logs | A request produces a log line that the API returns |
| B5 stop | After `--scaling=0` the service is reported `stopped`. Traffic-tag URLs are not covered by this setting, so the slice creates no tags |
| B6 delete | The service is gone from the list |
| B7 least privilege | As the deployer account these all fail: set an IAM policy on the service, act as any other service account, create a service account, read secrets, list buckets |
| B8 wrong credential | Without impersonation rights, every verb returns `PermissionDenied` |
| B9 nothing left | A final listing shows no service; image storage and logs are reported |

## 7. What you would need to approve for a real run

### Where each fact comes from

- **Checked against Google's documentation on 2026-12-01:** the three roles a deployer needs
  (Cloud Run Developer, Artifact Registry Reader on the repository, Service Account User on the
  service identity); that `roles/run.developer` includes create, get, list, update and delete **but
  also `run.services.sshRead` and `run.services.sshRoot`**, and not `setIamPolicy`; that
  `roles/logging.viewer` gives read access to all logs in the `_Default` and `_Required` buckets
  of the project; the flags `--no-allow-unauthenticated`, `--max-instances`, `--min-instances`,
  `--concurrency`, `--timeout`, `--service-account`, `--ingress`, `--scaling` (flag names
  `--cpu`, `--memory`, `--labels` seen only in the synopsis).
  Sources: [Cloud Run IAM roles](https://docs.cloud.google.com/run/docs/reference/iam/roles),
  [deploying](https://docs.cloud.google.com/run/docs/deploying),
  [logging access control](https://docs.cloud.google.com/logging/docs/access-control),
  [gcloud run deploy](https://docs.cloud.google.com/sdk/gcloud/reference/run/deploy),
  [manual scaling](https://docs.cloud.google.com/run/docs/configuring/services/manual-scaling).
- **Not verified:** whether the custom role below is enough for `gcloud run deploy` (it may need
  more permissions); whether `--no-allow-unauthenticated` needs a permission the role lacks;
  whether `--scaling=0` accepts every other setting used here; the other commands' exact syntax.
  `gcloud` is not installed on this machine, so nothing was checked against its help.

### Identities and roles

| Identity | Role | Scope |
|---|---|---|
| `nexus-deployer` (new) | Custom role `nexusRunDeployer`: `run.services.create`, `get`, `list`, `update`, `delete`; `run.revisions.get`, `list`; `run.operations.get`; `run.locations.list` | A **dedicated** project |
| `nexus-deployer` | `roles/logging.viewer` | Same project. **It reads all the project's ordinary logs**; narrowing needs a log view. This is why the project should be dedicated |
| `nexus-deployer` | `roles/iam.serviceAccountUser` | **Only** on `nexus-runtime` |
| `nexus-deployer` | `roles/artifactregistry.reader` | One repository; not needed for the public sample image |
| `nexus-runtime` (new) | **No roles** | |
| You | `roles/iam.serviceAccountTokenCreator` | **Only** on `nexus-deployer`, to impersonate it. **No key file is created** |

I propose the custom role instead of `roles/run.developer` because that role includes the SSH
permissions. If the custom role proves too narrow, add the single missing permission named in the
error, and record it.

OAuth scope on the short-lived token: `https://www.googleapis.com/auth/cloud-platform`
(not re-checked). It is broad; the IAM roles above are what limit the account.

APIs to enable: `run.googleapis.com`, `iam.googleapis.com`, `iamcredentials.googleapis.com`,
`logging.googleapis.com`, and `artifactregistry.googleapis.com` if you use your own images.

### One-time setup (run by you, as project owner). **NOT RUN.**

```bash
PROJECT=<your-new-dedicated-project>   REGION=<region>   ME=user:<your-account>
DEPLOYER=nexus-deployer@$PROJECT.iam.gserviceaccount.com
RUNTIME=nexus-runtime@$PROJECT.iam.gserviceaccount.com

gcloud services enable run.googleapis.com iam.googleapis.com iamcredentials.googleapis.com \
  logging.googleapis.com --project $PROJECT
gcloud iam service-accounts create nexus-deployer --project $PROJECT
gcloud iam service-accounts create nexus-runtime  --project $PROJECT
gcloud iam roles create nexusRunDeployer --project $PROJECT --title "Nexus Run deployer" \
  --permissions run.services.create,run.services.get,run.services.list,run.services.update,run.services.delete,run.revisions.get,run.revisions.list,run.operations.get,run.locations.list
gcloud projects add-iam-policy-binding $PROJECT --member serviceAccount:$DEPLOYER \
  --role projects/$PROJECT/roles/nexusRunDeployer
gcloud projects add-iam-policy-binding $PROJECT --member serviceAccount:$DEPLOYER \
  --role roles/logging.viewer
gcloud iam service-accounts add-iam-policy-binding $RUNTIME --project $PROJECT \
  --member serviceAccount:$DEPLOYER --role roles/iam.serviceAccountUser
gcloud iam service-accounts add-iam-policy-binding $DEPLOYER --project $PROJECT \
  --member $ME --role roles/iam.serviceAccountTokenCreator
```

Also create a budget with alerts for the project (in the console).

### Acceptance run (as the deployer, by impersonation). **NOT RUN.**

```bash
AS="--project $PROJECT --impersonate-service-account=$DEPLOYER"
gcloud run deploy nexus-slice --image us-docker.pkg.dev/cloudrun/container/hello \
  --region $REGION --no-allow-unauthenticated --service-account $RUNTIME \
  --min-instances 0 --max-instances 1 --cpu 1 --memory 512Mi --concurrency 10 --timeout 60 \
  --labels nexus-managed=true $AS
gcloud run services list --region $REGION $AS
URL=$(gcloud run services describe nexus-slice --region $REGION --format='value(status.url)' $AS)
curl -s -o /dev/null -w '%{http_code}\n' "$URL"          # expect a refusal
gcloud run services logs read nexus-slice --region $REGION --limit 20 $AS
gcloud run services update nexus-slice --region $REGION --scaling=0 $AS      # stop
gcloud run services delete nexus-slice --region $REGION --quiet $AS
gcloud run services list --region $REGION $AS           # expect no nexus-slice
```

B4 needs one allowed request. That means giving someone `run.routes.invoke` on this service,
which the deployer cannot do: you would grant yourself `roles/run.invoker` on it, or accept B4
using the startup log lines only.

Afterwards: remove your Token Creator binding, or delete the whole dedicated project.

## 8. Decisions for the owner

1. Is Cloud Run in your own project the first real target?
2. Dedicated project: yes or no? (Strongly advised; see T9 and the log scope.)
3. Local slice: allow outbound network at first, or build the egress proxy before A1?
4. Should NexusCloud ever make a service public? (Needs `setIamPolicy`, which this role lacks.)
5. For a hosted NexusCloud, how it gets short-lived credentials (workload identity federation)
   before any user connects a project. Pasted service account keys are not proposed.
6. Shared hosting: confirm it is out of scope.
