import type { ReactNode } from "react";
import type { LayoutSource } from "@/data/types";
import { cleanCopy } from "./utils";

export interface InlineMarkdownOptions {
  /** Whether `[label](href)` tokens may emit `<a>` elements (set false inside outer `<a>` cards). */
  allowLinks?: boolean;
}

function isHttpUrl(href: string): boolean {
  const lower = href.toLowerCase();
  return lower.startsWith("https://") || lower.startsWith("http://");
}

function hasScheme(href: string): boolean {
  const colon = href.indexOf(":");
  if (colon <= 0) return false;
  for (let i = 0; i < colon; i++) {
    const ch = href.charCodeAt(i);
    const isAlpha = (ch >= 65 && ch <= 90) || (ch >= 97 && ch <= 122);
    const isDigit = ch >= 48 && ch <= 57;
    const isExtra = ch === 43 || ch === 45 || ch === 46; // + - .
    if (i === 0 ? !isAlpha : !(isAlpha || isDigit || isExtra)) return false;
  }
  return true;
}

function resolveMarkdownHref(rawHref: string, source?: LayoutSource): string | null {
  const href = rawHref.trim();
  if (!href) return null;
  if (isHttpUrl(href)) return href;
  // Disallow non-http schemes (javascript:, data:, mailto:, etc.) and protocol-relative URLs.
  if (hasScheme(href) || href.startsWith("//")) return null;
  if (!source?.repo) return null;

  let cleanPath = href;
  if (cleanPath.startsWith("./")) cleanPath = cleanPath.slice(2);
  else if (cleanPath.startsWith("/")) cleanPath = cleanPath.slice(1);
  const [pathOnly] = cleanPath.split("#");
  const ref = source.ref || "main";
  const viewKind = pathOnly === "" || pathOnly.endsWith("/") ? "tree" : "blob";
  const suffix = cleanPath ? `/${cleanPath}` : "";
  return `https://github.com/${source.repo}/${viewKind}/${ref}${suffix}`;
}

/**
 * Finds the closing `]` of a markdown bracketed label starting at `openBracketIdx`,
 * skipping `]` inside paired inline backticks `` `...` `` in strictly O(n) time.
 */
function findClosingBracket(input: string, openBracketIdx: number): number {
  let i = openBracketIdx + 1;
  while (i < input.length) {
    const ch = input[i];
    if (ch === "`") {
      const closeTick = input.indexOf("`", i + 1);
      if (closeTick === -1) return -1;
      i = closeTick + 1;
      continue;
    }
    if (ch === "]") {
      return i;
    }
    i++;
  }
  return -1;
}

function isWordOrStar(ch: string | undefined): boolean {
  if (!ch) return false;
  const c = ch.charCodeAt(0);
  return (
    ch === "*" ||
    ch === "_" ||
    (c >= 48 && c <= 57) ||
    (c >= 65 && c <= 90) ||
    (c >= 97 && c <= 122)
  );
}

/**
 * Preprocesses ingested `status_note` quirks in strictly O(n) linear scans:
 * 1. Appends missing closing `)` on trailing `[label](href` at end of string.
 * 2. Collapses `[label][ref]` reference-style links to `label`.
 */
function normalizeMarkdownLinks(input: string): string {
  let out = "";
  let i = 0;
  while (i < input.length) {
    if (input[i] !== "[") {
      out += input[i++];
      continue;
    }
    const closeBracket = findClosingBracket(input, i);
    if (closeBracket === -1 || closeBracket === i + 1) {
      out += input[i++];
      continue;
    }
    const label = input.slice(i + 1, closeBracket);
    const next = input[closeBracket + 1];
    if (next === "[") {
      const closeRef = input.indexOf("]", closeBracket + 2);
      if (closeRef > closeBracket + 2) {
        out += label;
        i = closeRef + 1;
        continue;
      }
    } else if (next === "(") {
      let j = closeBracket + 2;
      let hasWhitespace = false;
      while (j < input.length && input[j] !== ")") {
        if (/\s/.test(input[j])) {
          hasWhitespace = true;
          break;
        }
        j++;
      }
      if (!hasWhitespace && j === input.length && j > closeBracket + 2) {
        out += `${input.slice(i, j)})`;
        i = j;
        continue;
      }
    }
    out += input[i++];
  }
  return out;
}

interface ParsedToken {
  end: number;
  node: ReactNode;
}

function tryParseAt(
  input: string,
  pos: number,
  source: LayoutSource | undefined,
  allowLinks: boolean,
  key: string,
): ParsedToken | null {
  const ch = input[pos];

  // 1. `[label](href)`
  if (ch === "[") {
    const closeBracket = findClosingBracket(input, pos);
    if (closeBracket > pos + 1 && input[closeBracket + 1] === "(") {
      const closeParen = input.indexOf(")", closeBracket + 2);
      if (closeParen > closeBracket + 2) {
        const hrefSlice = input.slice(closeBracket + 2, closeParen);
        if (!/\s/.test(hrefSlice)) {
          const linkLabel = input.slice(pos + 1, closeBracket);
          const resolvedHref = allowLinks ? resolveMarkdownHref(hrefSlice, source) : null;
          const labelHasBackticks = linkLabel.includes("`");
          const innerNodes = renderTokens(linkLabel, source, false, `${key}-l`);
          if (resolvedHref) {
            return {
              end: closeParen + 1,
              node: (
                <a
                  key={key}
                  href={resolvedHref}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-cyan underline decoration-cyan-dim/60 underline-offset-2 hover:decoration-cyan"
                >
                  {innerNodes}
                </a>
              ),
            };
          }
          if (labelHasBackticks) {
            return { end: closeParen + 1, node: <span key={key}>{innerNodes}</span> };
          }
          return {
            end: closeParen + 1,
            node: (
              <code
                key={key}
                className="rounded-[2px] border border-border bg-night px-1 py-0.5 font-mono text-[0.9em] text-cyan"
              >
                {linkLabel}
              </code>
            ),
          };
        }
      }
    }
    return null;
  }

  // 2. `` `code` ``
  if (ch === "`") {
    const closeTick = input.indexOf("`", pos + 1);
    if (closeTick > pos + 1) {
      return {
        end: closeTick + 1,
        node: (
          <code
            key={key}
            className="rounded-[2px] border border-border bg-night px-1 py-0.5 font-mono text-[0.9em] text-cyan"
          >
            {input.slice(pos + 1, closeTick)}
          </code>
        ),
      };
    }
    return null;
  }

  // 3. `**bold**`
  if (ch === "*" && input[pos + 1] === "*") {
    const closeBold = input.indexOf("**", pos + 2);
    if (closeBold > pos + 2) {
      const boldText = input.slice(pos + 2, closeBold);
      return {
        end: closeBold + 2,
        node: (
          <strong key={key} className="font-semibold text-fog">
            {renderTokens(boldText, source, allowLinks, `${key}-b`)}
          </strong>
        ),
      };
    }
    return null;
  }

  // 4. `*italic*` (bounded away from words and `**`)
  if (ch === "*" && input[pos + 1] !== "*" && !isWordOrStar(input[pos - 1])) {
    const firstInner = input[pos + 1];
    if (firstInner && !/\s/.test(firstInner)) {
      let searchFrom = pos + 2;
      while (searchFrom <= input.length) {
        const closeStar = input.indexOf("*", searchFrom);
        if (closeStar === -1) break;
        if (input[closeStar + 1] === "*") {
          searchFrom = closeStar + 2;
          continue;
        }
        if (!/\s/.test(input[closeStar - 1]) && !isWordOrStar(input[closeStar + 1])) {
          const italicText = input.slice(pos + 1, closeStar);
          return {
            end: closeStar + 1,
            node: (
              <em key={key} className="italic text-fog">
                {renderTokens(italicText, source, allowLinks, `${key}-i`)}
              </em>
            ),
          };
        }
        searchFrom = closeStar + 1;
      }
    }
  }

  return null;
}

function renderTokens(
  input: string,
  source: LayoutSource | undefined,
  allowLinks: boolean,
  keyPrefix: string,
): ReactNode[] {
  const nodes: ReactNode[] = [];
  let plainStart = 0;
  let pos = 0;
  let seq = 0;

  while (pos < input.length) {
    const ch = input[pos];
    if (ch === "[" || ch === "`" || ch === "*") {
      const parsed = tryParseAt(input, pos, source, allowLinks, `${keyPrefix}-${seq}`);
      if (parsed) {
        if (pos > plainStart) {
          nodes.push(input.slice(plainStart, pos));
        }
        nodes.push(parsed.node);
        seq++;
        pos = parsed.end;
        plainStart = pos;
        continue;
      }
    }
    pos++;
  }

  if (plainStart < input.length) {
    nodes.push(input.slice(plainStart));
  }
  return nodes;
}

/**
 * Scrubs em-dashes via `cleanCopy` and safely parses inline markdown
 * (`` `code` ``, `[label](href)` including ingested notes missing a trailing `)`,
 * `**bold**`, and `*italic*`) into React elements without `dangerouslySetInnerHTML`.
 */
export function renderInlineMarkdown(
  text: string | undefined,
  source?: LayoutSource,
  options?: InlineMarkdownOptions,
): ReactNode {
  if (!text) return null;
  const cleaned = normalizeMarkdownLinks(cleanCopy(text));
  const allowLinks = options?.allowLinks ?? true;
  const nodes = renderTokens(cleaned, source, allowLinks, "md");
  if (nodes.length === 0) return "";
  if (nodes.length === 1 && typeof nodes[0] === "string") return nodes[0];
  return nodes;
}
