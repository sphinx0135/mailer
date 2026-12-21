# mailer

mailer is a spec-driven CLI for inbox triage. It classifies messages, shows you a reviewable plan, and only applies mailbox changes when you explicitly confirm.

## Features

- **Inbox classification**: categorize messages (rules/cache/LLM) and store decisions locally.
- **Safe apply flow**: dry-run/review first, then apply with explicit confirmation.
- **Undo/audit trail**: applied actions are recorded locally so runs can be inspected and undone.
- **Provider support**:
  - **IMAP**: supported (classify/review/apply/undo flow).
  - **Gmail / Microsoft Graph**: in progress (provider wiring + batch-safe apply groundwork; live OAuth/API testing pending).
- **LLM options**: mock classifier, OpenAI-compatible endpoint, or local Ollama runtime (managed one-shot session).
- **Local-first state**: config/state/audit stored on your machine; no secrets or message bodies committed to the repo.

## How it works

1. **Connect/read** messages from a provider (or fixture input for dry runs).
2. **Classify** each message using sender rules/cache and an LLM when needed.
3. **Plan** intended actions (tag/archive/no-op) without changing the mailbox.
4. **Review** the plan/report (
eview, 
eport, explain).
5. **Apply** only after confirmation (--confirm-apply or typing APPLY).
6. **Undo** a run if needed using the recorded action log.

Safety defaults: no mailbox mutations during dry-run/classify planning; destructive/bulk actions require explicit confirmation.

## Requirements

- Python 3.11+ (for running from source)
- Windows + Git Bash (for the included build script)
- PyInstaller (for building the executable)
- Inno Setup 6/7 (for building the setup.exe installer)

## Run from source

`powershell
git clone <your-repo-url>
cd mailer
python -m pip install -e .
="src"
python -m pytest -q
python -m mailer --help
`

## Build your own Windows app/installer

Install build tools:

`powershell
python -m pip install pyinstaller
winget install --id JRSoftware.InnoSetup -e
`

Build (from Git Bash):

`bash
bash ./build.sh
`

What build.sh does:
- runs checks/tests (pytest)
- builds dist/mailer.exe (PyInstaller one-file)
- builds dist/installer/mailer-Setup.exe (Inno Setup)

Installer behavior (per-user, no admin required):
- installs to %LOCALAPPDATA%\Programs\mailer
- optionally adds mailer to your user PATH
- registers app path for uninstall/launch
- uninstall can optionally remove local mailer config/state data

If ISCC.exe is not found after installing Inno Setup, reopen your terminal and run the build again.

## Usage

Initialize config and check environment:

`powershell
python -m mailer init
python -m mailer doctor --json
`

Classify and review (safe/dry-run flow):

`powershell
python -m mailer classify --dry-run --json
python -m mailer review --json
python -m mailer report --json
python -m mailer explain <message_id> --json
`

Apply and undo:

`powershell
python -m mailer apply --confirm-apply
python -m mailer undo <run_id>
`

Other useful commands:

`powershell
python -m mailer rules list
python -m mailer accounts
python -m mailer config show
python -m mailer version
`

## Configuration & local data

- Config: %APPDATA%\mailer\config.json (Windows) / ~/.config/mailer/config.json
- State DB: %LOCALAPPDATA%\mailer\state.sqlite3 (Windows) / ~/.local/state/mailer/state.sqlite3
- Secrets: use env vars / OS keyring (do not store secrets in the repo)

Optional provider extras (for Phase 7 work):

`powershell
python -m pip install -e .[gmail]
python -m pip install -e .[graph]
`

## Safety & privacy

- Apply requires explicit confirmation.
- Dry-run modes do not mutate your mailbox.
- Do not commit secrets, OAuth tokens, message content, or local DB/state files.
- Gmail integration is designed for minimal scope (gmail.modify) and batch-friendly label actions.

## Status

Active development. IMAP flow is the most complete path today; Gmail/Graph live OAuth and real-world quota/rate-limit validation are still pending.
