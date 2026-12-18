"""Forma falada das palavras do roteiro (números por extenso, pt-BR).

O roteiro traz "2026", "30%", "18°", "8H", "25-19", "1,5"; o ASR devolve
"dois mil e vinte e seis", "trinta por cento"... Para o matcher (e a gramática
do Vosk) as palavras com dígitos viram a sequência falada.

Cada palavra de `matching_words` pode virar 0..N tokens; `ScriptTokens` guarda
o mapeamento token → palavra e palavra → primeiro token, para o cursor do
matcher (em tokens) voltar a word_id/line_id.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from num2words import num2words

from .models import MatchingWord, VisualLine
from .script_loader import normalize_word

_DIGITS = re.compile(r"\d")
_TRAILING_PUNCT = re.compile(r"[.,;:!?/)\]\"'»”]+$")
_LEADING_PUNCT = re.compile(r"^[(\[\"'«“]+")
_DECIMAL = re.compile(r"^\d{1,3}(?:\.\d{3})*,\d+$|^\d+,\d+$")
_THOUSANDS = re.compile(r"^\d{1,3}(?:\.\d{3})+$")
_ORDINAL = re.compile(r"^(\d+)\s*[ºª°]$")
_HOURS = re.compile(r"^(\d{1,2})[hH](\d{2})?$")
_MIXED = re.compile(r"\d+|[^\W\d_]+")


def _number(value: int) -> list[str]:
    return num2words(value, lang="pt_BR").replace("-", " ").split()


def _digits_words(digits: str) -> list[str]:
    """'040' → zero quarenta (zeros à esquerda falados), '2026' → dois mil e vinte e seis."""
    words: list[str] = []
    stripped = digits.lstrip("0")
    words.extend(["zero"] * (len(digits) - len(stripped)) if stripped else ["zero"])
    if stripped:
        words.extend(_number(int(stripped)))
    return words


def _clean_raw(raw: str) -> str:
    return _LEADING_PUNCT.sub("", _TRAILING_PUNCT.sub("", raw.strip()))


def spoken_forms(word: str, raw_token: str = "", first_in_token: bool = True) -> list[str]:
    """Tokens normalizados como seriam falados.

    `word` é a palavra de matching (sem pontuação); `raw_token` é o token
    visível de onde ela veio (com %, °, vírgula decimal etc.).
    """
    if not _DIGITS.search(word):
        normalized = normalize_word(word)
        return [normalized] if normalized else []

    raw = _clean_raw(raw_token) if raw_token else word
    # O token visível inteiro é esta palavra (ex.: "1,5", "2º"), não "BR-040".
    whole_token = re.sub(r"[^\d]", "", raw) == re.sub(r"[^\d]", "", word)

    if whole_token and _DECIMAL.match(raw):
        integer, decimals = raw.replace(".", "").split(",")
        return _digits_words(integer) + ["vírgula"] + _digits_words(decimals)
    if whole_token and _THOUSANDS.match(raw):
        return _digits_words(raw.replace(".", ""))
    if whole_token and (match := _ORDINAL.match(raw)) and not raw.endswith("°"):
        ordinal = num2words(int(match.group(1)), lang="pt_BR", to="ordinal")
        if raw.endswith("ª"):
            ordinal = " ".join(part[:-1] + "a" if part.endswith("o") else part for part in ordinal.split())
        return ordinal.replace("-", " ").split()

    if match := _HOURS.match(word):
        words = _number(int(match.group(1))) + ["horas"]
        if match.group(2):
            words += ["e"] + _number(int(match.group(2)))
        return words

    words: list[str] = []
    for part in _MIXED.findall(word):
        if part.isdigit():
            words.extend(_digits_words(part))
        else:
            normalized = normalize_word(part)
            if normalized:
                words.append(normalized)

    # Símbolos do token só uma vez (na última palavra dele não sabemos; usamos a primeira).
    if first_in_token and raw_token:
        if "%" in raw_token:
            words += ["por", "cento"]
        elif "°" in raw_token:
            words += ["graus"]
    return words


@dataclass(frozen=True)
class ScriptTokens:
    tokens: list[str]
    #: índice em matching_words de cada token
    token_word: list[int]
    #: primeiro token de cada palavra (palavras sem token apontam para o próximo)
    word_first_token: list[int]

    def token_for_word(self, word_index: int) -> int:
        if not self.word_first_token:
            return 0
        word_index = max(0, min(word_index, len(self.word_first_token) - 1))
        return min(self.word_first_token[word_index], max(0, len(self.tokens) - 1))

    def word_for_token(self, token_index: int) -> int:
        if not self.token_word:
            return 0
        return self.token_word[max(0, min(token_index, len(self.token_word) - 1))]


def build_script_tokens(
    matching: list[MatchingWord],
    visual_lines: list[VisualLine] | None = None,
) -> ScriptTokens:
    raw_tokens = {
        line.id: line.content.text.split() for line in (visual_lines or [])
    }
    tokens: list[str] = []
    token_word: list[int] = []
    word_first_token: list[int] = []
    previous_key: tuple[str, int] | None = None

    for index, item in enumerate(matching):
        line_tokens = raw_tokens.get(item.line_id, [])
        raw = (
            line_tokens[item.word_index_in_line]
            if 0 <= item.word_index_in_line < len(line_tokens)
            else ""
        )
        key = (item.line_id, item.word_index_in_line)
        forms = spoken_forms(item.word, raw, first_in_token=key != previous_key)
        previous_key = key

        word_first_token.append(len(tokens))
        for form in forms:
            tokens.append(form)
            token_word.append(index)

    return ScriptTokens(tokens=tokens, token_word=token_word, word_first_token=word_first_token)
