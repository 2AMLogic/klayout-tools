// @vitest-environment jsdom
/**
 * Regression tests for the `href` sanitizer in `inlineMarkdown.tsx` — the
 * module's only XSS control (issue #11071).
 *
 * `renderInlineMarkdown` renders *ingested third-party* block metadata
 * (`layout.description`, `spec_summary.status_note`, every `spec_summary.rows[]`
 * cell, `schematic.provenance`) into React elements, so a `[label](href)` token
 * carrying a hostile scheme would be a stored-XSS path from an upstream block
 * repo into klayout-tools.org. The sanitizer is correct today; these tests pin
 * its invariant so a future edit to `isHttpUrl()`, `hasScheme()`, the `//`
 * protocol-relative guard, or the order of the checks in `resolveMarkdownHref()`
 * cannot silently reopen it.
 *
 * The invariant is asserted directly rather than case by case: every emitted
 * `href` is either the input, when it already starts with `http(s)://`
 * (case-insensitively), or a string built with a literal `https://github.com/`
 * prefix — so an attacker-controlled scheme has no route to the attribute.
 *
 * Why there is both a "no anchor" and an "every href is http(s)" assertion, and
 * why every row runs with and without a `source`:
 *  - Without a `source`, every non-http href is dropped by the bare
 *    `!source?.repo` fallback, so that case alone proves nothing about
 *    `hasScheme()` or the `//` guard.
 *  - With a `source`, a hostile href is dropped only by `hasScheme()` (schemes)
 *    or the `//` guard (protocol-relative). Remove either and the href is
 *    *prefixed* into a wrong but harmless GitHub URL — which still satisfies
 *    `^https?://`, so only the "no anchor" assertion catches it.
 *  - Leading whitespace never reaches the sanitizer: the parser only links a
 *    href with no `\s`, so those rows are dropped one step earlier. Leading C0
 *    controls (which browsers strip before scheme detection) do reach it, and
 *    with a `source` are legitimately prefixed.
 *
 * Uses `@testing-library/react` with the per-file `jsdom` environment (matching
 * `LayoutCard.test.tsx`); the other `lib/` suites are node-environment
 * pure-logic tests.
 */
import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render } from "@testing-library/react";
import { renderInlineMarkdown } from "./inlineMarkdown";
import type { LayoutSource } from "@/data/types";

afterEach(cleanup);

const SOURCE: LayoutSource = {
  repo: "2AMLogic/example-block",
  ref: "0123456789abcdef0123456789abcdef01234567",
  path: "layout/top.gds",
};

const SOURCES: [label: string, source: LayoutSource | undefined][] = [
  ["no source", undefined],
  ["a source", SOURCE],
];

const LINK_MODES: [label: string, allowLinks: boolean][] = [
  ["allowLinks: true", true],
  ["allowLinks: false", false],
];

/** The only protocol an emitted `href` may carry; `HTTPS://` is passed through verbatim. */
const HTTP_URL = /^https?:\/\//i;

/** Non-http schemes and protocol-relative URLs, each as it would be ingested. */
const HOSTILE_HREFS = [
  "javascript:alert(1)",
  "JaVaScRiPt:alert(1)",
  "data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==",
  "vbscript:msgbox(1)",
  "mailto:a@b.example",
  "ftp://x.example",
  "//evil.example.com",
];

/** Leading whitespace (including the NBSP / BOM forms a hand-rolled check might miss). */
const WHITESPACE_PREFIXES = [" ", "\t", "\u00a0", "\ufeff"];

/** Leading C0 controls: `trim()` keeps them, and browsers strip them before scheme detection. */
const CONTROL_PREFIXES = ["\u0001", "\u0000"];

/** Ways a `[label](href)` token can be nested; links are rendered inside both emphasis forms. */
const WRAPPERS: [label: string, wrap: (token: string) => string][] = [
  ["unwrapped", (token) => token],
  ["wrapped in **bold**", (token) => `**${token}**`],
  ["wrapped in *italic*", (token) => `*${token}*`],
];

/** hrefs that must resolve to an anchor, so the "every href" assertions are never vacuous. */
const LEGIT_HREFS = [
  "https://x.example/spec",
  "HTTPS://x.example/spec",
  "http://x.example/spec",
  "docs/spec.md",
  "/docs/spec.md",
  "./docs/spec.md",
];

function prefixed(prefixes: string[], hrefs: string[]): string[] {
  return prefixes.flatMap((prefix) => hrefs.map((href) => `${prefix}${href}`));
}

const ALWAYS_DROPPED_HREFS = [...HOSTILE_HREFS, ...prefixed(WHITESPACE_PREFIXES, HOSTILE_HREFS)];
const ALL_HREFS = [
  ...ALWAYS_DROPPED_HREFS,
  ...prefixed(CONTROL_PREFIXES, HOSTILE_HREFS),
  ...LEGIT_HREFS,
];

interface EmittedLink {
  input: string;
  href: string | null;
  target: string | null;
  rel: string | null;
}

/** Renders each input and collects every `<a>` the renderer emitted, tagged with its input. */
function collectLinks(
  inputs: string[],
  source: LayoutSource | undefined,
  allowLinks: boolean,
): EmittedLink[] {
  return inputs.flatMap((input) => {
    const { container } = render(<>{renderInlineMarkdown(input, source, { allowLinks })}</>);
    const links = Array.from(container.querySelectorAll("a"), (a) => ({
      input,
      href: a.getAttribute("href"),
      target: a.getAttribute("target"),
      rel: a.getAttribute("rel"),
    }));
    cleanup();
    return links;
  });
}

function renderSingle(text: string, source?: LayoutSource, allowLinks?: boolean): HTMLElement {
  const { container } = render(<>{renderInlineMarkdown(text, source, { allowLinks })}</>);
  return container;
}

describe("renderInlineMarkdown href sanitizer", () => {
  describe.each(SOURCES)("with %s", (_sourceLabel, source) => {
    describe.each(LINK_MODES)("%s", (_modeLabel, allowLinks) => {
      it.each(ALWAYS_DROPPED_HREFS)("%j emits no anchor", (href) => {
        const container = renderSingle(`[x](${href})`, source, allowLinks);
        expect(container.querySelectorAll("a")).toHaveLength(0);
      });

      it.each(WRAPPERS)(
        allowLinks ? "every href from a token %s matches ^https?://" : "a token %s emits no anchor",
        (_wrapperLabel, wrap) => {
          const emitted = collectLinks(
            ALL_HREFS.map((href) => wrap(`[x](${href})`)),
            source,
            allowLinks,
          );
          if (!allowLinks) {
            expect(emitted).toHaveLength(0);
            return;
          }
          const offenders = emitted.filter(
            (link) => typeof link.href !== "string" || !HTTP_URL.test(link.href),
          );
          expect(offenders).toEqual([]);
          expect(emitted.length).toBeGreaterThan(0);
        },
      );
    });
  });

  it.each(SOURCES)("allowLinks: false emits no href= at all (%s)", (_label, source) => {
    const text = ALL_HREFS.map((href) => `[x](${href})`).join(" ");
    const container = renderSingle(text, source, false);
    expect(container.querySelectorAll("[href]")).toHaveLength(0);
    expect(container.innerHTML).not.toContain("href=");
  });

  it("gives every emitted link target=_blank with rel=noopener noreferrer", () => {
    const emitted = collectLinks(
      ["[a](https://x.example) **[b](docs/spec.md)** *[c](HTTPS://x.example)*"],
      SOURCE,
      true,
    );
    expect(emitted).toHaveLength(3);
    for (const link of emitted) {
      expect(link.target).toBe("_blank");
      expect(link.rel).toBe("noopener noreferrer");
    }
  });

  describe("positive controls", () => {
    it("links an https href verbatim, without a source", () => {
      const container = renderSingle("[spec](https://x.example/spec)");
      expect(container.querySelectorAll("a")).toHaveLength(1);
      expect(container.querySelector("a")).toHaveAttribute("href", "https://x.example/spec");
    });

    it("passes an HTTPS:// href through unchanged (why the protocol check is case-insensitive)", () => {
      const container = renderSingle("[spec](HTTPS://x.example/spec)");
      expect(container.querySelector("a")).toHaveAttribute("href", "HTTPS://x.example/spec");
    });

    it("resolves a repo-relative href against the source", () => {
      const container = renderSingle("[spec](docs/spec.md)", SOURCE);
      expect(container.querySelector("a")).toHaveAttribute(
        "href",
        `https://github.com/${SOURCE.repo}/blob/${SOURCE.ref}/docs/spec.md`,
      );
    });

    it("drops a repo-relative href when there is no source to resolve it against", () => {
      const container = renderSingle("[spec](docs/spec.md)");
      expect(container.querySelectorAll("a")).toHaveLength(0);
    });

    it.each(WRAPPERS)("still emits an anchor for an https href %s", (_label, wrap) => {
      const container = renderSingle(wrap("[spec](https://x.example/spec)"), SOURCE);
      const link = container.querySelector("a");
      expect(link).toHaveAttribute("href", "https://x.example/spec");
    });

    it("renders **bold** as <strong> and *italic* as <em>", () => {
      const container = renderSingle("a **bold** b *italic* c");
      expect(container.querySelector("strong")).toHaveTextContent("bold");
      expect(container.querySelector("em")).toHaveTextContent("italic");
    });
  });
});
