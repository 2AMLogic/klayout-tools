"""The runset's text layers and the layout's labels, for the ``klayout-runset``
LVS engine's zero-layout-pin disclosure (issue #9438).

Split into its own module because :mod:`klayout_tools.lvs_runset_ports` sits
near its file-size ratchet ceiling (500 lines), the same way that module was
split out of :mod:`klayout_tools.lvs_runset` (issue #6903). The trigger --
the compared top pair's pin counts -- is
:func:`klayout_tools.lvs_runset_findings.top_pin_coverage` (beside
``_pair_counts``); the disclosure is folded into the verdict by
:func:`klayout_tools.lvs_runset_ports.augment_verdict`.

The runset engine lets the PDK runset name nets from *its* text layers --
``<name> = labels(<layer>, <datatype>)`` in the deck and its ``# %include``
closure -- while the curated decks read port labels from another purpose of
the same conductor (IHP: the runsets read ``Metal1.text`` 8/25, the
``sg13cmos5l`` deck reads ``Metal1.pin`` 8/2). A stream drawn to the curated
convention extracts with no named net and no pin, and the runset's
strict-port mode then fails an otherwise-correct compare with one
``port.name_mismatch`` per port (or, on a pair that fails elsewhere, says
nothing beyond ``pin.unmatched`` warnings). The report used to show only
``counts.pins.layout == 0``; :func:`layout_pin_disclosure` names the cause in
the existing ``warnings`` channel. Everything here is best-effort and
static, read from files: a deck that declares no ``labels(...)`` it can
find, a layer map it cannot parse, and a stream it cannot open each degrade
the wording, never the verdict.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from typing import Any

from ._c_stdout import read_layout

#: A text-layer declaration in a KLayout LVS/DRC deck: an optional Ruby
#: assignment name, then ``labels(l, d)`` / ``input_labels(l, d)`` with the
#: blanks sky130 writes around the comma. ``get_polygons(8, 2)`` -- a *shape*
#: layer, which never carries text -- deliberately does not match.
_LABEL_LAYER_RE = re.compile(
    r"(?:(?P<name>[A-Za-z_]\w*)\s*=\s*)?\b(?:input_labels|labels)"
    r"\(\s*(\d+)\s*,\s*(\d+)\s*\)"
)

#: Ruby end-of-line comments, so a commented-out ``labels(...)`` is not taken
#: for a live one: ``#`` at the line's start or after a blank, except the
#: ``#{`` interpolation inside a string.
_RUBY_COMMENT_RE = re.compile(r"(?m)^[ \t]*#.*$|(?<=\s)#(?!\{)[^\n]*")

#: ``<name>..</name>`` then ``<source>..</source>``: KLayout's XML layer map,
#: the format the three pinned PDKs ship (IHP, gf180mcu, sky130). Both
#: element orders are accepted; the JSON form is read with :mod:`json`.
_LYP_XML_RE = re.compile(
    r"(?:<name>([^<]*)</name>\s*<source>([^<]*)</source>"
    r"|<source>([^<]*)</source>\s*<name>([^<]*)</name>)"
)

#: How many of the deck's text layers the disclosure spells out before it
#: summarises the rest as a count.
_LISTING_LIMIT = 10
#: Distinct label strings quoted per layout layer.
_TEXT_NAME_SAMPLE = 8
#: Text objects looked at per layer while sampling those strings; the count
#: itself comes from the C++ side.
_TEXT_SCAN_LIMIT = 1000

#: What a pinless layout top means for the port rows, whichever side the
#: cause is on: the runset's strict-port check grades the reference's ports
#: against layout net *names*, so with none named every port is an error
#: once the compare itself is clean, and only a one-sided ``pin.unmatched``
#: warning (#5664) when it is not.
_CONSEQUENCE = (
    "Each reference port is then a port.name_mismatch error when the rest of "
    "the compare is clean, or a pin.unmatched warning when it is not; this "
    "names the cause of those rows and leaves the verdict to the runset "
    "(issue #9438, docs/cli/lvs.md 'Zero layout pins under a runset')"
)


def deck_sources(deck_file: str) -> Iterator[str]:
    """The text of the deck and of each script in its include closure, end of
    line comments removed. An unreadable file is skipped."""
    from .drc_deck_includes import _deck_script_files

    for path in _deck_script_files(deck_file):
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        yield _RUBY_COMMENT_RE.sub("", text)


def runset_label_layers(deck_file: str) -> list[dict[str, Any]]:
    """The text layers the runset's deck reads, in source order across the
    deck and its include closure: ``[{"layer", "datatype", "deck_name"}]``,
    ``deck_name`` the Ruby variable or ``None``. De-duplicated per
    layer/datatype; ``[]`` when the deck is unreadable or declares none."""
    seen: set[tuple[int, int]] = set()
    out: list[dict[str, Any]] = []
    for text in deck_sources(deck_file):
        for match in _LABEL_LAYER_RE.finditer(text):
            key = (int(match.group(2)), int(match.group(3)))
            if key not in seen:
                seen.add(key)
                out.append(
                    {
                        "layer": key[0],
                        "datatype": key[1],
                        "deck_name": match.group("name"),
                    }
                )
    return out


def layout_text_layers(
    layout_path: str, top: str | None
) -> list[dict[str, Any]] | None:
    """Issue #9438: every layer carrying text under ``top`` (every top cell
    when ``top`` names no cell of the stream): ``[{"layer", "datatype",
    "count", "names"}]`` sorted by layer/datatype, ``names`` up to
    :data:`_TEXT_NAME_SAMPLE` distinct strings, sorted. ``None`` when the
    stream cannot be read."""
    import klayout.db as kdb

    try:
        layout = kdb.Layout()
        read_layout(layout, layout_path)
    except Exception:
        return None
    cell = layout.cell(top) if top else None
    cells = [cell] if cell is not None else list(layout.top_cells())
    rows: list[dict[str, Any]] = []
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        count = 0
        names: list[str] = []
        for current in cells:
            texts = kdb.Texts(kdb.RecursiveShapeIterator(layout, current, index))
            count += texts.count()
            for seen, text in enumerate(texts.each()):
                if len(names) >= _TEXT_NAME_SAMPLE or seen >= _TEXT_SCAN_LIMIT:
                    break
                if text.string not in names:
                    names.append(text.string)
        if count:
            rows.append(
                {
                    "layer": info.layer,
                    "datatype": info.datatype,
                    "count": count,
                    "names": sorted(names),
                }
            )
    return rows


def _lyp_files(directory: str) -> list[str]:
    try:
        entries = os.listdir(directory)
    except OSError:
        return []
    return [os.path.join(directory, e) for e in sorted(entries) if e.endswith(".lyp")]


def _read_layer_map(path: str) -> dict[tuple[int, int], str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return {}
    pairs: list[tuple[Any, Any]] = []
    try:
        data = json.loads(text)
    except ValueError:
        for name, source, source2, name2 in _LYP_XML_RE.findall(text):
            pairs.append((source or source2, name or name2))
    else:
        entries = data.get("layers") if isinstance(data, dict) else None
        pairs = [
            (entry.get("source"), entry.get("name"))
            for entry in entries or []
            if isinstance(entry, dict)
        ]
    names: dict[tuple[int, int], str] = {}
    for source, name in pairs:
        match = re.match(
            r"\s*(\d+)\s*/\s*(\d+)", source if isinstance(source, str) else ""
        )
        if match and isinstance(name, str) and name.strip():
            names.setdefault((int(match.group(1)), int(match.group(2))), name.strip())
    return names


def _layer_map_names(deck_file: str) -> dict[tuple[int, int], str]:
    """Issue #9438: layer/datatype -> name from the PDK's layer map (a
    KLayout ``.lyp``, XML or JSON), best effort: the map named like the deck
    beside it or one directory up (``tech/lvs/x.lvs`` -> ``tech/x.lyp``),
    else any ``.lyp`` in those directories or in ``tech/``. ``{}`` when none
    is readable -- the disclosure then spells bare layer/datatype pairs."""
    deck_dir = os.path.dirname(os.path.abspath(deck_file))
    parent = os.path.dirname(deck_dir)
    stem = os.path.splitext(os.path.basename(deck_file))[0]
    candidates = [os.path.join(d, stem + ".lyp") for d in (deck_dir, parent)]
    if not any(os.path.isfile(path) for path in candidates):
        for directory in (deck_dir, parent, os.path.join(parent, "tech")):
            candidates.extend(_lyp_files(directory))
    for path in candidates:
        names = _read_layer_map(path)
        if names:
            return names
    return {}


def _spelled(layer: int, datatype: int, *names: str | None) -> str:
    for name in names:
        if name:
            return f"{layer}/{datatype} {name}"
    return f"{layer}/{datatype}"


def _quoted(names: list[str]) -> str:
    return f" ({', '.join(repr(n) for n in names)})" if names else ""


def _read_layers_sentence(read: list[dict[str, Any]], names: dict) -> str:
    spelled = [
        _spelled(
            r["layer"],
            r["datatype"],
            names.get((r["layer"], r["datatype"])),
            r["deck_name"],
        )
        for r in read
    ]
    if not spelled:
        return (
            "its deck declares no labels(...) text layer klt could read, so the "
            "text layer it takes net names from is not known here"
        )
    more = len(spelled) - _LISTING_LIMIT
    return (
        "it takes net names only from its own text layers ("
        + (f"{len(read)} text layers: " if more > 0 else "")
        + ", ".join(spelled[:_LISTING_LIMIT])
        + (f", +{more} more" if more > 0 else "")
        + ")"
    )


def _unread_row(row: dict[str, Any], read: list[dict[str, Any]], names: dict) -> str:
    """``4 label(s) on 8/2 Metal1.pin ('A', 'VSS'), which the runset does not
    read (for layer 8 it reads 8/25 Metal1.text)`` -- the parenthetical names
    the same conductor's text layer when the deck reads one, the pairing that
    makes "8/2 was not read; 8/25 is" plain."""
    key = (row["layer"], row["datatype"])
    text = (
        f"{row['count']} label(s) on "
        + _spelled(row["layer"], row["datatype"], names.get(key))
        + _quoted(row["names"])
        + ", which the runset does not read"
    )
    twins = [r for r in read if r["layer"] == row["layer"]]
    if twins:
        twin = twins[0]
        text += (
            f" (for layer {row['layer']} it reads "
            + _spelled(
                twin["layer"],
                twin["datatype"],
                names.get((twin["layer"], twin["datatype"])),
                twin["deck_name"],
            )
            + ")"
        )
    return text


def _layout_sentences(
    texts: list[dict[str, Any]] | None,
    read: list[dict[str, Any]],
    names: dict,
) -> tuple[str, str]:
    """``(sentence, closing)`` for what the layout's own text shows, from
    evidence: unread labels, no label, labels only on the runset's layers,
    or a stream that could not be scanned."""
    read_keys = {(r["layer"], r["datatype"]) for r in read}
    unread = [r for r in texts or [] if (r["layer"], r["datatype"]) not in read_keys]
    if texts is None:
        return (
            "the layout's text could not be scanned, so whether its labels sit "
            "on a layer the runset does not read is not known here",
            _CONSEQUENCE,
        )
    if not texts:
        return (
            "the layout carries no text label under that top -- an unlabelled "
            "layout, not a text-layer mismatch",
            _CONSEQUENCE,
        )
    if unread:
        return (
            "the layout carries "
            + "; ".join(_unread_row(row, read, names) for row in unread)
            + " -- those labels were not read, so no layout net was named and "
            "no pin was promoted",
            _CONSEQUENCE,
        )
    deck_names = {(r["layer"], r["datatype"]): r["deck_name"] for r in read}
    return (
        "the layout's labels sit on the runset's own text layers ("
        + "; ".join(
            _spelled(
                r["layer"],
                r["datatype"],
                names.get((r["layer"], r["datatype"])),
                deck_names.get((r["layer"], r["datatype"])),
            )
            + ": "
            + ", ".join(repr(n) for n in r["names"])
            for r in texts
        )
        + ") yet no pin was promoted",
        "The text layer is not the cause; see provenance.runset.xref_log and "
        "the runset's own log (issue #9438)",
    )


def _scoped_sentences(
    ignored: int, texts: list[dict[str, Any]] | None, read: list, names: dict
) -> tuple[str, str]:
    """Issue #10608: ``(sentence, closing)`` when ``layout.label_scope`` left
    the top without a label on the scoped layers. The labels it ignored are
    the cause, not a missing or misplaced text layer; a label outside the
    runset's layers is still named beside it."""
    read_keys = {(r["layer"], r["datatype"]) for r in read}
    unread = [r for r in texts or [] if (r["layer"], r["datatype"]) not in read_keys]
    return (
        f"layout.label_scope top ignored {ignored} label(s) inside sub-cells on "
        "those layers and the top cell draws none there itself, so no layout net "
        "was named and no pin was promoted"
        + "".join(
            f"; the layout carries {_unread_row(r, read, names)}" for r in unread
        ),
        "Label the ports in the top cell, or omit layout.label_scope to read the "
        "sub-cell labels. " + _CONSEQUENCE,
    )


def layout_pin_disclosure(
    coverage: dict[str, int] | None,
    *,
    deck_file: str,
    layout_path: str,
    top: str | None,
    scoped_texts: tuple[int, int] | None = None,
) -> str | None:
    """Issue #9438: the ``warnings`` entry for a compared top whose layout
    side extracted no pin while its reference declares some; ``None`` for
    every other report, and whenever ``coverage`` (:func:`top_pin_coverage`)
    is ``None``. Names the text layers the runset's deck reads and the
    layout's labels that sit outside them -- or says, from evidence, that
    the text layer is *not* the cause. Explains the port rows; never grades
    them. Under ``layout.label_scope`` (issue #10608) ``layout_path`` is the
    scoped stream and ``scoped_texts`` counts its labels drawn in the top cell
    and those ignored below it."""
    if not coverage or coverage["layout"] > 0 or coverage["reference"] <= 0:
        return None
    names = _layer_map_names(deck_file)
    read = runset_label_layers(deck_file)
    where = f" on layout top '{top}'" if top else ""
    texts = layout_text_layers(layout_path, top)
    direct, ignored = scoped_texts or (0, 0)
    sentence, closing = (
        _scoped_sentences(ignored, texts, read, names)
        if ignored and not direct
        else _layout_sentences(texts, read, names)
    )
    return (
        f"the runset extracted 0 pins{where} while the reference top declares "
        f"{coverage['reference']}; "
        + _read_layers_sentence(read, names)
        + "; "
        + sentence
        + ". "
        + closing
    )
