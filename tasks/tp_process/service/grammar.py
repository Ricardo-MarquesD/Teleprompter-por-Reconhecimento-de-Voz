"""Gramática do Vosk a partir do roteiro.

Modos (`TP_ASR_GRAMMAR`):
- off: modelo de linguagem completo (padrão);
- script: só as palavras do roteiro inteiro + [unk];
- window: só as palavras perto do cursor (um pouco antes, várias centenas
  depois) + [unk]; renovada conforme o cursor avança e em saltos.

`[unk]` absorve fala fora do roteiro (improviso), para o reconhecedor não
"forçar" palavras do roteiro; o ASR descarta esse token antes do matcher.

Só modelos com grafo lookahead (HCLr.fst + Gr.fst, os modelos "small")
aceitam gramática; nos demais (HCLG.fst) o modo cai para off.
"""

from __future__ import annotations

import logging
import os
import struct
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

UNK = "[unk]"
MODES = ("off", "script", "window")

#: Tokens do roteiro antes do cursor (o leitor pode repetir/voltar um pouco).
WINDOW_BEHIND = 40
#: Tokens depois do cursor (cobre o lookahead de improviso do matcher, 80).
WINDOW_AHEAD = 400
#: Renova quando restar menos que isto à frente do cursor.
WINDOW_REFRESH_MARGIN = 200

_SYMBOL_TABLE_MAGIC = 2125658996  # OpenFst SymbolTable


def grammar_mode_from_env() -> str:
    mode = (os.environ.get("TP_ASR_GRAMMAR") or "off").strip().lower()
    if mode not in MODES:
        logger.warning("TP_ASR_GRAMMAR=%r inválido; usando off", mode)
        return "off"
    return mode


def model_supports_grammar(model_path: Path) -> bool:
    """Grafo lookahead (HCLr + Gr). Com HCLG.fst presente o Vosk usa o grafo
    estático, que não aceita gramática (é o caso dos modelos grandes)."""
    for folder in (model_path, model_path / "graph"):
        if (folder / "HCLG.fst").exists():
            return False
        if (folder / "Gr.fst").exists() and (folder / "HCLr.fst").exists():
            return True
    return False


def _read_symbol_table(data: bytes, offset: int) -> list[str]:
    magic, name_len = struct.unpack_from("<iI", data, offset)
    if magic != _SYMBOL_TABLE_MAGIC:
        raise ValueError("tabela de símbolos não encontrada")
    offset += 8 + name_len
    _available, size = struct.unpack_from("<qq", data, offset)
    offset += 16
    words: list[str] = []
    for _ in range(size):
        (length,) = struct.unpack_from("<I", data, offset)
        offset += 4
        words.append(data[offset : offset + length].decode("utf-8", "replace"))
        offset += length + 8  # + chave int64
    return words


def model_vocabulary(model_path: Path) -> set[str] | None:
    """Vocabulário do modelo (tabela embutida no Gr.fst, ou graph/words.txt)."""
    words_txt = model_path / "graph" / "words.txt"
    try:
        if words_txt.exists():
            return {
                line.split()[0]
                for line in words_txt.read_text(encoding="utf-8").splitlines()
                if line.strip()
            }
        gr = next((p for p in (model_path / "Gr.fst", model_path / "graph" / "Gr.fst") if p.exists()), None)
        if gr is None:
            return None
        # Cabeçalho FST: magic, tipo, tipo de arco, versão, flags... a tabela
        # vem logo depois; basta achar o magic dela no início do arquivo.
        with gr.open("rb") as handle:
            head = handle.read(4096)
            start = head.find(struct.pack("<i", _SYMBOL_TABLE_MAGIC))
            if start < 0:
                return None
            # A tabela pode passar de 4 KiB: lê o bastante para ~100k palavras.
            handle.seek(0)
            data = handle.read(start + 8 * 1024 * 1024)
        return set(_read_symbol_table(data, start))
    except Exception as error:  # vocabulário é só diagnóstico
        logger.warning("Não foi possível ler o vocabulário do modelo: %s", error)
        return None


@dataclass(frozen=True)
class Coverage:
    unique_words: int
    known_words: int
    unknown_sample: list[str]

    @property
    def ratio(self) -> float:
        return self.known_words / self.unique_words if self.unique_words else 1.0


def coverage(tokens: list[str], vocabulary: set[str] | None) -> Coverage | None:
    if vocabulary is None:
        return None
    unique = sorted(set(tokens))
    unknown = [word for word in unique if word not in vocabulary]
    return Coverage(len(unique), len(unique) - len(unknown), unknown[:25])


def build_grammar(
    tokens: list[str],
    vocabulary: set[str] | None = None,
    start: int = 0,
    end: int | None = None,
) -> list[str]:
    """Palavras distintas de tokens[start:end] (que o modelo conhece) + [unk]."""
    seen: dict[str, None] = {}
    for word in tokens[max(0, start) : end]:
        if word and (vocabulary is None or word in vocabulary):
            seen.setdefault(word, None)
    return [*seen, UNK]


@dataclass(frozen=True)
class GrammarWindow:
    start: int
    end: int

    def needs_refresh(self, cursor: int, total: int) -> bool:
        if cursor < self.start + WINDOW_BEHIND // 2 and self.start > 0:
            return True
        return self.end < total and cursor > self.end - WINDOW_REFRESH_MARGIN


def window_for_cursor(cursor: int, total: int) -> GrammarWindow:
    start = max(0, cursor - WINDOW_BEHIND)
    return GrammarWindow(start=start, end=min(total, cursor + WINDOW_AHEAD))
