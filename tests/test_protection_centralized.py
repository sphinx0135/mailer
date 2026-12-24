from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path('src/mailer')
SAFETY = ROOT / 'core' / 'safety.py'
MODELS = ROOT / 'core' / 'models.py'
ENGINE = ROOT / 'core' / 'engine.py'
REASON_ANNOTATION = 'if msg.starred or msg.important is True:'


class _DropNoneComparisons(ast.NodeTransformer):
    """Ignore neutral None checks like `x.important is None` when scanning gates."""

    def visit_Compare(self, node: ast.Compare):
        if len(node.ops) == 1 and isinstance(node.ops[0], (ast.Is, ast.IsNot)):
            if any(isinstance(c, ast.Constant) and c.value is None for c in node.comparators):
                return None
        return self.generic_visit(node)


def _function_lines(tree: ast.AST) -> dict[str, tuple[int, int]]:
    return {
        node.name: (node.lineno, node.end_lineno or node.lineno)
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _has_flag_gate(condition: ast.AST) -> bool:
    remaining = _DropNoneComparisons().visit(ast.parse(ast.unparse(condition), mode='eval').body)
    if remaining is None:
        return False
    leftover = ast.unparse(remaining)
    return 'starred' in leftover or 'important' in leftover


def protection_offenders(path: Path, text: str) -> list[str]:
    """Find protection logic outside core/safety.py (no whole-file exemptions)."""
    if path == SAFETY:
        return []
    offenders: list[str] = []
    tree = ast.parse(text)
    lines = text.splitlines()

    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == 'NEVER_ARCHIVE':
            # models.py may define the constant, never branch on it.
            if path == MODELS and isinstance(node.ctx, ast.Store):
                continue
            offenders.append(f'{path}:{node.lineno}: NEVER_ARCHIVE outside safety')
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in {'is_move_protected', 'coerce_category'}:
            offenders.append(f'{path}:{node.lineno}: duplicate guard definition')

    allowed_reason_lines: set[int] = set()
    if path == ENGINE:
        start, end = _function_lines(tree).get('apply_safety_overrides', (0, 0))
        for lineno in range(start, end + 1):
            if lines[lineno - 1].strip() == REASON_ANNOTATION:
                allowed_reason_lines.add(lineno)

    for node in ast.walk(tree):
        if isinstance(node, (ast.If, ast.IfExp, ast.While)):
            if node.lineno in allowed_reason_lines:
                continue
            if _has_flag_gate(node.test):
                offenders.append(f'{path}:{node.lineno}: direct starred/important gate')
    return offenders


def test_protection_logic_centralized():
    offenders: list[str] = []
    for path in sorted(ROOT.rglob('*.py')):
        offenders.extend(protection_offenders(path, path.read_text(encoding='utf-8')))
    assert offenders == []
    # The shared guard must actually be used by engine and every move-capable provider.
    for path in [ENGINE, ROOT / 'providers' / 'gmail.py', ROOT / 'providers' / 'imap.py', ROOT / 'providers' / 'graph.py']:
        assert 'is_move_protected' in path.read_text(encoding='utf-8')


def test_structure_check_does_not_exempt_engine_file():
    source = 'def apply_action(msg, action):\n    if msg.starred and action == "trash":\n        return False\n'
    assert protection_offenders(ENGINE, source) != []


def test_structure_check_allows_only_reason_annotation_in_apply_safety_overrides():
    allowed = (
        'def apply_safety_overrides(msg, classification, cfg):\n'
        '    ' + REASON_ANNOTATION + '\n'
        '        pass\n'
        '    return classification\n'
    )
    assert protection_offenders(ENGINE, allowed) == []
    outside = 'def other(msg):\n    ' + REASON_ANNOTATION + '\n        pass\n'
    assert protection_offenders(ENGINE, outside) != []


def test_no_utf8_bom_in_python_sources():
    bom = b'\xef\xbb\xbf'
    offenders = [
        str(path)
        for root in ('src/mailer', 'tests')
        for path in Path(root).rglob('*.py')
        if path.read_bytes().startswith(bom)
    ]
    assert offenders == []
