# AgentPact architecture

> 新版增强验收以 [reliability.md](reliability.md) 为准：自定义任务必须增加 contract，正常通过为 14 条门控；旧记录需要重新运行。学习顺序见 [learning-path.md](learning-path.md)。

## Scope and trust

Single-user, loopback-only application for small trusted Python unittest tasks. The filesystem user owns task definitions and evidence. Docker restrictions do not make the observation process adversarially tamper-proof. Local HMAC receipts reject artifact-only edits but cannot resist someone holding the host signing key.

## Modules

- core.py: restricted .env loading, task validation, immutable input snapshots, manifests, execution and atomic JSON persistence.
- gate.py: fourteen fail-closed evidence checks and compatible-run comparison.
- contracts.py / verification.py: requirement mappings, host-side value grading and fresh patch reconstruction.
- experiments.py: curated mutation controls, repeated suites and signed-summary comparisons.
- sealing.py: local HMAC receipts binding seven evidence artifacts; no public-key trust claim.
- server.py: local HTTP API, single worker queue, cooperative cancellation, OS-level directory lock, restart recovery and bounded request parsing.
- web/: dependency-free responsive UI; all dynamic text is escaped, no remote CDN or browser key storage.
- swe_agent/deepseek.py: Chat Completions adapter. Retains the full assistant tool-call message, drains each call in order and appends corresponding results before making the next API request. Usage is charged once per provider response.
- swe_agent/runner.py: owns budgets, tool permission checks, acceptance and final reporting. Cancellation is checked at safe action boundaries.

## Data flow

1. Validate the trusted task JSON and snapshot source and independent acceptance files.
2. Write manifest.json with task fingerprint, provider/model, image, limits and implementation digest; preserve original.json.
3. Enqueue the job. A single worker executes it; no request handlers execute model-generated code.
4. The existing restricted Docker runner performs tests. The source repository is never edited.
5. Finalize report, trace and patch. Reconstruct a fresh workspace from the original and patch, repeat tests and grade observations on the host. Seal evidence and evaluate independently of the UI.
6. Write terminal state. On restart, old queued/running states become interrupted.

Original snapshot, task text, acceptance snapshots and contract form task_digest. Implementation digest separately captures Python implementation files. revision is best-effort Git metadata. At execution, the configured image tag is resolved to an immutable image ID used by every container. Python, installed dependency versions and lockfile digest are recorded. Comparisons require matching recorded environments, but do not certify identical host kernels or hardware.

## Gate policy

The original nine checks remain: controller verified; public tests pass; acceptance tests pass; current workspace equals verified digest; protected files unchanged; exact patch matches recomputed diff; task/configuration provenance consistent; recorded budgets respected; final trace and verification match the report. Five additional checks require schema v2, a valid local HMAC receipt, recorded immutable environment, fresh reconstruction/test success, and externally recomputed contract grading. All fourteen must pass. Legacy evidence remains viewable but cannot satisfy the new policy.

Malformed, missing, nonfinite or inconsistent evidence never passes. Gate output is derived again when viewed or exported, so a stale gate.json cannot override changed artifacts. A report alone is insufficient. A complete run directory is needed for CLI gate; the downloadable ZIP is a review bundle, not a standalone revalidation package.

## HTTP API

| Method | Route | Purpose |
|---|---|---|
| GET | /api/config | Task catalog, environment presence checks and current-session request token; never keys |
| GET | /api/runs | Local run history |
| POST | /api/runs | Queue a validated registered task, mode, provider, model and limits |
| GET | /api/runs/{id} | Manifest, state, sanitized event display, patch and recalculated gate |
| POST | /api/runs/{id}/cancel | Set cooperative cancellation event |
| GET | /api/runs/{id}/download | Export terminal evidence for review |
| GET | /api/compare?baseline=...&candidate=... | Compare two local completed runs |

POST requires application/json and X-AgentPact-Token; requests require a loopback Host and same-origin Origin if present. No CORS is enabled. The token is a cross-site request defense, not multi-user authentication. Local software under the same user can access the service.

The UI polls every 1.5 seconds and preserves expanded event panels. It distinguishes pending, running, cancelling, cancelled, incomplete, environment error and verified. The full model internal reasoning is excluded from UI event display; raw evidence remains local and must be reviewed before sharing.

## Resource and operation limits

Console limits: 20 waiting jobs, one worker, up to 100 steps / 1800 seconds / 200000 tokens per job. JSON requests max 16 KB; task text max 32 KB. The source snapshot limits and Docker restrictions remain those of the original executor. Runs consume disk space over time; remove old completed directories manually after preserving evidence. No automatic deletion is performed.

Model requests currently timeout at 60 seconds. Container test timeout is 30 seconds plus bounded cleanup. Cancellation is cooperative and does not kill a model HTTP request in flight. Application shutdown waits for safe completion/cancellation.

One OS file lock guards each run directory across processes. Closing or crashing the process releases the lock; the lock file may remain harmlessly. CLI run/replay obtains the same lock as the server.

## Validation layers

1. Standard-library unit/integration tests exercise corrupted evidence, state transitions, configuration, HTTP restrictions and adapter behavior.
2. SDK transport tests exercise actual serialization without network calls.
3. Playwright exercises the real HTTP server and UI with an explicitly fake executor.
4. Real Docker replay validates restricted subprocess execution.
5. A separately recorded real model run validates provider tool calls and autonomous edits.

These layers are reported separately. Passing a fake-executor browser test is never reported as proof of model or Docker behavior.
