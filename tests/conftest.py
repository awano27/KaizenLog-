"""Shared fixtures for the desktop integration tests."""

import gc
import sys

import pytest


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
