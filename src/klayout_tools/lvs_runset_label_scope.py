"""``layout.label_scope: "top"`` for the ``klayout-runset`` LVS engine (issue
#10608).

A PDK runset extracts the stream itself and attaches every text on its label
layers to the conductor under it, so an instanced sub-cell's port label joins
the name of the top-level net it lands on (``A,IN``). A runset that compares
top ports strictly then fails an otherwise fully paired compare with one
``port.name_mismatch`` per such port. The inline engine keeps sub-cell text off
its connectivity graph (:mod:`klayout_tools.extract_label_scope`, issue #9298);
this engine does not own the graph, so it hands the runset a scratch copy of
the stream with that text erased.

**Which layers.** Only those the deck uses for nothing but naming nets. A text
layer may also drive device recognition: IHP's ``ind_text`` (27/25) both names
nets (``connect(ind_pin, ind_text)``) and locates an ``inductor2``'s ports, and
without its text no inductor is extracted at all. :func:`deck_label_layers`
reads both roles from the deck source; a layer a derivation reads is kept and
named in the report. The reading is static and errs toward keeping: a use it
does not recognise counts as a derivation.

**What the result is worth.** A stream with text erased is a modified
comparison, which the operator ruling on #6914 keeps diagnostic. The report
echoes the scope and ``klt signoff`` refuses it for T1 items 4 and 11
(:data:`klayout_tools.signoff_runset.REASON_RUNSET_LABEL_SCOPED`).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ._layout import load_layout, resolve_top_cell, write_layout
from .extract_label_scope import label_scope_field, validate_label_scope
from .lvs_base import LvsError
from .lvs_runset_label_layers import deck_sources

if TYPE_CHECKING:
    import klayout.db as kdb

_FIELD = "layout.label_scope"

#: Distinct ignored strings the warning lists before summarising the rest.
_SHOWN_STRINGS = 8

_STRING_RE = re.compile(r"\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'")
#: A text-layer read. ``labels`` is KLayout's shorthand for ``source.labels``;
#: a call on any other receiver reads some other layout.
_LABELS_CALL_RE = re.compile(
    r"(?:\bsource\.|(?<![.\w]))(?:input_labels|labels)\s*\(([^()]*)\)"
)
_LAYER_ARGS_RE = re.compile(r"\s*(\d+)\s*,\s*(\d+)\s*")
#: ``<name> = <name>``, the whole statement or up to an ``if``/``unless``
#: modifier: gf180mcu's ``top_metal_label = metal5_label``.
_ALIAS_RE = re.compile(
    r"(?m)(?:^|;)[ \t]*([A-Za-z_]\w*)[ \t]*=[ \t]*([A-Za-z_]\w*)[ \t]*"
    r"(?=$|;|\bif\b|\bunless\b)"
)
_CONNECT_RE = re.compile(r"(?<![.\w])(?:soft_)?connect\s*\(")
#: Uses that read no geometry: an assignment's own target, ``x.count``, and
#: the deck's log lines.
_INERT_RE = re.compile(
    r"(?m)(?:^|;)[ \t]*[A-Za-z_]\w*[ \t]*=(?![=~>])"
    r"|\b[A-Za-z_]\w*\.count\b"
    r"|^[ \t]*logger\b.*$"
)
_NAME_RE = re.compile(r"(?<![\w.@$])[A-Za-z_]\w*")

#: Stand-ins that replace a ``labels(...)`` call in the scanned source, so an
#: inline call and a named layer are followed the same way.
_TOKEN = "__klt_labels_"
_UNREAD_TOKEN = _TOKEN + "unread"


@dataclass(frozen=True)
class DeckLabelLayer:
    """One text layer of a deck: whether the deck ``connect``s it (its text
    names nets) and whether a derivation reads it."""

    layer: int
    datatype: int
    deck_name: str | None
    connected: bool
    derivation: bool

    def __str__(self) -> str:
        name = f" {self.deck_name}" if self.deck_name else ""
        return f"{self.layer}/{self.datatype}{name}"


@dataclass(frozen=True)
class LabelScope:
    """The stream the runset reads, and what the report says about it.
    ``texts`` is ``(drawn in the top cell, ignored below it)`` on the scoped
    layers, or ``None`` when the request set no scope."""

    layout: str
    echo: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    texts: tuple[int, int] | None = None


def refuse_unsupported_scope(layout_spec: dict[str, Any]) -> None:
    """Reject a ``layout.label_scope`` other than ``"top"``, and the scope
    beside ``layout.abstract_cells``, whose staging finds each abstracted
    cell's ports by the pin text drawn inside it."""
    scope = layout_spec.get("label_scope")
    validate_label_scope(scope, error_cls=LvsError, flag=f"request.{_FIELD}")
    if scope is not None and layout_spec.get("abstract_cells"):
        raise LvsError(
            f"{_FIELD} cannot be combined with layout.abstract_cells: the "
            "abstracted cells' ports are found by the pin text drawn inside "
            "them, which this scope ignores"
        )


def _call_argument_spans(text: str, start: int) -> list[tuple[int, int]]:
    """Spans of the top-level arguments of the call whose ``(`` ends at
    ``start``; ``[]`` when it is never closed."""
    spans: list[tuple[int, int]] = []
    depth, begin = 0, start
    for i in range(start, len(text)):
        char = text[i]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                return [*spans, (begin, i)]
            depth -= 1
        elif char == "," and depth == 0:
            spans.append((begin, i))
            begin = i + 1
    return []


def _label_token(match: re.Match[str]) -> str:
    args = _LAYER_ARGS_RE.fullmatch(match.group(1))
    return (
        f"{_TOKEN}{int(args.group(1))}_{int(args.group(2))}" if args else _UNREAD_TOKEN
    )


def _held_layers(
    text: str, aliases: list[tuple[str, str]]
) -> tuple[list[str], dict[str, set[str]]]:
    """The label tokens in source order, and every name that holds one or
    more of them, followed through plain aliases."""
    tokens = list(dict.fromkeys(re.findall(rf"\b{_TOKEN}\w+", text)))
    held = {token: {token} for token in tokens}
    grew = True
    while grew:
        grew = False
        for target, value in aliases:
            new = held.get(value, set()) - held.get(target, set())
            if new:
                held.setdefault(target, set()).update(new)
                grew = True
    return tokens, held


def deck_label_layers(deck_file: str) -> list[DeckLabelLayer]:
    """Every text layer the deck and its include closure read, in source
    order, with the two roles the scope needs told apart.

    Recognised uses are blanked out of the source one kind at a time; a label
    name still standing afterwards is read by something else, which is taken
    for a derivation. Raises ``LvsError`` when the deck connects a
    ``labels(...)`` call whose layer is not spelled as two numbers: that layer
    names nets and could not be scoped."""
    text = "\n".join(_STRING_RE.sub('""', part) for part in deck_sources(deck_file))
    text = _LABELS_CALL_RE.sub(_label_token, text)
    alias_matches = list(_ALIAS_RE.finditer(text))
    aliases = [(m.group(1), m.group(2)) for m in alias_matches]
    tokens, held = _held_layers(text, aliases)

    connected: set[str] = set()
    accounted = [m.span() for m in alias_matches if m.group(2) in held]
    for call in _CONNECT_RE.finditer(text):
        for begin, end in _call_argument_spans(text, call.end()):
            name = text[begin:end].strip()
            if name in held:
                connected |= held[name]
                accounted.append((begin, end))
    chars = list(text)
    for begin, end in accounted:
        chars[begin:end] = " " * (end - begin)
    rest = _INERT_RE.sub(" ", "".join(chars))
    read = set().union(*(held.get(n, set()) for n in set(_NAME_RE.findall(rest))))

    if _UNREAD_TOKEN in connected:
        raise LvsError(
            f"{_FIELD} cannot be applied: {os.path.basename(deck_file)} connects "
            "a labels(...) layer whose layer/datatype klt cannot read from the "
            "deck source, so its sub-cell text would still name nets"
        )
    out = []
    for token in tokens:
        if token == _UNREAD_TOKEN:
            continue
        layer, datatype = token.removeprefix(_TOKEN).split("_")
        deck_name = next((t for t, value in aliases if value == token), None)
        out.append(
            DeckLabelLayer(
                int(layer),
                int(datatype),
                deck_name,
                token in connected,
                token in read,
            )
        )
    return out


def _erase_texts_below(
    layout: kdb.Layout, top: kdb.Cell, layers: list[DeckLabelLayer]
) -> tuple[int, int, set[str]]:
    """Erase the text of every cell below ``top`` on ``layers``. Returns the
    texts drawn directly in ``top``, the placed texts erased (one per
    placement, as the runset would have read them), and their strings."""
    import klayout.db as kdb

    wanted = {(entry.layer, entry.datatype) for entry in layers}
    direct = ignored = 0
    strings: set[str] = set()
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        if (info.layer, info.datatype) not in wanted:
            continue
        direct += kdb.Texts(top.shapes(index)).count()
        below = top.begin_shapes_rec(index)
        below.min_depth = 1
        ignored += kdb.Texts(below).count()
        for cell_index in top.called_cells():
            shapes = layout.cell(cell_index).shapes(index)
            for text in list(shapes.each(kdb.Shapes.STexts)):
                strings.add(text.text_string)
                shapes.erase(text)
    return direct, ignored, strings


def _listed(layers: list[DeckLabelLayer]) -> str:
    return ", ".join(str(entry) for entry in layers)


def _notice(
    top: str,
    layers: list[DeckLabelLayer],
    direct: int,
    ignored: int,
    strings: set[str],
) -> str:
    """The ``warnings[]`` entry: what the runset read instead of the stream,
    what was ignored, what was kept and why, and what the result is worth."""
    scoped = [e for e in layers if e.connected and not e.derivation]
    kept = [e for e in layers if e.derivation]
    naming = [e for e in kept if e.connected]
    shown = sorted(strings)[:_SHOWN_STRINGS]
    more = len(strings) - len(shown)
    listing = f" ({', '.join(shown)}{f', ... and {more} more' if more else ''})"
    text = (
        f"{_FIELD} top: the runset compared a scratch copy of the layout, not the "
        f"stream on disk. {ignored} label text(s) inside sub-cells of '{top}'"
        f"{listing if shown else ''} were ignored on the runset's net-naming "
        f"layers ({_listed(scoped)}); the {direct} label text(s) drawn directly in "
        f"'{top}' name nets there. "
    )
    if kept:
        text += (
            "Sub-cell text was kept on the layers the deck also reads for something "
            f"other than naming nets, such as a device derivation ({_listed(kept)}). "
        )
    if naming:
        text += (
            f"The deck also names nets from {_listed(naming)}, so a sub-cell label "
            "there still joins a top-level net's name. "
        )
    return text + (
        "This comparison is diagnostic: `klt signoff` does not accept it for T1 "
        "items 4 and 11 (issues #6914, #10608)"
    )


def prepare_label_scope(
    layout_path: str, layout_spec: dict[str, Any], deck_file: str, work_dir: str
) -> LabelScope:
    """Stage the scoped stream in ``work_dir`` when the request asks for it;
    the original path, unread, when it does not. ``layout_path`` is never
    written."""
    scope = layout_spec.get("label_scope")
    if scope is None:
        return LabelScope(layout_path)
    layers = deck_label_layers(deck_file)
    scoped = [e for e in layers if e.connected and not e.derivation]
    if not scoped:
        raise LvsError(
            f"{_FIELD} cannot be applied: klt found no net-naming text layer in "
            f"{os.path.basename(deck_file)} or its includes -- a labels(<layer>, "
            "<datatype>) layer the deck connects and no derivation reads. Omit the "
            "field to compare the stream as drawn"
        )
    layout = load_layout(layout_path, LvsError)
    top_name = layout_spec.get("top")
    if not top_name and len(layout.top_cells()) != 1:
        raise LvsError(
            f"layout.top is required for {_FIELD}: '{layout_path}' does not have "
            "exactly one top cell"
        )
    top = resolve_top_cell(layout, top_name or None, LvsError, path=layout_path)
    direct, ignored, strings = _erase_texts_below(layout, top, scoped)
    staged = os.path.join(work_dir, "label_scope_" + os.path.basename(layout_path))
    write_layout(layout, staged, LvsError)
    return LabelScope(
        staged,
        label_scope_field(scope),
        [_notice(top.name, layers, direct, ignored, strings)],
        (direct, ignored),
    )
