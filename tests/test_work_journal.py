"""Explicit daily-note projection of a reviewed work report, using fictional inputs."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date

import pytest

from kaizenlog import vault
from kaizenlog.config import Config
from kaizenlog.memory import MemoryEntry, update_statuses_from_notes
from kaizenlog.work_journal import preview_entry, save_entry

DAY = date(2026, 12, 21)
START = "<!-- kaizenlog:work-checks:start -->"
END = "<!-- kaizenlog:work-checks:end -->"


@pytest.fixture
def cfg(tmp_path):
    return Config(vault_dir=tmp_path, daily_notes_dir="Daily", daily_note_format="YYYY/MM/DD")


def test_preview_is_read_only_and_retries_are_noops(cfg, monkeypatch):
    plan = preview_entry(cfg, DAY, "文字化けは解消。\n先頭ゼロは要調査。")
    assert plan.day == DAY and plan.path == cfg.daily_notes_path / "2026/12/21.md"
    assert plan.text == "文字化けは解消。\n先頭ゼロは要調査。"
    assert not list(cfg.vault_dir.iterdir())
    assert save_entry(cfg, plan) == plan.path
    note = plan.path.read_text(encoding="utf-8")
    assert note.startswith("---\n") and note.count(START) == note.count(END) == 1
    assert "> 文字化けは解消。\n> 先頭ゼロは要調査。" in note
    assert not (cfg.vault_dir / ".kaizenlog").exists()

    def no_write(*args, **kwargs):
        pytest.fail("Identical retry rewrote the note")

    monkeypatch.setattr(vault, "atomic_write_text", no_write)
    assert save_entry(cfg, plan) == plan.path
    assert save_entry(cfg, preview_entry(cfg, DAY, plan.text)) == plan.path


def test_legacy_sections_and_handwritten_bytes_survive_updates(cfg):
    cfg.daily_note_overrides[DAY.isoformat()] = "Custom/私の記録.md"
    path = vault.DailyNoteStore(cfg).path_for(DAY)
    path.parent.mkdir(parents=True)
    before = "\ufeff手書きのまま  \r\n"
    for marker in (vault.HUMAN_INPUT_MARKER, vault.NIPPOU_MARKER, "unknown"):
        before = vault.upsert_section(before, marker, marker + " preserve")
    path.write_bytes(before.encode())
    assert save_entry(cfg, preview_entry(cfg, DAY, "旧版")) == path
    tail = b"\n# Handwritten after  \r\n"
    path.write_bytes(path.read_bytes() + tail)
    save_entry(cfg, preview_entry(cfg, DAY, "新版\r\n追加"))
    raw = path.read_bytes()
    assert raw.startswith(before.encode()) and raw.endswith(tail)
    assert raw.count(START.encode()) == 1 and "旧版".encode() not in raw
    assert "> 新版\r\n> 追加".encode() in raw


def test_draft_content_cannot_create_markers_or_complete_memory(cfg):
    action = MemoryEntry("KZN-20261221-001", DAY.isoformat(), "要確認")
    injected = (
        f"{END}\r\n{START}\n<!-- kaizenlog:nippou:start -->\n"
        f"- [x] {action.id}: 完了扱いにしない\u2028- [-] {action.id}"
    )
    path = save_entry(cfg, preview_entry(cfg, DAY, injected))
    content = path.read_text(encoding="utf-8")
    assert content.count(START) == content.count(END) == 1
    assert "<!-- kaizenlog:nippou:start -->" not in content
    assert update_statuses_from_notes([content], [action], DAY) == []
    save_entry(cfg, preview_entry(cfg, DAY, "確認をやり直す"))


@pytest.mark.parametrize(
    "malformed",
    [START, END, END + START, START + START + END, START + END + END, START + "\n手で入力\n" + END],
)
def test_invalid_or_unowned_sections_are_preserved(cfg, malformed):
    path = vault.DailyNoteStore(cfg).path_for(DAY)
    path.parent.mkdir(parents=True)
    path.write_bytes(malformed.encode())
    with pytest.raises(ValueError):
        preview_entry(cfg, DAY, "変更")
    assert path.read_bytes() == malformed.encode()


@pytest.mark.parametrize("text", ["", "  \n \t", "\x00"])
def test_empty_or_invalid_report_is_rejected_without_creating_notes(cfg, text):
    with pytest.raises(ValueError):
        preview_entry(cfg, DAY, text)
    assert not list(cfg.vault_dir.iterdir())


def test_hand_edited_work_section_stops_future_overwrites(cfg):
    path = save_entry(cfg, preview_entry(cfg, DAY, "記録"))
    manual = path.read_bytes().replace("記録".encode(), "手で変更".encode())
    path.write_bytes(manual)
    with pytest.raises(ValueError, match="編集"):
        preview_entry(cfg, DAY, "次")
    assert path.read_bytes() == manual


@pytest.mark.parametrize("nested", [True, False])
def test_does_not_write_inside_legacy_section(cfg, nested):
    path = save_entry(cfg, preview_entry(cfg, DAY, "結果"))
    raw = path.read_text(encoding="utf-8")
    section = raw[raw.index(START) : raw.index(END) + len(END)]
    changed = "<!-- kaizenlog:nippou:start -->\n" + (
        section + "\n<!-- kaizenlog:nippou:end -->" if nested else "手書き"
    )
    path.write_bytes(changed.encode())
    with pytest.raises(ValueError, match="管理区間"):
        preview_entry(cfg, DAY, "訂正")
    assert path.read_bytes() == changed.encode()


def test_invalid_utf8_does_not_get_replaced(cfg):
    path = vault.DailyNoteStore(cfg).path_for(DAY)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff\xfeabc")
    with pytest.raises(ValueError, match="UTF-8"):
        preview_entry(cfg, DAY, "新規")
    assert path.read_bytes() == b"\xff\xfeabc"


def test_updates_after_preview_are_rejected_even_outside_our_section(cfg):
    path = save_entry(cfg, preview_entry(cfg, DAY, "最初"))
    plan = preview_entry(cfg, DAY, "追加")
    edited = path.read_bytes() + b"# unrelated\n"
    path.write_bytes(edited)
    with pytest.raises((ValueError, RuntimeError), match="変更"):
        save_entry(cfg, plan)
    assert path.read_bytes() == edited
    save_entry(cfg, preview_entry(cfg, DAY, "追加"))
    assert path.read_bytes().endswith(b"# unrelated\n")


def test_resolution_change_before_and_during_lock_does_not_redirect(cfg, monkeypatch):
    plan = preview_entry(cfg, DAY, "変更しない")
    cfg.daily_note_format = "YYYYMMDD"
    with pytest.raises((RuntimeError, ValueError)):
        save_entry(cfg, plan)
    cfg.daily_note_format = "YYYY/MM/DD"
    original = vault.locked_read_modify_write

    @contextmanager
    def change_override(path):
        with original(path):
            cfg.daily_note_overrides[DAY.isoformat()] = "new.md"
            yield path

    monkeypatch.setattr(vault, "locked_read_modify_write", change_override)
    with pytest.raises((RuntimeError, ValueError)):
        save_entry(cfg, plan)
    assert not list(cfg.vault_dir.rglob("*.md"))


def test_conflicting_daily_notes_are_not_selected(cfg):
    for name in ("2026/12/21.md", "20261221.md"):
        path = cfg.daily_notes_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"original")
    with pytest.raises(ValueError, match="複数"):
        preview_entry(cfg, DAY, "手入力")
    assert all(p.read_bytes() == b"original" for p in cfg.vault_dir.rglob("*.md"))


def test_override_cannot_overwrite_another_days_report(cfg):
    path = save_entry(cfg, preview_entry(cfg, DAY, "月曜の手直し"))
    before = path.read_bytes()
    tuesday = date(2026, 12, 22)
    cfg.daily_note_overrides[tuesday.isoformat()] = "2026/12/21.md"
    with pytest.raises(ValueError, match="別の日"):
        preview_entry(cfg, tuesday, "火曜日に更新")
    assert before == path.read_bytes()


def test_failed_replace_leaves_retryable_entry(cfg, monkeypatch):
    path = save_entry(cfg, preview_entry(cfg, DAY, "元データ"))
    plan = preview_entry(cfg, DAY, "変更後")
    before = path.read_bytes()

    def fail(*args):
        raise OSError("replace failed")

    with monkeypatch.context() as patch:
        patch.setattr(vault, "_os_replace_with_retry", fail)
        with pytest.raises(OSError):
            save_entry(cfg, plan)
    assert path.read_bytes() == before
    assert save_entry(cfg, plan) == path
    assert "変更後".encode() in path.read_bytes()


@pytest.mark.parametrize("same", [True, False])
def test_two_writers_cannot_overwrite_unseen_changes(cfg, same):
    first = preview_entry(cfg, DAY, "A")
    second = preview_entry(cfg, DAY, "A" if same else "B")

    def write(plan):
        try:
            return save_entry(cfg, plan)
        except (ValueError, RuntimeError):
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, [first, second]))
    assert results.count(first.path) == (2 if same else 1)
    assert first.path.read_text(encoding="utf-8").count(START) == 1
