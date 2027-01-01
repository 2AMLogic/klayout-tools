"""Which request a collected ``klt lvs --backend batch`` report answers
(issue #10076).

The staged digests (:mod:`klayout_tools.lvs_batch_report`) bind the bytes a
report was computed over. They cannot tell two requests over the *same* bytes
apart: one stream, reference and deck compare ``match`` plain and
``mismatch`` under ``options.flatten_layout``, and a gate-level power finding
becomes ``unchecked`` under ``options.power_connectivity: false``. So a
collected report must also echo the request that was staged.

:func:`expected_echo` builds that echo from the staged runner request with
the local option resolver (:func:`klayout_tools.lvs_run_options.
_parse_lvs_run_options`) and the same echo builders the report writer uses
(:func:`klayout_tools.lvs_options_echo.options_echo` for the whole ``options``
block, and the ``layout`` / ``reference`` echo helpers), so the expected
values are the ones a genuine runner report carries. Nothing is compared by
hand. :func:`echo_problems` names every difference.

A request field whose effect a report does not echo *as requested* cannot be
bound this way, so the route refuses it before submission
(:data:`UNBOUND_FIELDS`): the ``hints`` (the report records what the compare
applied, as resolved net names, not what was declared) and the
``klayout-runset`` deck fields. ``layout.top`` and ``reference.top`` are
required: a report records the resolved top, not whether it was named, so
without them a report of a request naming another top could not be told
apart.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from ._provenance import explicit_deck_options
from ._report_verify import get_path
from .lvs_abstract_cells import _layout_abstraction_echo
from .lvs_composite_reference import FIELD as VERILOG_FIELD
from .lvs_composite_report import conversion_echo
from .lvs_ignore_devices import ignore_devices_echo
from .lvs_label_layers import _label_layers_echo
from .lvs_options_echo import options_echo
from .lvs_pin_options import PIN_OPTION_KEYS, parse_layout_pin_options
from .lvs_replay import (
    _reference_conversion_echo,
    _validate_omit_mismatches,
    _validate_omit_net_correspondence,
)
from .lvs_run_options import _parse_lvs_run_options

#: ``(section, key)`` request fields a collected report cannot be bound to,
#: with why; :func:`unbound_fields` names any the request gives.
UNBOUND_FIELDS = {
    ("hints", "constant_nets"): "the report echoes only the bindings applied",
    ("hints", "equivalent_pins"): "the report echoes only the groups applied",
    ("hints", "same_nets"): "the report echoes the pairs as resolved net names",
    ("hints", "short_nets"): "no report field echoes it",
    ("hints", "layout_short_nets"): "no report field echoes it",
    (None, "deck_file"): "a klayout-runset field; no report field echoes it",
    (None, "deck_vars"): "a klayout-runset field; no report field echoes it",
}
#: The request ``top`` of each side, which the report echoes as resolved.
REQUIRED_TOPS = (("layout", "top"), ("reference", "top"))

#: Top-level report fields that echo the ``layout`` request.
_ABSTRACTION_KEYS = (
    "abstract_cells",
    "abstract_cell_lef",
    "abstract_cell_pins",
    "abstract_cell_contact_check",
)


def unbound_fields(request: Mapping[str, Any]) -> list[str]:
    """``"<field> (<why>)"`` for every :data:`UNBOUND_FIELDS` entry the
    request sets, and for each missing :data:`REQUIRED_TOPS` entry."""
    found = []
    for (section, key), why in UNBOUND_FIELDS.items():
        holder = request if section is None else request.get(section)
        if isinstance(holder, Mapping) and holder.get(key) not in (None, [], {}):
            found.append(f"{key if section is None else f'{section}.{key}'} ({why})")
    for section, key in REQUIRED_TOPS:
        spec = request.get(section)
        value = spec.get(key) if isinstance(spec, Mapping) else None
        if not (isinstance(value, str) and value):
            found.append(
                f"a missing {section}.{key} (the report records the resolved "
                "top, not whether it was named)"
            )
    return found


def _staged_file(path: Any, root: str) -> Any:
    """A recorded pin-order file path as the real path it names under
    ``root``; anything else (a ``$PDK_ROOT/`` token) unchanged."""
    if isinstance(path, str) and os.path.isabs(path):
        return os.path.realpath(path)
    if isinstance(path, dict) and path.get("scope") == "repo":
        if isinstance(path.get("path"), str):
            return os.path.realpath(os.path.join(root, path["path"]))
    return path


def _conversion(echoed: Any, root: str) -> dict[str, Any]:
    """``reference_conversion`` with its input files as real paths."""
    if not isinstance(echoed, dict):
        return {}
    return {
        **echoed,
        **{
            key: [_staged_file(f, root) for f in echoed[key]]
            for key in ("pin_order_files", VERILOG_FIELD)
            if isinstance(echoed.get(key), list)
        },
    }


def expected_echo(runner_request: dict[str, Any], root: str) -> dict[str, Any]:
    """The request-side echo a genuine report of ``runner_request`` carries,
    as the runner -- reading ``request.json`` at the tree ``root`` -- writes
    it, before any path is restored to the caller's spelling."""
    layout, reference = runner_request["layout"], runner_request["reference"]
    engine = runner_request.get("engine", "klayout")
    opts = _parse_lvs_run_options(runner_request, root, engine, layout, reference)
    abstraction = _layout_abstraction_echo(opts.layout_abstraction, [])
    pins = parse_layout_pin_options(layout, engine=engine).echo
    fields: dict[str, Any] = {
        "engine": engine,
        **{key: abstraction.get(key) for key in _ABSTRACTION_KEYS},
        "def_pins": opts.def_pins_echo,
        "label_layers": _label_layers_echo(opts.label_layers).get("label_layers"),
        "join_same_named_nets": True if opts.join_same_named_nets else None,
        "def_net_names": True if opts.def_net_names else None,
        "hierarchical": True if opts.hierarchical else None,
        "ignore_devices_in_cells": ignore_devices_echo(
            opts.ignore_devices_in_cells, []
        ).get("ignore_devices_in_cells"),
        **{key: pins.get(key) for key in PIN_OPTION_KEYS},
        "layout_conversion": opts.layout_conversion_echo.get("layout_conversion"),
        "top": layout["top"],
        "parameter_tolerance": opts.parameter_tolerance,
        "mismatches_omitted": _validate_omit_mismatches(
            runner_request.get("omit_mismatches")
        ),
        # Issue #11147: the response echo of the staged compaction request,
        # bound the same way -- a collected report that was not compacted
        # (or was compacted unrequested) does not answer the staged request.
        "net_correspondence_omitted": _validate_omit_net_correspondence(
            runner_request.get("omit_net_correspondence", False)
        ),
    }
    files = [
        os.path.realpath(os.path.join(root, rel))
        for rel in reference.get("pin_order_files") or ()
    ]
    echo = _reference_conversion_echo(
        reference.get("form", "plain-element"),
        reference,
        files,
        source_cards=opts.source_cards,
    )
    if reference.get(VERILOG_FIELD):
        verilog = [
            os.path.realpath(os.path.join(root, rel))
            for rel in reference[VERILOG_FIELD]
        ]
        echo = conversion_echo(echo, reference, verilog, files)
    conversion = echo.get("reference_conversion")
    return {
        "fields": fields,
        "reference_top": reference["top"],
        "reference_conversion": _conversion(conversion, root),
        "options": options_echo(opts),
        "deck_options": opts.deck_options or None,
    }


def _differences(where: str, recorded: Any, expected: Mapping[str, Any]) -> list[str]:
    """One problem per key of ``expected`` or ``recorded`` that differs."""
    recorded = recorded if isinstance(recorded, dict) else {}
    return [
        f"{where}.{key} is {recorded.get(key)!r}, not the staged request's "
        f"{expected.get(key)!r}"
        for key in [*expected, *(k for k in recorded if k not in expected)]
        if recorded.get(key) != expected.get(key)
    ]


def _conversion_problems(
    report: Mapping[str, Any], expected: Mapping[str, Any], root: str
) -> list[str]:
    """``reference_conversion`` against the staged request. A genuine report
    omits it or records a non-empty object, so any other value is refused
    before :func:`_conversion` would read it as omitted."""
    recorded = report.get("reference_conversion")
    if "reference_conversion" in report and not (
        isinstance(recorded, dict) and recorded
    ):
        return [f"reference_conversion is {recorded!r}, not a non-empty object"]
    return _differences("reference_conversion", _conversion(recorded, root), expected)


def net_correspondence_rows(report: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """The correspondence array with its required row fields, if well-formed."""
    rows = report.get("net_correspondence")
    if not isinstance(rows, list) or not all(
        isinstance(row, dict)
        and {"layout", "reference", "pin"} <= row.keys()
        and isinstance(row["layout"], (str, type(None)))
        and isinstance(row["reference"], (str, type(None)))
        and isinstance(row["pin"], bool)
        for row in rows
    ):
        return None
    return rows


def _correspondence_problems(report: dict[str, Any], omitted: bool) -> list[str]:
    """Check the collected rows and count against the staged omission mode.

    Batch supports only the klayout engine. Its matched-net tally counts every
    pairing, while the report builder keeps one row per (circuit scope, layout
    name, reference name), so the row count is at most that tally, and zero
    only when the tally is. Upgraded legacy reports are held to the same.
    """
    rows = net_correspondence_rows(report)
    if rows is None:
        return ["net_correspondence must be an array of well-formed rows"]
    count = report.get("net_correspondence_count")
    if type(count) is not int or count < 0:
        return [
            f"net_correspondence_count is {count!r}, expected a nonnegative integer"
        ]
    if omitted and rows:
        return ["net_correspondence must be empty when compaction was requested"]
    if not omitted and count != len(rows):
        return [f"net_correspondence_count is {count}, but there are {len(rows)} rows"]
    matched = get_path(report, ("counts", "nets", "matched"))
    if type(matched) is not int or count > matched or (matched > 0 and count == 0):
        return [
            f"net_correspondence_count is {count}, "
            f"but counts.nets.matched is {matched!r}"
        ]
    return []


def echo_problems(
    report: dict[str, Any], expected: Mapping[str, Any], root: str
) -> list[str]:
    """Every request-side echo of ``report`` that is not ``expected``
    (:func:`expected_echo`). A field the report omits reads as ``None``,
    which is how a genuine report records an option that was not given."""
    problems = [
        f"{key} is {report.get(key)!r}, not the staged request's {value!r}"
        for key, value in expected["fields"].items()
        if report.get(key) != value
        or (key == "net_correspondence_omitted" and report.get(key) is not value)
    ]
    problems += _correspondence_problems(
        report, expected["fields"]["net_correspondence_omitted"]
    )
    # A reference reader may fold the case of names (`TOP` for `top`); the
    # comparer looks circuits up case-insensitively, so case is no difference.
    top = report.get("reference_top")
    wanted = expected["reference_top"].casefold()
    if not (isinstance(top, str) and top.casefold() == wanted):
        problems.append(
            f"reference_top is {top!r}, not the staged request's "
            f"{expected['reference_top']!r}"
        )
    problems += _conversion_problems(report, expected["reference_conversion"], root)
    problems += _differences("options", report.get("options"), expected["options"])
    passed = explicit_deck_options(get_path(report, ("provenance", "deck")))
    if passed != expected["deck_options"]:
        problems.append(
            f"provenance.deck.options (as passed) is {passed!r}, not the staged "
            f"request's {expected['deck_options']!r}"
        )
    return problems


__all__ = [
    "REQUIRED_TOPS",
    "UNBOUND_FIELDS",
    "echo_problems",
    "expected_echo",
    "net_correspondence_rows",
    "unbound_fields",
]
