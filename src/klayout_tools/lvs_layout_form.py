"""``request.layout.form`` for a pre-extracted layout netlist (issue #8306).

Split out of ``lvs.py`` so the per-file size ratchet holds; ``lvs.py`` imports
this module only inside the functions that use it (the same direction
``lvs_run_options`` documents), so the import graph stays acyclic. The echo and
replay twins live in ``lvs_replay`` beside the reference ones.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator, Mapping
from typing import Any

from .lvs_base import LvsError

LAYOUT_FORMS = ("plain-element", "subckt-call")


def _parse_layout_form(layout_spec: Mapping[str, Any]) -> str | None:
    """``request.layout.form`` (issue #8306), or ``None`` when omitted.

    ``"plain-element"`` is the existing behaviour spelled out; ``"subckt-call"``
    converts a pre-extracted simulation-form layout netlist (Magic's, for one)
    with the reference side's converter. Omitting the field keeps the #2972
    refusal of a simulation-form layout netlist.
    """
    if "form" not in layout_spec:
        return None
    form = layout_spec["form"]
    if form not in LAYOUT_FORMS:
        raise LvsError(
            f"request.layout.form must be one of "
            f"{', '.join(repr(f) for f in LAYOUT_FORMS)}, got {form!r}"
        )
    if "netlist" not in layout_spec:
        raise LvsError(
            "request.layout.form applies only to a pre-extracted "
            "layout.netlist; it cannot be combined with layout.file "
            "(inline extraction, which never writes the simulation form). "
            "Remove layout.form, or pass the extractor's netlist as "
            "layout.netlist"
        )
    return form


def _convert_layout_netlist(
    path: str,
    text: str,
    layout_spec: Mapping[str, Any],
    deck_options: Mapping[str, str] | None,
    card_sources: dict[tuple[str, str], str | None] | None = None,
) -> tuple[str, str, dict[str, str]]:
    """Issue #8306: convert a simulation-form layout netlist to the
    plain-element form with the reference side's converter. Returns the
    converted text, the temp file it was written to (the caller removes it)
    and, since issue #9361, the conversion's own
    :attr:`~klayout_tools.netlist_normalize.ReferenceConversion.placeholder_value_classes`
    -- ``{"<device class>": "resistor"|"capacitor"}`` for every converted
    resistor/capacitor card whose value token is the literal ``0``
    placeholder, which ``run_lvs`` then excludes from the compare exactly as
    it does a reference-side one (``lvs_placeholder_values``).
    ``card_sources`` collects each emitted card's source card (issue #10568)."""
    import tempfile

    from .lvs_runset_top import resolve_relative_includes
    from .netlist_normalize import NormalizeError, convert_reference_netlist

    # KLayout will read the converted text from a different directory.
    text = resolve_relative_includes(text, os.path.dirname(os.path.realpath(path)))
    try:
        conversion = convert_reference_netlist(
            text,
            deck=layout_spec.get("deck"),
            device_map=layout_spec.get("device_map"),
            deck_options=deck_options,
            card_sources=card_sources,
        )
    except NormalizeError as exc:
        raise LvsError(
            f"could not convert subckt-call layout netlist '{path}' to "
            f"plain-element form: {exc}"
        ) from exc
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".spice", delete=False, encoding="utf-8"
    ) as tmp:
        tmp.write(conversion.text)
    return conversion.text, tmp.name, dict(conversion.placeholder_value_classes)


def _reject_subckt_call_layout_netlist(path: str, text: str) -> None:
    """Issue #2972: the layout-side twin of `read_reference_netlist`'s
    simulation-form guard. `klt extract --pdk` writes PDK-bound MOS `X` cards;
    read back unguarded they are undefined-subcircuit instances (zero layout
    devices, a topology cascade) rather than a form-mismatch error."""
    from .netlist_normalize import detect_subckt_call_devices

    offending = detect_subckt_call_devices(text)
    if offending:
        raise LvsError(
            f"layout netlist '{path}' is in the simulation "
            f"(subcircuit-call) form: it instantiates curated PDK device "
            f"subcircuit(s) {', '.join(offending)} via undefined 'X' cards, "
            "which 'klt lvs' cannot compare as extracted plain-element "
            "devices (it would silently read as zero layout devices and "
            "report a topology mismatch). Re-extract the layout without "
            "'--pdk' (plain-element M-cards) -- see docs/cli/lvs.md, "
            '"Netlist form".'
        )


def _prepare_layout_netlist(
    form: str | None,
    path: str,
    text: str,
    layout_spec: Mapping[str, Any],
    deck_options: Mapping[str, str] | None,
    card_sources: dict[tuple[str, str], str | None] | None = None,
) -> tuple[str, str, dict[str, str]]:
    """``(text, read_path, placeholder_value_classes)`` of the layout netlist
    to hand the SPICE reader: converted (``read_path`` a temp file, see
    :func:`_discard_temp`) for ``form == "subckt-call"``, else the original
    after the #2972 refusal (and no placeholder classes)."""
    if form == "subckt-call":
        return _convert_layout_netlist(
            path, text, layout_spec, deck_options, card_sources
        )
    _reject_subckt_call_layout_netlist(path, text)
    return text, path, {}


def _discard_temp(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


@contextlib.contextmanager
def _prepared_layout_netlist(
    form: str | None,
    path: str,
    text: str,
    layout_spec: Mapping[str, Any],
    deck_options: Mapping[str, str] | None,
    card_sources: dict[tuple[str, str], str | None] | None = None,
) -> Iterator[tuple[str, str, dict[str, str]]]:
    """:func:`_prepare_layout_netlist`, owning the converted temp file's
    lifetime (issue #8352): it is removed when the ``with`` block exits, however
    the body leaves it, so a check the caller runs between the conversion and
    the SPICE read cannot leak it."""
    text, read_path, placeholder_value_classes = _prepare_layout_netlist(
        form, path, text, layout_spec, deck_options, card_sources
    )
    try:
        yield text, read_path, placeholder_value_classes
    finally:
        if read_path != path:
            _discard_temp(read_path)
