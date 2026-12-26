from __future__ import annotations

import getpass
from typing import Callable, Optional

from .core.chat import (
    ChatIO,
    ChatPolicy,
    ChatRunner,
    parse_action_command,
    parse_chat_input,
    parse_clean_trash_spec,
)
from .core.models import IntendedAction
from .core.secrets import redact_error_text


_CHAT_HELP = """\
Commands:
  /connect                     Configure the LLM provider and model
  /login                       Connect a Gmail account with OAuth
  /color [name]                Change the UI colors (try navy blue, black, teal)
  <plain text>                 Add a triage instruction/policy for /classify (no reply writing)
  /classify                    Fetch and classify pending messages with current policy
  /review                      List pending actions (dry-run)
  /report                      Show classification summary
  /apply                       Apply pending mailbox actions (requires typing APPLY)
  /undo <run_id>               Undo a previous apply run
  /trash <category> [filters]  Plan trash (Gmail mailbox action at /apply; type APPLY to confirm)
  /archive <category> [filters] Plan archive (type APPLY to confirm)
  /tag <category> [filters]    Plan tag-only (y/N)
  /keep <category> [filters]   Plan keep/noop (y/N)
  filters: from:<text> subject:<text> newer-than:<days> older-than:<days> limit:<n>
  /clean-trash [opts]          Permanently empty Trash (type DELETE to confirm; irreversible)
                               opts: older-than <days>, from <sender>, limit <n>
  /policy                      Show current instructions and overrides
  /clear                       Clear instructions and overrides
  /cls                         Clear the screen (keeps session/policy)
  /new                         Start a fresh session (clears screen + policy; keeps config/credentials)
  /help                        Show this help
  /exit                        Quit
"""


def _render_progress(
    event: str,
    info: dict,
    output_fn: Callable[..., None] = print,
) -> None:
    if event == "remote_llm_notice":
        output_fn(info.get("notice", ""))
    elif event == "llm_batch_start":
        output_fn(f"[classify] LLM batch {info.get('index', 0) + 1} ({info.get('batch_size', 0)} messages)...")
    elif event == "apply_item_done":
        output_fn(f"[apply] {info.get('index',0)+1}/{info.get('total',0)} {info.get('message_id')} -> {info.get('status')}")


def _plain_input(prompt: str = "", *, hint: str | None = None) -> str:
    del hint
    return input(prompt)


def _plain_clear_screen() -> None:
    # ANSI clear + home; works in Windows Terminal/PowerShell and most terminals.
    print("\033[2J\033[H", end="", flush=True)


def plain_chat_io() -> ChatIO:
    return ChatIO(_plain_input, print, getpass.getpass, clear_screen=_plain_clear_screen)


def run_chat_repl(
    runner: ChatRunner,
    *,
    default_limit: Optional[int] = None,
    on_connect: Optional[Callable[[ChatIO], int]] = None,
    on_login: Optional[Callable[[ChatIO], int]] = None,
    on_color: Optional[Callable[[str], str]] = None,
    use_tui: bool = False,
    status_text: str = "Mail not configured | Model not configured",
    status_provider: Optional[Callable[[], str]] = None,
) -> int:
    if use_tui:
        try:
            from .terminal_ui import run_terminal_chat
        except ImportError:
            print("Full-screen UI unavailable; using plain mode.")
        else:
            def session(io: ChatIO, refresh_status, set_color):
                return _run_chat_session(
                    runner,
                    io,
                    default_limit=default_limit,
                    on_connect=on_connect,
                    on_login=on_login,
                    on_color=on_color or set_color,
                    refresh_status=refresh_status,
                    show_banner=False,
                )

            return run_terminal_chat(
                session,
                status_text=status_text,
                status_provider=status_provider,
                stop_fn=getattr(runner, "request_stop", None),
            )
    return _run_chat_session(
        runner,
        plain_chat_io(),
        default_limit=default_limit,
        on_connect=on_connect,
        on_login=on_login,
        on_color=on_color,
        refresh_status=lambda: None,
        show_banner=True,
    )


def _run_chat_session(
    runner: ChatRunner,
    io: ChatIO,
    *,
    default_limit: Optional[int],
    on_connect: Optional[Callable[[ChatIO], int]],
    on_login: Optional[Callable[[ChatIO], int]],
    on_color: Optional[Callable[[str], str]],
    refresh_status: Callable[[], None],
    show_banner: bool,
) -> int:
    output_fn = io.output
    policy = ChatPolicy()
    if show_banner:
        output_fn("mailer chat - type /help for commands, /exit to quit")
    try:
        while True:
            try:
                line = io.ask("mailer> ")
            except EOFError:
                output_fn()
                return 0
            except KeyboardInterrupt:
                output_fn()
                return 130

            cmd = parse_chat_input(line)
            kind = cmd.kind
            try:
                if kind == "empty":
                    continue
                if kind == "exit":
                    return 0
                if kind == "help":
                    output_fn(_CHAT_HELP, end="")
                    continue
                if kind in {"connect", "login"}:
                    if cmd.arg:
                        output_fn(f"Usage: /{kind}")
                        continue
                    setup = on_connect if kind == "connect" else on_login
                    if setup is None:
                        output_fn(f"/{kind} is unavailable in this session.")
                    else:
                        if setup(io) == 0:
                            refresh_status()
                    continue
                if kind == "color":
                    if on_color is None:
                        output_fn("/color is available in the full-screen interface.")
                    else:
                        output_fn(on_color(cmd.arg))
                    continue
                if kind == "instruction":
                    policy.add_instruction(cmd.arg)
                    output_fn(f"Instruction added ({len(policy.instructions)} total).")
                    continue
                if kind == "policy":
                    if not policy.instructions and not policy.overrides:
                        output_fn("No instructions or overrides in this session.")
                    else:
                        for text in policy.instructions:
                            output_fn(f"instruction: {text}")
                        for cat, action in sorted(policy.overrides.items(), key=lambda kv: kv[0].value):
                            output_fn(f"override: {cat.value} -> {action.value}")
                    continue
                if kind in {"clear", "cls"}:
                    if cmd.arg.strip():
                        output_fn(f"Usage: /{kind}")
                        continue
                    policy.clear()
                    io.clear_screen()
                    output_fn("Session policy cleared. Screen cleared (config/credentials unchanged).")
                    continue
                if kind == "new":
                    if cmd.arg.strip():
                        output_fn("Usage: /new")
                        continue
                    policy.clear()
                    io.clear_screen()
                    if show_banner:
                        output_fn("mailer chat - type /help for commands, /exit to quit")
                    output_fn("Started a new session (policy cleared; config/credentials unchanged).")
                    refresh_status()
                    continue

                if kind == "set_action":
                    try:
                        action, filters = parse_action_command(cmd.arg)
                    except ValueError as e:
                        output_fn(str(e))
                        continue
                    preview = runner.preview_override(action, filters)
                    if not preview.ok:
                        output_fn(preview.error or "Override preview failed.")
                        continue
                    counts = preview.counts
                    if filters.is_filtered:
                        output_fn(
                            f"Preview ({filters.describe()} -> {action.value}): "
                            f"matched={counts.get('matched',0)} protected={counts.get('protected',0)} unchanged={counts.get('unchanged',0)} "
                            f"missing_date={counts.get('missing_date',0)} eligible={counts.get('eligible',0)}"
                        )
                        if counts.get("limited", 0) > 0 and filters.limit is not None:
                            output_fn(f"limited to {counts.get('selected',0)} of {counts.get('eligible',0)}")
                    if counts.get("eligible", 0) == 0:
                        output_fn(
                            f"{filters.category.value} -> {action.value}: 0 pending message(s) updated"
                            + (f", {counts.get('protected',0)} protected" if counts.get("protected") else "")
                            + (f", {counts.get('unchanged',0)} unchanged" if counts.get("unchanged") else "")
                            + (f", {counts.get('missing_date',0)} missing-date excluded" if counts.get("missing_date") else "")
                        )
                        if not filters.is_filtered:
                            policy.set_override(filters.category, action)
                            output_fn("Stored as session policy: applies to future /classify runs in this session; mailbox changes only after /apply.")
                        continue
                    output_fn("Plan only: nothing in the mailbox changes until /apply.")
                    target = counts.get('selected', counts.get('eligible', 0)) if filters.is_filtered else counts.get('eligible', 0)
                    if action in {IntendedAction.TRASH, IntendedAction.TAG_AND_ARCHIVE}:
                        confirm = io.ask(f"Type APPLY to rewrite {target} message(s): ", hint="APPLY").strip()
                        confirmed = confirm == "APPLY"
                    else:
                        confirm = io.ask(f"Rewrite {target} message(s)? [y/N]: ", hint="y").strip().lower()
                        confirmed = confirm in {"y", "yes"}
                    if not confirmed:
                        output_fn("Aborted. No changes made.")
                        continue
                    applied = runner.apply_override(action, filters, confirmed=True)
                    if not applied.ok:
                        output_fn(applied.error or "Override failed.")
                        continue
                    ac = applied.counts
                    if not filters.is_filtered and ac.get("updated", 0) > 0:
                        policy.set_override(filters.category, action)
                    output_fn(
                        f"{filters.category.value} -> {action.value}: {ac.get('updated',0)} pending message(s) updated"
                        + (f", {ac.get('protected',0)} protected" if ac.get("protected") else "")
                        + (f", {ac.get('unchanged',0)} unchanged" if ac.get("unchanged") else "")
                        + (f", {ac.get('missing_date',0)} missing-date excluded" if ac.get("missing_date") else "")
                    )
                    if ac.get("updated", 0) != counts.get("selected", counts.get("eligible", 0)):
                        output_fn(f"Note: preview expected {counts.get('selected', counts.get('eligible',0))}, applied {ac.get('updated',0)}.")
                    if action == IntendedAction.TRASH and ac.get("updated", 0) > 0:
                        output_fn("Gmail Trash is soft-delete (reversible with /undo); run /review then /apply.")
                    continue

                if kind == "clean_trash":
                    try:
                        spec = parse_clean_trash_spec(cmd.arg)
                    except ValueError as e:
                        output_fn(str(e))
                        continue
                    preview = runner.preview_clean_trash(spec)
                    if not preview.ok:
                        output_fn(preview.error or "Trash preview failed.")
                        continue
                    if not preview.supported:
                        output_fn(preview.error or "Permanent Trash cleaning is not supported.")
                        continue
                    if preview.count == 0:
                        output_fn("Trash is empty (no matching messages).")
                        continue
                    output_fn(f"Permanent deletion preview: {preview.count} message(s) in Trash (cannot be undone).")
                    confirm = io.ask("Type DELETE to permanently empty Trash: ", hint="DELETE").strip()
                    if confirm != "DELETE":
                        output_fn("Cancelled.")
                        continue
                    res = runner.clean_trash(spec, confirmed=True)
                    if not res.ok:
                        output_fn(res.error or f"Trash clean failed: {res.errors}")
                    else:
                        output_fn(f"Deleted {res.deleted} message(s) from Trash.")
                        if res.errors:
                            output_fn(f"Errors: {len(res.errors)}")
                    continue

                if kind == "classify":
                    res = runner.classify(policy.prompt_text(), policy.overrides or None, default_limit, progress=lambda event, info: _render_progress(event, info, output_fn))
                    if res.interrupted:
                        c = res.counts
                        output_fn(f"classify: total={c.get('total',0)} classified={c.get('classified',0)} cache_hits={c.get('cache_hits',0)} errors={c.get('errors',0)}")
                        output_fn(f"Interrupted. Resume with: mailer classify --run-id {res.run_id}")
                    elif not res.ok:
                        output_fn(res.error or "Classify failed (no error details).")
                    else:
                        c = res.counts
                        output_fn(f"classify: total={c.get('total',0)} classified={c.get('classified',0)} cache_hits={c.get('cache_hits',0)} errors={c.get('errors',0)}")
                    continue
                if kind == "review":
                    res = runner.review(default_limit)
                    if not res.ok:
                        output_fn(res.error or "Review failed.")
                    elif not res.rows:
                        output_fn("No pending actions.")
                    else:
                        for row in res.rows:
                            output_fn(f"{row.message_id}\t{row.category}\t{row.intended_action}\t{row.subject}")
                    continue
                if kind == "report":
                    res = runner.report(default_limit)
                    if not res.ok:
                        output_fn(res.error or "Report failed.")
                    else:
                        for k, v in res.counts.items():
                            output_fn(f"{k}: {v}")
                    continue
                if kind == "apply":
                    preview = runner.preview_apply(default_limit)
                    if not preview.ok:
                        output_fn(preview.error or "Apply preview failed.")
                        continue
                    if preview.pending == 0:
                        output_fn("No pending actions to apply.")
                        continue
                    output_fn(f"Apply {preview.pending} action(s)? type APPLY to confirm:")
                    confirm = io.ask("Type APPLY to apply these actions: ", hint="APPLY").strip()
                    if confirm != "APPLY":
                        output_fn("Apply cancelled.")
                        continue
                    res = runner.apply(default_limit, confirmed=True, progress=lambda event, info: _render_progress(event, info, output_fn))
                    if res.interrupted:
                        c = res.counts
                        output_fn(f"apply: applied={c.get('applied',0)} skipped={c.get('skipped',0)} refused={c.get('refused',0)} errors={c.get('errors',0)} run_id={res.run_id}")
                        output_fn(f"Interrupted. Resume with: mailer apply --run-id {res.run_id} --confirm-apply")
                    elif not res.ok:
                        output_fn(res.error or "Apply failed.")
                    else:
                        c = res.counts
                        output_fn(f"apply: applied={c.get('applied',0)} skipped={c.get('skipped',0)} refused={c.get('refused',0)} errors={c.get('errors',0)} run_id={res.run_id}")
                    continue
                if kind == "undo":
                    if not cmd.arg:
                        output_fn("Usage: /undo <run_id>")
                        continue
                    res = runner.undo(cmd.arg)
                    if not res.ok:
                        output_fn(res.error or "Undo failed.")
                    else:
                        c = res.counts
                        output_fn(f"undo: undone={c.get('undone',0)} skipped={c.get('skipped',0)} errors={c.get('errors',0)}")
                    continue

                if kind == "unknown":
                    output_fn(f"Unknown command: {cmd.arg} (type /help)")
                    continue
                output_fn(f"Unhandled command: {kind}")
            except KeyboardInterrupt:
                output_fn()
                return 130
            except Exception as e:
                output_fn(f"Error: {redact_error_text(f'{type(e).__name__}: {e}')}")
                continue
    finally:
        try:
            runner.close()
        except Exception:
            pass
