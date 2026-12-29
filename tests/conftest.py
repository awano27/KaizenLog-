"""Shared fixtures for the desktop integration tests."""

import gc
import sys
import time

import pytest


@pytest.fixture(autouse=True)
def _isolate_local_state(tmp_path_factory, monkeypatch):
    """Keep the developer's own ops ledger and guard state out of reach of tests."""
    state = str(tmp_path_factory.mktemp("local-state"))
    monkeypatch.setenv("LOCALAPPDATA", state)
    monkeypatch.setenv("XDG_STATE_HOME", state)


@pytest.fixture(scope="session")
def tk_host():
    """Keep one Tcl interpreter alive across the journal and workspace tests."""
    import tkinter as tk

    # On Windows the second interpreter in the same process can fail to source
    # init.tcl after the first Tk root has been destroyed. Application windows
    # still get independent lifetimes, callbacks, executors and storage.
    try:
        host = tk.Tk()
    except tk.TclError as exc:
        if sys.platform == "win32" or "display" not in str(exc).lower():
            raise
        pytest.skip(f"Tk display unavailable: {exc}")
    host.withdraw()
    # Tk reads tclIndex on the first tk_focusNext. If that one read fails, as it can on
    # Windows CI, Tcl skips it silently and never retries, so Tab breaks for every later test.
    for _ in range(5):
        if host.tk.getboolean(host.tk.call("auto_load", "tk_focusNext")):
            break
        host.tk.eval("unset -nocomplain ::tcl::auto_oldpath")
        time.sleep(0.2)
    try:
        yield host
    finally:
        host.destroy()
        gc.collect()


@pytest.fixture
def tk_window(tk_host):
    import tkinter as tk

    window = tk.Toplevel(tk_host)
    window.withdraw()
    try:
        yield window
    finally:
        if window.winfo_exists():
            window.destroy()
        # Collect Tk variables on their owning thread before other tests run workers.
        gc.collect()
