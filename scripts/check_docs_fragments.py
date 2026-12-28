#!/usr/bin/env python3
"""Docs cross-reference fragment gate (issue #8629).

A relative Markdown link such as ``[x](cli/sim.md#whole-run-batch-summary)``
that names a fragment nobody defines renders normally on GitHub and simply does
not scroll -- the failure is invisible to a reader who does not already know
where they should have landed, and to every other CI gate. Heading slugs are
derived from heading text, so a reworded heading (or an appended ``(issue
#N)``) silently breaks every link to it; explicit ``<a id="...">`` anchors
break when someone tidies them away. This gate resolves the fragment at PR
time.

For every relative inline link under the scanned directory that carries a
``#fragment`` and points at a Markdown file (``#frag`` for the same file,
``other.md#frag``, ``../x/other.md#frag`` including targets outside the scanned
directory) it checks that the target file exists and that the fragment is one
of:

* a heading slug, computed the way GitHub does -- the heading's rendered text
  with inline-code text kept literally (so ``<run_id>`` and ``_LV`` inside
  backticks survive), tags / links / emphasis stripped elsewhere, lowercased,
  everything but Unicode letters / marks / digits / ``_`` / ``-`` / space
  removed, spaces turned into ``-``, and a repeated heading suffixed ``-1``,
  ``-2``, ...; or
* an explicit ``<a id="...">`` / ``<a name="...">`` anchor (single or double
  quoted).

Links, headings and anchors inside fenced code blocks, inline code spans and
HTML comments are ignored (they are not rendered as such). External URLs
(``http:``, ``mailto:``, ...), non-``.md`` targets (``code.py#L10``) and links
without a fragment are out of scope: the check stays offline and
deterministic. A link label may wrap across lines; the reported line is the one
carrying the ``](target)`` part.

Not checked (none occur under ``docs/``): reference-style definitions
(``[ref]: path.md#frag``), setext (underlined) headings, and headings inside
block quotes. Non-UTF-8 bytes are replaced rather than reported -- this gate
reads text only to find links and anchors.

Pure stdlib; reads only the scanned directory and the files it links to.

Usage::

    python scripts/check_docs_fragments.py            # check docs/
    python scripts/check_docs_fragments.py --dir DIR  # check another directory

Exit codes: 0 clean, 1 at least one broken link (each is named on stderr as
``file:line``, the link target and the reason), 2 the directory could not be
read.
"""

from __future__ import annotations

import argparse
import html
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIR = REPO_ROOT / "docs"

EXIT_OK = 0
EXIT_VIOLATIONS = 1
EXIT_ERROR = 2

REASON_MISSING_FILE = "missing target file"
REASON_MISSING_FRAGMENT = "unresolved fragment"

# Stands in for every character of a masked region. Not whitespace, so a
# heading whose last word is a code span still ends where the line ends, and
# it can never form `](`, `<a id=` or a leading `#`.
_MASK = "\x00"

_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
# CommonMark: an opening run of N backticks closes at the next run of exactly N;
# a code span never crosses a blank line (a lone backtick must not swallow the
# paragraphs after it). `\`` is a literal backtick, not an opener.
_CODE_SPAN_RE = re.compile(r"(?<![`\\])(`+)(?!`)((?:[^\n]|\n(?!\s*\n))+?)(?<!`)\1(?!`)")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_ATX_HEADING_RE = re.compile(
    r"^ {0,3}#{1,6}(?:[ \t]+(?P<text>.*?))?(?:[ \t]+#+)?[ \t]*$"
)
_ANCHOR_RE = re.compile(
    r"""<a\s[^>]*?(?<![\w-])(?:id|name)\s*=\s*(?:"([^"]*)"|'([^']*)')""",
    re.IGNORECASE,
)
_LINK_TARGET_RE = re.compile(r"\]\(\s*(?:<([^>]*)>|([^)\s]*))")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")

_HTML_TAG_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>|<!--.*?-->")
_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK_LABEL_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_UNDERSCORE_EMPHASIS_RE = re.compile(r"(?<!\w)(_{1,3})(?=\S)(.+?)(?<=\S)\1(?!\w)")
_BACKSLASH_ESCAPE_RE = re.compile(r"\\([!-/:-@\[-`{-~])")


@dataclass(frozen=True)
class Doc:
    """What a Markdown file offers to links (``anchors``) and asks of others."""

    anchors: frozenset[str]
    links: tuple[tuple[int, str], ...]  # (1-based line, raw target containing '#')


@dataclass(frozen=True)
class Violation:
    source: Path
    line: int
    target: str
    reason: str


@dataclass(frozen=True)
class Report:
    violations: list[Violation]
    files: int
    links: int


# --- masking -----------------------------------------------------------------


def _blank_fences(lines: list[str]) -> list[str]:
    """``lines`` with every fenced code block (fences included) emptied."""
    out: list[str] = []
    fence: tuple[str, int] | None = None
    for line in lines:
        match = _FENCE_RE.match(line)
        if fence is None:
            opens = match is not None and not (
                match.group(1)[0] == "`" and "`" in match.group(2)
            )
            if opens:
                assert match is not None
                fence = (match.group(1)[0], len(match.group(1)))
            out.append("" if opens else line)
            continue
        out.append("")
        if (
            match is not None
            and match.group(1)[0] == fence[0]
            and len(match.group(1)) >= fence[1]
            and not match.group(2).strip()
        ):
            fence = None
    return out


def _mask(match: re.Match[str]) -> str:
    return re.sub(r"[^\n]", _MASK, match.group(0))


def mask_text(text: str) -> tuple[list[str], list[str]]:
    """``(prose_lines, masked_lines)`` for ``text``.

    Both have one entry per source line. ``prose_lines`` only empties fenced
    code blocks; ``masked_lines`` additionally replaces inline code spans and
    HTML comments with same-length ``_MASK`` runs, so a column in one is the
    same column in the other.
    """
    prose = _blank_fences(text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    body = _COMMENT_RE.sub(_mask, _CODE_SPAN_RE.sub(_mask, "\n".join(prose)))
    return prose, body.split("\n")


# --- heading slugs -----------------------------------------------------------


def _split_code_spans(text: str) -> list[tuple[str, bool]]:
    """``text`` as ``(segment, is_code)`` pieces, code content already unwrapped."""
    pieces: list[tuple[str, bool]] = []
    pos = 0
    for match in _CODE_SPAN_RE.finditer(text):
        pieces.append((text[pos : match.start()], False))
        code = match.group(2).replace("\n", " ")
        if code.startswith(" ") and code.endswith(" ") and code.strip():
            code = code[1:-1]
        pieces.append((code, True))
        pos = match.end()
    pieces.append((text[pos:], False))
    return pieces


def _render_prose(segment: str) -> str:
    """Text a browser shows for a non-code heading fragment."""
    segment = _HTML_TAG_RE.sub("", segment)
    segment = _IMAGE_RE.sub("", segment)
    segment = _LINK_LABEL_RE.sub(r"\1", segment)
    segment = _UNDERSCORE_EMPHASIS_RE.sub(r"\2", segment)
    segment = _BACKSLASH_ESCAPE_RE.sub(r"\1", segment)
    return html.unescape(segment)


def _keeps_in_slug(char: str) -> bool:
    """GitHub removes everything but ``\\p{Word}``, ``-`` and the space."""
    category = unicodedata.category(char)
    return char in " -" or category[0] in "LM" or category in ("Nd", "Nl", "Pc")


def slugify(heading: str) -> str:
    """The anchor GitHub generates for the heading text ``heading``."""
    text = "".join(
        segment if is_code else _render_prose(segment)
        for segment, is_code in _split_code_spans(heading.strip())
    )
    return "".join(ch for ch in text.lower() if _keeps_in_slug(ch)).replace(" ", "-")


def heading_slugs(prose: list[str], masked: list[str]) -> list[str]:
    """Slug of every ATX heading, repeated headings suffixed ``-1``, ``-2``..."""
    seen: dict[str, int] = {}
    slugs: list[str] = []
    for raw, structure in zip(prose, masked, strict=True):
        match = _ATX_HEADING_RE.match(structure)
        if match is None or match.group("text") is None:
            continue
        base = slugify(raw[match.start("text") : match.end("text")])
        if not base:
            continue
        count = seen.get(base, 0)
        seen[base] = count + 1
        slugs.append(base if count == 0 else f"{base}-{count}")
    return slugs


# --- parsing and resolving ---------------------------------------------------


def parse_markdown(text: str) -> Doc:
    prose, masked = mask_text(text)
    anchors = set(heading_slugs(prose, masked))
    anchors.update(
        double or single for double, single in _ANCHOR_RE.findall("\n".join(masked))
    )
    links = tuple(
        (number, target)
        for number, line in enumerate(masked, start=1)
        for double, single in _LINK_TARGET_RE.findall(line)
        for target in (double or single,)
        if "#" in target
    )
    return Doc(frozenset(anchors), links)


def parse_target(raw: str) -> tuple[str, str] | None:
    """``(relative_path, fragment)`` of a checkable link, else ``None``.

    ``relative_path`` is empty for a same-file ``#fragment``. External URLs,
    non-``.md`` targets and links with an empty fragment are not checkable.
    """
    if _SCHEME_RE.match(raw) or raw.startswith("//"):
        return None
    path, _, fragment = raw.partition("#")
    path = unquote(path.partition("?")[0])
    if not fragment or (path and not path.endswith(".md")):
        return None
    return path, unquote(fragment)


def resolve_target(source: Path, relative: str) -> Path:
    """Where ``relative`` points: GitHub resolves a leading ``/`` from the repo root."""
    base = REPO_ROOT if relative.startswith("/") else source.parent
    return (base / relative.lstrip("/")).resolve()


class DocCache:
    """Each Markdown file is parsed once, however many links point at it."""

    def __init__(self) -> None:
        self._docs: dict[Path, Doc | None] = {}

    def get(self, path: Path) -> Doc | None:
        """The parsed file, or ``None`` when ``path`` is not a file."""
        if path not in self._docs:
            self._docs[path] = (
                parse_markdown(path.read_text(encoding="utf-8-sig", errors="replace"))
                if path.is_file()
                else None
            )
        return self._docs[path]


def _display(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def check_file(path: Path, cache: DocCache) -> tuple[list[Violation], int]:
    """Broken fragment links in ``path`` and how many links were checked."""
    doc = cache.get(path)
    assert doc is not None
    violations: list[Violation] = []
    checked = 0
    for line, raw in doc.links:
        parsed = parse_target(raw)
        if parsed is None:
            continue
        checked += 1
        relative, fragment = parsed
        target = cache.get(resolve_target(path, relative) if relative else path)
        if target is None:
            violations.append(Violation(path, line, raw, REASON_MISSING_FILE))
        elif fragment not in target.anchors:
            violations.append(Violation(path, line, raw, REASON_MISSING_FRAGMENT))
    return violations, checked


def markdown_paths(directory: Path) -> list[Path]:
    return sorted(p.resolve() for p in directory.rglob("*.md") if p.is_file())


def check_directory(directory: Path) -> Report:
    """Check every Markdown file under ``directory``; violations sorted."""
    cache = DocCache()
    paths = markdown_paths(directory)
    violations: list[Violation] = []
    links = 0
    for path in paths:
        found, checked = check_file(path, cache)
        violations.extend(found)
        links += checked
    violations.sort(key=lambda v: (_display(v.source), v.line, v.target))
    return Report(violations, len(paths), links)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--dir",
        type=Path,
        default=DEFAULT_DIR,
        help="directory of Markdown files to check (default: the repo's docs/)",
    )
    args = parser.parse_args(argv)
    if not args.dir.is_dir():
        print(f"error: docs directory not found: {args.dir}", file=sys.stderr)
        return EXIT_ERROR
    try:
        report = check_directory(args.dir)
    except OSError as exc:
        print(f"error: cannot read docs: {exc}", file=sys.stderr)
        return EXIT_ERROR
    for v in report.violations:
        print(f"{_display(v.source)}:{v.line}: {v.target}: {v.reason}", file=sys.stderr)
    if report.violations:
        print(
            f"{len(report.violations)} broken cross-reference fragment link(s): "
            "fix the link, or pin the target with an explicit "
            '<a id="..."></a> anchor',
            file=sys.stderr,
        )
        return EXIT_VIOLATIONS
    print(
        f"ok: {report.links} cross-reference fragment link(s) in "
        f"{report.files} Markdown file(s) checked"
    )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
