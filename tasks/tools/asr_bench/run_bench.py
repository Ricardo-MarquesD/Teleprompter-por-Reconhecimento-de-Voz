"""Benchmark do ASR do tp_process sobre os clipes do make_samples.py.

Passa cada WAV pelo mesmo caminho do app (VoskAsr → matcher → posições),
sem microfone, em pedaços de 100 ms. O tempo é o do áudio: um evento
emitido após o pedaço que termina em t segundos tem horário t. O custo de
processamento entra à parte (fator de tempo real, RTF).

Um processo por (modelo, modo), para a memória medida ser só dele:

    python run_bench.py --samples <pasta> --script slug_script.json \\
        --model <pasta do modelo> --label small --mode window --out resultado.json

Métricas por clipe:
- wer: erro de palavras entre o falado (roteiro em forma falada + improviso)
  e o texto final reconhecido;
- reached: fração das palavras do roteiro alcançadas pelo cursor;
- latency_p50/p90: atraso entre o fim (estimado) da palavra e a primeira
  posição que a alcança;
- adlib_false_advance: quantas palavras o cursor avançou durante o improviso
  (o certo é 0); adlib_flagged: se o status virou "improvising".
"""

from __future__ import annotations

import argparse
import json
import resource
import statistics
import sys
import time
import wave
from pathlib import Path

TASKS_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(TASKS_DIR))

from rapidfuzz.distance import Levenshtein  # noqa: E402

from tp_process.service import engine as engine_mod  # noqa: E402
from tp_process.service.asr_vosk import VoskAsr, tokenize_text  # noqa: E402
from tp_process.service.models import DeviceConfig  # noqa: E402
from tp_process.service.script_loader import normalize_word  # noqa: E402
from tp_process.service.spoken_forms import ScriptTokens  # noqa: E402

CHUNK_SECONDS = 0.1


class NoCapture:
    running = False
    last_rms = 0.0

    def start(self, _config) -> None:
        pass

    def stop(self) -> None:
        pass


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))]


def run_clip(engine, asr: VoskAsr, clip: dict, samples: Path, rate: int) -> dict:
    events: list[tuple[float, object]] = []
    finals: list[str] = []
    clock = {"t": 0.0}

    engine._emit_async = lambda message: events.append((clock["t"], message))
    on_spoken = engine._on_spoken

    def spy(tokens: list[str], is_final: bool) -> None:
        if is_final:
            finals.extend(tokens)
        on_spoken(tokens, is_final)

    asr._on_spoken = spy

    with wave.open(str(samples / clip["wav"]), "rb") as handle:
        assert handle.getframerate() == rate and handle.getnchannels() == 1
        pcm = handle.readframes(handle.getnframes())

    for message in engine.start(line_id=clip["start_line_id"]):
        events.append((0.0, message))

    step = int(rate * CHUNK_SECONDS) * 2
    wall = time.perf_counter()
    cpu = time.process_time()
    for offset in range(0, len(pcm), step):
        clock["t"] = (offset + step) / 2 / rate
        engine._on_audio_chunk(pcm[offset : offset + step])
    # Fecha a última frase como o app faria ao parar.
    with asr._lock:
        recognizer = asr._recognizer
        if recognizer is not None:
            tail = tokenize_text(json.loads(recognizer.FinalResult()).get("text") or "")
            if tail:
                finals.extend(tail)
                clock["t"] = len(pcm) / 2 / rate
                on_spoken(tail, True)
    wall = time.perf_counter() - wall
    cpu = time.process_time() - cpu
    engine.stop()

    duration = len(pcm) / 2 / rate
    positions = [(t, m.word_id) for t, m in events if getattr(m, "type", "") == "position"]
    statuses = [(t, m.state) for t, m in events if getattr(m, "type", "") == "status"]

    # Referência: o roteiro em forma falada (mesma expansão do matcher) + improviso.
    spoken = engine._spoken_script
    word_tokens: dict[int, list[str]] = {}
    for token_index, word_index in enumerate(spoken.token_word):
        word_tokens.setdefault(engine._matching[word_index].id, []).append(spoken.tokens[token_index])
    adlib = clip.get("adlib")
    reference: list[str] = []
    for word in clip["words"]:
        reference.extend(word_tokens.get(word["id"], []))
        if adlib and word["id"] == adlib["last_word_before"]:
            reference.extend(tokenize_text(adlib["text"]))
    wer = Levenshtein.distance(reference, finals) / max(1, len(reference))

    latencies: list[float] = []
    reached = 0
    for word in clip["words"]:
        hit = next((t for t, wid in positions if wid >= word["id"]), None)
        if hit is not None:
            reached += 1
            latencies.append(hit - word["t_end"])

    false_advance = 0
    flagged = False
    if adlib:
        window_end = adlib["t_end"] + 0.3
        during = [wid for t, wid in positions if adlib["t_start"] <= t <= window_end]
        before = adlib["last_word_before"]
        false_advance = max([0] + [wid - before for wid in during])
        flagged = any(
            state == "improvising" and adlib["t_start"] <= t <= window_end + 1.0
            for t, state in statuses
        )

    last_word = clip["words"][-1]["id"]
    final_word = positions[-1][1] if positions else -1
    return {
        "clip": clip["name"],
        "excerpt": clip["excerpt"],
        "variant": clip["variant"],
        "noise": clip["noise"],
        "duration": round(duration, 2),
        "wer": round(wer, 4),
        "reached": round(reached / len(clip["words"]), 4),
        "end_gap_words": last_word - final_word,
        "latency_p50": percentile(latencies, 0.5),
        "latency_p90": percentile(latencies, 0.9),
        "adlib_false_advance": false_advance if adlib else None,
        "adlib_flagged": flagged if adlib else None,
        "rtf": round(wall / duration, 4),
        "cpu_rtf": round(cpu / duration, 4),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--samples", type=Path, required=True)
    parser.add_argument("--script", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--mode", choices=("off", "script", "window"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--legacy-numbers",
        action="store_true",
        help="matcher sem números por extenso (como antes desta mudança)",
    )
    parser.add_argument("--only", default="", help="só clipes cujo nome contém isto")
    args = parser.parse_args()

    manifest = json.loads((args.samples / "manifest.json").read_text(encoding="utf-8"))
    rate = manifest["rate"]

    engine_mod.SLUG_SCRIPT_FILE = args.script
    engine_mod.load_device_config = lambda: DeviceConfig(sample_rate=rate)

    engine = engine_mod.TeleprompterEngine(grammar_mode=args.mode)
    asr = VoskAsr(model_path=args.model, sample_rate=rate, on_spoken=engine._on_spoken)
    engine._asr = asr
    engine._capture = NoCapture()

    load = time.perf_counter()
    engine.warmup()
    load = time.perf_counter() - load
    if args.legacy_numbers:
        words = [normalize_word(item.word) for item in engine._matching]
        identity = list(range(len(words)))
        engine._spoken_script = ScriptTokens(words, identity, identity)
        engine._script_tokens = words
    effective = engine._effective_grammar_mode()

    results = []
    for clip in manifest["clips"]:
        if args.only and args.only not in clip["name"]:
            continue
        result = run_clip(engine, asr, clip, args.samples, rate)
        results.append(result)
        print(
            f"{args.label}/{effective} {result['clip']}: wer={result['wer']:.3f} "
            f"reached={result['reached']:.2f} p50={result['latency_p50']} "
            f"adlib={result['adlib_false_advance']} rtf={result['rtf']:.2f}",
            flush=True,
        )

    summary = {
        "label": args.label,
        "mode": effective,
        "requested_mode": args.mode,
        "legacy_numbers": args.legacy_numbers,
        "model": args.model.name,
        "load_seconds": round(load, 2),
        "max_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
        "median_wer": statistics.median(r["wer"] for r in results) if results else None,
        "results": results,
    }
    args.out.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
