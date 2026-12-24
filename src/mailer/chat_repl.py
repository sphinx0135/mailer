from __future__ import annotations

from typing import Optional

from .core.chat import (
    ChatPolicy,
    ChatRunner,
    CleanTrashSpec,
    parse_action_command,
    parse_chat_input,
    parse_clean_trash_spec,
)
from .core.models import IntendedAction


_CHAT_HELP = """\
Commands:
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
  /help                        Show this help
  /exit                        Quit
"""


def _render_progress(event: str, info: dict) -> None:
    if event == "llm_batch_start":
        print(f"[classify] LLM batch {info.get('index', 0) + 1} ({info.get('batch_size', 0)} messages)...")
    elif event == "apply_item_done":
        print(f"[apply] {info.get('index',0)+1}/{info.get('total',0)} {info.get('message_id')} -> {info.get('status')}")


def run_chat_repl(runner: ChatRunner, *, default_limit: Optional[int] = None) -> int:
    policy = ChatPolicy()
    print("mailer chat - type /help for commands, /exit to quit")
    try:
        while True:
            try:
                line = input("mailer> ")
            except EOFError:
                print()
                return 0
            except KeyboardInterrupt:
                print()
                return 130

            cmd = parse_chat_input(line)
            kind = cmd.kind
            try:
                if kind == "empty":
                    continue
                if kind == "exit":
                    return 0
                if kind == "help":
                    print(_CHAT_HELP, end="")
                    continue
                if kind == "instruction":
                    policy.add_instruction(cmd.arg)
                    print(f"Instruction added ({len(policy.instructions)} total).")
                    continue
                if kind == "policy":
                    if not policy.instructions and not policy.overrides:
                        print("No instructions or overrides in this session.")
                    else:
                        for text in policy.instructions:
                            print(f"instruction: {text}")
                        for cat, action in sorted(policy.overrides.items(), key=lambda kv: kv[0].value):
                            print(f"override: {cat.value} -> {action.value}")
                    continue
                if kind == "clear":
                    policy.clear()
                    print("Session policy cleared.")
                    continue

                if kind == "set_action":
                    try:
                        action, filters = parse_action_command(cmd.arg)
                    except ValueError as e:
                        print(str(e))
                        continue
                    preview = runner.preview_override(action, filters)
                    if not preview.ok:
                        print(preview.error or "Override preview failed.")
                        continue
                    counts = preview.counts
                    if filters.is_filtered:
                        print(
                            f"Preview ({filters.describe()} -> {action.value}): "
                            f"matched={counts.get('matched',0)} protected={counts.get('protected',0)} unchanged={counts.get('unchanged',0)} "
                            f"missing_date={counts.get('missing_date',0)} eligible={counts.get('eligible',0)}"
                        )
                        if counts.get("limited", 0) > 0 and filters.limit is not None:
                            print(f"limited to {counts.get('selected',0)} of {counts.get('eligible',0)}")
                    if counts.get("eligible", 0) == 0:
                        print(
                            f"{filters.category.value} -> {action.value}: 0 pending message(s) updated"
                            + (f", {counts.get('protected',0)} protected" if counts.get("protected") else "")
                            + (f", {counts.get('unchanged',0)} unchanged" if counts.get("unchanged") else "")
                            + (f", {counts.get('missing_date',0)} missing-date excluded" if counts.get("missing_date") else "")
                        )
                        if not filters.is_filtered:
                            policy.set_override(filters.category, action)
                            print("Stored as session policy: applies to future /classify runs in this session; mailbox changes only after /apply.")
                        continue
                    print("Plan only: nothing in the mailbox changes until /apply.")
                    target = counts.get('selected', counts.get('eligible', 0)) if filters.is_filtered else counts.get('eligible', 0)
                    if action in {IntendedAction.TRASH, IntendedAction.TAG_AND_ARCHIVE}:
                        confirm = input(f"Type APPLY to rewrite {target} message(s): ").strip()
                        confirmed = confirm == "APPLY"
                    else:
                        confirm = input(f"Rewrite {target} message(s)? [y/N]: ").strip().lower()
                        confirmed = confirm in {"y", "yes"}
                    if not confirmed:
                        print("Aborted. No changes made.")
                        continue
                    applied = runner.apply_override(action, filters, confirmed=True)
                    if not applied.ok:
                        print(applied.error or "Override failed.")
                        continue
                    ac = applied.counts
                    if not filters.is_filtered and ac.get("updated", 0) > 0:
                        policy.set_override(filters.category, action)
                    print(
                        f"{filters.category.value} -> {action.value}: {ac.get('updated',0)} pending message(s) updated"
                        + (f", {ac.get('protected',0)} protected" if ac.get("protected") else "")
                        + (f", {ac.get('unchanged',0)} unchanged" if ac.get("unchanged") else "")
                        + (f", {ac.get('missing_date',0)} missing-date excluded" if ac.get("missing_date") else "")
                    )
                    if ac.get("updated", 0) != counts.get("selected", counts.get("eligible", 0)):
                        print(f"Note: preview expected {counts.get('selected', counts.get('eligible',0))}, applied {ac.get('updated',0)}.")
                    if action == IntendedAction.TRASH and ac.get("updated", 0) > 0:
                        print("Gmail Trash is soft-delete (reversible with /undo); run /review then /apply.")
                    continue

                if kind == "clean_trash":
                    try:
                        spec = parse_clean_trash_spec(cmd.arg)
                    except ValueError as e:
                        print(str(e))
                        continue
                    preview = runner.preview_clean_trash(spec)
                    if not preview.ok:
                        print(preview.error or "Trash preview failed.")
                        continue
                    if not preview.supported:
                        print(preview.error or "Permanent Trash cleaning is not supported.")
                        continue
                    if preview.count == 0:
                        print("Trash is empty (no matching messages).")
                        continue
                    print(f"Permanent deletion preview: {preview.count} message(s) in Trash (cannot be undone).")
                    confirm = input("Type DELETE to permanently empty Trash: ").strip()
                    if confirm != "DELETE":
                        print("Cancelled.")
                        continue
                    res = runner.clean_trash(spec, confirmed=True)
                    if not res.ok:
                        print(res.error or f"Trash clean failed: {res.errors}")
                    else:
                        print(f"Deleted {res.deleted} message(s) from Trash.")
                        if res.errors:
                            print(f"Errors: {len(res.errors)}")
                    continue

                if kind == "classify":
                    res = runner.classify(policy.prompt_text(), policy.overrides or None, default_limit, progress=_render_progress)
                    if res.interrupted:
                        c = res.counts
                        print(f"classify: total={c.get('total',0)} classified={c.get('classified',0)} cache_hits={c.get('cache_hits',0)} errors={c.get('errors',0)}")
                        print(f"Interrupted. Resume with: mailer classify --run-id {res.run_id}")
                    elif not res.ok:
                        print(res.error or "Classify failed (no error details).")
                    else:
                        c = res.counts
                        print(f"classify: total={c.get('total',0)} classified={c.get('classified',0)} cache_hits={c.get('cache_hits',0)} errors={c.get('errors',0)}")
                    continue
                if kind == "review":
                    res = runner.review(default_limit)
                    if not res.ok:
                        print(res.error or "Review failed.")
                    elif not res.rows:
                        print("No pending actions.")
                    else:
                        for row in res.rows:
                            print(f"{row.message_id}\t{row.category}\t{row.intended_action}\t{row.subject}")
                    continue
                if kind == "report":
                    res = runner.report(default_limit)
                    if not res.ok:
                        print(res.error or "Report failed.")
                    else:
                        for k, v in res.counts.items():
                            print(f"{k}: {v}")
                    continue
                if kind == "apply":
                    preview = runner.preview_apply(default_limit)
                    if not preview.ok:
                        print(preview.error or "Apply preview failed.")
                        continue
                    if preview.pending == 0:
                        print("No pending actions to apply.")
                        continue
                    print(f"Apply {preview.pending} action(s)? type APPLY to confirm:")
                    confirm = input().strip()
                    if confirm != "APPLY":
                        print("Apply cancelled.")
                        continue
                    res = runner.apply(default_limit, confirmed=True, progress=_render_progress)
                    if res.interrupted:
                        c = res.counts
                        print(f"apply: applied={c.get('applied',0)} skipped={c.get('skipped',0)} refused={c.get('refused',0)} errors={c.get('errors',0)} run_id={res.run_id}")
                        print(f"Interrupted. Resume with: mailer apply --run-id {res.run_id} --confirm-apply")
                    elif not res.ok:
                        print(res.error or "Apply failed.")
                    else:
                        c = res.counts
                        print(f"apply: applied={c.get('applied',0)} skipped={c.get('skipped',0)} refused={c.get('refused',0)} errors={c.get('errors',0)} run_id={res.run_id}")
                    continue
                if kind == "undo":
                    if not cmd.arg:
                        print("Usage: /undo <run_id>")
                        continue
                    res = runner.undo(cmd.arg)
                    if not res.ok:
                        print(res.error or "Undo failed.")
                    else:
                        c = res.counts
                        print(f"undo: undone={c.get('undone',0)} skipped={c.get('skipped',0)} errors={c.get('errors',0)}")
                    continue

                if kind == "unknown":
                    print(f"Unknown command: {cmd.arg} (type /help)")
                    continue
                print(f"Unhandled command: {kind}")
            except KeyboardInterrupt:
                print()
                return 130
            except Exception as e:
                print(f"Error: {type(e).__name__}: {e}")
                continue
    finally:
        try:
            runner.close()
        except Exception:
            pass
