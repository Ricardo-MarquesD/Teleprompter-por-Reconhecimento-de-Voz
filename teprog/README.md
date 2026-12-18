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
O `tp_process.spec` empacota a biblioteca nativa do Vosk da plataforma em que roda.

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

## Reconhecimento: gramática do roteiro (experimental)

O `tp_process` pode restringir o Vosk às palavras do roteiro. Vale para o processo
inteiro, pela variável de ambiente `TP_ASR_GRAMMAR` (o sidecar herda o ambiente do app):

- `off` (padrão): modelo de linguagem completo;
- `script`: só as palavras do roteiro + `[unk]` (fala fora do roteiro);
- `window`: só as palavras perto do cursor (40 tokens antes, 400 depois), renovadas
  conforme a leitura avança e nos saltos de lauda.

```bash
TP_ASR_GRAMMAR=window npm run tauri dev
```

Só modelos com grafo lookahead aceitam gramática (`HCLr.fst` + `Gr.fst`, como o
`vosk-model-small-pt`); com `HCLG.fst` (modelos grandes) o modo cai para `off` e o log
avisa. Palavras que o modelo não conhece (nomes, siglas) ficam fora da gramática; o log
de inicialização mostra quantas palavras do roteiro o modelo cobre.

Independente do modo, números do roteiro são comparados por extenso
("2026" → "dois mil e vinte e seis", "40%" → "quarenta por cento", "18°" → "dezoito graus").

Para medir: `tasks/tools/asr_bench/` (áudio sintético com Piper + benchmark; ver os
docstrings de `make_samples.py` e `run_bench.py`).
