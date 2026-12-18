"""Resume os JSON do run_bench.py em Markdown (por configuração e por ruído).

    python report.py resultado-*.json > relatorio.md
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path


def _median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def _fmt(value, pattern="{:.2f}"):
    return "–" if value is None else pattern.format(value)


def summarize(results: list[dict]) -> dict:
    adlib = [r for r in results if r["adlib_false_advance"] is not None]
    return {
        "wer": _median(r["wer"] for r in results),
        "reached": _median(r["reached"] for r in results),
        "p50": _median(r["latency_p50"] for r in results),
        "p90": _median(r["latency_p90"] for r in results),
        "adlib_max": max((r["adlib_false_advance"] for r in adlib), default=None),
        "adlib_flagged": sum(1 for r in adlib if r["adlib_flagged"]),
        "adlib_total": len(adlib),
        "rtf": _median(r["rtf"] for r in results),
    }


def line(name: str, s: dict) -> str:
    return (
        f"- **{name}**: WER {_fmt(s['wer'], '{:.1%}')}, alcançou {_fmt(s['reached'], '{:.0%}')} das palavras, "
        f"atraso p50 {_fmt(s['p50'])} s / p90 {_fmt(s['p90'])} s, "
        f"improviso: avanço indevido máx. {_fmt(s['adlib_max'], '{}')} palavras, "
        f"detectado {s['adlib_flagged']}/{s['adlib_total']}, RTF {_fmt(s['rtf'])}"
    )


def main(paths: list[str]) -> None:
    runs = [json.loads(Path(p).read_text(encoding="utf-8")) for p in paths]
    print("# Benchmark ASR (TTS sintético)\n")
    print("Medianas por clipe. Áudio sintético: compare as configurações entre si.\n")
    print("## Geral\n")
    for run in runs:
        name = f"{run['label']} / {run['mode']}"
        print(line(name, summarize(run["results"])) + f", RAM {run['max_rss_mb']:.0f} MB, carga {run['load_seconds']:.1f} s")

    noises = sorted({r["noise"] for run in runs for r in run["results"]})
    for noise in noises:
        print(f"\n## Ruído: {noise}\n")
        for run in runs:
            subset = [r for r in run["results"] if r["noise"] == noise]
            if subset:
                print(line(f"{run['label']} / {run['mode']}", summarize(subset)))

    print("\n## Ritmo rápido (limpo)\n")
    for run in runs:
        subset = [r for r in run["results"] if r["variant"] == "rapido"]
        if subset:
            print(line(f"{run['label']} / {run['mode']}", summarize(subset)))


if __name__ == "__main__":
    main(sys.argv[1:])
