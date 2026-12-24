# Mailer v0.1.0 (early preview)

First public preview of **Mailer**, a command-line tool that triages a large inbox. It classifies your mail, shows you a plan you can review, and changes your mailbox only after you explicitly confirm.

> **Status: early preview.** IMAP is the most complete path. Gmail and Microsoft Graph are included but have **not yet been validated against live accounts**. Try it on a test account or a small slice of mail first.

## Highlights

- **Review before anything changes.** Classifying never touches your mailbox. You review the plan, then apply it with a typed confirmation.
- **Undo.** Every applied action is recorded locally, so a run can be inspected and reversed.
- **Protected mail stays put.** Starred or important messages, and anything categorized Personal, Needs-Action or Unknown, are never archived, moved or trashed. This is enforced when the plan is built and again at the provider, so stale or manually edited plans cannot bypass it.
- **Works with your choice of AI.** Use a mock classifier, any OpenAI-compatible endpoint, or a local Ollama model. The model only classifies. It never writes replies or sends mail.
- **Local-first.** Config, state and the audit trail live on your machine. No telemetry.

## What's included

### Triage
- Classification into a fixed category set, with decisions stored locally.
- Sender-level rule cache, so repeat bulk senders don't need an AI call every time.
- Commands for classifying, reviewing, reporting, applying and undoing runs, with resumable, checkpointed processing.

### Chat mode (`mailer chat`)
- A plain terminal REPL. Plain text sets your triage policy, and slash commands give exact control.
- Bulk clean-up commands such as `/trash`, `/archive`, `/tag` and `/keep` with filters (`from:`, `subject:`, `newer-than:`, `older-than:`, `limit:`).
- Every override shows a preview of matched, protected, unchanged and eligible messages first. Moving or trashing mail requires typing `APPLY`. These steps only update the plan, and the mailbox changes only after `/apply`.
- Interrupted classify and apply runs report progress and tell you how to resume.

### Providers
- **IMAP:** supported, including classify, review, apply and undo.
- **Gmail:** implemented with labels, batching and Trash support. Live OAuth and quota testing is pending.
- **Microsoft Graph:** implemented at a basic level. Hardening is pending.

### Local AI (Ollama)
- Optional session-scoped Ollama instance for one-shot classify runs. It starts for the command and stops when the command ends.
- An Ollama instance that was already running is treated as read-only: the tool never stops, restarts or reconfigures it.

### Windows
- Build scripts for a standalone `mailer.exe` and a per-user installer (see `README.md`). Verify the installer on your own machine before sharing it.

## Safety notes

- **Trash is reversible, permanent clean-up is not.** Routine triage moves mail to Gmail's Trash, which you can undo. `mailer trash clean` (or `/clean-trash`) permanently empties Trash, requires typing `DELETE`, and cannot be undone.
- **Gmail permissions are broad.** To allow permanent clean-up, the Gmail connection uses the full `https://mail.google.com/` scope. You create your own Google OAuth client, so the permission is granted to your own project only.
- **Data leaves your machine only if you configure a remote AI.** With an external endpoint, sender, subject and optional preview text are sent to that provider. A local Ollama model keeps everything on your computer.
- Never commit your OAuth credentials, tokens, or the local state database.

## Known limitations

- Gmail and Microsoft Graph have not been tested against live accounts, including real quota and rate-limit behavior.
- Graph support needs more hardening.
- The Windows installer build has not been verified on every machine.
- Folder-based filing is used on accounts that cannot tag messages, and some protections (for example, the importance flag) are unavailable on providers that don't have the concept.
- Chat-mode classify does not start a managed Ollama instance. Use the `classify` command with the local model option for that.

## Getting started

See `README.md` for installation, configuration and usage. Start with a dry run on a small number of messages, read the plan, and only then apply.

## License

Released under the MIT License. See `LICENSE`.
