# Free-tier guard: what was run

2026-12-01, at `553ce4e`, on one local machine. **No cloud account, cloud credential or cloud
resource was involved.** MinIO stands in for S3, so none of this shows how R2, B2, AWS or any
other provider behaves.

## This repository

| Run | Before (`nexus-hardening`, `941e7c5`) | After |
|---|---|---|
| Backend, SQLite | 123 passed, 5 skipped | 192 passed, 12 skipped (need PostgreSQL or MinIO) |
| Backend, PostgreSQL (after: with MinIO too) | 128 passed | 204 passed |
| Frontend unit tests | 16 passed | 16 passed |
| ruff, stripe index check, frontend lint | pass | pass |
| `alembic upgrade head` and `check`, fresh PostgreSQL | pass | pass |
| Frontend build | not run | pass |

No existing test was edited. With the backend lock removed on purpose, all four concurrency tests
failed. MinIO tests run only when `TEST_S3_ENDPOINT` is set; CI does not set it.

## Coedit's contract and integration cases

Coedit `nexus-integration` at `ab78fe2`, exported with `git archive`. In the copy only, the Compose
project was renamed `nexuspool-it`, the image retagged and the ports moved from 18xxx to 197xx.
Run with the guard off and with it on (generous `aws` caps): **the same outcome for each of the 167
tests, 166 passed and 1 failed.**

| Group | Result |
|---|---|
| Contract, local fake driver (21) | 21 passed |
| Contract, NexusCloud driver on MinIO (21) | 20 passed, 1 failed |
| API key checks against the stack (4) | 4 passed |
| `test_nexuscloud_backend.py`, canned replies (51) | 51 passed |
| `test_nexuscloud_contract_methods.py`, canned replies (54) | 54 passed |
| `test_nexuscloud_round2.py`, canned replies (16) | 16 passed |

The failure is `test_share_link_stops_working_after_a_short_expiry[nexuscloud]`: NexusCloud offers
no download link shorter than an hour. Coedit's own results record the same failure.

Contract cases on NexusCloud that passed, each as `test_…`: `small_object_round_trips_byte_exact`,
`empty_object_round_trips`, `large_stream_round_trips_without_holding_it_in_memory`,
`put_over_the_limit_leaves_nothing`, `list_names_exactly_the_stored_objects`,
`quota_follows_puts_and_deletes`, `put_without_room_is_quota_exceeded`,
`delete_removes_and_is_idempotent`, `bad_credential_is_denied_on_every_operation`,
`another_tenant_cannot_read_share_list_or_delete`,
`share_link_works_without_credentials_and_states_its_expiry`,
`share_link_cannot_be_extended_by_editing_it`, `share_link_stops_working_after_delete`,
`share_link_for_a_missing_object_is_missing`, `provider_down_put_is_unavailable_and_leaves_nothing`,
`provider_down_get_is_unavailable_not_missing`,
`provider_down_delete_fails_and_a_later_success_means_gone`,
`one_broken_provider_put_goes_to_the_next`, `concurrent_uploads_all_round_trip`,
`errors_carry_only_a_status`.

### A gap when the guard refuses (run at `2c5f070`)

`put_without_room_is_quota_exceeded` passes above because the caps are generous. With a 1.5 MiB
byte cap on a fresh stack, the guard refused correctly (400), but **Coedit raised a plain
`StorageError`, not `StorageQuotaExceeded`**: it does not know the `free_tier_cap` reason. Adding
`"free_tier_cap"` to `_NO_ROOM` in Coedit's `backend/app/services/nexuscloud.py` made the case pass
in the scratch copy. Coedit itself was not changed.

## Later changes: placement and self-hosted limits

2026-12-01, after the runs above (same machine, MinIO again, no cloud account).

- **Placement.** The runs above ranked by free headroom whether or not the guard was on. Now the
  guard-off order is again that of `nexus-hardening`: its router and striping and the new code gave
  identical output on 40,000 seeded cases (2,804 routing cases with tied scores). Headroom ranking,
  with listed R2, B2 and GCS first, applies only with the guard on. One earlier test, which expected
  headroom to win with the guard off, was removed; `tests/test_placement.py` covers both modes.
- **`FREE_PLAN_MAX_CONNECTIONS` and `FREE_PLAN_MAX_BYTES`** were added (`tests/test_plan_limits.py`).

| Run | At `e6b4e57` | After these changes |
|---|---|---|
| Backend, SQLite | 192 passed, 12 skipped | 220 passed, 12 skipped |
| Backend, PostgreSQL with MinIO | 204 passed | 232 passed |
| ruff, frontend lint, unit tests (16), stripe check, build | pass | pass |
| `alembic upgrade head` and `check` on PostgreSQL; SQLite up, down to 0008, up | pass | pass |

The Coedit cases were not run again after these changes. On 2026-12-01, `pip-audit` (`dnspython`,
`pyasn1`) and `npm audit` (`react-router`) reported advisories for the locked versions; `dev`'s
lock files gave the same counts. They were then upgraded (`dnspython` 2.9.2, `pyasn1` 0.6.5,
`react-router` and `react-router-dom` 7.18.7); the runs in the table were repeated with the same
results, and both audits reported none.

## Not verified without real clouds

- That R2 or B2 accept these requests and signed URLs at all.
- How either provider counts operations, measures stored bytes, or bills; and when its month or day
  starts.
- Whether the guard's counts come close to a provider's own. Reuse of a signed URL, uploads larger
  than declared and use from outside NexusCloud are not seen
  ([runbook](BACKEND_RUNBOOK.md#free-tier-guard)).
- Limits of a particular account, for example a B2 account without a payment method.
- The template's figures beyond what the two providers' public pages said on 2026-12-01.
