"""Matching de roteiro com duas janelas deslizantes (tracking + recovery).

O score compara as últimas palavras faladas com uma janela do roteiro usando
alinhamento monotônico tolerante a inserções/omissões (o ASR frequentemente
troca "pra" por "para", separa "entorno" em "em torno", omite siglas etc.).
"""

from __future__ import annotations

from dataclasses import dataclass

from rapidfuzz.distance import Levenshtein

PHRASE_WINDOW = 4
# Palavras extras do roteiro permitidas na janela (omissões do ASR).
WINDOW_SLACK = 2
RECOVERY_SCORE = 2.2
DIVERGE_SCORE = 0.9
MAX_JUMP = 4
LOOKBACK = 6
LOOKAHEAD = 14
# Recovery limitado (sem varredura global do roteiro).
IMPROV_LOOKAHEAD = 80
DISTANCE_PENALTY = 0.35
HYSTERESIS_TICKS = 2
# Ticks consecutivos apontando para a mesma região distante antes de aceitar o salto.
FAR_JUMP_TICKS = 3
FAR_JUMP_TOLERANCE = PHRASE_WINDOW + WINDOW_SLACK

# Equivalências comuns fala/escrita (aplicadas a roteiro e fala).
_ALIASES = {
    "pra": "para",
    "pro": "para",
    "prá": "para",
    "pras": "para",
    "pros": "para",
    "tá": "esta",
    "ta": "esta",
    "né": "ne",
}


@dataclass
class FollowState:
    cursor: int = 0
    improvising: bool = False


@dataclass
class FollowResult:
    state: FollowState
    status_changed: bool
    previous_improvising: bool
    score: float | None = None
    window_index: int = -1


class ScriptMatcher:
    """Janela de tracking + janela de recuperação de improviso."""

    def __init__(self) -> None:
        self._diverge_streak = 0
        self._recover_streak = 0
        self._far_streak = 0
        self._far_index = -1

    def reset(self) -> None:
        self._diverge_streak = 0
        self._recover_streak = 0
        self._reset_far()

    def _reset_far(self) -> None:
        self._far_streak = 0
        self._far_index = -1

    def follow(
        self,
        script_words: list[str],
        spoken_words: list[str],
        previous: FollowState,
    ) -> FollowResult:
        if not script_words or not spoken_words:
            return FollowResult(previous, False, previous.improvising)

        cursor = previous.cursor
        improvising = previous.improvising
        previous_improvising = improvising

        if len(spoken_words) < PHRASE_WINDOW:
            last = canon(spoken_words[-1])
            if not improvising and cursor < len(script_words):
                exact = word_similarity(canon(script_words[cursor]), last)
                nxt = (
                    word_similarity(canon(script_words[cursor + 1]), last)
                    if cursor + 1 < len(script_words)
                    else 0.0
                )
                if exact >= 0.72:
                    cursor += 1
                elif nxt >= 0.72:
                    cursor += 2
            state = FollowState(cursor=cursor, improvising=improvising)
            return FollowResult(state, False, previous_improvising)

        spoken4 = [canon(word) for word in spoken_words[-PHRASE_WINDOW:]]

        # Tracking local; em improviso só amplia LOOKAHEAD (sem varrer o roteiro todo).
        local_from = max(0, cursor - LOOKBACK)
        local_to = min(
            len(script_words) - PHRASE_WINDOW,
            cursor + (IMPROV_LOOKAHEAD if improvising else LOOKAHEAD),
        )
        index, score, end = best_script_window(
            script_words,
            spoken4,
            local_from,
            local_to,
            prefer_near=cursor,
        )

        if (
            not improvising
            and index >= 0
            and score >= RECOVERY_SCORE
            and index > cursor + MAX_JUMP
        ):
            near_to = min(len(script_words) - PHRASE_WINDOW, cursor + MAX_JUMP)
            n_index, n_score, n_end = best_script_window(
                script_words,
                spoken4,
                max(0, cursor - LOOKBACK),
                near_to,
                prefer_near=cursor,
            )
            near_competitive = n_index >= 0 and (
                n_score >= RECOVERY_SCORE * 0.85 or n_score >= score - 0.3
            )
            if near_competitive:
                index, score, end = n_index, n_score, n_end
                self._reset_far()
            else:
                # Salto distante: só aceita se a mesma região se repetir por
                # alguns ticks (evita falso positivo em frases repetidas, mas
                # impede o cursor de ficar preso para sempre).
                if (
                    self._far_index >= 0
                    and abs(index - self._far_index) <= FAR_JUMP_TOLERANCE
                ):
                    self._far_streak += 1
                else:
                    self._far_streak = 1
                self._far_index = index

                if self._far_streak >= FAR_JUMP_TICKS:
                    self._reset_far()
                    self._diverge_streak = 0
                    self._recover_streak = 0
                    target = end + 1
                    if target > cursor:
                        cursor = target
                    state = FollowState(cursor=cursor, improvising=False)
                    return FollowResult(
                        state=state,
                        status_changed=previous_improvising,
                        previous_improvising=previous_improvising,
                        score=score,
                        window_index=index,
                    )

                self._diverge_streak = 0
                self._recover_streak = 0
                state = FollowState(cursor=cursor, improvising=improvising)
                return FollowResult(
                    state, False, previous_improvising, score=score, window_index=index
                )
        else:
            self._reset_far()

        if score >= RECOVERY_SCORE and index >= 0:
            self._diverge_streak = 0
            self._recover_streak += 1
            if not improvising or self._recover_streak >= HYSTERESIS_TICKS:
                target = end + 1
                if target > cursor:
                    cursor = clamp_cursor_step(cursor, target)
                improvising = False
                self._recover_streak = 0
        elif score < DIVERGE_SCORE:
            self._recover_streak = 0
            self._diverge_streak += 1
            if improvising or self._diverge_streak >= HYSTERESIS_TICKS:
                improvising = True
                self._diverge_streak = 0
        else:
            self._diverge_streak = 0
            self._recover_streak = 0

        state = FollowState(cursor=cursor, improvising=improvising)
        return FollowResult(
            state=state,
            status_changed=improvising != previous_improvising,
            previous_improvising=previous_improvising,
            score=score,
            window_index=index,
        )


def canon(word: str) -> str:
    return _ALIASES.get(word, word)


def word_similarity(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0

    shorter = min(len(a), len(b))
    longer = max(len(a), len(b))

    if shorter >= 3 and (a.startswith(b) or b.startswith(a)):
        ratio = shorter / longer
        if ratio >= 0.55:
            return 0.7 + 0.25 * ratio

    if abs(len(a) - len(b)) > 2:
        return 0.0

    dist = Levenshtein.distance(a, b)
    if dist == 1:
        return 0.72
    if dist == 2 and shorter >= 5:
        return 0.45
    return 0.0


def aligned_score(spoken: list[str], window: list[str]) -> tuple[float, int]:
    """Alinhamento monotônico (LCS ponderado) entre fala e janela do roteiro.

    Tolera palavras extras na fala (inserções) e palavras do roteiro que o ASR
    não reconheceu (omissões). Retorna (score, índice relativo da última
    palavra do roteiro casada; -1 se nada casou).
    """
    n, m = len(spoken), len(window)
    if n == 0 or m == 0:
        return 0.0, -1

    # cada célula: (score, último índice casado); empate → menor índice.
    prev = [(0.0, -1)] * (m + 1)
    for i in range(1, n + 1):
        cur = [(0.0, -1)] * (m + 1)
        for j in range(1, m + 1):
            best = prev[j]
            left = cur[j - 1]
            if left[0] > best[0] or (left[0] == best[0] and left[1] < best[1]):
                best = left
            sim = word_similarity(spoken[i - 1], window[j - 1])
            if sim > 0:
                diag = prev[j - 1]
                cand = (diag[0] + sim, j - 1)
                if cand[0] > best[0] or (cand[0] == best[0] and cand[1] < best[1]):
                    best = cand
            cur[j] = best
        prev = cur
    return prev[m]


def positional_score(a: list[str], b: list[str]) -> float:
    n = min(len(a), len(b))
    return sum(word_similarity(a[i], b[i]) for i in range(n))


def best_script_window(
    script_words: list[str],
    spoken4: list[str],
    from_index: int,
    to_index: int | None,
    prefer_near: int | None = None,
) -> tuple[int, float, int]:
    """Melhor janela do roteiro. Retorna (índice, score, índice absoluto do fim)."""
    best_index = -1
    best_score = -1.0
    best_end = -1
    best_adjusted = float("-inf")

    if len(spoken4) < PHRASE_WINDOW or len(script_words) < PHRASE_WINDOW:
        return best_index, best_score, best_end

    start = max(0, from_index)
    last = min(
        len(script_words) - PHRASE_WINDOW,
        len(script_words) - PHRASE_WINDOW if to_index is None else to_index,
    )
    if start > last:
        return best_index, best_score, best_end

    anchor = prefer_near if prefer_near is not None else start
    span = max(1, last - start)
    window_len = PHRASE_WINDOW + WINDOW_SLACK

    for i in range(start, last + 1):
        window = [canon(word) for word in script_words[i : i + window_len]]
        score, rel_end = aligned_score(spoken4, window)
        if rel_end < 0:
            score = 0.0
        adjusted = score - (abs(i - anchor) / span) * DISTANCE_PENALTY
        if adjusted > best_adjusted or (
            adjusted == best_adjusted
            and best_index >= 0
            and abs(i - anchor) < abs(best_index - anchor)
        ):
            best_index = i
            best_score = score
            best_end = i + max(rel_end, 0)
            best_adjusted = adjusted

    return best_index, best_score, best_end


def clamp_cursor_step(
    previous_cursor: int,
    target_cursor: int,
    max_jump: int = MAX_JUMP,
) -> int:
    if target_cursor <= previous_cursor:
        return previous_cursor
    delta = target_cursor - previous_cursor
    if delta > max_jump:
        return previous_cursor + max_jump
    return target_cursor
