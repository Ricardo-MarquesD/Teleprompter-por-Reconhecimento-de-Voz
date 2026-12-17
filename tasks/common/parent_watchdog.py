"""Encerra o processo quando o processo pai morre (somente no exe PyInstaller).

No modo onefile o PyInstaller cria um bootloader (pai) + o Python (filho).
O Tauri mata só o bootloader (`child.kill()`), deixando o Python órfão e o
`.exe` de `target/debug` travado — o que quebra o próximo `tauri dev` com
"Acesso negado" (os error 5). Este watchdog fecha o filho quando o pai some.
"""

from __future__ import annotations

import logging
import os
import sys
import threading

logger = logging.getLogger(__name__)

_SYNCHRONIZE = 0x00100000
_INFINITE = 0xFFFFFFFF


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


def start_parent_watchdog() -> None:
    if not getattr(sys, "frozen", False) or sys.platform != "win32":
        return
    parent_pid = os.getppid()
    if parent_pid <= 0:
        return
    threading.Thread(
        target=_watch_windows,
        args=(parent_pid,),
        name="parent-watchdog",
        daemon=True,
    ).start()
    logger.info("Watchdog do processo pai ativo (ppid=%s)", parent_pid)
