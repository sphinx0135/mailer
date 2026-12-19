# InboxTriage: Implementation Specification

**Status:** Consolidated v1 spec (merges drafts v1 to v5)
**Audience:** The implementing model or developer. This document describes behavior and requirements only. It contains no code by design.
**Placeholder name:** `inboxtriage` (command and project name, to be replaced)

**How to read this document:**
- Items marked **[Default]** are decisions made on the user's behalf that they have not yet explicitly confirmed. Implement them as written; they are listed again in the Open Questions appendix.
- "Must" and "never" are hard requirements. "Should" is a strong preference. "May" is optional.

---

## 1. Overview

InboxTriage is an installable, cross-platform command-line tool that processes large backlogs of unread email. It classifies each message into a fixed category set using any OpenAI-compatible LLM endpoint (local or external), tags each message, and archives only low-value categories. It works with any email platform for which an adapter exists.

### 1.1 Core Capabilities

- **Provider-agnostic mail access:** a provider abstraction layer with adapters for Generic IMAP, Gmail API, and Microsoft Graph.
- **Provider-agnostic LLM access:** any OpenAI-compatible chat completions endpoint (Ollama, llama.cpp, LM Studio, OpenRouter, Groq, Gemini, OpenAI, and others), switched by configuration only.
- **Managed local Ollama:** an optional, session-scoped Ollama instance the tool can start and stop itself.
- **Checkpointed state:** a SQLite database tracks every message so runs can be interrupted and resumed safely.
- **Sender-level rule caching:** repetitive bulk senders are classified once, eliminating redundant LLM calls.
- **Safe, non-destructive actions:** the tool tags and archives. It never deletes.
- **Two-phase operation:** a classify phase that changes nothing in the mailbox, and a separate, explicitly confirmed apply phase.
- **Polished CLI:** guided setup wizard, live dashboard, formatted reports, ASCII art identity, and full scriptability.

### 1.2 Goals

- Classify thousands of messages into a closed category set on any supported platform.
- Tag every classified message, and archive or move only low-value categories.
- Run unattended, survive interruption at any point, and resume without reprocessing or losing messages.
- Let users switch mail provider or LLM provider through configuration alone.
- Be distributable as a normal installable CLI with a first-run experience a non-expert can complete.

### 1.3 Non-Goals

- The tool never deletes, trashes, marks as read, forwards, replies to, or sends mail.
- No graphical or web UI, no background daemon or scheduler in v1, no attachment parsing.
- No simultaneous multi-account runs in v1, though the data model must not prevent it later (see Section 9).
- No telemetry of any kind.

---

## 2. Architecture

### 2.1 Layers

Three layers with strict boundaries:

1. **Core:** classifier, sender cache, safety overrides, state store, rate limiter, CLI, terminal UI. Contains no provider-specific logic or imports.
2. **Provider interface:** a small behavioral contract (Section 4) that core calls.
3. **Adapters:** one per mail platform, translating the contract into that platform's API or protocol.

The LLM client is a separate, equally neutral component. It receives only the normalized message record and never any provider-specific data.

### 2.2 Two-Phase Operation

1. **Classify phase:** fetch message summaries, consult the sender cache, call the LLM where needed, and write proposed decisions to the database. This phase makes **no mailbox changes**.
2. **Apply phase:** read pending decisions from the database and mutate the mailbox in bulk.

The database is the handoff between phases. This makes dry-run the natural default, keeps LLM cost separate from mailbox mutation, and lets a failed apply retry without re-calling the LLM.

### 2.3 Module Breakdown

The implementation should be split into independently testable modules: configuration, provider interface and adapters, LLM client, classifier, sender cache, state store, applier, rate limiter, Ollama session manager, terminal UI, and CLI. A single installed command is the only entry point.

---

## 3. Distribution and Packaging

- **Package:** a standard Python package with a console entry point, installable via `pipx` or `uv tool install`.
- **Dependency extras:** the base install covers core and IMAP. Gmail and Microsoft Graph dependencies are opt-in extras so users do not install SDKs they do not use.
- **Python version:** state a minimum supported version and test against it in CI.
- **Working directory independence:** the tool must run correctly from any working directory.
- **Later options (not v1):** standalone binaries, a Docker image, a Homebrew formula. Path and config handling must stay compatible with these.
- **No telemetry, and no update-check network calls by default.** An explicit `--check-update` flag may exist.
- **Repository hygiene:** ship a committed example config, and a `.gitignore` covering all config files, tokens, credentials, and the state database. A `tests/` folder is required.

### 3.1 Where Things Live

Use each platform's standard directories:

- **Config:** the user config directory.
- **State (database, logs):** the user data/state directory.
- **Secrets and tokens:** the OS keyring where available (Keychain, Credential Manager, Secret Service). Fall back to a file with restrictive permissions and a visible warning.
- Every location is overridable by environment variable or flag, and `doctor` prints the paths in use.
- `.env` support remains for development and containers. The primary config is a proper config file produced by the setup wizard.

### 3.2 OAuth Credentials Strategy

- Google classifies the mail modify scope as restricted. A publicly distributed app using it requires verification and a security assessment, which is costly and slow.
- **[Default]** For v1, use **bring-your-own credentials**: each user creates their own OAuth client in their own Google or Microsoft project. The tool ships a step-by-step guided setup, and the wizard validates the files the user provides.
- IMAP with an app password needs none of this and is the easiest path for new users. The README must say so.
- Revisit shipping a verified OAuth app only if the project goes public at scale.

---

## 4. Provider Interface Contract

Each adapter must implement the following operations. The contract describes behavior only.

- **Authenticate:** acquire and refresh credentials, with a clear actionable error when re-consent is needed.
- **List targets:** return stable identifiers for messages matching a provider-neutral filter (default: unread in the inbox), with paging and a per-run cap.
- **Fetch summaries:** for a batch of identifiers, return a normalized record (below).
- **Ensure tag destinations:** create any missing tag, label, category, or folder destinations for the configured categories, without creating duplicates.
- **Apply action:** for a batch of messages, apply a normalized action (tag, optionally archive).
- **Reverse action:** the inverse of apply, used by undo.
- **Declare capabilities:** a self-description so core adapts rather than assumes (Section 5).

### 4.1 Normalized Message Record

Provider, account ID, native message ID, thread ID if available, sender address and display name, subject, date, unsubscribe and list headers if present, an optional short preview, and normalized flags: unread, starred/flagged, important (if the platform has the concept).

### 4.2 Read-Only Rule

Fetching and classifying must **never change any message's read/unread state or any other flag**, on every adapter. This is a testable requirement.

---

## 5. Capability Model

Each adapter declares its capabilities and core degrades gracefully.

| Capability | Gmail API | IMAP | Microsoft Graph |
|---|---|---|---|
| Multiple tags per message | Labels | Keywords only, server-dependent | Categories |
| Tag without moving | Yes | Keywords only, if supported | Yes |
| Archive semantics | Remove INBOX label | Move to archive folder | Move to Archive folder |
| Server-provided preview | Snippet | No | Body preview |
| Importance flag | Yes | No | Yes |
| Batch mutation | Yes, large | Per-UID sets | Limited batch size |
| Stable message IDs | Yes | UID, valid only per UIDVALIDITY | Yes |

### 5.1 Tagging Strategy and Fallback Order

1. Native tag, label, or category if supported.
2. IMAP keyword flags if the server advertises support.
3. Otherwise **folder-based filing:** move the message into an `AI/<Category>` folder.

When an account can only file by folder, categories that are "tag only, leave in inbox" (Needs-Action, Personal, Unknown, Finance, Travel) become **record-only no-ops** so they stay in the inbox untouched. Only archive-eligible categories are moved. The report must state clearly which tagging mode the account is in.

### 5.2 Supported Providers and Ship Order

**[Default]** Ship in this order:

1. **Generic IMAP:** the universal baseline (Fastmail, iCloud, Yahoo, Proton Bridge, self-hosted, and Gmail or Outlook as a fallback).
2. **Gmail API:** native, because its label model and batch API are far better than its IMAP.
3. **Microsoft Graph:** native (Outlook.com and Microsoft 365), because Microsoft has been retiring basic-auth IMAP for many accounts. Verify current status at implementation time.

Further adapters (for example JMAP) must be addable without touching core.

---

## 6. Provider-Specific Requirements

### 6.1 Generic IMAP

- **Non-marking fetches:** use the peek form for every fetch so read state is preserved. A test must prove unread status is unchanged.
- **Identity:** a message is identified by folder, UID, and the folder's UIDVALIDITY. If UIDVALIDITY changes, all stored identifiers for that folder are invalid. The adapter must detect this and fall back to matching on the Message-ID header rather than silently acting on the wrong messages.
- **Moves change the UID:** after a move, record the new location so undo can find the message. Prefer the atomic MOVE extension. If absent, use copy, flag deleted, then expunge **only that specific UID**, never the whole folder.
- **Preview:** IMAP has no snippet. Optionally fetch the first N bytes of the text part (peek), capped and truncated. **[Default]** headers only; body excerpt is opt-in and configurable.
- **Capability discovery:** read the server capability list at connect time and select behavior from it. Discover inbox and archive folders via special-use attributes where possible, with manual override.
- **Connection handling:** reconnect after idle timeouts, and respect per-provider connection and bandwidth limits.

### 6.2 Gmail API

- **Scope:** the single `gmail.modify` scope. It covers labeling and archiving but cannot permanently delete. Never request broader scopes.
- **Fetching:** metadata only (From, Subject, Date, List-Unsubscribe, List-Id, Precedence) plus Gmail's snippet. No full bodies in v1.
- **Batching:** batch fetches, and batch label modification of up to 1,000 IDs per call during apply.
- **Labels:** on startup, list existing labels and create any missing `AI/<Category>` labels. Cache the name-to-ID map. Never create duplicates.
- **Archive:** removing the INBOX label. Never remove the UNREAD label.
- **Token handling:** first-run browser consent, silent refresh afterward. If the refresh token is revoked or expired, discard it and re-prompt with a clear message.
- **Rate limits:** treat Gmail rate-limit and quota errors with the same backoff policy as the LLM, with jitter.

### 6.3 Microsoft Graph

- Request the minimum mail read/write permissions only, preferring delegated over application permissions.
- Handle throttling responses and honor retry hints.
- Respect its smaller batch limits.
- Use categories for tagging and the Archive folder for archiving.

---

## 7. Authentication

- **OAuth** for Gmail and Microsoft: first-run browser consent, silent refresh afterward.
- **IMAP:** username plus app-specific password, or OAuth (XOAUTH2) where the provider requires it. State clearly in docs that many providers now require app passwords or OAuth and plain account passwords will fail.
- Credentials are stored outside the code, never logged, never committed, and kept with restrictive file permissions or in the OS keyring.
- Revoked or expired credentials produce a clear, actionable message, not a stack trace.

---

## 8. Configuration

All settings come from a config file (primary) or environment variables (override), validated at startup with fail-fast, human-readable messages. Defaults must be documented.

- **Provider selection:** provider type and account identifier.
- **Per-provider settings:** IMAP host, port, security mode, inbox and archive folder names; credential locations for OAuth providers.
- **Filter:** provider-neutral target definition (default: unread in inbox) and max messages per run.
- **LLM:** base URL, API key (optional for local), model name, request timeout, max retries, temperature (default 0), messages per LLM call.
- **Behavior:** confidence threshold for taking action, minimum message count before a sender is cached as a bulk sender, tag prefix (default `AI`), which categories auto-archive.
- **Exclusions:** senders or labels that must never be sent to an external LLM provider.
- **Rate limiting:** requests-per-minute caps for both the LLM and the mail provider, plus backoff base and maximum delays.

Persistent config must **never** contain managed-Ollama runtime values (Section 13).

---

## 9. Categories, Safety Overrides, and Sender Cache

### 9.1 Category Taxonomy

A fixed, closed set. The model must choose from it. Anything else is coerced to Unknown. All entries are configurable, but these defaults are the shipped behavior.

| Category | Meaning | Auto-archive |
|---|---|---|
| Needs-Action | Requires a reply or task from the user | Never |
| Personal | Real people writing directly to the user | Never |
| Finance | Bills, statements, bank and payment alerts | No |
| Travel | Itineraries, bookings | No |
| Receipts | Purchase confirmations, invoices | Yes |
| Notifications | App, service, and system alerts | Yes |
| Newsletters | Subscribed content | Yes |
| Promotions | Marketing and sales | Yes |
| Social | Social network notifications | Yes |
| Unknown | Low confidence or unparseable | Never |

**[Default]** Finance and Travel stay in the inbox but are labeled.

### 9.2 Safety Overrides (hard rules)

Applied after the model's answer, and also on cache hits:

- A starred, flagged, or important message is never archived or moved.
- Confidence below the threshold becomes Unknown: tagged where supported, but left in the inbox.
- Needs-Action, Personal, and Unknown are never archived or moved, regardless of configuration.
- Never remove or alter the unread state.
- If a platform has no importance flag, that protection is unavailable and the report must say so.

### 9.3 Sender-Level Rule Cache

Cache conservatively, because a wrong entry silently misfiles many messages.

- **Key:** the full sender address, scoped to provider plus account ID. Domain-level rules are out of scope for v1.
- **Eligibility:** only bulk categories (Newsletters, Promotions, Social, Notifications, Receipts), **and** the sender shows bulk signals (List-Unsubscribe or List-Id header, or at least N messages in the run, all classified consistently).
- **Never cache:** Personal, Needs-Action, Finance, Unknown. These are always evaluated per message.
- **Stored fields:** sender, category, confidence, evidence count, source (llm or manual), created and updated timestamps.
- **Manual override:** a user-defined rule takes precedence over everything and is never overwritten by the LLM.
- **Cache hit:** skip the LLM, assign the cached category, still apply the safety overrides.
- **Management:** CLI commands to list, add, and delete rules.

### 9.4 Account Scoping

Every cache rule, message record, and run is keyed by provider plus account ID. The same sender may be classified differently on different accounts, and multi-account support becomes a later extension rather than a rewrite.

---

## 10. LLM Interaction

- **Protocol:** OpenAI-compatible chat completions only.
- **Batching:** several messages per request, configurable, each with a stable per-message identifier.
- **Input:** only the normalized record (sender, subject, date, list headers, optional preview), with each field length-capped.
- **Output contract:** structured JSON giving, per message, a category from the closed set, a confidence from 0 to 1, and an optional short reason. Prefer JSON mode or structured output where supported. The parser must tolerate surrounding prose and code fences, because some local models do not follow strict output formats.
- **Validation:** reject and retry on malformed JSON, missing IDs, or invalid categories. After the retry budget, mark those messages Unknown rather than crashing.
- **Prompt injection defense:** the prompt must state that email content is untrusted data. The model has no tools and no ability to act. Its output is only ever a category label validated against the enum, so an injected instruction cannot cause harm beyond a wrong label.
- **Retries:** exponential backoff with jitter on 429 and 5xx responses, honoring `Retry-After` when present. Fail fast on authentication errors with a clear message.
- **Determinism:** temperature 0 by default. The model name is recorded against every decision.
- **Rate limiting:** configurable requests-per-minute cap.

---

## 11. State Store (SQLite)

Tables are described below. The implementer chooses exact types.

- **accounts:** configured accounts, provider, detected capabilities.
- **messages:** composite primary key of provider, account ID, and native identifier. Fields: thread ID, sender, subject, date, status (pending, classified, applied, error, skipped), category, confidence, source (cache, llm, manual, override), intended action (tag only, or tag and archive), model used, error text, timestamps. Nullable IMAP folder and UIDVALIDITY columns, and the message's current location after any move.
- **sender_rules:** as in Section 9.3, account-scoped.
- **runs:** run ID, provider, account, start and end times, mode, counts by outcome, and a config snapshot that **excludes** managed-Ollama runtime settings (see Section 13).
- **actions_log:** per message, the exact before-and-after location and tags. Required for undo across tags, labels, and folder moves.
- **schema_version:** supports future migrations.

Requirements:
- Status transitions are committed per batch, so a crash loses at most one batch.
- Every operation is idempotent. Re-running never double-processes or double-labels.
- Use write-ahead logging mode.

---

## 12. Command-Line Interface

### 12.1 Command Surface

The bare command shows the banner, a short status, and a command menu. Commands:

- **init:** the guided setup wizard (Section 14).
- **doctor:** connects to the configured account and prints detected capabilities, the tagging mode that will be used (native tags, keywords, or folders), discovered folder names, LLM reachability, Ollama status, resolved file paths, and warnings. Run before first classify.
- **classify:** dry-run by default. Processes messages into the database and prints a summary. Resumes interrupted runs by default.
- **report:** category breakdown, top senders per category, would-be archive count, Unknown count, tagging mode, and a sample of low-confidence decisions.
- **apply:** executes pending decisions in the mailbox. Resumes by default (Section 12.2).
- **undo:** reverses a given run using the actions log, restoring original location and tags.
- **rules:** list, add, and delete sender rules, with filtering.
- **accounts:** list configured accounts and capabilities.
- **config:** show, edit, and print config path.
- **version.**

Common options: limit, verbose logging, and an option to reclassify messages previously marked Unknown or error.

### 12.2 Apply Safeguards

- **Dry-run is the default** for anything touching the mailbox. Nothing changes unless the user explicitly runs apply.
- Apply shows a confirmation screen with exact counts per action, the tagging mode, and the account, then requires the user to **type a confirmation word**, not just press Enter.
- A deliberately named non-interactive flag is the only way to skip confirmation.
- A final summary prints the run ID and the exact undo command.

### 12.3 Exit Codes

Distinct codes for success, partial success, and fatal configuration error.

### 12.4 Interrupt Handling

Ctrl-C finishes the current batch, commits, and prints a resume hint. A single message failing must never abort a run.

---

## 13. Managed Ollama Sessions

### 13.1 Principle

When Ollama is installed, the tool can start, configure, and stop a **session-scoped Ollama instance**. The tool only ever stops what it started, and nothing about the managed instance leaks outside the session: no persistent config changes, no changes to the user's existing Ollama setup, and no process left behind.

### 13.2 Definitions

- **Session:** the lifetime of one tool process (a single command, or the interactive shell). It ends on normal exit, Ctrl-C, terminal close, or termination signal.
- **Managed instance:** an Ollama server process launched by this tool in this session.
- **External instance:** an Ollama server already running before the session (desktop app, system service, another terminal). Treated as read-only infrastructure.

### 13.3 Detection

At startup, `doctor` and the wizard detect: whether an Ollama binary is installed (PATH plus standard per-OS locations) and its version; whether a server is already responding and where; which models are locally available. If Ollama is not installed, the feature is **hidden entirely** rather than shown disabled, and `doctor` mentions it as an optional extra with install instructions.

### 13.4 The Toggle

- A single on/off control, available as a flag on one-shot commands, a command in the interactive shell, and a hotkey on the live dashboard.
- **Default state at every launch is off.** The toggle state is never persisted.
- **Turning on:** start the server, wait for a health check with a timeout, optionally preload the selected model, then point the LLM client at the managed instance for this session only.
- **Turning off:** drain in-flight requests, unload models, stop the server, revert the LLM client to the configured endpoint.
- **If an external instance is already running:** say so and offer three choices: use it as-is with no lifecycle control (default), start a separate managed instance on a different port, or cancel. The tool never takes over or kills an external instance.

### 13.5 Session-Scoped Settings

- **Settable:** model, context length, keep-alive duration, parallel request count, max loaded models, GPU/CPU preference, models directory.
- **Mechanism:** applied only to the child process environment and per-request options. The tool must never modify the user's shell environment, system service configuration, Ollama's own config, or the tool's persistent config.
- **Never written to disk:** none of these values may appear in the config file, the state database, run config snapshots, or logs. The run record notes only that a managed instance was used, plus model name and Ollama version.
- **Display:** a status view shows current session settings, labeled session-only.
- **Reset:** settings vanish at session end, and an in-session reset command restores defaults.

### 13.6 Networking and Isolation

- The managed instance binds to **localhost only** on a **free ephemeral port**, never the default port.
- The tool never sets a network-wide bind address.
- The data-egress notice treats managed Ollama as local with no external transmission.

### 13.7 Ownership and Shutdown Guarantees

**Ownership tracking:** record the child's identity (PID plus process start time, so a recycled PID is never mistaken for it) in memory and in a small session lockfile in the temp or state directory. The lockfile is removed at clean exit.

**Shutdown must run on all of:**
- Normal command completion or shell exit.
- Ctrl-C (finish batch, commit, then stop Ollama).
- Termination and hangup signals, including terminal window close.
- Uncaught exceptions and fatal errors.
- Windows console close, logoff, and shutdown events.

**Shutdown sequence:** stop accepting new requests, wait briefly for in-flight work, request model unload, send graceful terminate, wait a bounded time, force-kill if still alive, confirm the port is released, print a one-line confirmation.

**Hard-kill protection (defense in depth):**
- Launch the server so the OS ties its lifetime to the parent where supported (job object on Windows, parent-death signaling or process groups on Linux, process groups on macOS).
- On every startup, check for a stale session lockfile. If its owner is dead and the recorded server process is still alive with a **matching start time**, stop it and report what was cleaned up. Never act on a process whose identity does not match.

**Documented platform wrinkle:** the Ollama desktop app (macOS, Windows) and the systemd service (Linux) may auto-restart a server. This is why the tool refuses to manage external instances and launches its own separate process.

### 13.8 Models and Resources

- **Never pull models automatically.** If the selected model is absent, show its approximate download size and require explicit confirmation. State that pulled models persist in Ollama's normal storage, since only the server and settings are session-scoped.
- Check disk space before offering a pull.
- Warn if the model plus context size likely exceeds available memory, using a conservative estimate. **[Default]** warn, do not refuse.
- Local mode defaults to lower request parallelism.

### 13.9 Interaction with Classify Runs

- If the managed instance is toggled off or crashes mid-run, classification **pauses**, not fails. The dashboard shows the state, in-flight messages return to pending, and the user can restart it or switch endpoints.
- A bounded number of automatic restarts occur before pausing and asking.
- Model names remain recorded per decision, so mixed-model runs stay auditable.

### 13.10 Logging and Concurrency

- The managed server's output goes to a session-temporary log, deleted at clean exit, kept only if the server failed to start (with the path shown). Server verbose logging stays off, so no prompts or message content are ever recorded.
- The tool never reads or writes Ollama's own history or configuration.
- **[Default]** Each session that enables managed mode owns its own instance on its own port. Two sessions never share or stop each other's instance. `doctor` warns if memory is likely insufficient for two loaded models.
- **[Default]** For one-shot commands, Ollama stops when the command ends. The interactive shell is the way to keep an instance across several commands within a session.
- **[Default]** Design the lifecycle manager behind a generic local-runtime interface so `llama.cpp` server or LM Studio could be added later. Only Ollama ships in v1.

---

## 14. First-Run Experience (`init` Wizard)

Runs automatically when no config exists:

1. Show the banner and explain in two sentences what the tool does and does not do (it never deletes or sends).
2. Choose a mail provider, with credential setup instructions specific to that choice.
3. Choose an LLM: local endpoint, managed Ollama (if installed), or a named external provider. External choices show the data-leaves-your-machine notice.
4. Run `doctor` automatically and show results.
5. Offer a small dry-run classification (for example 50 messages) so the user sees results before committing to anything larger.

The wizard is skippable and re-runnable, each step is drivable by flags for non-interactive setup, and aborting midway never leaves a half-written config.

---

## 15. Terminal UX

### 15.1 Visual Identity

- A branded ASCII-art banner on interactive entry points (`init`, the bare command, `--version`), with a compact variant for narrow terminals.
- Consistent status marks for success, warning, failure, and in-progress, each with a plain-text equivalent.
- Color used semantically (green safe, yellow caution, red destructive or error), never as the only signal.
- **[Default]** Distinctive retro-terminal aesthetic for the banner and dashboard, while remaining clean and legible.

### 15.2 Screens

- **Doctor:** checklist of provider connection, capabilities, tagging mode, folder names, LLM reachability, Ollama status, each with pass, warn, or fail.
- **Classify dashboard:** a single in-place updating view with overall progress bar, processed and total counts, cache hits versus LLM calls, error count, throughput, estimated time remaining, a running category tally as horizontal bars, and the current rate-limit or backoff state so a pause never looks like a hang. It also shows the Ollama status line (`managed · running · model · port`, `external`, or `off`) and the toggle hotkey, with confirmation only when turning off during an active batch.
- **Report:** formatted tables for category breakdown, top senders, would-be archives, Unknown count, and low-confidence sample, with bar charts for proportions.
- **Apply:** the confirmation screen described in Section 12.2, then a final summary.
- **Rules:** tabular list with filtering.

Layout reference, for orientation only:

```
 ┌─ inboxtriage ─ classify ─ user@example.com ─ imap ─────────────┐
 │ Progress  [██████████░░░░░░░░░░]  2,140 / 5,000   ETA 06:12    │
 │ Cache hits 1,310   LLM calls 84   Errors 3   14.2 msg/s        │
 │                                                                │
 │ Newsletters   ████████████████░░░░  812                        │
 │ Promotions    ███████████░░░░░░░░░  540                        │
 │ Notifications ████████░░░░░░░░░░░░  388                        │
 │ Unknown       ██░░░░░░░░░░░░░░░░░░  61                         │
 │                                                                │
 │ Ollama: managed · running · llama3 · :51234   [o] toggle       │
 │ Status: backing off 4s (LLM rate limit)       Ctrl-C to pause  │
 └────────────────────────────────────────────────────────────────┘
```

### 15.3 Terminal Compatibility and Scriptability

- **TTY detection:** rich output only when attached to a terminal. When piped or in CI, fall back to plain line-oriented logs with no banner or animation.
- **Flags:** `--plain`, `--no-color`, `--quiet`, `--verbose`, and `--json` for machine-readable output on report, doctor, and run summaries. Respect the `NO_COLOR` convention.
- **Character fallback:** an ASCII-only mode, auto-selected when the locale lacks Unicode support.
- **Width:** minimum supported width of 80 columns, adapting to wider or narrower terminals and mid-run resizing.
- **Platforms:** Windows, macOS, and Linux terminals are all first-class.
- **Help:** every command has examples in its help text, a top-level overview exists, and shell completion is available for common shells.
- **Accessibility:** all information conveyed by color, symbols, or bars must also be present as text or numbers.
- Managed Ollama works in plain, JSON, and non-TTY modes, with lifecycle events emitted as plain log lines or structured events.

---

## 16. Reliability, Observability, Security, Privacy

### 16.1 Reliability

- Graceful shutdown as in Section 12.4.
- Progress output showing processed, total, cache hits, LLM calls, errors, and estimated time remaining.
- Rotating log file containing no message content and no secrets.
- Mail provider rate limits and disconnects use the same backoff policy as the LLM.

### 16.2 Security and Privacy

- Secrets live only in the keyring or restricted-permission files, never logged or committed.
- Plaintext secret storage requires an explicit, visible warning.
- When an external LLM provider is configured, show a startup notice stating plainly which fields leave the machine (sender, subject, optional preview). The README documents this too.
- Honor the exclusion list from Section 8 so selected senders or labels are never sent to external providers.
- Message content and model responses are never written to logs.

---

## 17. Testing Requirements

### 17.1 Core

- Unit tests for category validation, safety overrides, cache eligibility, tolerant JSON parsing, and state transitions.
- Fake in-memory adapters and mocked LLM clients.
- Crash-resume after simulated interruption at arbitrary points, rate-limit backoff, and malformed model output.
- Dry-run proven to make zero mutating calls to the mail provider.
- An end-to-end dry run against a small fixture set with no network.

### 17.2 Provider Adapters

- A shared **provider contract test suite** every adapter must pass.
- IMAP-specific: unread status preserved after fetch, UIDVALIDITY change detection, move then undo, missing-MOVE fallback, and never expunging beyond the target UID.

### 17.3 Managed Ollama

- Fake Ollama server and fake process launcher for all lifecycle tests.
- Shutdown tests for each trigger (normal exit, Ctrl-C, termination signal, simulated terminal close, uncaught exception): the fake server is stopped and the lockfile removed every time.
- Stale-lockfile recovery, including the PID-reuse case where an identity mismatch must prevent any kill.
- Proof that an external instance is never signaled, stopped, or reconfigured.
- Proof that no managed-Ollama setting appears in config, database, run snapshots, or logs after a session.
- Port selection: never the default port, always localhost.
- Mid-run server death: classify pauses and resumes without losing or duplicating messages.
- Ollama not installed: feature absent, nothing errors.

### 17.4 Terminal and Packaging

- Snapshot tests of rendered screens at several widths, in color, no-color, and ASCII-only modes.
- Non-TTY runs emit no control characters or banner, and `--json` output is valid and stable.
- Wizard tests driven by scripted input, including aborting midway.
- Packaging test: install in a clean environment, run `doctor` against a fake adapter, confirm no files are written outside the standard directories.

---

## 18. Acceptance Criteria

**Correctness and safety**
1. Interrupted at any point and restarted, no message is processed twice and none is lost.
2. Fetching and classifying never change any message's read/unread state, on every adapter.
3. No starred, flagged, important, Personal, Needs-Action, or Unknown message is ever archived or moved.
4. Dry-run makes zero mutating calls to the mail provider.
5. Undo restores every moved or archived message from a run to its original location with its original tags.

**Architecture and efficiency**
6. Core contains no provider-specific imports. Adding an adapter requires no core changes.
7. A repetitive 5,000-message inbox makes materially fewer LLM calls than messages.
8. Switching mail provider or LLM requires only configuration changes.

**Managed Ollama**
9. After any session ends by any means the tool can handle, no process it started remains running.
10. After a hard kill, the next launch cleans up the orphan without touching any process it did not start.
11. An already-running Ollama is never stopped, restarted, or reconfigured.
12. No managed-Ollama setting survives the session anywhere on disk. The next session starts with the toggle off and default settings.
13. The managed server is reachable only from the local machine.
14. No model is downloaded without explicit, informed confirmation.
15. A managed server crash mid-run pauses classification and loses no work.

**Distribution and UX**
16. A new user can go from install to a completed 50-message dry run using only the wizard and printed instructions.
17. All output is readable and correct with color disabled and in a non-Unicode terminal.
18. Piped or redirected output is clean, parseable text with no escape sequences.
19. The tool runs correctly from any working directory and never stores secrets in plaintext without an explicit warning.
20. Apply cannot be triggered by accident: it always requires typed confirmation, except via the deliberately named non-interactive flag.

---

## 19. Out of Scope for v1

Body-content classification by default, domain-level rules, scheduled or daemon runs, a graphical review UI, learning from the user's manual relabeling, simultaneous multi-account runs, standalone binaries, Docker image, Homebrew formula, and other local runtimes beyond Ollama.

---

## Appendix A: Open Questions

These have **[Default]** answers baked into the spec above. Confirm or overrule before implementation.

1. **First provider to build and test against:** Spec ships IMAP first, then Gmail, then Graph. If your own account is Gmail, building the Gmail adapter first is reasonable as long as the abstraction is respected.
2. **Folder fallback:** is moving archive-eligible mail into `AI/<Category>` folders acceptable on platforms that cannot tag?
3. **Preview text:** is headers-only enough for IMAP accounts, or should a short body excerpt be fetched (better accuracy, less privacy)?
4. **Category list and archive policy:** is the default taxonomy right for your inbox?
5. **BYO OAuth credentials for v1:** comfortable with users registering their own Google or Microsoft app, with IMAP app-password as the easy path?
6. **Audience:** just you and technical friends, or a public open-source release? This changes how much polish the wizard and docs need.
7. **Name:** command and project name, or keep the `inboxtriage` placeholder?
8. **Ollama one-shot behavior:** stop when the command ends (default), or lean on the interactive shell?
9. **External Ollama default:** use as-is with no control (default), or also offer a takeover option with a warning?
10. **Memory estimation:** warn only (default), or refuse to load models that seem too large?
