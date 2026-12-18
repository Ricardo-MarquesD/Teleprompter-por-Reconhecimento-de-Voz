import type { MatchingWord, VisualLine } from "../types/script";
import type { StyleConfig } from "../types/style";

type ScriptLinesProps = {
  lines: VisualLine[];
  matchingWords: MatchingWord[];
  style: StyleConfig;
  currentLineId: string | null;
  currentWordId: number | null;
  spokenWordIds: number[];
  fontScale?: number;
};

/**
 * Renderiza o texto original da linha (com pontuação, números, hífens),
 * destacando cada token visível pelas palavras de matching que apontam
 * para ele via `word_index_in_line` (mesma divisão por espaço do slug_process).
 */
function renderTokens(
  text: string,
  words: MatchingWord[],
  currentWordId: number | null,
  spoken: Set<number>,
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
    const isSpoken = !isCurrent && ids.length > 0 && ids.some((id) => spoken.has(id));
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

export function ScriptLines({
  lines,
  matchingWords,
  style,
  currentWordId,
  spokenWordIds,
  fontScale = 1,
}: ScriptLinesProps) {
  const wordsByLine = new Map<string, MatchingWord[]>();
  for (const word of matchingWords) {
    const list = wordsByLine.get(word.line_id) ?? [];
    list.push(word);
    wordsByLine.set(word.line_id, list);
  }

  const spoken = new Set(spokenWordIds);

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
        const isTechnical = line.content.type === "technical";
        const words = wordsByLine.get(line.id) ?? [];

        return (
          <div
            key={line.id}
            data-line-id={line.id}
            data-lauda-id={line.lauda_id}
            className="py-1"
            style={
              isTechnical
                ? {
                    backgroundColor: "#ffffff",
                    color: "#000000",
                    display: "inline-block",
                    padding: "0.1em 0.35em",
                    margin: "0.15em 0",
                    borderRadius: "2px",
                    fontWeight: 700,
                  }
                : undefined
            }
          >
            {isTechnical || words.length === 0 ? (
              <span>{line.content.text}</span>
            ) : (
              renderTokens(line.content.text, words, currentWordId, spoken, style)
            )}
          </div>
        );
      })}
    </div>
  );
}
