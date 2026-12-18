from slug_process.service.body import (
    Segment,
    classify_segment,
    extract_words,
    parse_body,
)


def _classified(body: str):
    return [c for c in (classify_segment(s) for s in parse_body(body)) if c]


def test_text_keeps_punctuation_and_numbers():
    (line,) = _classified("<p>Custa R$ 1.500,00 — bem-vindo!</p>")
    assert line.type == "text"
    assert line.text == "Custa R$ 1.500,00 — bem-vindo!"


def test_braces_become_technical_command():
    (line,) = _classified("<p><pi>{ RODA VT }</pi></p>")
    assert line.type == "technical"
    assert line.text == "{{RODA VT}}"


def test_instruction_without_braces_and_separators_are_dropped():
    assert _classified("<p><pi>nota interna</pi></p><p>=====</p>") == []


def test_cc_content_is_ignored():
    (line,) = _classified("<p>Fala <cc>trecho de entrevista</cc>final</p>")
    assert "entrevista" not in line.text


def test_paragraphs_and_line_breaks_split_lines():
    lines = _classified("<p>um</p><p>dois\ntrês</p>")
    assert [l.text for l in lines] == ["um", "dois", "três"]


def test_spoken_and_instruction_parts_are_separate_segments():
    segments = parse_body("<p>texto <pi>{CAM 2}</pi></p>")
    assert [s.is_instruction for s in segments] == [False, True]


def test_extract_words_maps_to_visible_token_index():
    words = extract_words("Custa R$ 1.500,00 — bem-vindo!")
    # "—" vira token sem palavra; "bem-vindo" gera duas palavras no mesmo token.
    assert words == [
        ("Custa", 0),
        ("R", 1),
        ("150000", 2),
        ("bem", 4),
        ("vindo", 4),
    ]


def test_classify_collapses_whitespace():
    content = classify_segment(Segment("  a \t  b  ", False))
    assert content is not None and content.text == "a b"
