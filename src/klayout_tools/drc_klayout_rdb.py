"""KLayout report-database (``.lyrdb``, RDB XML) parsing for the ``klayout``
DRC engine (issue #565).

Split out of :mod:`klayout_tools.drc_klayout_engine` (file-size ratchet,
issue #8696) so the report parser sits beside the per-item evidence it
attaches (:mod:`klayout_tools.drc_klayout_rdb_values`).
:func:`_parse_klayout_rdb_report` remains importable from
:mod:`klayout_tools.drc_klayout_engine`, which re-exports it.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

from .drc import DrcError
from .drc_klayout_rdb_values import rdb_item_evidence

#: Matches a coordinate pair inside a KLayout report-database (`.lyrdb`) item
#: value string, e.g. the `(0.2,1;0.2,0)` in
#: `"edge-pair: (0,0;0,1)|(0.2,1;0.2,0)"` or the `(0,0;0,1;0.2,1;0.2,0)` in
#: `"polygon: (0,0;0,1;0.2,1;0.2,0)"` (both forms verified empirically against
#: a real `klayout -b -r ... -rd report=...lyrdb` run for this issue --
#: KLayout's RDB writer always reports coordinates in the layout's *user*
#: units, i.e. micrometres, regardless of the check kind). Deliberately
#: generic across every value kind (`edge-pair:`, `polygon:`, `box:`,
#: `edge:`, ...) rather than one regex per kind, since an arbitrary
#: PDK-native deck can emit `.output()` calls this module has no static list
#: of.
_RDB_COORD_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)")


def _strip_rdb_quotes(text: str) -> str:
    """Strip a matching pair of leading/trailing single quotes KLayout's RDB
    writer sometimes wraps a category name in (empirically, when the name
    contains a period -- `'.'` is the RDB category-path hierarchy separator,
    so a literal rule id like ``"poly.width.1"`` is quoted to disambiguate it
    from a three-level category path; a name with no period, e.g. ``"L1"``,
    is written bare). Both forms were verified against real
    ``klayout -b -r ...`` output for this issue -- this normalises them back
    to the same rule id either way."""
    text = text.strip()
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        return text[1:-1]
    return text


def _rdb_value_points_um(value_text: str) -> list[tuple[float, float]]:
    """Every coordinate pair in one RDB item ``<value>`` string, in the
    layout's user units (micrometres) -- see :data:`_RDB_COORD_RE`."""
    return [(float(x), float(y)) for x, y in _RDB_COORD_RE.findall(value_text)]


def _parse_rdb_categories(root: ET.Element[str]) -> dict[str, str]:
    """``{rule id: description}`` for every ``<category>`` the report
    declares; a category without a usable ``<name>`` is skipped."""
    descriptions: dict[str, str] = {}
    categories_el = root.find("categories")
    if categories_el is not None:
        for category_el in categories_el.findall("category"):
            name_el = category_el.find("name")
            if name_el is None or not name_el.text:
                continue
            rule_id = _strip_rdb_quotes(name_el.text)
            desc_el = category_el.find("description")
            descriptions[rule_id] = (
                desc_el.text if desc_el is not None and desc_el.text else ""
            )
    return descriptions


def _parse_rdb_item(
    item_el: ET.Element[str],
    rule_id: str,
    cell_name: str,
    descriptions: dict[str, str],
    dbu: float,
) -> dict[str, Any]:
    """One ``violations[]`` record for an RDB ``<item>`` -- see
    :func:`_parse_klayout_rdb_report` for the field contract and the
    ``bbox``/``polygon`` derivation."""
    points_um: list[tuple[float, float]] = []
    polygon_points_um: list[tuple[float, float]] | None = None
    values = [el.text for el in item_el.findall("values/value") if el.text]
    for value_text in values:
        value_points = _rdb_value_points_um(value_text)
        points_um.extend(value_points)
        if value_text.lstrip().startswith("polygon:") and value_points:
            polygon_points_um = value_points

    if points_um:
        xs = [round(x / dbu) for x, _ in points_um]
        ys = [round(y / dbu) for _, y in points_um]
        bbox = {
            "left": min(xs),
            "bottom": min(ys),
            "right": max(xs),
            "top": max(ys),
        }
        polygon = (
            [[round(x / dbu), round(y / dbu)] for x, y in polygon_points_um]
            if polygon_points_um
            else None
        )
    else:
        bbox = {"left": 0, "bottom": 0, "right": 0, "top": 0}
        polygon = None

    return {
        "rule": rule_id,
        "description": descriptions.get(rule_id, ""),
        "check": "external",
        "layer": rule_id,
        "cell": cell_name,
        "source_cell": None,
        "source_path": None,
        "bbox": bbox,
        "polygon": polygon,
        **rdb_item_evidence(values),
    }


def _parse_klayout_rdb_report(
    report_path: str, dbu: float
) -> tuple[list[dict[str, Any]], dict[str, int], list[str]]:
    """Classify a KLayout report-database (``.lyrdb``, RDB XML) file into
    ``(violations, rule_counts, rule_categories)`` -- the first two matching
    ``klt drc``'s existing ``violations[]``/``rule_counts`` shape (see
    :func:`run_drc`'s docstring), the third (issue #1996) the sorted,
    deduplicated list of ``<category>`` names the report *declares*.

    ``rule_categories`` is the closest thing an externally-run deck offers to
    "which rules did you actually run": KLayout's DRC DSL creates a category
    the moment a rule calls ``output(...)``, whether or not that rule found
    anything, so an ordinary clean run still declares one category per rule
    and an empty ``<items/>`` list. A report declaring **no** categories at
    all therefore means the deck never reached a single ``output(...)`` --
    the all-rules-gated-behind-an-unset-``--deck-var`` case
    :func:`~klayout_tools.drc_klayout_engine.run_drc_klayout_engine` reports
    as ``coverage.nothing_checked``. (A deck that instead creates its
    categories lazily, only when a violation exists, would report the same
    emptiness on a genuinely clean run; that is an honest "this report cannot
    distinguish the two", not a misclassification this module can silently
    resolve.)

    Unlike the curated engine (:func:`run_drc`), an arbitrary PDK-native
    ``.lydrc``/``.drc`` script is not built from this module's own
    :class:`~klayout_tools.decks.DrcRule` table -- there is no declarative
    ``check``/``layer`` identity to report per violation, only whatever the
    deck's own ``report(...)``/``.output(...)`` calls wrote to the RDB. This
    parser is therefore necessarily generic: each RDB ``<category>`` becomes
    one ``violations[].rule`` id (with its ``<description>`` carried
    through), ``violations[].check`` is always the literal string
    ``"external"`` (this module cannot recover a `width`/`space`/... kind
    from RDB XML alone), and ``violations[].layer`` echoes the same rule id
    (an external deck's own category naming is the only per-violation layer
    identity available). ``source_cell``/``source_path`` are left ``None``
    here; the caller fills them (``drc_klayout_attribution``).

    ``bbox``/``polygon`` are derived from every coordinate pair embedded in
    an item's ``<values><value>`` text (see :data:`_RDB_COORD_RE`), converted
    from the RDB's reported micrometre user units back to the input layout's
    own database units via ``dbu`` (``round(value_um / dbu)``) -- the same
    integer-dbu convention :func:`run_drc`'s own ``violations[].bbox`` uses.
    ``polygon`` is populated only for a value whose text starts with
    ``"polygon:"`` (a plain closed-polygon vertex list echoes back
    faithfully); every other value kind (``edge-pair:``, ``box:``, ``edge:``,
    ...) still contributes its points to the ``bbox`` bound but leaves
    ``polygon`` ``None``, matching :func:`run_drc`'s own "``None`` if the
    check produced a degenerate edge pair" convention for the analogous case.
    An item with no recognisable coordinate payload at all gets a degenerate
    zero ``bbox`` rather than being silently dropped -- mirroring
    ``_parse_netgen_report``'s "never silently drop a declared defect"
    discipline (`lvs.py`).

    Raises :class:`DrcError` if ``report_path`` is not well-formed XML at
    all -- a malformed/truncated report must never silently parse as "no
    violations found."
    """
    try:
        tree = ET.parse(report_path)  # noqa: S314 - KLayout-written .lyrdb in the verb-owned output dir; no DTD/external entities consumed
    except ET.ParseError as exc:
        raise DrcError(
            f"could not parse klayout DRC report '{report_path}': {exc}"
        ) from exc

    root = tree.getroot()
    descriptions = _parse_rdb_categories(root)
    rule_categories = sorted(descriptions)

    violations: list[dict[str, Any]] = []
    rule_counts: dict[str, int] = {}
    items_el = root.find("items")
    if items_el is None:
        return violations, rule_counts, rule_categories

    for item_el in items_el.findall("item"):
        category_el = item_el.find("category")
        cell_el = item_el.find("cell")
        if (
            category_el is None
            or not category_el.text
            or cell_el is None
            or not cell_el.text
        ):
            continue
        rule_id = _strip_rdb_quotes(category_el.text)
        violations.append(
            _parse_rdb_item(item_el, rule_id, cell_el.text, descriptions, dbu)
        )
        rule_counts[rule_id] = rule_counts.get(rule_id, 0) + 1

    # A rule id that produced items but was never declared under
    # `<categories>` (a deck writing RDB XML by hand, say) still counts as a
    # rule this run reported on -- union rather than trust `<categories>`
    # alone, so `rule_categories` can never be empty for a report that
    # plainly found violations.
    return (
        violations,
        rule_counts,
        sorted(set(rule_categories) | set(rule_counts)),
    )
