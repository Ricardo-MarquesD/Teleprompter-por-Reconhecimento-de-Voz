from tp_process.service.matcher import (
    FollowState,
    ScriptMatcher,
    clamp_cursor_step,
    word_similarity,
)

SCRIPT = (
    "bom dia vamos começar o jornal de hoje com as principais notícias "
    "do distrito federal e do entorno a previsão é de chuva forte "
    "durante toda a tarde em brasília e nas cidades vizinhas"
).split()


def _feed(matcher, words, state=None, step=1):
    """Simula o ASR entregando a fala aos poucos (finais acumulados)."""
    state = state or FollowState()
    spoken: list[str] = []
    for i in range(0, len(words), step):
        spoken.extend(words[i : i + step])
        state = matcher.follow(SCRIPT, spoken[-32:], state).state
    return state, spoken


def test_word_similarity_basics():
    assert word_similarity("jornal", "jornal") == 1.0
    assert word_similarity("jornal", "jornai") == 0.72
    assert word_similarity("a", "") == 0.0
    assert word_similarity("casa", "previsão") == 0.0


def test_reading_the_script_advances_cursor():
    matcher = ScriptMatcher()
    state, _ = _feed(matcher, SCRIPT[:16])
    assert not state.improvising
    assert 12 <= state.cursor <= 16


def test_aliases_pra_para_still_track():
    script = "vamos para o centro da cidade ver o movimento para o feriado".split()
    spoken_words = [("pra" if w == "para" else w) for w in script]
    matcher = ScriptMatcher()
    state = FollowState()
    spoken: list[str] = []
    for word in spoken_words:
        spoken.append(word)
        state = matcher.follow(script, spoken, state).state
    assert not state.improvising
    assert state.cursor >= len(script) - 3


def test_unrelated_speech_enters_improvising():
    matcher = ScriptMatcher()
    state, spoken = _feed(matcher, SCRIPT[:8])
    off_script = "olha que gatinho fofo pulando ali no sofá azul".split()
    for word in off_script:
        spoken.append(word)
        state = matcher.follow(SCRIPT, spoken[-32:], state).state
    assert state.improvising


def test_recovers_from_improvising_when_script_resumes():
    matcher = ScriptMatcher()
    state = FollowState(cursor=8, improvising=True)
    spoken = "olha que gatinho fofo".split()
    for word in SCRIPT[8:20]:
        spoken.append(word)
        state = matcher.follow(SCRIPT, spoken[-32:], state).state
    assert not state.improvising
    assert state.cursor > 12


def test_cursor_never_moves_backwards_while_reading():
    matcher = ScriptMatcher()
    state = FollowState()
    spoken: list[str] = []
    last = 0
    for word in SCRIPT:
        spoken.append(word)
        state = matcher.follow(SCRIPT, spoken[-32:], state).state
        assert state.cursor >= last
        last = state.cursor


def test_clamp_cursor_step():
    assert clamp_cursor_step(10, 5) == 10
    assert clamp_cursor_step(10, 12) == 12
    assert clamp_cursor_step(10, 30, max_jump=4) == 14
