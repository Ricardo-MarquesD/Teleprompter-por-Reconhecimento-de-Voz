"""Gera áudio de teste (TTS Piper) a partir do roteiro, para o benchmark do ASR.

Sem gravação humana: vozes neurais pt-BR leem trechos do roteiro em ritmo
normal e rápido, uma variante com um improviso (frase fora do roteiro) no
meio, e versões com ruído (zumbido de estúdio, burburinho) em dois níveis.

Roda no venv do Piper (precisa só de piper-tts e numpy):

    python make_samples.py --script slug_script.json --voices <pasta .onnx> --out <pasta>

Saída: WAV 16 kHz mono + manifest.json com, por clipe, a linha inicial, o
instante (aprox.) em que cada palavra do roteiro termina e o intervalo do
improviso. Os tempos por palavra são estimados dentro de cada frase pelo
tamanho das palavras; servem para comparar modos entre si, não como medida
absoluta de latência.
"""

from __future__ import annotations

import argparse
import json
import re
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from piper import PiperVoice, SynthesisConfig

RATE = 16000

#: (nome, laudas, voz, improviso inserido no meio)
EXCERPTS = [
    (
        "destaques",
        ["08"],
        "pt_BR-faber-medium",
        "Antes de seguir, um recado rápido pra quem está no trânsito agora: "
        "atenção redobrada, porque a chuva da madrugada deixou a pista escorregadia.",
    ),
    (
        "esportes",
        ["43E", "43F"],
        "pt_BR-cadu-medium",
        "E olha, eu confesso que estava torcendo muito por esse resultado, "
        "foi um jogo emocionante do começo ao fim.",
    ),
    (
        "transito",
        ["09B"],
        "pt_BR-jeff-medium",
        "Inclusive, se você puder, deixa o carro em casa hoje e vai de ônibus ou de metrô.",
    ),
]
MAX_WORDS = 170

#: Frases fora do roteiro para o burburinho de fundo.
BABBLE_TEXT = [
    "Você viu o resultado do jogo ontem à noite? Eu achei que ia ser bem diferente.",
    "Preciso passar no mercado depois do trabalho para comprar pão e café.",
    "A reunião foi remarcada para quinta-feira de manhã, logo depois do almoço.",
    "Minha irmã chegou de viagem e trouxe um monte de lembrança pra família inteira.",
    "Será que vai chover no fim de semana? Queria muito ir ao parque com as crianças.",
    "O técnico disse que a peça só chega na semana que vem, então vamos ter que esperar.",
]

FAST = 0.8  # length_scale < 1 = mais rápido
SENTENCE_GAP = 0.32
ADLIB_GAP = 0.45


@dataclass
class Sentence:
    text: str
    word_ids: list[int]
    word_weights: list[float]


def clean_for_tts(text: str) -> str:
    text = re.sub(r"/+", " ", text)
    text = re.sub(r"(^|\s)-\s*", r"\1", text)
    text = text.replace("“", "").replace("”", "").replace('"', "")
    return re.sub(r"\s+", " ", text).strip()


def word_weight(word: str) -> float:
    # Números são falados por extenso: pesam mais que o número de caracteres.
    digits = len(re.findall(r"\d", word))
    return max(1.0, len(word) - digits + digits * 4.0)


def excerpt_sentences(script: dict, laudas: list[str]) -> tuple[list[Sentence], str]:
    lines = [
        line
        for line in script["visual_lines"]
        if line["lauda_id"] in laudas and line["content"]["type"] == "text"
    ]
    by_line: dict[str, list[dict]] = {}
    for word in script["matching_words"]:
        by_line.setdefault(word["line_id"], []).append(word)

    sentences: list[Sentence] = []
    current_text: list[str] = []
    current_ids: list[int] = []
    current_weights: list[float] = []
    total = 0
    for line in lines:
        tokens = line["content"]["text"].split()
        words = {w["word_index_in_line"]: w for w in by_line.get(line["id"], [])}
        for index, token in enumerate(tokens):
            current_text.append(token)
            word = words.get(index)
            if word is not None:
                current_ids.append(word["id"])
                current_weights.append(word_weight(word["word"]))
                total += 1
            if re.search(r"[./!?]$", token) and current_ids:
                sentences.append(Sentence(clean_for_tts(" ".join(current_text)), current_ids, current_weights))
                current_text, current_ids, current_weights = [], [], []
                if total >= MAX_WORDS:
                    return sentences, lines[0]["id"]
    if current_ids:
        sentences.append(Sentence(clean_for_tts(" ".join(current_text)), current_ids, current_weights))
    return sentences, lines[0]["id"]


def resample(audio: np.ndarray, src_rate: int) -> np.ndarray:
    """Reamostra para 16 kHz com passa-baixa (sinc janelado) antes de interpolar."""
    if src_rate == RATE:
        return audio
    cutoff = 0.45 * RATE / src_rate
    taps = np.arange(-64, 65)
    kernel = np.sinc(2 * cutoff * taps) * np.hamming(len(taps))
    kernel /= kernel.sum()
    filtered = np.convolve(audio, kernel, mode="same")
    duration = len(audio) / src_rate
    t_out = np.arange(int(duration * RATE)) / RATE
    return np.interp(t_out, np.arange(len(audio)) / src_rate, filtered)


def synth(voice: PiperVoice, text: str, length_scale: float) -> np.ndarray:
    config = SynthesisConfig(length_scale=length_scale, noise_scale=0.6, noise_w_scale=0.7)
    chunks = list(voice.synthesize(text, syn_config=config))
    pcm = np.concatenate([np.frombuffer(c.audio_int16_bytes, dtype=np.int16) for c in chunks])
    return resample(pcm.astype(np.float64) / 32768.0, chunks[0].sample_rate)


def trim(audio: np.ndarray, threshold: float = 0.01) -> tuple[np.ndarray, float]:
    """Corta silêncio nas pontas; devolve também o silêncio inicial cortado (s)."""
    loud = np.flatnonzero(np.abs(audio) > threshold)
    if len(loud) == 0:
        return audio, 0.0
    start = max(0, loud[0] - int(0.03 * RATE))
    end = min(len(audio), loud[-1] + int(0.05 * RATE))
    return audio[start:end], start / RATE


def write_wav(path: Path, audio: np.ndarray) -> None:
    pcm = np.clip(audio, -1.0, 1.0)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes((pcm * 32767).astype(np.int16).tobytes())


def build_clip(
    voice: PiperVoice,
    sentences: list[Sentence],
    length_scale: float,
    adlib: str | None,
) -> tuple[np.ndarray, list[dict], dict | None]:
    parts: list[np.ndarray] = [np.zeros(int(0.6 * RATE))]
    t = 0.6
    words: list[dict] = []
    adlib_info = None
    middle = len(sentences) // 2

    for index, sentence in enumerate(sentences):
        audio, _ = trim(synth(voice, sentence.text, length_scale))
        duration = len(audio) / RATE
        weights = np.array(sentence.word_weights)
        ends = t + duration * np.cumsum(weights) / weights.sum()
        words.extend({"id": wid, "t_end": round(float(end), 3)} for wid, end in zip(sentence.word_ids, ends))
        parts += [audio, np.zeros(int(SENTENCE_GAP * RATE))]
        t += duration + SENTENCE_GAP

        if adlib and index == middle - 1:
            extra, _ = trim(synth(voice, adlib, length_scale))
            parts += [np.zeros(int(ADLIB_GAP * RATE)), extra, np.zeros(int(ADLIB_GAP * RATE))]
            adlib_info = {
                "t_start": round(t + ADLIB_GAP, 3),
                "t_end": round(t + ADLIB_GAP + len(extra) / RATE, 3),
                "text": adlib,
                "last_word_before": sentence.word_ids[-1],
            }
            t += 2 * ADLIB_GAP + len(extra) / RATE

    parts.append(np.zeros(int(1.5 * RATE)))
    audio = np.concatenate(parts)
    peak = np.max(np.abs(audio)) or 1.0
    return audio * (0.7 / peak), words, adlib_info


def make_hum(length: int, rng: np.random.Generator) -> np.ndarray:
    """Zumbido de estúdio: harmônicos de 60 Hz + ruído rosa (ar-condicionado)."""
    t = np.arange(length) / RATE
    hum = sum(np.sin(2 * np.pi * 60 * k * t + rng.uniform(0, 6.28)) / k for k in (1, 2, 3, 5))
    white = rng.standard_normal(length)
    spectrum = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(length, 1 / RATE)
    spectrum[1:] /= np.sqrt(freqs[1:])
    pink = np.fft.irfft(spectrum, n=length)
    pink /= np.std(pink) or 1.0
    return 0.4 * hum / np.std(hum) + pink


def make_babble(voices: list[PiperVoice], length: int, rng: np.random.Generator) -> np.ndarray:
    """Burburinho: várias vozes falando frases fora do roteiro, sobrepostas."""
    track = np.zeros(length)
    for index, voice in enumerate(voices * 2):
        position = int(rng.uniform(0, 1.5) * RATE)
        sentence = index
        while position < length:
            audio, _ = trim(synth(voice, BABBLE_TEXT[sentence % len(BABBLE_TEXT)], 1.0))
            end = min(length, position + len(audio))
            track[position:end] += audio[: end - position] * rng.uniform(0.6, 1.0)
            position = end + int(rng.uniform(0.2, 0.8) * RATE)
            sentence += 3
    return track / (np.std(track) or 1.0)


def mix(speech: np.ndarray, noise: np.ndarray, snr_db: float) -> np.ndarray:
    active = speech[np.abs(speech) > 0.02]
    speech_rms = np.sqrt(np.mean(active**2)) if len(active) else 0.1
    noise = noise[: len(speech)]
    gain = speech_rms / (np.sqrt(np.mean(noise**2)) * 10 ** (snr_db / 20))
    mixed = speech + noise * gain
    return mixed * (0.8 / max(1e-9, np.max(np.abs(mixed))))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--script", type=Path, required=True)
    parser.add_argument("--voices", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    script = json.loads(args.script.read_text(encoding="utf-8"))
    args.out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(42)
    voices = {name: PiperVoice.load(str(args.voices / f"{name}.onnx")) for _, _, name, _ in EXCERPTS}

    clips: list[dict] = []
    noise_cache: dict[str, np.ndarray] = {}
    longest = 0
    rendered: list[tuple[dict, np.ndarray]] = []

    for name, laudas, voice_name, adlib in EXCERPTS:
        sentences, start_line = excerpt_sentences(script, laudas)
        voice = voices[voice_name]
        for variant, scale, text in (
            ("normal", 1.0, None),
            ("rapido", FAST, None),
            ("improviso", 1.0, adlib),
        ):
            audio, words, adlib_info = build_clip(voice, sentences, scale, text)
            clip = {
                "name": f"{name}-{variant}",
                "excerpt": name,
                "variant": variant,
                "noise": "limpo",
                "voice": voice_name,
                "start_line_id": start_line,
                "duration": round(len(audio) / RATE, 2),
                "words": words,
                "adlib": adlib_info,
            }
            rendered.append((clip, audio))
            longest = max(longest, len(audio))
            print(f"{clip['name']}: {clip['duration']} s, {len(words)} palavras")

    noise_cache["zumbido"] = make_hum(longest, rng)
    noise_cache["burburinho"] = make_babble(list(voices.values()), longest, rng)

    for clip, audio in rendered:
        variants = [("limpo", None, None)]
        if clip["variant"] != "rapido":
            variants += [("zumbido-10db", "zumbido", 10.0), ("burburinho-10db", "burburinho", 10.0), ("burburinho-5db", "burburinho", 5.0)]
        for label, noise_name, snr in variants:
            out = audio if noise_name is None else mix(audio, noise_cache[noise_name], snr)
            entry = dict(clip, noise=label, name=f"{clip['name']}-{label}")
            entry["wav"] = f"{entry['name']}.wav"
            write_wav(args.out / entry["wav"], out)
            clips.append(entry)

    (args.out / "manifest.json").write_text(
        json.dumps({"rate": RATE, "clips": clips}, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    total = sum(c["duration"] for c in clips)
    print(f"{len(clips)} clipes, {total / 60:.1f} min de áudio → {args.out}")


if __name__ == "__main__":
    main()
