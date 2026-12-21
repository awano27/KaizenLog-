"""Local interruption records must survive a restart without touching legacy data."""

import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from kaizenlog.config import Config, load_config
from kaizenlog.workspace import Board, Conflict, setup_local

FRIDAY = datetime(2026, 12, 11, 10, 20, tzinfo=ZoneInfo("Asia/Tokyo"))


def test_empty_read_setup_and_creation_race(tmp_path):
    vault = tmp_path / "保存先"
    cfg = Config(vault_dir=vault)
    assert Board(cfg).tasks() == ()
    assert not vault.exists()
    path = tmp_path / "AppData" / "config.toml"
    setup_local(vault, path)
    original = path.read_bytes()
    assert load_config(str(path)).vault_dir == vault
    assert load_config(str(path)).llm.backend == "none"
    with pytest.raises(Conflict):
        setup_local(tmp_path / "別", path)
    assert original == path.read_bytes()
    assert not (tmp_path / "別").exists()
    assert not list(vault.iterdir())


def test_individual_work_same_day_weekend_and_restart(tmp_path):
    now = FRIDAY
    cfg = Config(vault_dir=tmp_path)
    board = Board(cfg, now=lambda: now)
    first = board.create("CSVの表示", project="受注管理", next_step="Excelを開く")
    first = board.add_check(first, "氏名を読めるか")
    second = board.create("速度", project="受注管理")
    assert first.id != second.id
    assert first.paused_at == FRIDAY
    now += timedelta(minutes=40)
    reopened = Board(cfg, now=lambda: now)
    assert reopened.tasks() == (second, first)
    resumed = reopened.resume(first)
    assert resumed.status == "active"
    assert resumed.checks == first.checks
    assert reopened.resume(resumed) == resumed
    assert len(reopened.history(first.id)) == 3
    with pytest.raises(Conflict):
        board.resume(first)
    now += timedelta(minutes=6)
    paused = reopened.pause(resumed)
    assert paused.paused_at == now
    assert paused.status == "paused"
    now += timedelta(days=31)
    assert Board(cfg, now=lambda: now).resume(paused).checks[0].label == "氏名を読めるか"
    assert reopened.tasks()[1] == second
    done = board.complete(second)
    assert done.status == "done"
    assert board.reopen(done).status == "paused"
    assert not (tmp_path / ".kaizenlog" / "human").exists()
    assert not cfg.daily_notes_path.exists()


def test_idempotent_create_and_concurrent_edits(tmp_path):
    board = Board(Config(vault_dir=tmp_path))
    task = board.create("再現手順", task_id="a" * 32)
    assert board.create("再現手順", task_id=task.id) == task
    with pytest.raises(Conflict):
        board.create("別の作業", task_id=task.id)

    def attempt(value):
        try:
            return board.edit(task, title="切り分け", progress=value)
        except Conflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ("A", "B")))
    assert results.count(None) == 1
    (new,) = board.tasks()
    assert new.revision == 2 and new in results
    assert board.edit(new, progress=new.progress) == new
    assert len(board.history(task.id)) == 2
    with pytest.raises(Conflict):
        board.add_check(task, "古い表示")


def test_lost_writer_and_broken_database_are_safe(tmp_path):
    cfg = Config(vault_dir=tmp_path)
    board = Board(cfg)
    task = board.create("明細を開く")
    code = (
        "import os,sqlite3,sys\n"
        "db=sqlite3.connect(sys.argv[1])\n"
        "db.execute('BEGIN IMMEDIATE')\n"
        "db.execute('DELETE FROM events')\n"
        "os._exit(23)\n"
    )
    assert (
        subprocess.run([sys.executable, "-c", code, str(board.path)], timeout=12, check=False).returncode
        == 23
    )
    assert Board(cfg).tasks() == (task,)
    board.path.write_bytes(b"not a database")
    with pytest.raises((sqlite3.DatabaseError, ValueError)):
        board.create("上書き禁止")
    assert board.path.read_bytes() == b"not a database"


def test_first_write_interrupted_before_schema_commit_can_be_retried(tmp_path):
    board = Board(Config(vault_dir=tmp_path))
    board.path.parent.mkdir()
    code = (
        "import os,sqlite3,sys\n"
        "db=sqlite3.connect(sys.argv[1])\n"
        "db.execute('BEGIN IMMEDIATE')\n"
        "db.execute('CREATE TABLE events (id TEXT)')\n"
        "os._exit(24)\n"
    )
    assert (
        subprocess.run([sys.executable, "-c", code, str(board.path)], timeout=12, check=False).returncode
        == 24
    )
    assert board.tasks() == ()
    task = board.create("入力し直せる")
    assert board.tasks() == (task,)


def test_refuse_more_writes_when_a_current_record_is_unreadable(tmp_path):
    board = Board(Config(vault_dir=tmp_path))
    board.create("架空の記録")
    with sqlite3.connect(board.path) as db:
        db.execute("UPDATE events SET payload='{}'")
    db.close()
    with pytest.raises(ValueError):
        board.tasks()
    with pytest.raises(ValueError):
        board.create("再送")
    with sqlite3.connect(board.path) as db:
        assert db.execute("SELECT COUNT(*) FROM events").fetchone() == (1,)
    db.close()


def test_document_only_relink_change_loss_and_explicit_open(tmp_path, monkeypatch):
    from kaizenlog import work_files

    doc = tmp_path / "受注.csv"
    doc.write_text("code\n00127", encoding="utf-8")
    opened = []
    monkeypatch.setattr(work_files, "open_local", lambda path, stamp: opened.append((path, stamp)))
    board = Board(Config(vault_dir=tmp_path))
    task = board.create(path=doc)
    assert task.title == doc.name
    task = board.add_check(task, "先頭のゼロ")
    task = board.resume(task)
    assert opened == []
    board.open(task)
    assert opened == [(doc, task.stamp)]
    assert board.tasks() == (task,)
    old = doc.stat()
    doc.write_text("code\n11127", encoding="utf-8")
    os.utime(doc, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert board.inspect(task) == "changed"
    new = board.attach(task, doc)
    assert new.stamp != task.stamp
    assert board.inspect(new) == "current"
    moved = doc.rename(tmp_path / "移動.csv")
    assert board.inspect(new) == "missing"
    fixed = board.attach(new, moved)
    assert board.inspect(fixed) == "current"
    assert fixed.title == moved.name
    assert fixed.target == str(moved)
    with pytest.raises(Conflict):
        board.open(new)
    assert len(opened) == 1
    folder = board.create(path=tmp_path)
    assert board.inspect(folder) == "current"


@pytest.mark.skipif(os.name != "nt", reason="Windows drive types")
def test_no_network_drive_or_unc_probe_on_setup_or_read(tmp_path, monkeypatch):
    from kaizenlog import work_files

    monkeypatch.setattr(work_files, "_drive_type", lambda anchor: 4)
    for network in (tmp_path / "remote", Path(r"\\example.invalid\share\vault")):
        with pytest.raises(ValueError):
            setup_local(network, tmp_path / "setup.toml")
        with pytest.raises(ValueError):
            Board(Config(vault_dir=network)).tasks()
    assert not list(tmp_path.iterdir())


def test_invalid_operations_leave_no_partial_input(tmp_path):
    board = Board(Config(vault_dir=tmp_path))
    for text in ("", " ", "\x00", "a" * 10000):
        with pytest.raises(ValueError):
            board.create(text)
    assert not board.path.exists()
    task = board.create("記録")
    with pytest.raises(ValueError):
        board.add_check(task, "  ")
    with pytest.raises(ValueError):
        board.edit(task, title="")
    assert board.tasks() == (task,)


def test_legacy_human_data_and_notes_untouched(tmp_path):
    from kaizenlog.work_history import load_work_history
    from kaizenlog.work_service import finish_operation, save_work

    cfg = Config(vault_dir=tmp_path)
    day = FRIDAY.date()
    assert save_work(cfg, finish_operation(day, "受注", "済", "来週"), expected_revision=0).status == "saved"
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    board = Board(cfg, now=lambda: FRIDAY)
    board.resume(board.create("今すぐ", project="受注"))
    assert all(p.read_bytes() == raw for p, raw in before.items())
    assert not load_work_history(cfg, day).pending()
    assert load_work_history(cfg, day + timedelta(days=3)).pending()[0].next_action == "来週"


def test_refuse_storage_redirected_out_of_vault(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (root / ".kaizenlog").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Creating symlinks is disabled")
    with pytest.raises(ValueError):
        Board(Config(vault_dir=root)).create("メモ")
    assert not list(outside.iterdir())


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions only")
def test_redirected_work_database_is_not_created_through_windows_junction(tmp_path):
    import _winapi

    vault, outside = tmp_path / "vault", tmp_path / "outside"
    vault.mkdir()
    outside.mkdir()
    try:
        _winapi.CreateJunction(str(outside), str(vault / ".kaizenlog"))
    except OSError as exc:
        pytest.skip(f"Windows cannot create a directory junction here: {exc}")
    with pytest.raises(ValueError):
        Board(Config(vault_dir=vault)).create("架空の中断")
    assert not list(outside.iterdir())
