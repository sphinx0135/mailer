# InboxTriage

Spec-driven CLI for inbox triage (see `inboxtriage-spec.md`). Implementation is in progress.

## Dev (Phase 1 scaffold)

```powershell
python -m pip install -e .
python -m inboxtriage --help
```

## Notes
- Managed local-model sessions follow decisions 1A/2A/3A/4A in `handoff.md`.
- This repo should not store secrets, message content, or local runtime state.
