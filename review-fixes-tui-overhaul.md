# Review Fix Queue: Full-Screen Workspace Overhaul

**Reviewed range:** `6d4a18f..32c3d28` (full-screen workspace, `/connect`, `/login`, `/color`, keyring, build changes)
**Audience:** the implementing agent. Describes required behavior and tests only.
**Items marked [Default]** are recommended decisions not yet confirmed by the user. Implement them as written unless told otherwise.

Six fixes, in the order below. Fixes 1 to 5 change behavior or build output. Fix 6 is a behavior-neutral cleanup in its own commit.

---

## 0. Rules (apply to every fix)

### Workflow
1. One fix at a time, in order. For each fix: implement, run the **full** test suite, clear temp and cache data (`__pycache__`, `.pytest_cache`, temp DBs, and any `build/` or `dist/` you created), then **stop and ask me to commit** with a recommended message. Do not commit unless I ask. Do not start the next fix until I reply.
2. If a fix needs a decision not covered here, stop and ask. Do not guess.
3. Do not rewrite or squash pushed git history.

### Scope
4. Change only what the fix describes. No drive-by renames or refactors.
5. Add **no** new prompts or confirmations. Existing gates stay exactly as they are: typed `APPLY` (mailbox apply, `/trash` and `/archive` overrides), y/N for `/tag` and `/keep`, typed `DELETE` for permanent clean-up, `--confirm-apply`, `--confirm-delete`.
6. Safety invariants must keep holding:
   - `core/safety.py` is the only definition of "protected".
   - Protection fails closed.
   - Refusals are per message.
   - `confirmed=False` refuses with zero mutation.
   - The UNREAD state is never altered.
   - No broader OAuth scopes.
   - Audit events never contain message-derived values or secrets.
7. Secrets (API keys, OAuth tokens) must never appear in the config file, the database, logs, audit events, the TUI transcript, error text, or test output.

### Testing
8. Every fix ships tests that **fail before the fix and pass after**. Say in your report which test proves which fix.
9. Prefer real code paths over fakes that re-implement the logic under test.
10. Tests never touch real user state. Set `HOME`, `XDG_CONFIG_HOME`, `XDG_STATE_HOME`, `APPDATA` and `LOCALAPPDATA` to a per-test temp directory (the existing conftest does this).
11. The full suite must pass in a clean environment. Existing tests must pass unchanged unless a fix explicitly changes the behavior they assert. Say so in your report.

### Reporting (end of each fix)
12. Report: files changed, tests added or changed (and why), test count and pass/fail, and any place where code and spec disagree. Then recommend a commit message.

---

## Fix 1: Ctrl+C must stop a running classify or apply in the full-screen UI

**Problem.** In the full-screen workspace the chat session runs in a worker thread, so `KeyboardInterrupt` never reaches the engine. Ctrl+C only sets a flag and prints "Waiting for the current operation to finish before exiting". A long classify or apply cannot be paused, and the "Interrupted. Resume with: ..." path is unreachable in this mode. The spec says Ctrl+C finishes the current batch, commits, and prints a resume hint.

**Required behavior**
- Add a cooperative stop signal. The engine's classify and apply loops check it between batches (classify: between LLM batches; apply: between chunks or messages), commit what is done, and return the same "interrupted" result the `KeyboardInterrupt` path returns today (`ok=True`, `interrupted=True`, `run_id`, partial counts).
- `core/` stays free of UI and thread-library details. Pass a plain callable (`should_stop`) into the engine functions. Default `None` means current behavior.
- `ChatRunner` gains `request_stop()`. The CLI adapter owns a thread-safe event, resets it at the start of every command, and passes its check into the engine.
- In the full-screen UI:
  - If an operation is running (no active input request), Ctrl+C calls `runner.request_stop()` and shows "Stopping after the current batch...".
  - Pressing it again does not kill the operation (data integrity). It repeats the message.
  - If an input prompt is active, Ctrl+C cancels the prompt as today.
- The plain REPL's existing `KeyboardInterrupt` path is unchanged.
- After a stop, the REPL prints the existing resume hint (classify: `mailer classify --run-id <id>`; apply: `mailer apply --run-id <id> --confirm-apply`) and stays open.
- No new confirmation prompts.

**Tests**
- Engine: classify and apply stop between batches when `should_stop` returns True, commit partial work, mark the run interrupted, and resume correctly with `--run-id` without duplicating or losing messages.
- Adapter: `request_stop()` during a running command yields `ok=True, interrupted=True`, and the event is reset for the next command.
- TUI: Ctrl+C during a running (fake, blocking) operation calls `request_stop` and does not exit. Ctrl+C at an input prompt still cancels the prompt.
- Existing interrupted-result REPL tests keep passing.

---

## Fix 2: Notice when mail details are sent to a remote AI

**Problem.** `classify` and chat now default to the configured provider after `/connect`, so a hosted endpoint receives sender, subject and optional preview text with no flag or reminder. The spec requires a notice whenever the LLM base URL is not local.

**Required behavior**
- One short line, shown **once per command or per chat session** (not per batch), before the first LLM call. It states that sender, subject and optional preview text are sent to `<host>`. Example: "Notice: sender, subject and preview text are sent to `<host>`. Use a local Ollama model to keep everything on this machine."
- "Local" means host is `localhost`, `127.0.0.0/8`, `::1`, or the managed Ollama instance. Mock and local endpoints print nothing.
- Notice only: no confirmation, no new prompt, no change to results.
- JSON mode: stdout must stay valid JSON. Write the notice to stderr (or the log), not stdout. Plain and full-screen modes show it as an output line.
- `/connect`: if the base URL is plain `http://`, not local, and an API key will be sent, show a one-line warning before sending the key. Still no confirmation.
- The exclusion list from the config (senders or labels never sent to external providers) must keep working. If it is not implemented yet, do not add it here. Just report that.

**Tests**
- Remote host prints the notice exactly once per command. `localhost`, `127.0.0.1`, `::1`, managed Ollama and mock print none.
- JSON-mode stdout stays parseable.
- `/connect` with `http://` non-local plus an API key shows the warning. `https://` does not.

---

## Fix 3: Sanitize error text that can echo server responses or secrets

**Problem.** `list_models` puts the HTTP error body into the exception message, and the full-screen UI prints exceptions verbatim. Most providers mask keys, but it is not guaranteed.

**Required behavior**
- Add one small redaction helper in `core/secrets.py`. It removes any occurrence of a known secret value and any `Bearer <token>` pattern, strips control characters, and truncates to a short length (about 200 characters).
- Use it in: `list_models` error construction, the TUI's session-error output, the REPL's generic "Error: ..." line, and `_connect` / `_login` error output.
- Do not change successful-path behavior, or the wording of non-secret errors beyond the truncation.

**Tests**
- A fake server response body containing the API key and a bearer token is redacted in the raised error and in what the REPL and TUI output.
- Control characters are removed. Long bodies are truncated.
- Normal short error messages are unchanged.

---

## Fix 4: Reliable Windows build, and requirements files as the dependency source of truth

**Problems**
- `build.sh` deletes the tracked `mailer.spec` on every run and builds from command-line flags, so the tracked spec is unused and leaves a dirty git tree after each build.
- `build.sh` does not check that the optional provider SDKs are installed. PyInstaller bundles them only if they are present at build time, so the installer can ship without Gmail or Graph support and nobody notices.
- Dependencies are declared in two places (`pyproject.toml` and `requirements.txt`) and can drift.
- `textual` is a hard dependency even though `--plain` and non-TTY runs do not need it.

**Required behavior**

*Spec file.* [Default] `git rm mailer.spec` and add it to `.gitignore`. `build.sh` stays flag-driven. If `build.sh` turns out to need a spec for correctness, stop and tell me instead.

*Build checks.* Before running PyInstaller, `build.sh` checks that `googleapiclient`, `google_auth_oauthlib` and `msal` import with the selected Python. If any is missing, it fails with a clear message that includes `python -m pip install -e ".[gmail,graph]"` and exits non-zero. It does not install anything automatically.

*Requirements files are the source of truth for dependencies.* [Default]
1. Split `requirements.txt` into plain files containing only requirement lines and comments (no `-e`, no `-r`):

   | File | Contents |
   |---|---|
   | `requirements.txt` | core runtime dependencies (`keyring`, `textual`) |
   | `requirements-gmail.txt` | `google-api-python-client`, `google-auth-httplib2`, `google-auth-oauthlib` |
   | `requirements-graph.txt` | `msal`, `requests` |
   | `requirements-dev.txt` | `pytest` |

   Keep the current version specifiers (`>=` style). Do not pin exact versions.
2. `pyproject.toml` declares `dependencies` and `optional-dependencies` as dynamic and reads them from those files (setuptools dynamic file support). Remove the static dependency lists. Extra names stay `gmail` and `graph`. Add a `dev` extra from `requirements-dev.txt`. Raise the setuptools minimum if the dynamic file support requires it. Confirm the behavior against the setuptools version actually used for the build.
3. Make sure the requirements files are included in the source distribution (`MANIFEST.in` or setuptools package-data config), so building or installing from an sdist works.
4. `README.md` and `build.sh` reference the real commands: `pip install -e ".[gmail,graph]"` and `pip install -e ".[dev]"`. The missing-extras message in `build.sh` uses the same command.
5. Grep check: no reference to the removed spec remains, and no dependency is declared in two places.

*Optional full-screen UI.* [Default] Keep `textual` as a base dependency so the default experience works, but make the full-screen UI optional at runtime. If importing the terminal UI fails, print one line ("Full-screen UI unavailable; using plain mode.") and run the plain REPL. No crash.

**Tests**
- A failing `textual` import makes chat fall back to the plain REPL with the one-line message.
- A check that `build.sh`'s extras check fails when a module is missing (a shell-level test with a fake `python` command if feasible; otherwise report how you verified it by hand).
- The installed package metadata (`importlib.metadata` requires and extras) matches the contents of the requirements files.
- Build an sdist and a wheel in a temp directory and install the wheel into a clean venv. It must import and run `mailer version`. If a venv build is not feasible inside the test suite, report how you verified it.
- Grep confirms no references to the removed spec.

---

## Fix 5: One version number, and docs that match reality

**Problems**
- `pyproject.toml` says `1.0.0`, `mailer.__version__` says `0.1.0`, the frozen exe and installer script read `__version__`, and the docs say v0.1.0.
- `RELEASE_NOTES.md` still describes a plain terminal REPL, while `README.md` describes the full-screen workspace.
- The spec and handoff still say "plain terminal REPL, no full-screen TUI".

**Required behavior**
- Make `pyproject.toml` the single source of truth for the version. For example, `__version__` reads the installed package metadata with a safe fallback for the frozen exe and source runs, or use a single dynamic-version setting. `build_installer.ps1` and `mailer version` must show the same number as `pyproject.toml`, including in the frozen build.
- **Ask me which number to use (0.1.0 or 1.0.0) before changing it.** Gmail and Graph are still not validated against live accounts, so I lean toward 0.x, but it is my call. Until I answer, implement the mechanism and leave the current `pyproject.toml` value in place.
- Update `RELEASE_NOTES.md` and `README.md` to match the real state: the full-screen workspace (with plain fallback for `--plain`, `--no-color` and non-TTY), `/connect`, `/login`, `/color`, keyring storage of API keys, the remote-AI notice from Fix 2, Ctrl+C behavior from Fix 1, and known limitations (Gmail and Graph not live-tested, Windows installer verification pending). Do not claim anything that is not implemented.
- If `inboxtriage-spec.md` and the handoff file exist locally (they are not tracked in git), record there that chat is now a full-screen workspace with a plain fallback, plus the new commands. If they are not present, say so in your report.

**Tests**
- `__version__` equals the package metadata version in a source install.
- `mailer version` and `--version` print the same value.

---

## Fix 6: Cleanup (behavior-neutral, separate commit, do this last)

No behavior changes. The full suite must pass before and after, with no test edits other than imports, patch targets or call sites that the moves require (list each in your report).

1. **One LLM-name resolver.** The rule "use the configured provider when a model is set and the provider is supported, otherwise mock" is written out in the adapter's `classify`, the CLI `classify` handler, and partly in `_chat_status`. Extract one function and use it in all three.
2. **A small `ChatIO` type** in `core/chat.py` (pure): input, output and password callables bundled together. Use it in `run_chat_repl`, the full-screen session, `_run_chat_session`, `_connect` and `_login`, so the three callables stop travelling separately and the `on_login` lambda that drops an argument goes away. Reduce `_run_chat_session`'s parameter list accordingly.
3. **Remove prompt-text sniffing.** `terminal_ui.py` chooses placeholder examples by matching words in prompt text and detects the chosen provider by sniffing user input. Replace this with an optional hint passed by the code that asks the question (a `ChatIO` ask with an optional hint; the plain REPL ignores it; the full-screen UI shows it as the placeholder). If this needs more than a small change, stop and tell me.
4. **Move setup flows out of `cli.py`.** Move `_connect`, `_login`, `_test_gmail_connection` and `_chat_status` into a new module (for example `src/mailer/setup_flows.py`). `cli.py` imports them. Update test patch targets if needed and list them in the report.
5. **Dead code.** After the above, remove anything now unused (confirm each with a search).

**Tests**
- Existing tests pass unchanged apart from the listed patch targets and call sites.
- The structure test (no protection logic outside `core/safety.py`) and the boundary test (`chat_repl.py` and `core/chat.py` import no cli, providers or storage) still pass.

---

## Final checks (after all fixes)

- Full suite in a clean environment.
- Build the executable with `build.sh` on Windows if you can. Otherwise tell me exactly what you could not verify. Confirm the frozen exe starts, opens the full-screen UI in a real terminal, falls back to plain mode with `--plain`, and shows the same version as `pyproject.toml`.
- Report anything in the code that still disagrees with the spec.

---

## Decisions for the user

| # | Decision | Default |
|---|---|---|
| 1 | Version number: 0.x or 1.0.0 | Agent asks before changing (I lean 0.x) |
| 2 | Missing Gmail/Graph SDKs at build time: fail the build, or auto-install | Fail with a clear message |
| 3 | Remove the tracked `mailer.spec` and keep `build.sh` flag-driven | Yes |
| 4 | Requirements files as the dependency source of truth, split per purpose | Yes |
| 5 | Keep `textual` a base dependency with a runtime fallback to plain mode | Yes |
| 6 | Fix 6 item 3 (hint-based placeholders): do it, or skip if it grows | Do it, stop if it grows |
