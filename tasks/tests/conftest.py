"""Configuração comum dos testes dos sidecars.

common.paths cria pastas de dados/config no import: no Linux/macOS o
platformdirs respeita XDG_*, então apontamos tudo para um diretório
temporário antes de qualquer import do código da aplicação.
"""

import os
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="teprog-tests-"))
os.environ.setdefault("XDG_DATA_HOME", str(_TMP / "data"))
os.environ.setdefault("XDG_CONFIG_HOME", str(_TMP / "config"))

TASKS_DIR = Path(__file__).resolve().parents[1]
if str(TASKS_DIR) not in sys.path:
    sys.path.insert(0, str(TASKS_DIR))

SAMPLE_SCRIPT = TASKS_DIR.parent / "roteiros" / "BDDF-07042026.txt"
