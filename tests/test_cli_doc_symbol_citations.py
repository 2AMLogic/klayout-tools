"""``<module>.py``'s ``<symbol>`` citations in ``docs/cli/*.md`` must name a
module that defines the symbol (issue #8575).

Refactor splits (``gen.py`` -> ``gen_layer_*.py``, ``sim.py`` ->
``sim_remote.py``, ``pdk.py`` -> ``pdk_cells.py``, ...) left citations
pointing at a module that no longer holds the symbol, sending a reader to a
file where it does not exist. ``tests/test_cli_doc_pointers_packaged.py``
guards page pointers and wheel packaging, not source-symbol citations; this
test closes that gap.
"""

import re
from collections import defaultdict
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_SOURCE_ROOTS = ("src", "examples")

# `` `<module>.py`'s `<symbol>` `` / `` `<symbol>()` ``: an identifier module,
# an identifier symbol with an optional ``()``, closing backticks. Whitespace
# or at most one newline (a line-wrapped citation) may sit between ``'s`` and
# the symbol. Deliberately does not match `` `test_gen.py`'s `klt gen
# <generator>` `` (gen-compose.md), `` `place_and_route.py`'s
# `estimate_parasitics -placement` `` (sta.md, a Tcl command) or a dotted
# `` `module.symbol` `` -- those are not Python-symbol citations.
_CITATION = re.compile(
    r"`([A-Za-z_]\w*)\.py`'s[ \t]*\n?[ \t]*`([A-Za-z_]\w*)(?:\(\))?`"
)


def _definition(symbol: str) -> re.Pattern[str]:
    # Top-level ``def``/``class``/assignment only (``^`` under MULTILINE): a
    # nested or imported name is not where the symbol is defined.
    sym = re.escape(symbol)
    return re.compile(
        rf"^(?:async\s+)?(?:def|class)\s+{sym}\b|^{sym}\b\s*(?::[^=\n]+)?=",
        re.MULTILINE,
    )


def _module_index() -> dict[str, list[Path]]:
    # Several files may share a basename (``src/klayout_tools/extract.py`` and
    # ``src/klayout_tools/cli/parsers/extract.py``); a citation passes if any
    # of them defines the symbol.
    index: dict[str, list[Path]] = defaultdict(list)
    for root in _SOURCE_ROOTS:
        for path in sorted((_ROOT / root).rglob("*.py")):
            index[path.stem].append(path)
    return index


# Citations an open PR already repoints, as (doc, module stem, symbol). Keyed
# narrowly so an entry matches nothing once that PR merges -- drop it then.
_FIXED_BY_OPEN_PR = {
    # PR #8563 (closes #8545) repoints this at ``economy_rows.py``'s
    # ``row_utilization``; economy.md is out of scope for issue #8575.
    ("economy.md", "economy", "_row_utilization"),
}


def _citations(page: Path) -> list[tuple[int, str, str]]:
    text = page.read_text(encoding="utf-8")
    return [
        (text.count("\n", 0, match.start()) + 1, match.group(1), match.group(2))
        for match in _CITATION.finditer(text)
    ]


def test_cli_doc_symbol_citations_name_the_defining_module():
    index = _module_index()
    pages = sorted((_ROOT / "docs" / "cli").glob("*.md"))
    assert pages, "expected shipped docs/cli pages to exist"
    stale = []
    found = 0
    for page in pages:
        for line, module, symbol in _citations(page):
            found += 1
            if (page.name, module, symbol) in _FIXED_BY_OPEN_PR:
                continue
            candidates = index.get(module, [])
            if not candidates:
                why = f"no {module}.py under {' or '.join(_SOURCE_ROOTS)}/"
            elif not any(
                _definition(symbol).search(path.read_text(encoding="utf-8"))
                for path in candidates
            ):
                why = "defined in none of: " + ", ".join(map(str, candidates))
            else:
                continue
            stale.append(f"  {page.name}:{line}: `{module}.py`'s `{symbol}` -- {why}")
    # Guards the pattern itself: a regex regression must not pass vacuously.
    assert found, (
        "expected docs/cli pages to cite at least one `<module>.py`'s `<symbol>`"
    )
    assert not stale, (
        "docs/cli citations name a module that does not define the symbol; "
        "cite the module that defines it instead:\n" + "\n".join(stale)
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "`extract.py`'s `PARASITIC_MODEL_SCOPE`",
            ("extract", "PARASITIC_MODEL_SCOPE"),
        ),
        (
            "`extract.py`'s `_resolve_black_box_regions()`",
            ("extract", "_resolve_black_box_regions"),
        ),
        (
            "(`gen_layer_params.py`'s\n`_PDK_GATE_BOTTOM_ENDCAP_UM` gained",
            ("gen_layer_params", "_PDK_GATE_BOTTOM_ENDCAP_UM"),
        ),
        ("`test_gen.py`'s `klt gen <generator>`", None),
        ("`place_and_route.py`'s `estimate_parasitics -placement`", None),
        ("`pdk.py`'s `list_cell_libraries.lef_files`", None),
    ],
)
def test_citation_pattern_matches_only_symbol_citations(text, expected):
    match = _CITATION.search(text)
    assert (match.groups() if match else None) == expected
