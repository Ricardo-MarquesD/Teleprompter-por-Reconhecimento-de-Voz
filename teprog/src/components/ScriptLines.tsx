import { memo, useMemo } from "react";
import type { MatchingWord, VisualLine } from "../types/script";
import type { StyleConfig } from "../types/style";

type ScriptLinesProps = {
  lines: VisualLine[];
  matchingWords: MatchingWord[];
  style: StyleConfig;
  currentLineId: string | null;
  currentWordId: number | null;
  /** Maior word_id já falado; -1 = nenhum. */
  spokenUpTo: number;
  fontScale?: number;
};

type LineWords = {
  words: MatchingWord[];
  firstId: number;
  lastId: number;
};

const TECHNICAL_STYLE = {
  backgroundColor: "#ffffff",
  color: "#000000",
  display: "inline-block",
  padding: "0.1em 0.35em",
  margin: "0.15em 0",
  borderRadius: "2px",
  fontWeight: 700,
} as const;

/**
 * Renderiza o texto original da linha (com pontuação, números, hífens),
 * destacando cada token visível pelas palavras de matching que apontam
 * para ele via `word_index_in_line` (mesma divisão por espaço do slug_process).
 */
function renderTokens(
  text: string,
  words: MatchingWord[],
  currentWordId: number | null,
  spokenUpTo: number,
  style: StyleConfig,
) {
  const idsByToken = new Map<number, number[]>();
  for (const word of words) {
    const ids = idsByToken.get(word.word_index_in_line) ?? [];
    ids.push(word.id);
    idsByToken.set(word.word_index_in_line, ids);
  }

  const tokens = text.split(/\s+/).filter(Boolean);
  return tokens.map((token, index) => {
    const ids = idsByToken.get(index) ?? [];
    const isCurrent = currentWordId !== null && ids.includes(currentWordId);
    const isSpoken = !isCurrent && ids.length > 0 && ids[0] <= spokenUpTo;
    return (
      <span key={index}>
        <span
          data-word-id={ids[0]}
          style={
            isCurrent
              ? {
                  backgroundColor: style.colorCurrent || undefined,
                  color: style.colorCurrentFg || undefined,
                }
              : isSpoken
                ? { color: style.colorSpoken, opacity: 0.85 }
                : undefined
          }
        >
          {token}
        </span>
        {index < tokens.length - 1 ? " " : null}
      </span>
    );
  });
}

type ScriptLineProps = {
  line: VisualLine;
  lineWords: LineWords | undefined;
  style: StyleConfig;
  /** Só o que afeta esta linha, para o memo pular as demais. */
  currentWordId: number | null;
  spokenUpTo: number;
};

const ScriptLine = memo(function ScriptLine({
  line,
  lineWords,
  style,
  currentWordId,
  spokenUpTo,
}: ScriptLineProps) {
  const isTechnical = line.content.type === "technical";
  return (
    <div
      data-line-id={line.id}
      data-lauda-id={line.lauda_id}
      className="py-1"
      style={isTechnical ? TECHNICAL_STYLE : undefined}
    >
      {isTechnical || !lineWords ? (
        <span>{line.content.text}</span>
      ) : (
        renderTokens(line.content.text, lineWords.words, currentWordId, spokenUpTo, style)
      )}
    </div>
  );
});

export function ScriptLines({
  lines,
  matchingWords,
  style,
  currentWordId,
  spokenUpTo,
  fontScale = 1,
}: ScriptLinesProps) {
  const wordsByLine = useMemo(() => {
    const map = new Map<string, LineWords>();
    for (const word of matchingWords) {
      const entry = map.get(word.line_id);
      if (entry) {
        entry.words.push(word);
        entry.firstId = Math.min(entry.firstId, word.id);
        entry.lastId = Math.max(entry.lastId, word.id);
      } else {
        map.set(word.line_id, { words: [word], firstId: word.id, lastId: word.id });
      }
    }
    return map;
  }, [matchingWords]);

  return (
    <div
      className="mx-auto w-full max-w-3xl px-6"
      style={{
        fontFamily: style.fontFamily || undefined,
        fontSize: `${Math.max(14, Math.round(style.fontSizePx * fontScale))}px`,
        textAlign: style.textAlign,
        color: style.colorNormal,
        lineHeight: 1.55,
      }}
    >
      {lines.map((line) => {
        const lineWords = wordsByLine.get(line.id);
        // Normaliza para valores que só mudam quando ESTA linha muda de aparência.
        let lineCurrent: number | null = null;
        let lineSpoken = -1;
        if (lineWords) {
          if (
            currentWordId !== null &&
            currentWordId >= lineWords.firstId &&
            currentWordId <= lineWords.lastId
          ) {
            lineCurrent = currentWordId;
          }
          lineSpoken =
            spokenUpTo < lineWords.firstId
              ? -1
              : Math.min(spokenUpTo, lineWords.lastId);
        }
        return (
          <ScriptLine
            key={line.id}
            line={line}
            lineWords={lineWords}
            style={style}
            currentWordId={lineCurrent}
            spokenUpTo={lineSpoken}
          />
        );
      })}
    </div>
  );
}
