"""Per-pin helpers for ``klt lef-abstract``: what works on the resolved
``pins_report`` entries alone -- the report's ``pins[]`` array, grouping
same-named socket pins into one LEF ``PIN`` (issue #8336), the
``unroutable_pins[]`` echo (issue #464), and the supply-pin verdict graded on
the written bytes (issue #2839) -- plus the oversize-port warning a matched
drawn shape raises (issue #4283). Kept out of ``lef_abstract.py`` so that
file, pinned by ``file-size-baseline.json``'s ratchet, does not grow;
``lef_abstract`` imports ``_lef_tokens`` (moved here with the verdict,
issue #11330) and ``check_power_pins`` back by name, so
``check_lef_structure`` and the tests that import them from ``lef_abstract``
are unaffected.
"""

from __future__ import annotations

from typing import Any


def warn_oversize_pin_shapes(
    pin: dict[str, Any],
    extents_dbu: list[tuple[int, int, int, int]],
    dbu_um: float,
    warnings: list[str],
) -> None:
    """Warn (never drop) when a matched drawn shape's extent exceeds the
    pin's declared ``width_um``/``height_um`` (issue #4283). Each entry of
    ``extents_dbu`` is one whole matched shape's ``(left, bottom, right,
    top)``, not a piece of its PORT: splitting a shape into PORT rectangles
    must not silence the warning (issue #10897)."""
    width_um = pin.get("width_um")
    height_um = pin.get("height_um")
    if width_um is None and height_um is None:
        return
    tol_um = dbu_um
    for x0, y0, x1, y1 in extents_dbu:
        w_um = (x1 - x0) * dbu_um
        h_um = (y1 - y0) * dbu_um
        if (width_um is not None and w_um > width_um + tol_um) or (
            height_um is not None and h_um > height_um + tol_um
        ):
            warnings.append(
                f"pin '{pin['name']}': PORT rectangle "
                f"({round(x0 * dbu_um, 6)}, {round(y0 * dbu_um, 6)}, "
                f"{round(x1 * dbu_um, 6)}, {round(y1 * dbu_um, 6)}) um is larger "
                f"than the declared {width_um} x {height_um} um pin size"
            )


def report_pins(pins_report: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The report's ``pins[]`` array: the public subset of each resolved pin
    entry, in ``pins_report``'s own (name-sorted) order. Moved here unchanged
    from ``lef_abstract.py`` (issue #10902) so that file does not grow;
    ``obs_covering_layers`` is set on each entry beforehand by
    :func:`~klayout_tools.lef_abstract_obs_access.report_obs_coverage`."""
    return [
        {
            "name": pin["name"],
            "direction": pin["direction"],
            "use": pin["use"],
            "layer": pin["lef_layer"],
            # Issue #2839: the descriptor's declared GDS (layer,
            # datatype), so a consumer can match this PIN against the
            # same pin's `klt socket-check` port facts.
            "gds_layer": pin["gds_layer"],
            "geometry_source": pin["geometry_source"],
            "rects_um": pin["rects_um"],
            "polygons_um": pin["polygons_um"],
            "antenna": pin["antenna"],
            "obs_covering_layers": pin["obs_covering_layers"],
        }
        for pin in pins_report
    ]


def unroutable_pins(pins_report: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Issue #464's top-level ``unroutable_pins[]`` echo: every emitted pin
    with ``geometry_source: "none"`` (no ``PORT`` at all), paired with its
    original *declared* GDS ``(layer, datatype)`` -- the same information
    the per-pin ``warnings[]`` string already reports in prose, promoted to
    a structured, programmatically-checkable field. Name-sorted, matching
    ``pins_report``'s own sort order. Each entry's own ``gds_layer`` is used,
    so a repeated pin name reports the right layer (issue #8336)."""
    return [
        {"name": pin["name"], "layer": list(pin["gds_layer"])}
        for pin in pins_report
        if pin["geometry_source"] == "none"
    ]


def group_pins_by_name(
    pins_report: list[dict[str, Any]],
) -> list[list[dict[str, Any]]]:
    """Group ``pins_report`` entries that share a name, in order (issue
    #8336): a net tied at two edges is two socket entries with one name, and
    LEF allows one ``PIN`` per name, so each group becomes one ``PIN`` with
    one ``PORT`` per entry. Entries that disagree on ``direction``/``use``
    cannot share a ``PIN`` and raise :class:`ValueError` (the caller maps it
    to ``LefAbstractError``, CLI exit 1, before any file is written)."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for pin in pins_report:
        groups.setdefault(pin["name"], []).append(pin)
    for name, group in groups.items():
        for field in ("direction", "use"):
            values = list(dict.fromkeys(pin[field] for pin in group))
            if len(values) > 1:
                raise ValueError(
                    f"pin '{name}' is declared {len(group)} times with "
                    f"conflicting {field.upper()} ({', '.join(values)}); "
                    "same-named socket pins become one LEF PIN and must agree"
                )
    return list(groups.values())


# --------------------------------------------------------------------------- #
# LEF tokeniser shared by the structural self-check (`lef_abstract`) and the
# supply-pin verdict's read-back
# --------------------------------------------------------------------------- #


def _lef_tokens(text: str) -> list[tuple[str, int, bool]]:
    """Tokenise LEF text into ``(token, line_number, first_on_line)``
    triples, dropping ``#`` comments and splitting a trailing ``;`` off any
    token it is glued to."""
    tokens: list[tuple[str, int, bool]] = []
    for line_number, raw in enumerate(text.splitlines(), start=1):
        first = True
        for word in raw.split("#", 1)[0].split():
            pieces = (
                [word[:-1], ";"] if len(word) > 1 and word.endswith(";") else [word]
            )
            for piece in pieces:
                tokens.append((piece, line_number, first))
                first = False
    return tokens


def _read_back_pin_uses(text: str) -> dict[str, str]:
    """``{pin_name: USE value}`` as actually written in LEF ``text`` (issue
    #2839) -- the ``USE`` statement inside each ``PIN <name>`` ... ``END
    <name>`` block. A pin with no ``USE`` statement is absent."""
    uses: dict[str, str] = {}
    tokens = _lef_tokens(text)
    current: str | None = None
    for index, (token, line, first) in enumerate(tokens):
        following = tokens[index + 1] if index + 1 < len(tokens) else None
        if token == "PIN" and first and following and following[1] == line:
            current = following[0]
        elif token == "END" and current is not None and following:
            if following[1] == line and following[0] == current:
                current = None
        elif token == "USE" and first and current is not None and following:
            uses.setdefault(current, following[0])
    return uses


def check_power_pins(pins: list[dict[str, Any]], lef_text: str) -> dict[str, Any]:
    """The LEF abstract's supply-pin verdict (issue #2839, T1 item 11 port
    accessibility -- provisional until 2AMLogic/product#134 ratifies the
    amendment). ``pins`` are this command's own resolved pins (``use``,
    ``geometry_source``, ``lef_layer``); ``lef_text`` is the file read back
    from disk, whose ``USE`` statements are what is checked.

    Returns::

        {
            "status": "pass" | "fail",
            "findings": [{"code", "pin", "message"}, ...],
            "pins": [{"name", "use", "use_read_back", "layer",
                      "geometry_source"}, ...],   # supply pins only
        }

    Finding codes: ``no_power_pin``/``no_ground_pin`` (no pin is ``USE
    POWER``/``USE GROUND``; ``pin`` is ``null``), ``use_not_written`` (the
    file's own ``USE`` for a supply pin is absent or differs), and
    ``port_not_drawn`` (a supply pin's ``PORT`` is a synthesized placeholder
    or missing, not drawn layout geometry). ``status`` is ``"pass"`` iff
    there are no findings.
    """
    read_back = _read_back_pin_uses(lef_text)
    supply = [pin for pin in pins if pin["use"] in ("POWER", "GROUND")]
    findings: list[dict[str, Any]] = []
    uses = {pin["use"] for pin in supply}
    for use, code in (("POWER", "no_power_pin"), ("GROUND", "no_ground_pin")):
        if use not in uses:
            findings.append(
                {
                    "code": code,
                    "pin": None,
                    "message": f"no PIN with USE {use} in the abstract",
                }
            )
    for pin in supply:
        if read_back.get(pin["name"]) != pin["use"]:
            findings.append(
                {
                    "code": "use_not_written",
                    "pin": pin["name"],
                    "message": (
                        f"PIN {pin['name']}: expected USE {pin['use']} in the "
                        f"written file, found {read_back.get(pin['name'])!r}"
                    ),
                }
            )
        if pin["geometry_source"] != "drawn":
            findings.append(
                {
                    "code": "port_not_drawn",
                    "pin": pin["name"],
                    "message": (
                        f"PIN {pin['name']}: PORT geometry is "
                        f"{pin['geometry_source']!r}, not drawn layout geometry"
                    ),
                }
            )
    return {
        "status": "fail" if findings else "pass",
        "findings": findings,
        "pins": [
            {
                "name": pin["name"],
                "use": pin["use"],
                "use_read_back": read_back.get(pin["name"]),
                "layer": pin["lef_layer"],
                "geometry_source": pin["geometry_source"],
            }
            for pin in supply
        ],
    }
