"""Project an explicitly approved work report into its own daily-note section."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date
from hashlib import sha256
from html import escape, unescape
from pathlib import Path
from typing import Literal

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
_EDITS_PREFIX = "<!-- work-edits:v1 "
Choice = Literal["keep", "replace"]


def _lines(text: str) -> list[str]:
    # Treat Unicode line breaks as new lines too, including in quoted Markdown.
    return (text + "\n").splitlines()


def _consume(counts: Counter[str], key: str) -> bool:
    if not counts[key]:
        return False
    counts[key] -= 1
    return True


def _difference(lines: list[str], other: list[str]) -> tuple[str, ...]:
    """Show the actual changed lines, in order, including repeated sentences."""
    counts = Counter(other)
    return tuple(line for line in lines if not _consume(counts, line))


@dataclass(frozen=True, slots=True)
class EntryPreview:
    day: date
    path: Path
    text: str
    generated: str
    previous: str | None
    kept: str
    legacy: bool
    _carried: tuple[str, ...] = field(repr=False)
    _resolution: DailyNoteResolution = field(repr=False)
    _destination: Path = field(repr=False)
    _before: bytes | None = field(repr=False)

    @property
    def removed(self) -> tuple[str, ...]:
        return _difference(_lines(self.previous), _lines(self.text)) if self.previous is not None else ()

    @property
    def removed_if_kept(self) -> tuple[str, ...]:
        return _difference(_lines(self.previous), _lines(self.kept)) if self.previous is not None else ()

    @property
    def added(self) -> tuple[str, ...]:
        return _difference(_lines(self.text), _lines(self.previous) if self.previous is not None else [])


def _fingerprint(line: str) -> str:
    return sha256(line.encode("utf-8")).hexdigest()


def _edits(text: str, generated: str, carried: tuple[str, ...]) -> str:
    # Store only indices into the visible text and digests of omitted source lines.
    # The section signature covers this comment as well as the quoted report.
    lines = _lines(text)
    visible, source = Counter(lines), Counter(_lines(generated))
    # A later check may generate the exact sentence someone already added by hand.
    # Keep one copy with its existing origin; a later unshare must not erase it.
    handwritten = (visible - source) | Counter(carried)
    manual = [i for i in reversed(range(len(lines))) if _consume(handwritten, lines[i])]
    manual.reverse()
    omitted = [_fingerprint(line) for line in (source - visible).elements()]
    return _EDITS_PREFIX + json.dumps([manual, omitted], separators=(",", ":")) + " -->"


@dataclass(frozen=True, slots=True)
class _Previous:
    lines: list[str]
    manual: set[int] | None  # None for the original format, which has no edit metadata.
    omitted: list[str]

    @property
    def carried(self) -> tuple[str, ...]:
        return tuple(self.lines[i] for i in sorted(self.manual or ()))

    def merge(self, text: str, generated: str) -> str:
        # Keep a deletion or rewording only while its original source line still exists.
        # An old generated result (e.g. sharing revoked) is never copied as a user note.
        submitted = _lines(text)
        source_count = Counter(_lines(generated))
        # Where the user already changed how many copies of a sentence to keep,
        # do not subtract the same deletion a second time on the next save.
        submitted_count = Counter(submitted)
        suppressed = Counter(self.omitted)
        current = [
            s for s in submitted
            if submitted_count[s] != source_count[s] or not _consume(suppressed, _fingerprint(s))
        ]
        manual = self.manual if self.manual is not None else set(range(len(self.lines)))
        if text != generated and not text.startswith(generated + "\n"):
            # A surviving automatic line may also have an intentionally identical
            # handwritten twin. Reserve the automatic occurrences before matching
            # notes already present in the edited draft, including newly matching text.
            carry = [line for i, line in enumerate(self.lines) if i in manual]
            previous_auto = Counter(self.lines) - Counter(carry)
            available = Counter(current) - (previous_auto & source_count)
            current.extend(line for line in carry if not _consume(available, line))
            return "\n".join(current)
        # For a regenerated draft (possibly with a new postscript), preserve
        # the saved order and put new lines after the existing handwriting.
        available = Counter(current)
        kept = []
        for i, line in enumerate(self.lines):
            if i in manual:
                _consume(available, line)
                kept.append(line)
            elif _consume(source_count, line) and _consume(available, line):
                kept.append(line)
        kept.extend(s for s in current if _consume(available, s))
        return "\n".join(kept)


def _signature(body: str, *, legacy: bool = False) -> str:
    # RC3 compares the entire marker. Version it so older writers refuse to
    # overwrite a report whose handwritten lines they cannot distinguish.
    version = "" if legacy else "v2:"
    return f"{_DIGEST_PREFIX}{version}{sha256(body.encode('utf-8')).hexdigest()} -->"


def _validate_section(content: str, day: date) -> _Previous | None:
    """Refuse to replace unknown, damaged or manually edited content."""
    # A pasted block (or a missing legacy end tag) may leave the insertion
    # point inside a section that is owned by another journal writer.
    prefix = content.partition(_START)[0]
    for marker in vault.SECTION_ORDER:
        if prefix.rfind(vault._start_tag(marker)) > prefix.rfind(vault._end_tag(marker)):
            raise ValueError("ほかの管理区間の中には書き込めません。日誌の区切りを確認してください。")
    counts = content.count(_START), content.count(_END), content.count(_DIGEST_PREFIX)
    if counts == (0, 0, 0) and f"<!-- {_MARKER}" not in content:
        return None
    span = vault._find_section_span(content, _MARKER)
    if counts != (1, 1, 1) or span is None or content.count(f"<!-- {_MARKER}") != 2:
        raise ValueError("日誌の確認結果欄の区切りが重複または破損しています。日誌を確認してください。")
    start, end = span
    section = content[start + len(_START) : end - len(_END)].replace("\r\n", "\n")
    body, _, signature = section[1:-1].rpartition("\n")
    versioned = signature.startswith(_DIGEST_PREFIX + "v2:")
    if (
        not section.startswith("\n") or not section.endswith("\n")
        or signature != _signature(body, legacy=not versioned)
    ):
        raise ValueError(
            "日誌の確認結果欄が編集されています。手書きを欄の外に移し、元の内容を確認してください。"
        )
    heading = f"## 作業の確認結果（{day}）\n\n"
    if not body.startswith(heading):
        raise ValueError("別の日の確認結果があるため反映を止めました。日誌の保存先を確認してください。")
    quoted = body[len(heading) :].split("\n")
    manual, omitted = None, []
    invalid = "日誌の確認結果欄の形式が不明です。元の内容を確認してください。"
    if quoted[-1].startswith(_EDITS_PREFIX) and quoted[-1].endswith(" -->"):
        try:
            indices, omitted = json.loads(quoted.pop()[len(_EDITS_PREFIX) : -4])
            if (
                not isinstance(indices, list)
                or any(type(i) is not int or not 0 <= i < len(quoted) for i in indices)
                or not isinstance(omitted, list)
                or any(not re.fullmatch("[0-9a-f]{64}", digest) for digest in omitted)
            ):
                raise ValueError
            manual = set(indices)
        except (ValueError, TypeError) as exc:
            raise ValueError(invalid) from exc
    if (versioned and manual is None) or not quoted or any(not s.startswith("> ") for s in quoted):
        raise ValueError(invalid)
    return _Previous([unescape(s[2:]) for s in quoted], manual, omitted)


def preview_entry(cfg: Config, day: date, text: str, *, generated: str | None = None) -> EntryPreview:
    """Compare both choices against one immutable read without creating a note or lock."""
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
    previous = _validate_section(content, day)
    generated = text if generated is None else generated
    return EntryPreview(
        day=day,
        path=path,
        text=text,
        generated=generated,
        previous="\n".join(previous.lines) if previous else None,
        kept=previous.merge(text, generated) if previous else text,
        legacy=bool(previous and previous.manual is None),
        _carried=previous.carried if previous else (),
        _resolution=resolution,
        _destination=path.resolve(),
        _before=before,
    )


def _render(preview: EntryPreview, choice: Choice | None) -> str:
    if choice is None and preview.legacy:
        raise ValueError("旧形式の日報です。前回の本文を確認して更新方法を選んでください。")
    if choice not in (None, "keep", "replace"):
        raise ValueError("日誌の更新方法を選んでください。")
    text = preview.text if choice == "replace" else preview.kept
    if not text.strip():
        raise ValueError("前回の削除を反映すると空欄になります。日報に文を加えてください。")
    before = preview._before
    content = before.decode("utf-8") if before is not None else vault.default_frontmatter(preview.day) + "\n"

    # Memory scans every line for KZN checkboxes. Quote even blank lines and
    # escape embedded HTML comments and Markdown image embeds in edited text.
    quoted = "\n".join("> " + escape(s, quote=False).replace("![", "&#33;[") for s in _lines(text))
    metadata = _edits(text, preview.generated, () if choice == "replace" else preview._carried)
    body = f"## 作業の確認結果（{preview.day}）\n\n{quoted}\n{metadata}"
    return vault.upsert_section(content, _MARKER, f"{body}\n{_signature(body)}", position="bottom")


def _already_saved(cfg: Config, preview: EntryPreview, after: str) -> bool:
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
        and preview.path.read_bytes() == after.encode("utf-8")
    )


def save_entry(cfg: Config, preview: EntryPreview, *, choice: Choice | None = None) -> Path:
    """Commit only the previewed bytes under the lock shared with all journal writers."""
    after = _render(preview, choice)
    try:
        with vault.DailyNoteStore(cfg).locked_note(
            preview.day,
            expected_resolution=preview._resolution,
            expected_bytes=preview._before,
        ) as (path, content):
            if path != preview.path or path.resolve() != preview._destination:
                raise ValueError("日誌の保存先が変更されました。もう一度内容を確認してください。")
            if content != after:
                actual = path.read_bytes() if path.is_file() else None
                if actual != preview._before:
                    raise ValueError("日誌が変更されました。もう一度内容を確認してください。")
                vault.atomic_write_text(path, after, newline="")
    except (ValueError, RuntimeError):
        if not _already_saved(cfg, preview, after):
            raise
    return preview.path
