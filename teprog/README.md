# TeproG (Tauri 2)

Teleprompter guiado por voz. O React orquestra a UI; os sidecars `slug_process` e `tp_process` fazem importação de roteiro e reconhecimento/matching.

## Desenvolvimento

```bash
cd teprog
npm install
npm run tauri dev
```

Os sidecars não ficam no git. Antes do primeiro `tauri dev`/`tauri build`, gere-os
(precisa de Python 3.14 e Rust no PATH):

```bash
python tasks/build_sidecars.py              # os dois
python tasks/build_sidecars.py tp_process   # só um, após mudar o código dele
```

O script cria um venv por sidecar em `tasks/.sidecar-venvs/`, roda o PyInstaller e copia
para `src-tauri/binaries/<nome>-<target-triple>.exe` (no Windows: `x86_64-pc-windows-msvc`).
O `tp_process.spec` só empacota no Windows (DLLs do Vosk).

## Release

O workflow `.github/workflows/release.yml` gera sidecars + instaladores (MSI/NSIS) no
Windows. Uma tag `v*` publica um GitHub Release; rodar manualmente só gera artefatos.

Na subida o app spawna os sidecars, lê o JSON de bootstrap na stdout e fala com eles via plugin HTTP + WebSocket (`127.0.0.1`).

## Dados

Alinhados com `tasks/common/paths.py` (Windows abaixo; no Linux: `~/.local/share/TeproG/` e `~/.config/TeproG/config/`; no macOS: `~/Library/Application Support/TeproG/`):

- Roteiro: `%LOCALAPPDATA%\Squad42\TeproG\slug_script.json`
- Estilo: `%APPDATA%\Squad42\TeproG\config\config_style.json`
- Áudio: `%APPDATA%\Squad42\TeproG\config\config_device.json`
- Modelo Vosk: `%LOCALAPPDATA%\Squad42\TeproG\models\model-pt\`
