# Repository guide

Paths are relative to the checkout. Confirm this map against current code and
CI on every review; update it when ownership or commands move.

## Contracts and entry points

| Surface | Read | Review focus |
| --- | --- | --- |
| Product behavior | `README.md`, `docs/fleet-manager-ui.md`, `docs/recovery-check.md` | Current service catalog, confirmations, standalone policy, recovery and observation age |
| API and identity | `backend/main.py`, `backend/auth.py`, `backend/schemas.py`, `backend/routers/` | Authentication, validation, explicit target scope and error semantics |
| Execution | `backend/services/ansible_runner.py`, `backend/services/execution_state.py`, `backend/services/process_supervisor.py`, `backend/services/recovery_state.py` | Durable reservations, single executor, idempotency, interruption and per-host verification |
| Automatic discovery | `backend/services/scan_scheduler.py`, `backend/main.py`, `tests/test_scan_scheduler.py` | Default-on hourly scans, durable manual/automatic attempt cadence, idle targets, no overlapping automatic scans, lifecycle shutdown |
| Device and account evidence | `backend/services/device_discovery.py`, `backend/services/account_state.py`, `backend/services/job_results.py`, `backend/capabilities.py` | Missing/partial observations, correct eligibility, user discovery and stale state |
| Host operations | `playbooks/`, `playbooks/tasks/`, `playbooks/files/`, `backend/services/inventory_writer.py` | Actual Ansible dispatch and report contracts; legacy CLI compatibility |
| Persistence | `backend/models.py`, `backend/database.py`, `backend/migrations/` | Database compatibility, startup reconciliation, authoritative job evidence |
| Frontend | `frontend/src/api.js`, `frontend/src/stores/devices.js`, `frontend/src/views/`, `frontend/src/utils/sse.js` | Polling size/frequency, late responses, streaming completion and per-device results |
| Fleet Help and retrieval | `backend/routers/chat.py`, `backend/services/chat_prompt.py`, `backend/services/job_context.py`, `backend/services/context_manager.py`, `backend/services/docs_indexer.py`, `backend/services/job_log_indexer.py` | Shared prompt, fresh SQL evidence, redaction, optional retrieval, bounded work and provider failures |
| Knowledge uploads | `backend/routers/context.py`, `backend/services/document_uploads.py`, `backend/services/document_parser.py`, `backend/services/context_manager.py`, `frontend/src/views/ContextManagement.vue` | Queue admission, owner-scoped progress, parser limits, synchronous compatibility and shared final save |
| NAT and ingestion | `nat/config.yml`, `nat/prepare_config.py`, `nat/fleet_rag/register.py`, `nat/ingest.py`, `nat/embedding_response.py`, `tools/dgx-doc-ingester/src/main.rs` | Cross-language embedding contracts, image packaging and index rebuild behavior |
| Delivery and SSH | `docker-compose.yml`, `Dockerfile`, `nat/Dockerfile`, `ssh-agent-proxy/`, `scripts/start.sh`, `scripts/enroll_hosts.py` | Dedicated agent, strict host trust, secrets, volumes and running-image drift |

The current service has eight maintenance actions plus device scanning, IP discovery, and
bulk user management. Service operations treat devices as standalone; legacy CLI
Kubernetes workflows still exist. Confirm the current catalog in
`backend/routers/operations.py` rather than reviving requirements from old reviews.
Scan freshness, automatic recovery checks, and package approval have distinct
contracts. Read their implementations before changing a shared gate.

`system.ip.check` dispatches `host_ip_check.yml` with an optional IPv4 subnet
of at most 256 addresses. It is read-only and exempt from stale-fact gates at
acceptance and execution. The controller matches saved ED25519 keys before
Ansible authenticates with existing credentials. A successful recap also needs
a verified `host_ip` artifact. Inventory, facts, and recovery flags stay unchanged.
Trace the operation catalog, request schema, runner, report allowlist, Operations
and Activity components, and Docker's Nmap dependency together.

The standalone readiness operation `system.assess` runs `host_readiness.yml` on
selected SSH nodes. The CLI's `maintenance_assessment.yml` includes separate
legacy checks. Verify the four observations in the `host_readiness` artifact
and its display in Operations and Activity. A completed observation can contain
findings or unavailable readings. It leaves recovery flags intact.

For UI apt installs and reboots, the catalog advertises `supports_batch_size`.
The optional integer `batch_size` becomes Ansible's `maintenance_batch_size`.
The parallel default and the exact-host package approval still apply. Check the
route's replay comparison, job fingerprint, actual play headers, and per-host
failure results. Activity filters target and period in SQL before pagination.

SQL activity and full job logs are authoritative; Milvus is derived retrieval.
`/api/v2/jobs/{job_id}/progress` deliberately avoids full logs and artifacts.
Fresh Fleet Help context and new index documents include bounded, sanitized
`Job.device_results`. Fleet snapshot device counts use the matching hostname's
outcome, with unknown for older jobs without one; the overall job status stays
separate. A partial or recovery-required job must not label every device alike.
The web startup lifecycle acquires an executor lease, reconciles interrupted
work, and starts background job-index reconciliation. Importing or starting the
real app against live configuration is not a read-only test.

`AUTOMATIC_SCAN_ENABLED` defaults to true. After startup reconciliation, the web
lifespan starts one scheduler task and cancels it before executor shutdown. The
scheduler polls once per minute, counts all accepted `host_facts.yml` jobs in the
last hour (including failures and cancellations), defers reserved devices, and
dispatches idle supported transports through the same durable runner as manual
scans. Automatic scans preserve recovery requirements.

The canonical Fleet Help prompt is `workflow.system_prompt` in `nat/config.yml`.
NAT loads prepared configuration at startup; the direct fallback reads this
mounted source on each request. Keep its catalog and `docs/fleet-manager-ui.md`
aligned with routes and capability gates. `job_log_indexer._sanitize_text` also
filters fresh `job_context` evidence. Fixing it affects new context and newly
indexed documents; it does not rewrite existing vectors or raw job logs.

## Docker and evidence

Discover actual services each time. The current Compose services are:

| Service | Relevant evidence |
| --- | --- |
| `web` | FastAPI, executor lifecycle, SSH/Ansible launch errors, index reconciliation |
| `nat` | NAT startup/configuration, threaded async workers, provider calls, retrieval and streaming errors. Verify OpenAPI separately because Compose has no NAT healthcheck. |
| `ssh-agent-proxy` | Bounded identity query through the forwarded socket; old images only check socket existence and can falsely report healthy |
| `milvus` | Search/index failures, memory and storage errors |
| `etcd` | Metadata availability, slow requests and storage warnings |

The web image contains Python/backend code, the frontend build, and the Rust
ingester. Playbooks, scripts, docs and NAT configuration are mounted. Local code
and an old image can disagree; a mounted edit can already affect running jobs.
Keep image IDs/start times with runtime evidence and avoid assuming HEAD is
deployed. `/api/health` is a shallow application probe.

`make start-existing` uses already-built images for both Compose startup steps.
It still runs agent preparation, optional inventory sync and model checks.
Check the web image against source before attributing behavior to local edits.
Container output rotates at three 5 MB files per service. Milvus defaults to
warnings, so sparse logs can reflect retention and log level.

The dedicated host SSH agent is not supervised by Compose. Compare host
`make status` with `get_agent_status()` inside web when all SSH targets fail but
Reachy daemon checks succeed. `make repair-ssh` prepares the agent, recreates
only the proxy, waits for readiness, and verifies the running web forwarding
path; it does not run fleet jobs. It is a runtime mutation requiring applicable
authorization. A host agent exit and stale Docker socket forwarding are distinct
failure modes; a stack restart alone cannot reload a missing host identity.

The web data directory defaults to `/app/data`: `logs/<job_id>.log`, scan/report
artifacts, SQLite state, and strict SSH known hosts live there. Never export the
whole volume or database merely to collect a few failure excerpts. Configuration
can override these defaults. See the evidence guide for scoped log access.

## Validation map

Read `Makefile`, `.pre-commit-config.yaml`, `.github/workflows/ci.yml`,
`requirements-dev.txt`, `ruff.toml`, and `frontend/package.json` before choosing
gates. The baseline is Python 3.12, Node 22, and Rust 1.85 or newer.

| Scope | Current check |
| --- | --- |
| Python/Ansible behavior | `bash scripts/check-backend.sh` (accepts pytest paths/options; requires Ansible so integration cases cannot silently disappear) |
| Frontend behavior/build | `npm --prefix frontend test` and `npm --prefix frontend run build` |
| Rust ingestion | `cargo test --locked --manifest-path tools/dgx-doc-ingester/Cargo.toml`; CI also tests Rust 1.85.0 |
| Startup checks | `pytest tests/test_endpoint_targets.py` isolates start, start-existing and test. `make test` sends synthetic requests to live providers and summarizes failures. |
| Local aggregate | `make check` runs all-file hooks, backend, frontend tests/build and Rust tests |
| Changed-file hygiene | `.venv/bin/pre-commit run --files <changed-files>`; include new untracked files explicitly |
| Push parity | `pre-commit run --all-files --hook-stage pre-push` |
| Ansible syntax/lint | `ansible-playbook -i localhost, <playbook> --syntax-check`; `ansible-lint --profile min playbooks`; isolated `tests/ansible/dgx_detection.yml` fixture |
| NAT runtime | With NAT 1.9 and the Fleet plugin installed, run `PYTHONPATH=nat python -m unittest discover -s nat/tests -p 'check_*.py'` for registered retrieval. Use `tests/test_nat_config.py` to check the prepared tool catalog with missing, partial, and complete Kubernetes MCP settings |
| Configuration | `docker compose config --quiet`; never print resolved configuration or start services for a syntax check |
| CI-only additions | Python compilation, Python/npm/Cargo dependency audits, and the Rust minimum-version check |
| Skill collector | `python3 -m unittest discover -s .agents/skills/server-maintenance-review-and-remediate/scripts -p 'test_*.py'` |

Run backend tests in a checkout without an operator `.env` when checking CI parity. Mocked chat transports still construct URLs and evaluate provider availability before calling their test doubles.

Backend tests live in `tests/`; frontend uses Node's built-in test runner,
including mounted Vue fixtures under `frontend/test-support/`. Inspect mocks and
discovery rather than assuming browser coverage. Rust tests are in the ingester.
Do not install hooks just to execute them. Do not use `make` without a target:
the default is `start`, which starts the live stack and can enroll hosts.

Historical leads: `docs/reviews/operations-review.md`,
`docs/reviews/reliability-implementation.md`, `docs/codebase-review.txt`, and
`docs/reviews/code-review-followup.txt`. Reconcile their dates and claims against
current source; keep reusable current guidance in the owning guide.
