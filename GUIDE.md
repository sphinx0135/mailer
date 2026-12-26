# Mailer user GUIDE

A step-by-step GUIDE to setting up Mailer and triaging an inbox safely. For a feature overview and command reference, see [README.md](README.md); for what changed in this version, see [RELEASE_NOTES.md](RELEASE_NOTES.md).

Mailer runs on **v1.0.0**. IMAP is the most complete path; Gmail and Microsoft Graph have not been validated against live accounts. Try Mailer on a test account or a small batch of mail first.

## The core idea

Mailer separates **reading and planning** from **changing your mailbox**:

1. **Classify** messages into fixed categories using sender rules, a local cache, and an AI model only when needed. Classification never changes your mailbox.
2. **Review** the resulting plan (`review`, `report`, `explain`).
3. **Apply** only after an explicit confirmation (`--confirm-apply`, or typing `APPLY` in chat). Every applied action is recorded locally so a run can be **undone**.

Mailer never sends, replies to, forwards, or marks messages as read. Starred or important messages, and anything categorized Personal, Needs-Action or Unknown, are **protected**: they are never archived, moved or trashed. That guard is enforced when the plan is built and again at the provider.

## 1. Install

**Windows installer:** if you have `mailer-Setup.exe`, run it. The per-user installer needs no admin rights and installs to `%LOCALAPPDATA%\Programs\mailer`. To build it yourself, see [section 9](#9-building-the-windows-app); otherwise install from source below.

**From source** (Python 3.11+):

```bash
git clone <your-repo-url>
cd mailer
python -m pip install -e .
python -m mailer --help
```

Add provider support when needed:

```bash
python -m pip install -e ".[gmail,graph]"   # Gmail and Microsoft Graph SDKs; also needed for building the Windows exe
python -m pip install -e ".[dev]"           # test dependencies
python -m pytest -q                         # verify your install
```

From source, use `python -m mailer` everywhere below; with an installed package or the Windows exe, use `mailer`. Dependencies are declared in `requirements.txt`, `requirements-gmail.txt`, `requirements-graph.txt` and `requirements-dev.txt`, which `pyproject.toml` reads.

## 2. Connect a mail account

### IMAP (easiest start)

Use your provider's IMAP host and an **app-specific password** (most providers reject normal account passwords).

```bash
mailer init
mailer doctor
```

`init` asks for the provider (`imap`), an account id, IMAP host, username, inbox/archive folders, and LLM settings. It does **not** store passwords in `config.json` or prompt for your IMAP password: set the `mailer_IMAP_PASSWORD` environment variable, or save the password in the OS keyring under service `mailer` with key `<account_id>:<username>` (for example `default:you@example.com`). `mailer doctor` checks config fields, Ollama availability, secret resolution and provider authentication/capabilities.

### Gmail

You create your own Google OAuth client, so permission is granted to your own project only:

1. In the [Google Cloud Console](https://console.cloud.google.com), create or pick a project and enable the **Gmail API**.
2. Configure the OAuth consent screen (for personal use, **External** with yourself as a test user).
3. Create an **OAuth Desktop app** client and download the credentials JSON.
4. Run `mailer login` (or `/login` in chat), enter an account name and point it at the credentials JSON. A browser opens for consent; the OAuth token is saved in Mailer's local state directory.

Mailer requests the full `https://mail.google.com/` scope so it can permanently empty Trash. While the OAuth app is in testing mode, authorization commonly expires after about 7 days and needs re-approval.

### Microsoft Graph

Install the `graph` extra and register your own Microsoft app. Run `mailer init` and choose `graph`. Support is basic and still being hardened; `mailer doctor` reports that Graph OAuth/client wiring is not yet complete in the CLI.

## 3. Choose an AI classifier

Classifying without an AI model still works: rules and the sender cache handle repeat bulk senders, and `--llm mock` is available for testing. To add a model:

```bash
mailer connect       # or /connect in chat
```

Choose `openai_compatible` (hosted API) or `ollama_external` (an Ollama server you already run), enter the base URL ending in `/v1`, and pick a discovered model by number. For hosted providers, enter the API key when asked: it is masked while typing and stored in the OS keyring, never in `config.json`. An API key already present in the environment variable named by `config.llm.api_key_env` is used instead and is not re-stored.

After connecting, the configured model is used by default:

```bash
mailer classify --limit 5
```

Single-run overrides:

```bash
mailer classify --llm mock                          # no AI, for testing
mailer classify --llm openai_compatible             # any OpenAI-compatible endpoint
mailer classify --llm ollama_external               # an Ollama server you already run
mailer classify --use-local-model --llm-model <m>   # start a managed Ollama for this command only
```

A managed Ollama (`--use-local-model`) listens only on localhost, starts for the command, and stops when it ends. An Ollama you already run is read-only: Mailer never stops or reconfigures it. Chat-mode classify does not start a managed Ollama; use `classify --use-local-model` for that.

**Remote AI privacy:** when the configured endpoint is not local, Mailer prints a notice before the first AI call stating that sender, subject and optional preview text are sent to that host. `/connect` warns if a plain `http://` remote URL would send your API key unencrypted. A local Ollama instance prints no notice. No extra confirmation prompt is added.

## 4. Your first safe triage run

Work in small steps:

```bash
mailer doctor                 # verify configuration and runtime
mailer classify --limit 50    # dry run on 50 messages; mailbox unchanged
mailer review                 # see the pending actions
mailer report                 # summary by category
mailer explain <message_id>   # why a message got its category
```

Read the review, adjust if needed, and only then apply:

```bash
mailer apply --confirm-apply
mailer undo <run_id>          # reverse that run if you don't like the result
```

Useful `classify` flags: `--run-id` to resume an interrupted run, `--reclassify-unknown` and `--reclassify-errors` to retry, `--input-json` to classify from a fixture file without touching a mail provider, `--dry-run` (the default). Global flags: `--json`, `--plain`, `--no-color`, `--quiet`, `--verbose`.

If you press **Ctrl+C** during a running `/classify` or `/apply` in the full-screen UI, Mailer stops after the current batch, commits what is done, and prints the `--run-id` command to resume. Pressing Ctrl+C again repeats the stop message rather than killing the operation. Ctrl+C at an input prompt cancels that prompt. In plain mode, the usual `KeyboardInterrupt` behavior applies.

## 5. Work in the chat workspace

Run `mailer` (or `mailer chat`) in a terminal. By default you get a full-screen workspace with a scrollable transcript, a persistent composer, live guidance above the composer, example placeholders where useful, masked API-key entry, and a status footer. Use `--plain`, `--no-color`, or a non-interactive terminal for the line-based prompt. If the full-screen UI library cannot be loaded, Mailer prints `Full-screen UI unavailable; using plain mode.` and falls back to the plain REPL.

Plain text you type becomes a triage instruction for the next `/classify`. Slash commands do exact things:

| Command | What it does |
|---|---|
| `/connect` | Configure the LLM endpoint, credentials and model |
| `/login` | Connect a Gmail account using Google OAuth |
| `/color [name]` | Change workspace colors (`navy blue`, `black`, `royal blue`, `teal`, `forest green`, `purple`, `amber`); no name lists palettes |
| `/classify` | Fetch and classify pending messages with the current policy |
| `/review` | List pending actions (changes nothing) |
| `/report` | Show a classification summary |
| `/apply` | Apply pending mailbox actions (requires typing `APPLY`) |
| `/undo <run_id>` | Undo a previous apply run |
| `/trash <category> [filters]` | Plan moving matching mail to Trash (requires `APPLY` to update the plan) |
| `/archive <category> [filters]` | Plan archiving (requires `APPLY` to update the plan) |
| `/tag <category> [filters]` | Plan tag-only (y/N) |
| `/keep <category> [filters]` | Plan leave-alone (y/N) |
| `/clean-trash [opts]` | Permanently empty Trash (requires `DELETE`; irreversible) |
| `/policy`, `/clear` | Show or clear current instructions and overrides |
| `/help`, `/exit` | Help and quit |

Filters: `from:<text>`, `subject:<text>`, `newer-than:<days>`, `older-than:<days>`, `limit:<n>`. Quote values with spaces, for example `from:"daily deals"`.

Example bulk clean-up:

```text
/trash promotions older-than:30 limit:200
```

The preview shows how many messages matched, how many are protected, how many are unchanged and how many are eligible. Typing `APPLY` **only updates the plan**; nothing in your mailbox changes until you run `/apply` and type `APPLY` again. An unfiltered `/trash promotions` also stays active as a session rule for later `/classify` runs.

**Permanent clean-up:** `mailer trash clean` (or `/clean-trash`) permanently deletes messages already in Trash. It shows a count, requires typing `DELETE` (or `--confirm-delete` non-interactively), supports `--older-than`, `--sender` and `--limit`, and **cannot be undone**. Routine triage only moves mail to Trash, which is reversible.

## 6. Categories and protection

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

Starred or important messages and anything in Needs-Action, Personal or Unknown are protected from archive, move and trash regardless of rules or chat overrides. On accounts that cannot tag messages, folder-based filing is used, and some protections (for example, the importance flag) are unavailable on providers that do not have the concept.

## 7. Configuration, data and diagnostics

- Config: `%APPDATA%\mailer\config.json` (Windows), `~/.config/mailer/config.json` (Linux/macOS)
- State database (classification results, plans, audit trail): `%LOCALAPPDATA%\mailer\state.sqlite3` (Windows), `~/.local/state/mailer/state.sqlite3` (Linux/macOS)
- Secrets: environment variables or the OS keyring, never in the config file or repo.

Inspect your setup with:

```bash
mailer config show      # config path and current values
mailer accounts         # configured accounts
mailer rules list       # sender rules (add/remove subcommands available)
mailer doctor           # diagnostics
mailer version          # installed version (1.0.0)
```

Error text is redacted: known secret values and `Bearer <token>` patterns are stripped, control characters removed, and long messages truncated.

## 8. Troubleshooting

| Symptom | What to do |
|---|---|
| IMAP login fails | Use an app-specific password, not your normal account password; then run `mailer doctor`. |
| Gmail authorization expires | Re-run `/login` (or `mailer login`) and approve consent again; testing-mode OAuth apps commonly expire after ~7 days. |
| `connect requires an interactive terminal` | Run `/connect` or `mailer connect` in an interactive terminal; `--json` is not supported for interactive setup. |
| `Full-screen UI unavailable; using plain mode.` | Harmless fallback to the line-based REPL; `textual` is a base dependency, so check your install if you want the full-screen workspace. |
| Need plain output in scripts | Use `--plain` / `--no-color` / `--json`. |
| Interrupted `/classify` or `/apply` | Resume with the printed `mailer classify --run-id <id>` or `mailer apply --run-id <id>` command; partial work is already committed. |
| Provider SDK missing at build time | Install `python -m pip install -e ".[gmail,graph]"` before `bash ./build.sh`; the build fails with the exact install command rather than auto-installing. |

## 9. Building the Windows app

Install PyInstaller and Inno Setup 6 or 7, plus the provider extras, then run from Git Bash:

```bash
python -m pip install -e ".[gmail,graph]" pyinstaller
winget install --id JRSoftware.InnoSetup -e
bash ./build.sh
```

`build.sh` checks Python/PyInstaller, provider SDK imports and the full test suite, then builds `dist/mailer.exe` (PyInstaller one-file, bundling `pyproject.toml` for version resolution) and `dist/installer/mailer-Setup.exe` (per-user Inno Setup installer). Both report `1.0.0`. If `ISCC.exe` is not found after installing Inno Setup, reopen your terminal and build again.

## 10. Known limitations

- Gmail and Microsoft Graph have not been tested against live accounts, including quota and rate-limit behavior; Graph support needs more hardening.
- The `exclusions` setting in config (senders or labels never sent to external providers) is parsed but **not yet enforced**. Until it is implemented, avoid pointing a remote AI endpoint at a mailbox containing senders or labels you want withheld.
- Chat-mode classify does not start a managed Ollama instance.
- Live flag revalidation before trashing is not implemented.
- The Windows installer build has not been verified on every machine.

See [README.md](README.md) for the feature overview and [RELEASE_NOTES.md](RELEASE_NOTES.md) for the v1.0.0 release notes.
