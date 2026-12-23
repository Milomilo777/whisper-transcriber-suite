"""The app shows an engine line to the person only when the engine marked it "WARN:"
(app/domain/status_line.py). A new line that says something failed has to choose."""
from __future__ import annotations

import ast
from pathlib import Path

from app.domain.log_line import reads_like_error

_CORE = Path(__file__).parents[2] / "core"
_FILES = ["transcriber.py", "denoise.py", "separator.py", "collapse_rescue.py", *(
    f"backends/{path.name}" for path in (_CORE / "backends").glob("*.py"))]
#: For the details only, on purpose: the beginning of the line and why.
_QUIET = {
    "Note:": "marked as such",
    "Task cancelled": "the person did that",
    "CUDA decode failed; retrying": "the GPU notice of the app says it",
    "Could not read a suspect stretch again": "the transcript is as good as without the check",
    "Could not cache vocals stem": "the next run separates the voice again",
    "Speaker detection failed": "said when the job ends, with the transcript",
    "Hallucination detector failed": "a hint in the viewer less",
}


def _literal(node: ast.expr) -> str:
    if isinstance(node, ast.JoinedStr):
        return "".join(part.value if isinstance(part, ast.Constant) else "{}" for part in node.values)
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def test_every_engine_line_about_a_failure_says_whether_the_person_needs_it():
    unmarked = []
    for name in _FILES:
        for node in ast.walk(ast.parse((_CORE / name).read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            called = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            text = _literal(node.args[0])
            if called in ("log", "log_cb") and reads_like_error(text) and not text.startswith(
                    ("WARN:", "ERROR:", *_QUIET)):
                unmarked.append(f"{name}:{node.lineno}: {text}")
    assert unmarked == []
