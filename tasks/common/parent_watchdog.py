"""Encerra o processo quando o processo pai morre (somente no exe PyInstaller).

No modo onefile o PyInstaller cria um bootloader (pai) + o Python (filho).
O Tauri mata só o bootloader (`child.kill()`), deixando o Python órfão e o
`.exe` de `target/debug` travado — o que quebra o próximo `tauri dev` com
"Acesso negado" (os error 5). Este watchdog fecha o filho quando o pai some.

No Linux/macOS acontece o mesmo: o bootloader morre e o Python é adotado pelo
init (ou por um subreaper), continuando vivo sem ninguém para falar com ele.
Lá não há handle para esperar, então o watchdog verifica periodicamente se o
pai original ainda é o pai (getppid muda quando o processo é reparentado).
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time

logger = logging.getLogger(__name__)

_SYNCHRONIZE = 0x00100000
_INFINITE = 0xFFFFFFFF
_POSIX_POLL_SECONDS = 0.5


def _watch_windows(parent_pid: int) -> None:
    import ctypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(_SYNCHRONIZE, False, parent_pid)
    if not handle:
        # Pai já inexistente.
        logger.warning("Processo pai %s não encontrado — encerrando", parent_pid)
        os._exit(0)
    try:
        kernel32.WaitForSingleObject(handle, _INFINITE)
    finally:
        kernel32.CloseHandle(handle)
    logger.warning("Processo pai %s encerrou — encerrando sidecar", parent_pid)
    os._exit(0)


def _watch_posix(parent_pid: int) -> None:
    while True:
        if os.getppid() != parent_pid:
            logger.warning("Processo pai %s encerrou — encerrando sidecar", parent_pid)
            os._exit(0)
        time.sleep(_POSIX_POLL_SECONDS)


def start_parent_watchdog() -> None:
    # Só no exe PyInstaller: rodando via `python main.py` o pai é o shell/IDE.
    if not getattr(sys, "frozen", False):
        return
    parent_pid = os.getppid()
    if parent_pid <= 1:
        # Já órfão (pai morreu antes de chegarmos aqui).
        logger.warning("Processo pai ausente na inicialização — encerrando")
        os._exit(0)
    threading.Thread(
        target=_watch_windows if sys.platform == "win32" else _watch_posix,
        args=(parent_pid,),
        name="parent-watchdog",
        daemon=True,
    ).start()
    logger.info("Watchdog do processo pai ativo (ppid=%s)", parent_pid)
