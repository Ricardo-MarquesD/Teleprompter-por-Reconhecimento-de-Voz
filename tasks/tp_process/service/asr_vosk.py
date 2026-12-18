from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any, Callable

from common.paths import MODELS_DIR

from .grammar import UNK, model_supports_grammar
from .script_loader import normalize_word

logger = logging.getLogger(__name__)

MODEL_DIR = MODELS_DIR / "model-pt"
SpokenHandler = Callable[[list[str], bool], None]


def _import_vosk() -> Any:
    """Importa Vosk sob demanda (exige DLLs no bundle PyInstaller)."""
    try:
        from vosk import KaldiRecognizer, Model, SetLogLevel
    except OSError as error:
        raise FileNotFoundError(
            "Falha ao carregar a biblioteca nativa do Vosk (libvosk). "
            "Isso NÃO é o modelo de idioma — regenere o exe com tp_process.spec "
            f"(DLLs do pacote vosk). Detalhe: {error}"
        ) from error
    except Exception as error:
        raise RuntimeError(f"Falha ao importar vosk: {error}") from error
    return KaldiRecognizer, Model, SetLogLevel


class VoskAsr:
    """ASR Vosk offline — processa chunks PCM e emite tokens normalizados."""

    def __init__(
        self,
        model_path: Path = MODEL_DIR,
        sample_rate: int = 16000,
        on_spoken: SpokenHandler | None = None,
    ) -> None:
        self._model_path = model_path
        self._sample_rate = sample_rate
        self._on_spoken = on_spoken
        self._model: Any = None
        self._recognizer: Any = None
        self._kaldi_cls: Any = None
        # RLock: process_audio() chama reset() com o lock já tomado.
        self._lock = threading.RLock()
        self._last_partial_tokens: list[str] = []
        #: Gramática desejada (None = modelo de linguagem completo).
        self._grammar: list[str] | None = None
        #: Nova gramática a aplicar no próximo fim de frase.
        self._grammar_dirty = False

    @property
    def model_path(self) -> Path:
        return self._model_path

    @property
    def supports_grammar(self) -> bool:
        return model_supports_grammar(self._model_path)

    def set_grammar(self, words: list[str] | None, immediate: bool = False) -> None:
        """Restringe o reconhecimento a `words` (deve incluir [unk]).

        Aplicada no próximo fim de frase (trocar no meio descarta o parcial)
        ou já, com `immediate` (início/salto).
        """
        with self._lock:
            self._grammar = list(words) if words else None
            self._grammar_dirty = True
            if immediate and self._recognizer is not None:
                self._apply_grammar()

    def _apply_grammar(self) -> None:
        """Com o lock tomado."""
        self._grammar_dirty = False
        if self._recognizer is None:
            return
        # SetGrammar só existe/funciona em modelos lookahead; sem gramática
        # recria o reconhecedor com o modelo de linguagem completo.
        if self._grammar is None:
            self._recognizer = self._new_recognizer()
        else:
            self._recognizer.SetGrammar(json.dumps(self._grammar, ensure_ascii=False))
        self._last_partial_tokens = []

    def _new_recognizer(self) -> Any:
        assert self._model is not None and self._kaldi_cls is not None
        if self._grammar is not None:
            recognizer = self._kaldi_cls(
                self._model,
                self._sample_rate,
                json.dumps(self._grammar, ensure_ascii=False),
            )
        else:
            recognizer = self._kaldi_cls(self._model, self._sample_rate)
        recognizer.SetWords(True)
        return recognizer

    def ensure_model(self) -> None:
        if self._model is not None:
            return
        if not self._model_path.exists():
            raise FileNotFoundError(
                f"Modelo Vosk não encontrado em {self._model_path}. "
                'Baixe o modelo pt-BR e renomeie a pasta para "model-pt".'
            )
        if not any(self._model_path.iterdir()):
            raise FileNotFoundError(
                f"Pasta do modelo Vosk está vazia: {self._model_path}"
            )

        KaldiRecognizer, Model, SetLogLevel = _import_vosk()
        self._kaldi_cls = KaldiRecognizer
        SetLogLevel(-1)
        logger.info("Carregando modelo Vosk: %s", self._model_path)
        self._model = Model(str(self._model_path))
        logger.info("Modelo Vosk carregado")

    def reset(self) -> None:
        with self._lock:
            self.ensure_model()
            self._recognizer = self._new_recognizer()
            self._grammar_dirty = False
            self._last_partial_tokens = []

    def process_audio(self, chunk: bytes) -> None:
        if not chunk:
            return
        # O callback roda FORA do lock do ASR: ele pega o lock do engine e,
        # com start()/stop() segurando o do engine e pedindo o do ASR, haveria
        # deadlock (ordem de locks invertida).
        pending: tuple[list[str], bool] | None = None
        with self._lock:
            if self._recognizer is None:
                self.reset()
            assert self._recognizer is not None

            if self._recognizer.AcceptWaveform(chunk):
                payload = json.loads(self._recognizer.Result())
                tokens = tokenize_text(payload.get("text") or "")
                self._last_partial_tokens = []
                if tokens:
                    # DEBUG: é o texto falado; não vai para o log em produção.
                    logger.debug("ASR final: %s", " ".join(tokens))
                    pending = (tokens, True)
                if self._grammar_dirty:
                    self._apply_grammar()
            else:
                payload = json.loads(self._recognizer.PartialResult())
                tokens = tokenize_text(payload.get("partial") or "")
                if tokens != self._last_partial_tokens:
                    self._last_partial_tokens = tokens
                    if tokens:
                        logger.debug("ASR partial: %s", " ".join(tokens))
                        pending = (tokens, False)

        if pending is not None and self._on_spoken:
            self._on_spoken(*pending)

    def close(self) -> None:
        with self._lock:
            self._recognizer = None
            self._last_partial_tokens = []


def tokenize_text(text: str) -> list[str]:
    """Tokens normalizados; descarta [unk] (fala fora da gramática)."""
    tokens: list[str] = []
    for part in (text or "").split():
        if part == UNK:
            continue
        normalized = normalize_word(part)
        if normalized:
            tokens.append(normalized)
    return tokens
