import pytest

from common import parent_watchdog


class _Exited(Exception):
    pass


def test_posix_watchdog_exits_when_reparented(monkeypatch):
    ppids = iter([1234, 1234, 1])  # pai vivo, vivo, reparentado ao init
    monkeypatch.setattr(parent_watchdog.os, "getppid", lambda: next(ppids))
    monkeypatch.setattr(parent_watchdog.time, "sleep", lambda _s: None)

    def fake_exit(code):
        raise _Exited(code)

    monkeypatch.setattr(parent_watchdog.os, "_exit", fake_exit)
    with pytest.raises(_Exited):
        parent_watchdog._watch_posix(1234)


def test_watchdog_is_inactive_outside_pyinstaller(monkeypatch):
    monkeypatch.delattr(parent_watchdog.sys, "frozen", raising=False)
    started = []
    monkeypatch.setattr(parent_watchdog.threading, "Thread", lambda *a, **k: started.append(1))
    parent_watchdog.start_parent_watchdog()
    assert started == []
