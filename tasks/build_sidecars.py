"""Gera os executáveis dos sidecars e copia para teprog/src-tauri/binaries/.

Uso (a partir da raiz do repositório ou de qualquer lugar):

    python tasks/build_sidecars.py                 # os dois sidecars
    python tasks/build_sidecars.py tp_process      # só um

Cada sidecar ganha um venv próprio em tasks/.sidecar-venvs/<nome>/ (as
dependências de slug_process e tp_process não são idênticas), instala
<nome>/requirements.txt + requirements.txt (PyInstaller) e roda o .spec.
O executável é copiado com o sufixo do target triple que o Tauri exige
(`<nome>-<triple>[.exe]`), lido de `rustc -vV`.

É o mesmo script usado pelo workflow de release (.github/workflows/release.yml).
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

TASKS_DIR = Path(__file__).resolve().parent
REPO_DIR = TASKS_DIR.parent
BINARIES_DIR = REPO_DIR / "teprog" / "src-tauri" / "binaries"
VENVS_DIR = TASKS_DIR / ".sidecar-venvs"
SIDECARS = ("slug_process", "tp_process")


def run(cmd: list[str], **kwargs) -> None:
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run(cmd, check=True, **kwargs)


def host_triple() -> str:
    output = subprocess.run(
        ["rustc", "-vV"], check=True, capture_output=True, text=True
    ).stdout
    for line in output.splitlines():
        if line.startswith("host:"):
            return line.split(":", 1)[1].strip()
    raise SystemExit("Não foi possível ler o host triple de `rustc -vV`.")


def venv_python(name: str) -> Path:
    env_dir = VENVS_DIR / name
    python = env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.exists():
        print(f"Criando venv {env_dir}", flush=True)
        venv.EnvBuilder(with_pip=True, clear=True).create(env_dir)
    return python


def build(name: str, triple: str) -> Path:
    python = venv_python(name)
    run([str(python), "-m", "pip", "install", "--upgrade", "pip"])
    run(
        [
            str(python), "-m", "pip", "install",
            "-r", str(TASKS_DIR / name / "requirements.txt"),
            "-r", str(TASKS_DIR / "requirements.txt"),
        ]
    )
    run(
        [
            str(python), "-m", "PyInstaller", f"{name}.spec",
            "--noconfirm", "--clean",
            "--distpath", "dist", "--workpath", "build",
        ],
        cwd=TASKS_DIR,
    )

    suffix = ".exe" if "windows" in triple else ""
    built = TASKS_DIR / "dist" / f"{name}{suffix}"
    if not built.exists():
        raise SystemExit(f"PyInstaller não gerou {built}")

    BINARIES_DIR.mkdir(parents=True, exist_ok=True)
    target = BINARIES_DIR / f"{name}-{triple}{suffix}"
    shutil.copy2(built, target)
    print(f"OK: {target}", flush=True)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("sidecars", nargs="*", choices=SIDECARS, default=list(SIDECARS))
    args = parser.parse_args()

    triple = host_triple()
    for name in args.sidecars:
        build(name, triple)


if __name__ == "__main__":
    sys.exit(main())
