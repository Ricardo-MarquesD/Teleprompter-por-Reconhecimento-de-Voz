from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path

from .asr_vosk import VoskAsr
from .audio_capture import AudioCapture
from .device_config import load_device_config, refresh_portaudio
from .grammar import (
    GrammarWindow,
    build_grammar,
    coverage,
    grammar_mode_from_env,
    model_vocabulary,
    window_for_cursor,
)
from .matcher import FollowState, ScriptMatcher
from .models import (
    MatchingWord,
    OperationalIn,
    OutgoingMessage,
    PositionJumpIn,
    PositionOut,
    StatusOut,
    VisualLine,
)
from .script_loader import (
    SLUG_SCRIPT_FILE,
    find_word_index_by_line,
    load_slug_script,
)
from .spoken_forms import ScriptTokens, build_script_tokens

logger = logging.getLogger(__name__)

EmitHandler = Callable[[OutgoingMessage], Awaitable[None] | None]
SPOKEN_TAIL = 32


class TeleprompterEngine:
    """Orquestra captura → Vosk → matcher → eventos WebSocket."""

    def __init__(self, grammar_mode: str | None = None) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._emit: EmitHandler | None = None
        self._matcher = ScriptMatcher()
        self._follow = FollowState()
        self._matching: list[MatchingWord] = []
        self._visual_lines: list[VisualLine] = []
        #: Roteiro em forma falada (números por extenso); o cursor do matcher
        #: é um índice nestes tokens, não em matching_words.
        self._spoken_script = ScriptTokens([], [], [])
        self._script_tokens: list[str] = []
        self._grammar_mode = grammar_mode or grammar_mode_from_env()
        self._grammar_window: GrammarWindow | None = None
        self._vocabulary: set[str] | None = None
        self._vocabulary_loaded = False
        self._script_mtime: float | None = None
        self._spoken_committed: list[str] = []
        self._active = False
        self._warm = False
        self._last_spoken_text = ""
        self._last_score: float | None = None
        self._lock = threading.RLock()
        # Referências fortes às tasks de envio (o loop só guarda referência fraca).
        self._emit_tasks: set[asyncio.Task[None]] = set()

        self._asr = VoskAsr(on_spoken=self._on_spoken)
        self._capture = AudioCapture(on_chunk=self._on_audio_chunk)

    @property
    def active(self) -> bool:
        return self._active

    @property
    def warm(self) -> bool:
        return self._warm

    def diagnostics(self) -> dict[str, object]:
        """Estado leve para /api/health (nível de áudio, último texto, cursor)."""
        return {
            "audio_rms": self._capture.last_rms,
            "last_spoken": self._last_spoken_text,
            "last_score": self._last_score,
            "cursor": self._follow.cursor,
            "improvising": self._follow.improvising,
            "grammar": self._effective_grammar_mode(),
        }

    def bind(self, loop: asyncio.AbstractEventLoop, emit: EmitHandler) -> None:
        self._loop = loop
        self._emit = emit

    def unbind(self, emit: EmitHandler | None = None) -> None:
        # Se outro WebSocket já assumiu (reconexão), não derruba a sessão nova.
        if emit is not None and self._emit is not emit:
            return
        self.stop()
        if emit is not None and self._emit is not emit:
            return
        self._emit = None
        self._loop = None

    def warmup(self) -> None:
        """Pré-carrega roteiro + modelo Vosk (startup) para start quase imediato."""
        with self._lock:
            try:
                self._load_script_cache(force=True)
                self._asr.ensure_model()
                self._log_grammar_setup()
                self._warm = True
                logger.info(
                    "Warmup ok: %s palavras, modelo=%s",
                    len(self._matching),
                    self._asr.model_path,
                )
            except FileNotFoundError as error:
                self._warm = False
                logger.warning("Warmup parcial (recurso ausente): %s", error)
            except Exception:
                self._warm = False
                logger.exception("Falha no warmup do tp_process")
                raise

    def handle_message(self, message: OperationalIn | PositionJumpIn) -> list[OutgoingMessage]:
        if isinstance(message, OperationalIn):
            if message.state:
                return self.start(line_id=message.line_id)
            self.stop()
            return []
        return self.jump_to_line(message.line_id)

    def start(self, line_id: str | None = None) -> list[OutgoingMessage]:
        # Para captura/ASR ANTES de tomar o lock: o worker de áudio pode estar
        # aguardando o lock do engine em _on_spoken e o join dele ficaria preso.
        self.stop()
        with self._lock:
            try:
                # Só relê disco se cache vazio ou arquivo mudou (stat barato).
                self._load_script_cache(force=False)
                if not self._matching:
                    raise ValueError("matching_words vazio no roteiro")

                cursor = self._cursor_for_line(line_id)
                self._follow = FollowState(cursor=cursor, improvising=False)
                self._matcher.reset()
                self._spoken_committed = []

                config = load_device_config()
                # Gramática antes do reset: o recognizer novo já nasce com ela.
                self._update_grammar(cursor, force=True)
                # Modelo já warm → só cria novo recognizer.
                self._asr.reset()
                self._capture.start(config)

                self._active = True
                logger.info(
                    "Teleprompter ativo line_id=%s cursor=%s device_id=%s warm=%s",
                    line_id,
                    cursor,
                    config.device_id,
                    self._warm,
                )

                outgoing: list[OutgoingMessage] = [
                    StatusOut(state="tracking"),
                ]
                if cursor > 0:
                    outgoing.append(self._position_for_index(cursor - 1))
                elif self._matching:
                    outgoing.append(self._position_for_index(0))
                return outgoing
            except Exception:
                self._stop_unlocked()
                raise

    def stop(self) -> None:
        with self._lock:
            was_active = self._active
            self._active = False
        # Fora do lock: o join do worker não pode competir com _on_spoken.
        self._capture.stop()
        self._asr.close()
        if was_active:
            logger.info("Teleprompter desativado")

    def restart_capture(self) -> None:
        """Reabre a captura com a config atual (ex.: troca de microfone ativo)."""
        if not self._active:
            return
        self._capture.stop()
        with self._lock:
            if not self._active:
                return
            config = load_device_config()
            self._capture.start(config)
            logger.info("Captura reiniciada com device_id=%s", config.device_id)

    def refresh_devices(self) -> None:
        """Re-inicializa o PortAudio para enxergar dispositivos novos.

        Só com o engine ocioso: terminar o PortAudio derruba streams abertos.
        O lock impede um start() concorrente durante a reinicialização.
        """
        with self._lock:
            if self._active or self._capture.running:
                return
            refresh_portaudio()

    def _stop_unlocked(self) -> None:
        was_active = self._active
        self._active = False
        self._capture.stop()
        self._asr.close()
        if was_active:
            logger.info("Teleprompter desativado")

    def jump_to_line(self, line_id: str) -> list[OutgoingMessage]:
        with self._lock:
            self._load_script_cache(force=False)
            if not self._matching:
                raise ValueError("matching_words vazio no roteiro")

            cursor = self._cursor_for_line(line_id)
            self._follow = FollowState(cursor=cursor, improvising=False)
            self._matcher.reset()
            self._spoken_committed = []
            self._update_grammar(cursor, force=True, immediate=True)
            logger.info("Salto de lauda para line_id=%s cursor=%s", line_id, cursor)

            outgoing: list[OutgoingMessage] = [StatusOut(state="tracking")]
            index = cursor - 1 if cursor > 0 else 0
            outgoing.append(self._position_for_index(index))
            return outgoing

    def _cursor_for_line(self, line_id: str | None) -> int:
        """Índice no roteiro falado do primeiro token da linha (ou depois)."""
        word_index = find_word_index_by_line(self._matching, line_id, self._visual_lines)
        return self._spoken_script.token_for_word(word_index)

    def _effective_grammar_mode(self) -> str:
        if self._grammar_mode != "off" and not self._asr.supports_grammar:
            return "off"
        return self._grammar_mode

    def _ensure_vocabulary(self) -> set[str] | None:
        if not self._vocabulary_loaded:
            self._vocabulary = model_vocabulary(self._asr.model_path)
            self._vocabulary_loaded = True
        return self._vocabulary

    def _log_grammar_setup(self) -> None:
        mode = self._effective_grammar_mode()
        if mode != self._grammar_mode:
            logger.warning(
                "Modelo %s não aceita gramática (sem HCLr.fst/Gr.fst); TP_ASR_GRAMMAR=%s → off",
                self._asr.model_path,
                self._grammar_mode,
            )
        cov = coverage(self._script_tokens, self._ensure_vocabulary())
        if cov is not None:
            logger.info(
                "Gramática=%s; vocabulário do modelo cobre %s/%s palavras distintas do roteiro (%.0f%%)",
                mode,
                cov.known_words,
                cov.unique_words,
                cov.ratio * 100,
            )
            if cov.unknown_sample:
                logger.debug("Fora do vocabulário (amostra): %s", ", ".join(cov.unknown_sample))

    def _update_grammar(self, cursor: int, force: bool = False, immediate: bool = False) -> None:
        """Com o lock do engine. Define/renova a gramática conforme o modo."""
        mode = self._effective_grammar_mode()
        total = len(self._script_tokens)
        if mode == "off":
            if force:
                self._grammar_window = None
                self._asr.set_grammar(None, immediate=immediate)
            return

        if mode == "script":
            if force or self._grammar_window is None:
                self._grammar_window = GrammarWindow(0, total)
                words = build_grammar(self._script_tokens, self._ensure_vocabulary())
                self._asr.set_grammar(words, immediate=immediate)
            return

        window = self._grammar_window
        if not force and window is not None and not window.needs_refresh(cursor, total):
            return
        window = window_for_cursor(cursor, total)
        self._grammar_window = window
        words = build_grammar(
            self._script_tokens, self._ensure_vocabulary(), window.start, window.end
        )
        logger.debug(
            "Gramática janela tokens %s–%s (%s palavras)", window.start, window.end, len(words)
        )
        self._asr.set_grammar(words, immediate=immediate)

    def _load_script_cache(self, force: bool = False) -> None:
        path = Path(SLUG_SCRIPT_FILE)
        if not path.exists():
            raise FileNotFoundError(f"Roteiro não encontrado: {path}")

        mtime = path.stat().st_mtime
        if (
            not force
            and self._matching
            and self._visual_lines
            and self._script_tokens
            and self._script_mtime == mtime
        ):
            return

        script = load_slug_script(path)
        self._matching = list(script.matching_words)
        self._visual_lines = list(script.visual_lines)
        self._spoken_script = build_script_tokens(self._matching, self._visual_lines)
        self._script_tokens = self._spoken_script.tokens
        self._script_mtime = mtime
        self._grammar_window = None

    def _on_audio_chunk(self, chunk: bytes) -> None:
        if not self._active:
            return
        try:
            self._asr.process_audio(chunk)
        except Exception as error:
            logger.exception("Erro no ASR: %s", error)

    def _on_spoken(self, tokens: list[str], is_final: bool) -> None:
        if not self._active or not tokens:
            return

        messages: list[OutgoingMessage] = []
        with self._lock:
            if not self._active:
                return

            if is_final:
                self._spoken_committed.extend(tokens)
                if len(self._spoken_committed) > SPOKEN_TAIL * 4:
                    self._spoken_committed = self._spoken_committed[-SPOKEN_TAIL * 2 :]
                spoken = self._spoken_committed[-SPOKEN_TAIL:]
            else:
                spoken = (self._spoken_committed + tokens)[-SPOKEN_TAIL:]

            previous_cursor = self._follow.cursor
            result = self._matcher.follow(
                self._script_tokens,
                spoken,
                self._follow,
            )
            self._follow = result.state
            if result.state.cursor != previous_cursor:
                self._update_grammar(result.state.cursor)
            self._last_spoken_text = " ".join(spoken[-8:])
            self._last_score = result.score
            logger.debug(
                "Matcher final=%s score=%s window=%s cursor %s→%s improvising=%s | %s",
                is_final,
                "-" if result.score is None else f"{result.score:.2f}",
                result.window_index,
                previous_cursor,
                result.state.cursor,
                result.state.improvising,
                self._last_spoken_text,
            )

            if result.status_changed:
                state = "improvising" if result.state.improvising else "tracking"
                messages.append(StatusOut(state=state))
                logger.debug("Status → %s", state)

            if (
                not result.state.improvising
                and result.state.cursor > previous_cursor
                and result.state.cursor > 0
            ):
                messages.append(self._position_for_index(result.state.cursor - 1))
                logger.debug(
                    "Posição word_id=%s line_id=%s cursor=%s",
                    messages[-1].word_id if isinstance(messages[-1], PositionOut) else "?",
                    getattr(messages[-1], "line_id", "?"),
                    result.state.cursor,
                )

        # Emite fora do lock para não bloquear o worker de áudio/ASR.
        for message in messages:
            self._emit_async(message)

    def _position_for_index(self, token_index: int) -> PositionOut:
        """Posição (word_id/line_id) da palavra do roteiro dona do token."""
        index = self._spoken_script.word_for_token(token_index)
        word = self._matching[max(0, min(index, len(self._matching) - 1))]
        return PositionOut(
            word_id=word.id,
            word_line_id=word.word_index_in_line,
            line_id=word.line_id,
        )

    def _emit_async(self, message: OutgoingMessage) -> None:
        loop = self._loop
        emit = self._emit
        if loop is None or emit is None:
            return

        def on_done(task: asyncio.Task[None]) -> None:
            self._emit_tasks.discard(task)
            if not task.cancelled() and task.exception() is not None:
                logger.warning("Falha ao emitir mensagem WS: %s", task.exception())

        def runner() -> None:
            try:
                result = emit(message)
                if asyncio.iscoroutine(result):
                    task = loop.create_task(result)
                    self._emit_tasks.add(task)
                    task.add_done_callback(on_done)
            except Exception as error:
                logger.warning("Falha ao emitir mensagem WS: %s", error)

        try:
            loop.call_soon_threadsafe(runner)
        except RuntimeError:
            logger.debug("Loop asyncio indisponível para emitir WS")


# Instância única do processo
engine = TeleprompterEngine()
