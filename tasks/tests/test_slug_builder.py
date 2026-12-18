import json
import re

import pytest

from conftest import SAMPLE_SCRIPT
from slug_process.service import import_script_file
from slug_process.service.builder import build_slug_script
from slug_process.service.errors import (
    InvalidFileContentError,
    InvalidScriptStructureError,
    UnsupportedFileError,
)
from slug_process.service.file_reader import parse_uploaded_file


def _payload(*slugs):
    return {"mirror": {"path": "JORNAIS.TESTE"}, "slugs": list(slugs)}


def test_laudas_follow_order_and_ids_are_unique():
    script = build_slug_script(
        _payload(
            {"order": 2, "page": "1 B", "body": "<p>segunda</p>"},
            {"order": 1, "page": "1B", "body": "<p>primeira</p>"},
            {"order": None, "page": "", "body": "<p>sem ordem</p>"},
        )
    )
    assert [l.id for l in script.laudas] == ["1B", "1B_2", "SEM_PG_2"]
    assert script.visual_lines[0].content.text == "primeira"
    assert script.meta.program_name == "JORNAIS.TESTE"


def test_title_falls_back_to_retranca_field():
    script = build_slug_script(
        _payload(
            {
                "page": "2",
                "body": "<p>x</p>",
                "extraFields": [{"label": "RETRANCA", "value": " ABRE  JORNAL "}],
            }
        )
    )
    assert script.laudas[0].title == "ABRE JORNAL"


def _check_word_mapping(script):
    """Invariantes que o frontend usa para destacar o texto original."""
    by_line: dict[str, list] = {}
    for word in script.matching_words:
        by_line.setdefault(word.line_id, []).append(word)
    lines = {l.id: l for l in script.visual_lines}
    for line_id, words in by_line.items():
        line = lines[line_id]
        assert line.content.type == "text"
        # mesma divisão do ScriptLines.tsx: text.split(/\s+/).filter(Boolean)
        tokens = [t for t in re.split(r"\s+", line.content.text) if t]
        ids = [w.id for w in words]
        assert ids == list(range(ids[0], ids[0] + len(ids))), "ids contíguos por linha"
        assert all(0 <= w.word_index_in_line < len(tokens) for w in words)
    assert [w.id for w in script.matching_words] == list(range(len(script.matching_words)))


def test_word_mapping_invariants_small():
    script = build_slug_script(
        _payload({"page": "1", "body": "<p>R$ 1.500,00 — bem-vindo!</p><p>{CAM}</p>"})
    )
    _check_word_mapping(script)
    assert [l.content.type for l in script.visual_lines] == ["text", "technical"]


@pytest.mark.skipif(not SAMPLE_SCRIPT.exists(), reason="roteiro de exemplo ausente")
def test_word_mapping_invariants_on_sample_script():
    script = build_slug_script(parse_uploaded_file(SAMPLE_SCRIPT.name, SAMPLE_SCRIPT.read_bytes()))
    assert script.meta.total_words == len(script.matching_words) > 0
    _check_word_mapping(script)


@pytest.mark.parametrize(
    ("name", "raw", "error"),
    [
        ("a.pdf", b"{}", UnsupportedFileError),
        ("a.json", b"   ", InvalidFileContentError),
        ("a.json", b"\xff\xfe", InvalidFileContentError),
        ("a.json", b"{nope", InvalidFileContentError),
        ("a.json", b"[]", InvalidScriptStructureError),
        ("a.json", b'{"slugs": {}}', InvalidScriptStructureError),
        ("a.json", b'{"slugs": [1]}', InvalidScriptStructureError),
        ("a.json", b'{"mirror": [], "slugs": []}', InvalidScriptStructureError),
    ],
)
def test_file_reader_rejects_bad_input(name, raw, error):
    with pytest.raises(error):
        parse_uploaded_file(name, raw)


def test_import_writes_script_json():
    raw = json.dumps(_payload({"page": "1", "body": "<p>olá mundo</p>"})).encode()
    script, path = import_script_file("roteiro.json", raw)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["meta"]["total_words"] == script.meta.total_words == 2
