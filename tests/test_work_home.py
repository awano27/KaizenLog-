"""Exercise the real Tk widgets against a temporary vault (when a desktop is available)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from time import monotonic, sleep
import tkinter as tk

import pytest

from kaizenlog import home_service, journal_service
from kaizenlog.config import Config
from kaizenlog.home_gui import HomeController, HomeView, ResultQueue
from kaizenlog.human_input import load_human_day


def test_home_daily_to_month_with_confirmation(tmp_path, monkeypatch):
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("No Tk display available")
    root.withdraw()
    cfg = Config(vault_dir=tmp_path)
    friday, monday = date(2026, 12, 11), date(2026, 12, 14)
    with ThreadPoolExecutor(max_workers=2) as pool:
        view = HomeView(root)
        controller = HomeController(cfg, service=home_service, journal=journal_service,
                                    view=view, root=root, scheduler=root, executor=pool, queue=ResultQueue())
        view.bind_controller(controller)
        view.set_setup_available(False)

        def settle():
            limit = monotonic() + 8
            while controller._busy and monotonic() < limit:
                root.update()
                sleep(0.01)
            assert not controller._busy
            assert not view._error

        try:
            controller.load(friday)
            settle()
            view.work_project.set("CSV")
            view.work_outcome.insert(0, "文字化けを再現")
            view.work_next.insert(0, "Excelで確認")
            monkeypatch.setattr(view, "ask_confirmation", lambda *_: False)
            view.finish_button.invoke()
            assert not list(tmp_path.iterdir())
            monkeypatch.setattr(view, "ask_confirmation", lambda *_: True)
            view.finish_button.invoke()
            settle()
            assert "日報ドラフト" in view.work_text.get("1.0", "end")
            assert "保存しました" in str(view.status_label.cget("text"))
            controller.load(monday)
            settle()
            assert not view.work_next.get()
            assert "Excelで確認" in view.resume_combo.get()
            view.resume_button.invoke()
            settle()
            assert "Excelで確認" in view.work_text.get("1.0", "end")
            assert view.resume_button.instate(["disabled"])
            view.rule_entry.insert(0, "再現方法を先に残す")
            view._keep_rule()
            settle()
            assert "再現方法を先に残す" in view.review_text.get("1.0", "end")
            assert "再開" in view.history_text.get("1.0", "end")
            view.month_button.invoke()
            settle()
            month = view.history_text.get("1.0", "end")
            assert "2026-12 の実績" in month and "文字化けを再現" in month
            assert "再現方法を先に残す" not in month
            assert load_human_day(cfg, monday).revision == 2
        finally:
            controller.close()
