/**
 * The assistant's answers are plain text that often carries light Markdown emphasis.
 * This turns `**bold**` and `` `code` `` into tokens the panel renders as elements. Nothing is ever
 * interpreted as HTML: every token's text is shown as text, so model or provider text cannot
 * become markup. Anything that is not a complete, simple marker is left exactly as written.
 */
export type RichToken = { kind: "text" | "strong" | "code"; text: string };

const MARKER = /\*\*([^*\n]+)\*\*|`([^`\n]+)`/g;

export function richTokens(text: string): RichToken[] {
  const tokens: RichToken[] = [];
  let cursor = 0;
  for (const match of text.matchAll(MARKER)) {
    const start = match.index;
    if (start > cursor) {
      tokens.push({ kind: "text", text: text.slice(cursor, start) });
    }
    if (match[1] !== undefined) {
      tokens.push({ kind: "strong", text: match[1] });
    } else {
      tokens.push({ kind: "code", text: match[2] ?? "" });
    }
    cursor = start + match[0].length;
  }
  if (cursor < text.length) {
    tokens.push({ kind: "text", text: text.slice(cursor) });
  }
  return tokens;
}
