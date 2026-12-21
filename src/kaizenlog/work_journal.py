"""Project an explicitly approved work report into its own daily-note section."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from hashlib import sha256
from html import escape
from pathlib import Path

from . import vault
from .config import Config
from .note_paths import (
    DailyNoteResolution,
    DailyNoteResolutionError,
    resolve_daily_note,
)

_MARKER = "kaizenlog:work-checks"
_START = vault._start_tag(_MARKER)
_END = vault._end_tag(_MARKER)
_DIGEST_PREFIX = "<!-- work-checks-sha256:"


@dataclass(frozen=True, slots=True)
class EntryPreview:
    day: date
    path: Path
    text: str
    _resolution: DailyNoteResolution = field(repr=False)
    _destination: Path = field(repr=False)
    _before: bytes | None = field(repr=False)
    _after: str = field(repr=False)


def _signature(body: str) -> str:
    return f"{_DIGEST_PREFIX}{sha256(body.encode('utf-8')).hexdigest()} -->"


def _validate_section(content: str, day: date) -> None:
    """Refuse to replace unknown, damaged or manually edited content."""
    # A pasted block (or a missing legacy end tag) may leave the insertion
    # point inside a section that is owned by another journal writer.
    prefix = content.partition(_START)[0]
    for marker in vault.SECTION_ORDER:
        if prefix.rfind(vault._start_tag(marker)) > prefix.rfind(vault._end_tag(marker)):
            raise ValueError("ほかの管理区間の中には書き込めません。日誌の区切りを確認してください。")
    counts = content.count(_START), content.count(_END), content.count(_DIGEST_PREFIX)
    if counts == (0, 0, 0) and f"<!-- {_MARKER}" not in content:
        return
    span = vault._find_section_span(content, _MARKER)
    if counts != (1, 1, 1) or span is None or content.count(f"<!-- {_MARKER}") != 2:
        raise ValueError("日誌の確認結果欄の区切りが重複または破損しています。日誌を確認してください。")
    start, end = span
    section = content[start + len(_START) : end - len(_END)].replace("\r\n", "\n")
    body, _, signature = section[1:-1].rpartition("\n")
    if not section.startswith("\n") or not section.endswith("\n") or signature != _signature(body):
        raise ValueError(
            "日誌の確認結果欄が編集されています。手書きを欄の外に移し、元の内容を確認してください。"
        )
    if not body.startswith(f"## 作業の確認結果（{day}）\n"):
        raise ValueError("別の日の確認結果があるため反映を止めました。日誌の保存先を確認してください。")


def preview_entry(cfg: Config, day: date, text: str) -> EntryPreview:
    """Prepare the exact file replacement without creating a note, directory or lock."""
    if not text.strip() or "\0" in text:
        raise ValueError("日誌に反映する文章を確認してください。")
    resolution = resolve_daily_note(cfg, day)
    path = resolution.path
    if resolution.status not in ("selected", "missing") or path is None:
        raise DailyNoteResolutionError(resolution)
    before = path.read_bytes() if resolution.status == "selected" else None
    try:
        content = before.decode("utf-8") if before is not None else vault.default_frontmatter(day) + "\n"
    except UnicodeDecodeError as exc:
        raise ValueError("日誌が UTF-8 で読み取れないため、反映を中止しました。") from exc
    _validate_section(content, day)

    # Memory scans every line for KZN checkboxes. Quote even blank lines and
    # escape embedded HTML comments and Markdown image embeds in edited text.
    quoted = "\n".join("> " + escape(line, quote=False).replace("![", "&#33;[") for line in text.splitlines())
    body = f"## 作業の確認結果（{day}）\n\n" + quoted
    after = vault.upsert_section(content, _MARKER, f"{body}\n{_signature(body)}", position="bottom")
    return EntryPreview(day, path, text, resolution, path.resolve(), before, after)


def _already_saved(cfg: Config, preview: EntryPreview) -> bool:
    """Allow a retry after a successful replace whose acknowledgement was lost."""
    expected = preview._resolution
    if expected.status == "missing":
        expected = replace(
            expected,
            status="selected",
            candidates=tuple(
                replace(c, exists=True) if c.path == preview.path else c for c in expected.candidates
            ),
        )
    return (
        resolve_daily_note(cfg, preview.day) == expected
        and preview.path.resolve() == preview._destination
        and preview.path.read_bytes() == preview._after.encode("utf-8")
    )


def save_entry(cfg: Config, preview: EntryPreview) -> Path:
    """Commit only the previewed bytes under the lock shared with all journal writers."""
    try:
        with vault.DailyNoteStore(cfg).locked_note(
            preview.day,
            expected_resolution=preview._resolution,
            expected_bytes=preview._before,
        ) as (path, content):
            if path != preview.path or path.resolve() != preview._destination:
                raise ValueError("日誌の保存先が変更されました。もう一度内容を確認してください。")
            if content != preview._after:
                actual = path.read_bytes() if path.is_file() else None
                if actual != preview._before:
                    raise ValueError("日誌が変更されました。もう一度内容を確認してください。")
                vault.atomic_write_text(path, preview._after, newline="")
    except (ValueError, RuntimeError):
        if not _already_saved(cfg, preview):
            raise
    return preview.path
