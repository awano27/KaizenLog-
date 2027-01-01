from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from kaizenlog.advisor import AdvisorError, BackendUnavailable, generate_text
from kaizenlog.config import LLMConfig, existing_config_candidates
from kaizenlog.runlog import load_runs, log_run, render_status
from kaizenlog.stats import missing_days

NOW = datetime(2026, 7, 6, 21, 30, tzinfo=timezone.utc)


# ---- 実行ログ ----

def test_log_run_and_status(tmp_path):
    log_run(tmp_path, "run", ok=True, duration_seconds=12.3, now=NOW)
    log_run(tmp_path, "run", ok=False, duration_seconds=1.0,
            error="ActivityWatchに接続できません", now=NOW + timedelta(days=1))

    runs = load_runs(tmp_path)
    assert len(runs) == 2
    status = render_status(runs)
    assert "## run" in status
    assert "❌" in status
    assert "最後に成功: 2026-07-0" in status
    assert "ActivityWatchに接続できません" in status


def test_log_run_prunes_old_entries(tmp_path):
    log_run(tmp_path, "run", ok=True, duration_seconds=1.0,
            now=NOW - timedelta(days=200))
    log_run(tmp_path, "run", ok=True, duration_seconds=1.0,
            now=NOW, retention_days=90)
    runs = load_runs(tmp_path)
    assert len(runs) == 1  # 200日前の記録は間引かれる
    assert runs[0]["ts"] == NOW.isoformat()


def test_render_status_empty():
    assert "実行履歴はまだありません" in render_status([])


def test_render_status_shows_v2_operational_correlation_and_value_age():
    """Removing v2 diagnostics or an unparsable-age guard must be visible."""
    status = render_status([
        {
            "schema_version": 2,
            "run_id": "top",
            "ts": "2026-09-01T00:00:00+00:00",
            "command": "run",
            "ok": True,
            "duration_seconds": 1.0,
            "configured_backend": "claude-code-cli",
            "actual_backend": None,
            "reason_codes": ["provider_auth_required"],
            "source_quality": {"input": {"state": "stale", "last_event_at": None}},
        },
        {
            "schema_version": 2,
            "run_id": "health",
            "parent_run_id": "top",
            "ts": "not-a-timestamp",
            "command": "advise_health",
            "ok": True,
            "duration_seconds": 0.1,
            "outcome": "ok",
        },
    ])

    assert "claude-code-cli → 不明" in status
    assert "provider_auth_required" in status
    assert "親 run: top" in status
    assert "入力: state=stale / last_event_at=なし" in status
    assert "提案の最終正常値から: 不明" in status


def test_load_runs_skips_broken_lines(tmp_path):
    (tmp_path / "runs.jsonl").write_text('{"ts": "2026-07-06T00:00:00+00:00", "command": "run", "ok": true}\n{broken\n', encoding="utf-8")
    assert len(load_runs(tmp_path)) == 1


# ---- LLMリトライ ----

def _cfg(backend="copilot-cli", retries=2, fallback=True):
    return LLMConfig(backend=backend, retries=retries, retry_wait_seconds=1,
                     fallback_to_local=fallback)


def test_generate_text_retries_then_succeeds(monkeypatch):
    calls = {"n": 0}

    def flaky(cfg, system, user):
        calls["n"] += 1
        if calls["n"] < 3:
            raise AdvisorError("一時エラー")
        return "成功しました"

    monkeypatch.setattr("kaizenlog.advisor._call_copilot_cli", flaky)
    sleeps = []
    result = generate_text(_cfg(), "sys", "user", sleep=sleeps.append)
    assert result == "成功しました"
    assert calls["n"] == 3
    assert sleeps == [1, 1]  # 2回リトライ待ちした


def test_generate_text_raises_after_all_retries(monkeypatch):
    def always_fail(cfg, system, user):
        raise AdvisorError("恒久エラー")

    monkeypatch.setattr("kaizenlog.advisor._call_copilot_cli", always_fail)
    with pytest.raises(AdvisorError, match="恒久エラー"):
        generate_text(_cfg(retries=1, fallback=False), "sys", "user", sleep=lambda s: None)


# ---- ローカルLLMフォールバック ----

def test_generate_text_falls_back_to_local(monkeypatch):
    """CLI未インストール時はリトライ待ちせず即ローカルLLMに切り替える。"""
    def missing_cli(cfg, system, user):
        raise BackendUnavailable("copilot が見つかりません")

    monkeypatch.setattr("kaizenlog.advisor._call_copilot_cli", missing_cli)
    monkeypatch.setattr("kaizenlog.advisor._call_openai_compatible",
                        lambda cfg, system, user: "ローカルLLMの提案")
    sleeps = []
    result = generate_text(_cfg(), "sys", "user", sleep=sleeps.append)
    assert result == "ローカルLLMの提案"
    assert sleeps == []  # 未インストールはリトライしない（即フォールバック）


def test_generate_text_fallback_disabled(monkeypatch):
    def missing_cli(cfg, system, user):
        raise BackendUnavailable("copilot が見つかりません")

    called = []
    monkeypatch.setattr("kaizenlog.advisor._call_copilot_cli", missing_cli)
    monkeypatch.setattr("kaizenlog.advisor._call_openai_compatible",
                        lambda cfg, system, user: called.append(1) or "呼ばれてはいけない")
    with pytest.raises(AdvisorError, match="copilot が見つかりません"):
        generate_text(_cfg(fallback=False), "sys", "user", sleep=lambda s: None)
    assert called == []


def test_generate_text_all_backends_fail_reports_both(monkeypatch):
    def missing_cli(cfg, system, user):
        raise BackendUnavailable("copilot が見つかりません")

    def ollama_down(cfg, system, user):
        raise BackendUnavailable("LLM API に接続できません")

    monkeypatch.setattr("kaizenlog.advisor._call_copilot_cli", missing_cli)
    monkeypatch.setattr("kaizenlog.advisor._call_openai_compatible", ollama_down)
    with pytest.raises(AdvisorError) as ei:
        generate_text(_cfg(), "sys", "user", sleep=lambda s: None)
    msg = str(ei.value)
    assert "copilot が見つかりません" in msg
    assert "LLM API に接続できません" in msg


def test_generate_text_backend_none_does_not_retry():
    sleeps = []
    with pytest.raises(AdvisorError, match="none"):
        generate_text(_cfg(backend="none"), "sys", "user", sleep=sleeps.append)
    assert sleeps == []  # 設定エラーはリトライしない


# ---- 設定ファイルの影武者検出 ----

def test_existing_config_candidates_lists_all(tmp_path, monkeypatch):
    """優先順は env → AppData → CWD。AppData が存在するとき CWD より前に並ぶ。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KAIZENLOG_CONFIG", raising=False)
    monkeypatch.setattr("kaizenlog.config.sys.platform", "win32")
    app = tmp_path / "AppData" / "kaizenlog"
    app.mkdir(parents=True)
    app_cfg = app / "config.toml"
    app_cfg.write_text("[general]\n", encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
    (tmp_path / "kaizenlog.toml").write_text("[general]\n", encoding="utf-8")
    (tmp_path / "config.toml").write_text("[general]\n", encoding="utf-8")
    found = existing_config_candidates()
    assert app_cfg.resolve() in {p.resolve() for p in found}
    cwd_cfg = (tmp_path / "kaizenlog.toml").resolve()
    assert found.index(next(p for p in found if p.resolve() == app_cfg.resolve())) < \
        found.index(next(p for p in found if p.resolve() == cwd_cfg))
    names = [p.name for p in found]
    assert "kaizenlog.toml" in names
    assert "config.toml" in names


# ---- 欠損日検出 ----

def test_missing_days(tmp_path):
    end = date(2026, 7, 6)
    (tmp_path / "2026-07-04.json").write_text("{}", encoding="utf-8")
    result = missing_days(tmp_path, end, lookback=3)
    assert result == [date(2026, 7, 3), date(2026, 7, 5)]  # 当日(7/6)は含まない


def test_missing_days_empty_dir(tmp_path):
    end = date(2026, 7, 6)
    result = missing_days(tmp_path / "nonexistent", end, lookback=2)
    assert result == [date(2026, 7, 4), date(2026, 7, 5)]


def test_render_status_notify_failures_do_not_claim_it_never_succeeded():
    """通知は失敗だけを記録するため、成功の記録がないことを「未成功」と言わない。"""
    status = render_status([
        {"ts": "2026-10-19T08:31:00+09:00", "command": "notify", "ok": False,
         "duration_seconds": 0.0, "error": "NotificationDeliveryError",
         "notify_failed": True},
        {"ts": "2026-11-16T08:31:00+09:00", "command": "run", "ok": False,
         "duration_seconds": 1.0, "error": "x"},
    ])
    notify, run = status.split("## notify")[1].split("## run")
    assert "一度も成功していません" not in notify
    assert "直近の失敗: ❌" in notify
    assert "最後に成功: 記録なし（通知は失敗したときだけ記録します）" in notify
    assert "NotificationDeliveryError" in notify
    # 成功も記録するコマンドの表示は変えない
    assert "最後に成功: なし（一度も成功していません）" in run
    assert "直近の実行: ❌" in run
