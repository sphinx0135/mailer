# Mailer v1.0.1

**Mailer** is a command-line tool that triages a large inbox. It classifies your mail, shows you a plan you can review, and changes your mailbox only after you explicitly confirm.

> **Status:** v1.0.1. IMAP is the most complete path. Gmail and Microsoft Graph are included but have **not yet been validated against live accounts**. Try it on a test account or a small slice of mail first.
>
> **Documentation:** [README.md](README.md) for the overview, [GUIDE.md](GUIDE.md) for a step-by-step walkthrough.

## What's new in 1.0.1

- **Gmail login accepts file selection and pasted paths.** `/login` (and `mailer login`) now accepts `browse` (or `pick`) at the OAuth credentials prompt to open a native file picker, so you can select your downloaded Google OAuth Desktop `credentials.json` without typing the path. Pasted paths are also cleaned (quoted paths and PowerShell drag/drop `& '...'` forms), and the missing-file error now explains what file is expected.
- **Chat session commands.** Added `/cls` (alias of clear-screen/session reset behavior) and `/new`. `/clear` and `/cls` clear the screen and reset the current session policy/instructions while keeping saved config and credentials. `/new` starts a fresh chat session (clears screen + policy) while keeping saved config/credentials on disk.

## Highlights

- **Review before anything changes.** Classifying never touches your mailbox. You review the plan, then apply it with a typed confirmation.
- **Undo.** Every applied action is recorded locally, so a run can be inspected and reversed.
- **Protected mail stays put.** Starred or important messages, and anything categorized Personal, Needs-Action or Unknown, are never archived, moved or trashed. This is enforced when the plan is built and again at the provider, so stale or manually edited plans cannot bypass it.
- **Full-screen chat workspace.** `mailer` (or `mailer chat`) opens a scrollable workspace with a persistent composer, live step guidance, masked API-key entry, and a status footer. `--plain`, `--no-color`, non-interactive terminals, and a missing full-screen UI library fall back to a line-based REPL.
- **Works with your choice of AI.** Use a mock classifier, any OpenAI-compatible endpoint, or a local Ollama model. The model only classifies. It never writes replies or sends mail.
- **Local-first.** Config, state and the audit trail live on your machine. No telemetry.

## What's included

### Triage
- Classification into a fixed category set, with decisions stored locally.
- Sender-level rule cache, so repeat bulk senders don't need an AI call every time.
- Commands for classifying, reviewing, reporting, applying and undoing runs, with resumable, checkpointed processing.

### Chat workspace (`mailer chat`)
- Full-screen workspace with a scrollable conversation, persistent composer, live instruction above the composer, and a status footer. Input fields show examples where useful; API keys stay masked while typing.
- Plain fallback for `--plain`, `--no-color`, and non-TTY runs; if the full-screen UI cannot be imported, prints `Full-screen UI unavailable; using plain mode.` and runs the line-based REPL.
- `/connect` configures an OpenAI-compatible or Ollama endpoint and stores entered API keys in the OS keyring. `/login` connects a Gmail account using your own Google OAuth client. `/color [name]` changes the workspace palette for the current session.
- When the LLM endpoint is not local, a one-line notice before the first AI call states that sender, subject and optional preview text are sent to that host. `/connect` warns before sending an API key over plain `http://` to a non-local host. No new confirmation prompts were added.
- Plain text sets your triage policy; slash commands give exact control: `/classify`, `/review`, `/report`, `/apply`, `/undo <run_id>`, `/connect`, `/login`, `/color`, `/trash`, `/archive`, `/tag`, `/keep`, `/clean-trash`, `/policy`, `/clear`, `/help`, `/exit`.
- Bulk clean-up commands such as `/trash`, `/archive`, `/tag` and `/keep` with filters (`from:`, `subject:`, `newer-than:`, `older-than:`, `limit:`). Every override shows a preview of matched, protected, unchanged and eligible messages first. Moving or trashing mail requires typing `APPLY`. These steps only update the plan, and the mailbox changes only after `/apply`.
- Ctrl+C during a running `/classify` or `/apply` stops after the current batch, commits partial work, and prints the `--run-id` command to resume; pressing it again repeats the stop message without killing the operation. Ctrl+C at an input prompt cancels the prompt. Plain mode keeps its existing `KeyboardInterrupt` behavior.

### Providers
- **IMAP:** supported, including classify, review, apply and undo.
- **Gmail:** implemented with labels, batching and Trash support. Live OAuth and quota testing is pending.
- **Microsoft Graph:** implemented at a basic level. Hardening is pending.

### Local AI (Ollama)
- Optional session-scoped Ollama instance for one-shot classify runs. It starts for the command and stops when the command ends.
- An Ollama instance that was already running is treated as read-only: the tool never stops, restarts or reconfigures it.

### Windows
- `build.sh` checks Python, provider SDKs and the test suite, then builds a standalone `mailer.exe` (PyInstaller) and a per-user installer (Inno Setup). Build dependencies come from `requirements*.txt` via `pyproject.toml`; install the provider extras with `python -m pip install -e ".[gmail,graph]"` before building.

## Safety notes

- **Trash is reversible, permanent clean-up is not.** Routine triage moves mail to the provider's Trash, which you can undo. `mailer trash clean` (or `/clean-trash`) permanently empties Trash, requires typing `DELETE`, and cannot be undone.
- **Gmail permissions are broad.** To allow permanent clean-up, the Gmail connection uses the full `https://mail.google.com/` scope. You create your own Google OAuth client, so the permission is granted to your own project only.
- **Data leaves your machine only if you configure a remote AI.** With an external endpoint, sender, subject and optional preview text are sent to that provider, and Mailer prints a notice before doing so. A local Ollama model keeps everything on your computer.
- **Error output is redacted.** Known secret values and `Bearer <token>` patterns are removed from error text, control characters are stripped, and long messages are truncated.
- Never commit your OAuth credentials, tokens, or the local state database.

## Known limitations

- Gmail and Microsoft Graph have not been tested against live accounts, including real quota and rate-limit behavior.
- Graph support needs more hardening.
- The Windows installer build has not been verified on every machine.
- The `exclusions` list in the config (senders or labels never sent to external providers) is parsed but not yet enforced.
- Folder-based filing is used on accounts that cannot tag messages, and some protections (for example, the importance flag) are unavailable on providers that don't have the concept.
- Chat-mode classify does not start a managed Ollama instance. Use the `classify` command with the local model option for that.

## Verification

- Full test suite in a clean environment: **178 passed, 0 failed**.
- Windows `bash ./build.sh` succeeded, building `dist/mailer.exe` (PyInstaller one-file) and `dist/installer/mailer-Setup.exe` (Inno Setup, per-user).
- Frozen `dist/mailer.exe` starts, opens the full-screen workspace in a real Windows console, falls back to the plain REPL with `--plain`, and reports `1.0.0` (`version`, `--version`, installer metadata), matching `pyproject.toml`.
- Not verified: live Gmail/Graph accounts and quota behavior, installer execution on other machines, and interactive command responses typed inside the real-console full-screen UI (initial render verified).

## Getting started

Follow the [user GUIDE](GUIDE.md) for a step-by-step walkthrough, or see `README.md` for installation, configuration and command reference. Start with a dry run on a small number of messages, read the plan, and only then apply.

## License

Released under the MIT License. See `LICENSE`.
