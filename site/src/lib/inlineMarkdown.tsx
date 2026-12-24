import type { ReactNode } from "react";
import type { LayoutSource } from "@/data/types";
import { cleanCopy } from "./utils";

export interface InlineMarkdownOptions {
  /** Whether `[label](href)` tokens may emit `<a>` elements (set false inside outer `<a>` cards). */
  allowLinks?: boolean;
}

const TOKEN_RE =
  /\[((?:`[^`]+`|[^\]])+)\]\(([^)\s]+)\)|`([^`]+)`|\*\*([^*]+(?:\*(?!\*)[^*]+)*)\*\*|(?<![*\w])\*(\S(?:[^*]*?\S)?)\*(?![*\w])/g;

function resolveMarkdownHref(rawHref: string, source?: LayoutSource): string | null {
  const href = rawHref.trim();
  if (!href) return null;
  if (/^https?:\/\//i.test(href)) return href;
  // Disallow non-http schemes (javascript:, data:, mailto:, etc.) and protocol-relative URLs.
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(href) || href.startsWith("//")) return null;
  if (!source?.repo) return null;

  const cleanPath = href.replace(/^\.?\//, "");
  const [pathOnly] = cleanPath.split("#");
  const ref = source.ref || "main";
  const viewKind = pathOnly === "" || pathOnly.endsWith("/") ? "tree" : "blob";
  const suffix = cleanPath ? `/${cleanPath}` : "";
  return `https://github.com/${source.repo}/${viewKind}/${ref}${suffix}`;
}

function renderTokens(
  input: string,
  source: LayoutSource | undefined,
  allowLinks: boolean,
  keyPrefix: string,
): ReactNode[] {
  const nodes: ReactNode[] = [];
  let lastIdx = 0;
  let seq = 0;

  for (const match of input.matchAll(TOKEN_RE)) {
    const idx = match.index ?? 0;
    if (idx > lastIdx) {
      nodes.push(input.slice(lastIdx, idx));
    }

    const [full, linkLabel, linkHref, codeText, boldText, italicText] = match;
    const key = `${keyPrefix}-${seq++}`;

    if (linkLabel !== undefined && linkHref !== undefined) {
      const resolvedHref = allowLinks ? resolveMarkdownHref(linkHref, source) : null;
      const labelHasBackticks = linkLabel.includes("`");
      const innerNodes = renderTokens(linkLabel, source, false, `${key}-l`);
      if (resolvedHref) {
        nodes.push(
          <a
            key={key}
            href={resolvedHref}
            target="_blank"
            rel="noopener noreferrer"
            className="text-cyan underline decoration-cyan-dim/60 underline-offset-2 hover:decoration-cyan"
          >
            {innerNodes}
          </a>,
        );
      } else if (labelHasBackticks) {
        nodes.push(<span key={key}>{innerNodes}</span>);
      } else {
        nodes.push(
          <code
            key={key}
            className="rounded-[2px] border border-border bg-night px-1 py-0.5 font-mono text-[0.9em] text-cyan"
          >
            {linkLabel}
          </code>,
        );
      }
    } else if (codeText !== undefined) {
      nodes.push(
        <code
          key={key}
          className="rounded-[2px] border border-border bg-night px-1 py-0.5 font-mono text-[0.9em] text-cyan"
        >
          {codeText}
        </code>,
      );
    } else if (boldText !== undefined) {
      nodes.push(
        <strong key={key} className="font-semibold text-fog">
          {renderTokens(boldText, source, allowLinks, `${key}-b`)}
        </strong>,
      );
    } else if (italicText !== undefined) {
      nodes.push(
        <em key={key} className="italic text-fog">
          {renderTokens(italicText, source, allowLinks, `${key}-i`)}
        </em>,
      );
    } else {
      nodes.push(full);
    }

    lastIdx = idx + full.length;
  }

  if (lastIdx < input.length) {
    nodes.push(input.slice(lastIdx));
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
  const cleaned = cleanCopy(text)
    // Repair ingested parenthesized status_note links missing their closing `)` at EOL.
    .replace(/\[(?:`[^`]+`|[^\]])+\]\([^)\s]+$/g, (m) => `${m})`)
    // Collapse `[label][ref-id]` reference-style markdown links to `label`.
    .replace(/\[([^\]]+)\]\[[^\]]+\]/g, "$1");

  TOKEN_RE.lastIndex = 0;
  if (!TOKEN_RE.test(cleaned)) {
    return cleaned;
  }
  TOKEN_RE.lastIndex = 0;
  const allowLinks = options?.allowLinks ?? true;
  return renderTokens(cleaned, source, allowLinks, "md");
}
