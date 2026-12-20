# mailer Handoff

## Context
- Repo currently contains the product/implementation spec: `inboxtriage-spec.md`.
- Goal: implement mailer per spec, working phase-by-phase.
- Workflow rule: after each phase is complete, clear any temp/cache data, then ask the user to commit with a recommended commit message.

## Confirmed Decisions (from Open Questions)
- `1A` Session scope (managed Ollama, one-shot): start for the command and stop when the command ends. No persistent managed instance across one-shot commands.
- `2A` External Ollama instance: treat as external/read-only. Never stop, restart, reconfigure, or “take over”.
- `3A` Memory/fit estimation: conservative estimate + prominent warning; require confirmation to proceed (no hard block by default).
- `4A` Other local runtimes: Ollama-only in v1, but design a small internal `LocalModelRuntime` interface (start/stop/health/models/pull) to allow future adapters (e.g., llama.cpp server, LM Studio).

Spec defaults already aligned: IMAP first (then Gmail, Graph), folder fallback acceptable, headers-only default, default taxonomy/archive policy, BYO OAuth with IMAP app-password easy path, `mailer` name placeholder.

## Phase Plan

### Phase 1 — Foundation (in progress)
**Scope**
- Add `.gitignore` (Python, venv, caches, local state, secrets, temp).
- Create Python package scaffold (`src/mailer`), `pyproject.toml`, minimal CLI entrypoint.
- Add minimal `README.md` with dev/run notes.
- Establish baseline project layout for core/provider/llm/cli/tests.

**Exit criteria**
- `python -m mailer --help` (or equivalent) runs locally.
- No temp/cache files left behind.

### Phase 2 — Core Domain & Contracts
**Scope**
- Domain models (Message, Classification, Run, Decision, etc.).
- Provider interface contract + capability model (per spec sections 4-6).
- Config loading/validation (XDG paths, secrets boundaries) and SQLite state store schema/migrations.
- Shared provider contract test harness scaffolding.

**Exit criteria**
- Unit tests for config/state/models pass.
- No provider-specific imports in core.

### Phase 3 — IMAP Adapter + Auth
**Scope**
- IMAP adapter (read/search/fetch/move/copy/fallbacks) preserving unread state.
- Keyring + secret handling; IMAP app-password auth path.
- `doctor` checks for IMAP connectivity/auth.

**Exit criteria**
- Contract tests pass for IMAP adapter (with fake/mail test harness where possible).

### Phase 4 — Classification Pipeline & LLM (External)
**Scope**
- Two-phase run engine (classify then review/apply), idempotency, checkpoints, dry-run.
- Sender cache, safety overrides, prompt/JSON parsing/validation.
- LLM adapter interface + OpenAI-compatible + external Ollama providers.
- `classify`, `report`, `explain`, `review` commands.

**Exit criteria**
- End-to-end dry run on fixture inbox; no mutating calls in dry-run.

### Phase 5 — Managed Ollama Runtime
**Scope**
- `LocalModelRuntime` interface + Ollama implementation.
- Managed session lifecycle (ephemeral port, localhost bind, lockfile, cleanup on exit/signals/crash recovery).
- Model confirmation/pull flow and conservative memory-fit warning (1A/2A/3A).
- CLI flags: `--use-local-model`, `--llm-model`, `--ollama-path`, `--keep-model-loaded`.

**Exit criteria**
- Lifecycle/cleanup tests pass; no external instance touched; no session settings persisted.

### Phase 6 — CLI UX, Apply/Undo, TUI & Wizard
**Scope**
- `init` wizard, `apply`, `undo`, `doctor` full behavior.
- TUI/non-TTY/--json/--plain modes, progress, accessibility.
- Safety confirmations and audit logging (no secrets/content).

**Exit criteria**
- Acceptance criteria for UX/safety flows met on fixtures.

### Phase 7 — Gmail/Graph Adapters
**Scope**
- Gmail adapter (OAuth, labels/archive) then Graph adapter.
- Provider-specific contract tests.

**Exit criteria**
- Contract suite passes for added adapters.

### Phase 8 — Hardening, Packaging, Release
**Scope**
- Full test coverage per spec, packaging/install verification, docs polish.
- Performance pass for sender-cache/materialized LLM-call reduction.

**Exit criteria**
- Spec acceptance criteria pass.

## Current Status
- Phase 1 complete: scaffold, CLI smoke test, `.gitignore`, `handoff.md`.
- Phase 2 complete: core models/contracts/config validation, SQLite schema/init, runtime/LLM interfaces, baseline tests passing.
- Phase 3 complete (baseline): IMAP adapter (PEEK fetch/UIDVALIDITY/capability capture/MOVE fallback scaffold), secret resolution (env/keyring), `doctor`/`init` CLI wiring, fake IMAP tests.
- Phase 4 baseline present: classify/report/explain fixture-mode flow, mock/OpenAI-compatible classifiers, safety overrides, sender cache/idempotency basics, tests.
- Phase 5 baseline implemented: `LocalModelRuntime` + Ollama runtime (ephemeral localhost port, lockfile/start-time identity, stale-lock cleanup, stop-on-exit session), CLI `--use-local-model/--llm-model/--ollama-path/--keep-model-loaded`, memory-fit warning (warn-only), external Ollama treated as read-only.
- Phase 6 in progress (improving): `init` wizard baseline (interactive/non-interactive), `apply`/`undo` commands with confirmation guard + idempotent run resume, IMAP reverse-action scaffold, provider-backed classify fetch path, `report`/`review`/`rules`/`accounts`/`config`/`version` CLI commands, phase tests.
- Verification: `$env:PYTHONPATH="src"; python -m pytest -q` passes (24 tests). Temp/cache cleaned.

## Next Actions
1. Commit Phase 6 checkpoint (recommended message below).
2. Finish remaining Phase 6 gaps: richer doctor/apply summaries, TUI/progress/plain-mode polish, safer IMAP undo UID/location mapping, better interactive UX/error handling.
3. After each phase: run verification, clear temp/cache, ask user to commit.
