import json

import pytest

from tp_process.service import engine as engine_mod
from tp_process.service.asr_vosk import tokenize_text
from tp_process.service.grammar import (
    UNK,
    WINDOW_AHEAD,
    WINDOW_BEHIND,
    build_grammar,
    coverage,
    window_for_cursor,
)
from tp_process.service.models import MatchingWord, LineContent, VisualLine
from tp_process.service.spoken_forms import build_script_tokens, spoken_forms


@pytest.mark.parametrize(
    ("word", "raw", "expected"),
    [
        ("2026", "2026./", "dois mil e vinte e seis"),
        ("40", "40%", "quarenta por cento"),
        ("18", "18°,", "dezoito graus"),
        ("8H", "8H", "oito horas"),
        ("7h30", "7h30", "sete horas e trinta"),
        ("2", "2º", "segundo"),
        ("1", "1ª", "primeira"),
        ("1.500", "1.500", "mil e quinhentos"),
        ("1,5", "1,5", "um vírgula cinco"),
        ("040", "BR-040", "zero quarenta"),
        ("Brasília", "Brasília,", "brasília"),
    ],
)
def test_spoken_forms(word, raw, expected):
    assert spoken_forms(word, raw) == expected.split()


def _script(lines: dict[str, str]):
    visual = [
        VisualLine(id=line_id, lauda_id="1", content=LineContent(type="text", text=text))
        for line_id, text in lines.items()
    ]
    matching: list[MatchingWord] = []
    for line in visual:
        for index, token in enumerate(line.content.text.split()):
            word = token.strip(".,;:%°")
            matching.append(
                MatchingWord(id=len(matching), word=word, line_id=line.id, word_index_in_line=index)
            )
    return visual, matching


def test_script_tokens_map_back_to_words():
    visual, matching = _script({"1-1": "Em 2026, 40% votaram", "1-2": "hoje"})
    tokens = build_script_tokens(matching, visual)
    assert tokens.tokens == [
        "em", "dois", "mil", "e", "vinte", "e", "seis", "quarenta", "por", "cento", "votaram", "hoje",
    ]
    # "seis" (token 6) pertence a "2026" (palavra 1); "cento" a "40" (palavra 2).
    assert tokens.word_for_token(6) == 1
    assert tokens.word_for_token(9) == 2
    assert tokens.token_for_word(3) == 10
    assert tokens.token_for_word(4) == 11


def test_grammar_dedupes_filters_vocabulary_and_adds_unk():
    tokens = ["bom", "dia", "bom", "anvisa", "dia"]
    assert build_grammar(tokens) == ["bom", "dia", "anvisa", UNK]
    assert build_grammar(tokens, vocabulary={"bom", "dia"}) == ["bom", "dia", UNK]
    assert build_grammar(tokens, start=2, end=4) == ["bom", "anvisa", UNK]
    cov = coverage(tokens, {"bom", "dia"})
    assert cov is not None and (cov.known_words, cov.unique_words) == (2, 3)
    assert cov.unknown_sample == ["anvisa"]


def test_window_bounds_and_refresh():
    window = window_for_cursor(1000, 5000)
    assert (window.start, window.end) == (1000 - WINDOW_BEHIND, 1000 + WINDOW_AHEAD)
    assert not window.needs_refresh(1100, 5000)
    assert window.needs_refresh(1000 + WINDOW_AHEAD - 50, 5000)
    # Fim do roteiro dentro da janela: nada a renovar.
    tail = window_for_cursor(4900, 5000)
    assert tail.end == 5000 and not tail.needs_refresh(4990, 5000)


def test_tokenize_drops_unk():
    assert tokenize_text("bom [unk] dia [unk]") == ["bom", "dia"]
    assert tokenize_text("[unk]") == []


class FakeAsr:
    model_path = None
    supports_grammar = True

    def __init__(self):
        self.grammars: list[list[str] | None] = []

    def set_grammar(self, words, immediate=False):
        self.grammars.append(None if words is None else list(words))

    def ensure_model(self):
        pass


@pytest.fixture()
def window_engine(tmp_path, monkeypatch):
    lines = {f"1-{i}": " ".join(f"palavra{i}x{j}" for j in range(10)) for i in range(100)}
    lines["1-50"] = "Em 2026, 40% votaram"
    visual, matching = _script(lines)
    script = {
        "meta": {
            "program_name": "teste",
            "create_at": "2026-12-18",
            "total_words": len(matching),
            "total_lines": len(visual),
            "total_laudas": 1,
        },
        "visual_lines": [line.model_dump() for line in visual],
        "matching_words": [word.model_dump() for word in matching],
        "laudas": [{"id": "1", "title": "Lauda", "order": 0, "first_line_id": "1-0"}],
    }
    path = tmp_path / "slug_script.json"
    path.write_text(json.dumps(script), encoding="utf-8")
    monkeypatch.setattr(engine_mod, "SLUG_SCRIPT_FILE", path)

    engine = engine_mod.TeleprompterEngine(grammar_mode="window")
    fake = FakeAsr()
    engine._asr = fake
    engine._vocabulary_loaded = True  # sem modelo: grammar sem filtro de vocabulário
    return engine, fake


def test_jump_sets_window_grammar_and_reports_word_ids(window_engine):
    engine, fake = window_engine
    out = engine.jump_to_line("1-50")
    window = engine._grammar_window
    assert window is not None and window.start < engine._follow.cursor < window.end
    assert fake.grammars and fake.grammars[-1][-1] == UNK
    assert "votaram" in fake.grammars[-1] and "palavra0x0" not in fake.grammars[-1]
    # Posição = palavra anterior à linha (token → word_id do roteiro original).
    assert out[-1].line_id == "1-49" and out[-1].word_id == 499


def test_cursor_advance_refreshes_window(window_engine):
    engine, fake = window_engine
    engine.jump_to_line("1-0")
    first = engine._grammar_window
    count = len(fake.grammars)
    engine._update_grammar(first.end - 10)
    assert len(fake.grammars) == count + 1
    assert engine._grammar_window.start > first.start


def test_numbers_are_matched_in_spoken_form(window_engine):
    engine, _fake = window_engine
    engine.jump_to_line("1-50")
    engine._active = True
    sent = []
    engine._emit_async = sent.append
    engine._on_spoken("em dois mil e vinte e seis quarenta por cento".split(), True)
    positions = [m for m in sent if getattr(m, "type", "") == "position"]
    assert positions, sent
    assert positions[-1].line_id == "1-50"
    assert positions[-1].word_id >= 501  # passou de "2026"


def test_grammar_support_depends_on_graph_type(tmp_path):
    from tp_process.service.grammar import model_supports_grammar

    small = tmp_path / "small"
    small.mkdir()
    (small / "HCLr.fst").touch()
    (small / "Gr.fst").touch()
    assert model_supports_grammar(small)

    large = tmp_path / "large" / "graph"
    large.mkdir(parents=True)
    for name in ("HCLr.fst", "Gr.fst", "HCLG.fst"):
        (large / name).touch()
    assert not model_supports_grammar(tmp_path / "large")
