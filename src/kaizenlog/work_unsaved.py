"""Text typed on the home but not saved yet. Kept beside the store, never inside a job."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from . import work_files
from .vault import atomic_write_text
from .workspace import Board


@dataclass(frozen=True)
class Unsaved:
    memo: str = ""
    next_steps: dict[str, str] = field(default_factory=dict)
    checks: dict[str, str] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.memo or self.next_steps or self.checks)


def _path(board: Board) -> Path:
    path = board.path.with_name("home-unsaved.json")
    work_files.validate_storage(path)
    return path


def load(board: Board) -> Unsaved:
    """A damaged file only loses unsaved text. It must not block the saved work."""
    try:
        data = json.loads(_path(board).read_text(encoding="utf-8"))
        kept = Unsaved(data["memo"], data["next_steps"], data["checks"])
        texts = (kept.memo, *kept.next_steps.values(), *kept.checks.values())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return Unsaved()
    return kept if all(isinstance(text, str) for text in texts) else Unsaved()


def save(board: Board, kept: Unsaved) -> None:
    path = _path(board)
    if kept:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(vars(kept), ensure_ascii=False))
    else:
        path.unlink(missing_ok=True)
