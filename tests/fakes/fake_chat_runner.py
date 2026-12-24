from __future__ import annotations

from mailer.core.chat import (
    ApplyPreview, ApplyResult, ClassifyResult, CleanTrashPreview, CleanTrashResult,
    OverrideApplyResult, OverridePreviewResult, ReportResult, ReviewResult, ReviewRow,
    UndoResult,
)


class FakeRunner:
    def __init__(self):
        self.closed = 0
        self.calls = []
        self.apply_confirmed = []
        self.clean_confirmed = []
        self.override_confirmed = []
        self.override_preview = OverridePreviewResult(ok=True, action='trash', category='Promotions', filters={}, counts={'matched':2,'protected':0,'unchanged':0,'missing_date':0,'eligible':2,'selected':2,'limited':0}, selected_ids=['m1','m2'])
        self.override_apply = OverrideApplyResult(ok=True, action='trash', category='Promotions', filters={}, counts={'matched':2,'protected':0,'unchanged':0,'missing_date':0,'eligible':2,'selected':2,'limited':0,'updated':2})
        self.clean_preview = CleanTrashPreview(ok=True, supported=True, count=3)
        self.clean_result = CleanTrashResult(ok=True, deleted=3, count=3, errors=[])

    def classify(self, policy_text, overrides, limit, *, progress=None):
        self.calls.append(('classify', policy_text, overrides, limit))
        if progress:
            progress('llm_batch_start', {'index':0,'batch_size':1})
        return ClassifyResult(ok=True, run_id='r1', counts={'total':1,'classified':1,'cache_hits':0,'errors':0}, fetched=1)

    def review(self, limit):
        self.calls.append(('review', limit))
        return ReviewResult(ok=True, rows=[ReviewRow('m1','Promotions','trash','Subj')])

    def report(self, limit):
        self.calls.append(('report', limit))
        return ReportResult(ok=True, counts={'total': 1})

    def preview_apply(self, limit):
        self.calls.append(('preview_apply', limit))
        return ApplyPreview(ok=True, pending=1, by_action={'trash':1})

    def apply(self, limit, *, confirmed=False, progress=None):
        self.calls.append(('apply', limit, confirmed))
        self.apply_confirmed.append(confirmed)
        if not confirmed:
            return ApplyResult(ok=False, error='Refusing to apply without confirmation.')
        return ApplyResult(ok=True, run_id='run-1', counts={'planned':1,'applied':1,'skipped':0,'errors':0,'refused':0})

    def undo(self, run_id):
        self.calls.append(('undo', run_id))
        return UndoResult(ok=True, counts={'undone':1,'skipped':0,'errors':0})

    def preview_override(self, action, filters):
        self.calls.append(('preview_override', action, filters))
        return self.override_preview

    def apply_override(self, action, filters, *, confirmed=False):
        self.calls.append(('apply_override', action, filters, confirmed))
        self.override_confirmed.append(confirmed)
        if not confirmed:
            return OverrideApplyResult(ok=False, action=action.value, category=filters.category.value, filters=filters.as_dict(), error='Refusing to rewrite without confirmation.')
        return self.override_apply

    def preview_clean_trash(self, spec):
        self.calls.append(('preview_clean_trash', spec))
        return self.clean_preview

    def clean_trash(self, spec, *, confirmed=False):
        self.calls.append(('clean_trash', spec, confirmed))
        self.clean_confirmed.append(confirmed)
        if not confirmed:
            return CleanTrashResult(ok=False, error='Refusing to permanently delete without confirmation.')
        return self.clean_result

    def close(self):
        self.closed += 1
