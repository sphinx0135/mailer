# Mailer
 
Mailer is a command-line tool for triaging a large inbox. It classifies your messages, shows you a plan you can review, and changes your mailbox **only after you explicitly confirm**. Everything is undoable except permanently emptying Trash.
 
> **Status: v1.0.1.** IMAP is the most complete path. Gmail and Microsoft Graph are included but have not yet been validated against live accounts. Try Mailer on a test account, or a small slice of mail, before pointing it at an inbox you care about. See [Status](#status).
>
> New here? Follow the [user GUIDE](GUIDE.md) for a step-by-step walkthrough from setup to safe bulk triage.
 
## Features
 
- **Classification:** sorts messages into a fixed set of categories (rules, a sender cache, and an AI model when needed) and stores the decisions locally.
- **Review first:** classifying never touches your mailbox. You read the plan, then apply it.
- **Safe apply and undo:** applying needs an explicit confirmation, every action is recorded locally, and a run can be undone.
- **Protected mail:** starred or important messages, and anything categorized Personal, Needs-Action or Unknown, are never archived, moved or trashed. This is enforced when the plan is built and again at the provider.
- **Chat mode:** `mailer` opens a full-screen terminal workspace when run interactively. Plain text sets your triage policy; slash commands include `/connect` for an LLM and `/login` for Gmail. The AI only classifies. It never writes replies or sends mail.
- **Providers:**
  - **IMAP:** supported (classify, review, apply, undo).
  - **Gmail:** implemented (labels, batching, Trash), live testing pending.
  - **Microsoft Graph:** implemented at a basic level, hardening pending.
- **AI options:** a mock classifier, any OpenAI-compatible endpoint, or a local Ollama model (optionally a managed, one-shot Ollama session).
- **Local-first:** config, state and the audit trail stay on your machine. No telemetry.
 
## How it works
 
1. **Read** messages from your mail provider.
2. **Classify** each message using sender rules and cache first, and an AI model only when needed.
3. **Plan** intended actions (tag, archive, trash, or leave alone) without changing the mailbox.
4. **Review** the plan with `review`, `report` and `explain`.
5. **Apply** only after confirmation (`--confirm-apply`, or typing `APPLY` in chat).
6. **Undo** a run if needed, using the recorded action log.
 
## Categories
 
| Category | Meaning | Moved out of the inbox? |
|---|---|---|
| Needs-Action | Needs a reply or a task from you | Never |
| Personal | Real people writing to you | Never |
| Unknown | Low confidence or unparseable | Never |
| Finance | Bills, statements, bank alerts | No (labeled only) |
| Travel | Itineraries, bookings | No (labeled only) |
| Receipts | Purchase confirmations, invoices | Yes |
| Notifications | App and service alerts | Yes |
| Newsletters | Subscribed content | Yes |
| Promotions | Marketing and sales | Yes |
| Social | Social network notifications | Yes |
 
## Requirements
 
- Python 3.11 or newer (to run from source)
- A mail account: IMAP with an app password (the easiest start), or Gmail or Microsoft with your own OAuth app
- Optional: [Ollama](https://ollama.com) for local AI
- To build the Windows installer: Windows, Git Bash, PyInstaller, Inno Setup 6 or 7
 
## Install and run from source
 
```bash
git clone https://github.com/sphinx0135/mailer.git
cd mailer
python -m pip install -e .
python -m mailer --help
```

Dependencies come from `requirements.txt` (core), `requirements-gmail.txt`, `requirements-graph.txt` and `requirements-dev.txt`; `pyproject.toml` reads them for package metadata.

Optional provider extras (needed for Gmail and Microsoft Graph, and for building the Windows executable):
 
```bash
python -m pip install -e ".[gmail,graph]"
```
 
Install test dependencies and run the tests:
 
```bash
python -m pip install -e ".[dev]"
python -m pytest -q
```
 
PowerShell users can run the same commands. If imports fail when running tests without an editable install, set `PYTHONPATH` to `src` first (`$env:PYTHONPATH = "src"`).
 
## Quick start
 
```bash
mailer                      # full-screen workspace; then run /login and /connect
mailer doctor               # run configuration and runtime diagnostics
mailer classify --limit 50  # dry run on a small batch, changes nothing
mailer review               # see what would happen
mailer report               # summary by category
mailer apply --confirm-apply
mailer undo <run_id>        # reverse a run
```
 
(From source, replace `mailer` with `python -m mailer`.)

Start with a small `--limit`, read the review, and only then apply. For detailed setup, account connection and bulk clean-up walkthroughs, see the [user GUIDE](GUIDE.md).
 
### Classifier options
 
Use `/connect` (or `mailer connect`) to choose OpenAI-compatible or Ollama, enter the provider URL, and select a discovered model. For hosted providers, enter the API key when asked; it is masked and stored in the OS keyring. Environment variables take precedence. Use `/login` (or `mailer login`) separately to name the Gmail account and provide your downloaded Google OAuth credentials JSON. Each flow explains its current input in the UI and preserves the other provider's settings. `mailer init` remains available to write a default config without connecting.

After connecting, the configured model is used by default:

```powershell
mailer classify --limit 5
```

You can still override the backend for an individual run:

```bash
mailer classify --llm mock                          # no AI, for testing
mailer classify --llm openai_compatible             # any OpenAI-compatible endpoint
mailer classify --llm ollama_external               # an Ollama server you already run
mailer classify --use-local-model --llm-model <m>   # start a managed Ollama for this command only
```
 
Useful flags: `--run-id` to resume an interrupted run, `--reclassify-unknown` and `--reclassify-errors` to retry, `--input-json` to classify from a fixture file with no mailbox access.
 
### Other commands
 
```bash
mailer explain <message_id>   # why a message got its category
mailer rules list             # sender rules (manage the sender cache)
mailer accounts               # configured accounts
mailer config show            # config location and values
mailer version
```
 
Global flags: `--json`, `--plain`, `--no-color`, `--quiet`, `--verbose`.
 
## Chat mode
 
Run `mailer` in a terminal, or use `mailer chat` to open the workspace explicitly. It has a scrollable conversation, a persistent composer, and a live instruction above the composer that explains exactly what the current step needs. Input fields include examples where useful; API keys stay masked while typing. The layout reflows for narrow or short terminals. The footer shows the configured mail/model and reminds you that mailbox changes wait for `/apply`. With `--plain`, `--no-color`, or a non-interactive terminal, Mailer uses the line-based prompt instead; if the full-screen UI cannot be loaded, it prints `Full-screen UI unavailable; using plain mode.` and falls back to the plain prompt.

Use `/connect` to configure an LLM endpoint and `/login` to connect Gmail. API keys entered in `/connect` are stored in the OS keyring, never the config file. When the configured endpoint is not local, Mailer prints a one-line notice before the first AI call stating that sender, subject and optional preview text are sent to that host. `/connect` also warns if a plain `http://` remote URL would send your API key unencrypted. A local Ollama model or managed Ollama instance prints no notice.

Ctrl+C while a `/classify` or `/apply` is running stops after the current batch, commits what is done, and prints the `--run-id` command to resume; pressing Ctrl+C again repeats the stop message instead of killing the operation. Ctrl+C at an input prompt cancels the prompt. In plain mode, the existing `KeyboardInterrupt` behavior is unchanged.
 
Plain text becomes a triage instruction for the next `/classify`. Slash commands do exact things:
 
| Command | What it does |
|---|---|
| `/connect` | Configure the LLM endpoint, credentials and model |
| `/login` | Connect a Gmail account using Google OAuth |
| `/color [name]` | Change the workspace colors; try `navy blue`, `black`, `royal blue`, `teal`, `forest green`, `purple` or `amber` |
| `/classify` | Fetch and classify pending messages with the current policy |
| `/review` | List pending actions (changes nothing) |
| `/report` | Show a classification summary |
| `/apply` | Apply pending mailbox actions (type `APPLY` to confirm) |
| `/undo <run_id>` | Undo a previous apply run |
| `/trash <category> [filters]` | Plan moving matching mail to Trash (type `APPLY`) |
| `/archive <category> [filters]` | Plan archiving (type `APPLY`) |
| `/tag <category> [filters]` | Plan tag-only (y/N) |
| `/keep <category> [filters]` | Plan leaving mail alone (y/N) |
| `/clean-trash [opts]` | Permanently empty Trash (type `DELETE`, irreversible) |
| `/policy`, `/clear`, `/cls`, `/new` | Show or reset session policy; clear screen / start fresh session (keeps config/credentials) |
| `/help`, `/exit` | Help and quit |
 
Filters: `from:<text>`, `subject:<text>`, `newer-than:<days>`, `older-than:<days>`, `limit:<n>`. Quote values with spaces, for example `from:"daily deals"`.

`/color` with no name lists available palettes and the current selection. Color changes apply immediately for the current session.
 
Example:
 
```text
/trash promotions older-than:30 limit:200
```
 
Each override first shows how many messages matched, how many are protected, how many are unchanged and how many are eligible. Confirming only **updates the plan**. Nothing in your mailbox changes until you run `/apply`. An unfiltered `/trash promotions` also stays active as a session rule for later `/classify` runs.
 
## Connecting a mail account
 
**IMAP (easiest):** use your provider's IMAP host and an app-specific password. Many providers no longer accept your normal account password. Run `mailer init` and follow the prompts, then `mailer doctor`.
 
**Gmail:** you create your own Google OAuth client, so permission is granted to your own project only.
 
1. In the [Google Cloud Console](https://console.cloud.google.com), create or pick a project and enable the **Gmail API**.
2. Configure the OAuth consent screen (Google Auth platform). For personal use choose **External** and add yourself as a test user.
3. Create an OAuth client of type **Desktop app** and download the JSON as `credentials.json`.
4. Run `mailer`, enter `/login`, and point it at the downloaded credentials JSON. The wizard opens a browser for consent and validates Gmail inbox access. The OAuth token is saved to Mailer's local state directory. Configure your LLM separately with `/connect`.
 
Mailer requests the full `https://mail.google.com/` scope so it can permanently empty Trash. Google treats this as a restricted scope. While your OAuth app is in "testing" mode, authorization may expire after a short period (commonly 7 days) and you will need to approve again.
 
**Microsoft (Outlook / Microsoft 365):** install the `graph` extra and register your own Microsoft app. Support is basic and still being hardened.
 
## Safety and privacy
 
- Classifying and review never change your mailbox. Applying requires explicit confirmation.
- Protected mail (starred, important, Personal, Needs-Action, Unknown) is never archived, moved or trashed, even if a plan or chat command asks for it.
- Routine triage can move low-value mail to Trash, which is a soft delete you can undo. `mailer trash clean` and `/clean-trash` **permanently** delete what is in Trash, require typing `DELETE`, and cannot be undone.
- Mailer never sends, replies to, forwards, or marks mail as read.
- With a remote AI endpoint, sender, subject and optional preview text are sent to that provider. A local Ollama model keeps everything on your machine.
- A managed Ollama instance (`--use-local-model`) listens only on localhost, starts for the command, and stops when it ends. An Ollama you already run is treated as read-only and is never stopped or reconfigured.
- Never commit OAuth credentials, tokens, message content, or the local state database.
 
## Configuration and local data
 
- Config: `%APPDATA%\mailer\config.json` (Windows), `~/.config/mailer/config.json` (Linux, macOS)
- State database: `%LOCALAPPDATA%\mailer\state.sqlite3` (Windows), `~/.local/state/mailer/state.sqlite3` (Linux, macOS)
- Secrets: environment variables or the OS keyring, never the repo. The `/connect` flow stores entered LLM API keys in the OS keyring.
 
`mailer config show` prints the paths in use.
 
## Windows app and installer
 
Install the build tools:
 
```powershell
python -m pip install -e ".[gmail,graph]" pyinstaller
winget install --id JRSoftware.InnoSetup -e
```
 
Build from Git Bash:
 
```bash
bash ./build.sh
```
 
`build.sh` runs the tests, builds `dist/mailer.exe` (PyInstaller one-file), then builds `dist/installer/mailer-Setup.exe` (Inno Setup).
 
The installer is per-user and needs no admin rights. It installs to `%LOCALAPPDATA%\Programs\mailer`, can add Mailer to your user PATH, registers an app path, and on uninstall can optionally remove your local config and state data.
 
If `ISCC.exe` is not found after installing Inno Setup, reopen your terminal and build again.
 
## Status

Version 1.0.0. Current state:

- **Working:** IMAP flow, classification pipeline, sender cache, full-screen chat workspace with plain fallback, `/connect`, `/login`, `/color`, keyring API keys, protected-mail guards, undo and audit trail, managed Ollama for one-shot `classify`.
- **Pending:** live Gmail OAuth and quota testing, Microsoft Graph hardening, Windows installer verification on more machines.
- **Not yet enforced:** the `exclusions` list in the config (senders or labels never sent to external providers) is parsed but not applied when building AI prompts. Until it is implemented, avoid pointing a remote AI endpoint at a mailbox with senders or labels you want withheld.
- **Chat mode** does not start a managed Ollama instance. Use `mailer classify --use-local-model` for that.

**Verified for v1.0.0:** full test suite (178 passed), `bash ./build.sh` on Windows, and the frozen `dist/mailer.exe` (full-screen workspace in a real console, `--plain` fallback, and version `1.0.0` matching `pyproject.toml` and the installer).

See [GUIDE.md](GUIDE.md) for the step-by-step user GUIDE and [RELEASE_NOTES.md](RELEASE_NOTES.md) for what's in this version.
 
## License
 
MIT. See `LICENSE`.
 
