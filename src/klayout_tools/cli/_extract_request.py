"""``klt extract``'s request-document half: the field table and the
``_apply_request`` normalizer (split out of ``cli/extract_cmd.py``, which is
under a file-size ratchet; the pure move offsets issue #9207's wiring,
following the precedent ``cli/_drc_request_fields.py``).

Both names are re-imported by ``cli/extract_cmd.py`` so its call sites and
the test suite keep importing them from there.
"""

from __future__ import annotations

import argparse
import os
from typing import Any

from .._jsonnum import is_int
from ..extract import REQUEST_SCHEMA, ExtractError, load_request_arg
from ..extract_on_resistance import on_resistance_option
from ..extract_openrcx import OPENRCX_ENGINE
from . import _request_document as reqdoc


def _on_resistance(args: argparse.Namespace) -> dict[str, Any] | None:
    """``run_extract``'s ``on_resistance`` value from the parsed flags."""
    return on_resistance_option(
        args.on_resistance_ports,
        args.on_resistance_channels,
        args.on_resistance_current,
        args.on_resistance_max_nodes,
    )


def _request_probes(request: dict) -> list[Any] | None:
    """The request document's ``probes`` -- an array of ``--probe`` spec
    strings and/or ``{"name", "layer", "x", "y"}`` objects (issue #2986),
    handed to the shared :func:`.._parsing.parse_probes` unchanged."""
    value = request.get("probes")
    if value is None:
        return None
    if not isinstance(value, list):
        raise ExtractError(
            "`klt extract` request field 'probes' must be an array of probe "
            f"objects or spec strings (got {type(value).__name__})"
        )
    return value


def _request_resistance_paths(request: dict) -> list[list[str]] | None:
    """The request document's ``resistance_paths`` -- an array of
    ``{"net_id": <int>, "from": <str>, "to": <str>}`` objects -- normalized
    into the ``[[NET_ID, FROM, TO], ...]`` argv encoding the repeatable
    ``--resistance-path`` flag accumulates (issue #2765), so both forms run
    through :func:`_parse_resistance_paths` unchanged."""
    value = request.get("resistance_paths")
    if value is None:
        return None
    expected = 'an array of {"net_id": int, "from": str, "to": str} objects'
    if not isinstance(value, list):
        raise ExtractError(
            f"`klt extract` request field 'resistance_paths' must be {expected}"
        )
    triples: list[list[str]] = []
    for entry in value:
        if (
            not isinstance(entry, dict)
            or set(entry) != {"net_id", "from", "to"}
            or not is_int(entry["net_id"])
            or not isinstance(entry["from"], str)
            or not isinstance(entry["to"], str)
        ):
            raise ExtractError(
                f"`klt extract` request field 'resistance_paths' must be "
                f"{expected} (got entry {entry!r})"
            )
        triples.append([str(entry["net_id"]), entry["from"], entry["to"]])
    return triples


def _request_int(request: dict, key: str) -> int | None:
    """``request[key]`` as an integer, or ``None`` when absent/``null``
    (``bool`` and non-integral numbers are rejected)."""
    value = request.get(key)
    if value is None:
        return None
    if not is_int(value):
        raise ExtractError(
            f"`klt extract` request field {key!r} must be an integer (got "
            f"{type(value).__name__}: {value!r})"
        )
    return value


#: Request document fields mapped to argparse destinations (issue #1867).
#: ``tests/test_extract.py`` checks coverage against the subparser.
_REQUEST_FIELD_DESTS = {
    "deck_vars": "deck_var",
    **{
        name: name
        for name in (
            "file",
            "deck",
            "output",
            "no_netlist",
            "progress",
            "top",
            "pdk",
            "pdk_root",
            "parasitics",
            "parasitics_file",
            "resistance_temperature_c",
            "resistance_tempco_file",
            "mom_net",
            "substrate_spreading",
            "spef",
            "report_parasitics",
            "critical_nets",
            "parasitics_nets",
            "critical_net_patterns",
            "critical_net_all",
            "critical_net_excludes",
            "parasitics_net_patterns",
            "strict_net_patterns",
            "fail_on_unmodelled",
            "parasitic_variants",
            "parasitics_top_cell_only",
            "parasitics_exclude_mom_cap_metal",
            "parasitics_delay",
            "resistance_graph",
            "resistance_graph_r_cut",
            "resistance_graph_max_terminals",
            "resistance_graph_max_cells",
            "resistance_graph_max_nodes",
            "resistance_graph_max_edges",
            "resistance_graph_max_net_seconds",
            "resistance_ports",
            "resistance_subcircuit",
            "on_resistance_ports",
            "on_resistance_channels",
            "on_resistance_current",
            "on_resistance_max_nodes",
            "load_solve",
            "distributed_rc",
            "substrate_tie_ohms",
            "resistance_paths",
            "resistance_path_max_nodes",
            "resistance_path_max_resistors",
            "mom_rlc_net",
            "mom_rlc_resistance_ohm",
            "mom_rlc_capacitance_ff",
            "mom_rlc_inductance_nh",
            "def_net_names",
            "def_net_connections",
            "net_names_from_lvs",
            "top_cell_pins",
            "pins",
            "def_pins",
            "rename_declared_pins",
            "tie_declared_pins",
            "safe_spice_names",
            "pin_source_cells",
            "deck_options",
            "label_layers",
            "label_scope",
            "device_models",
            "device_params",
            "probes",
            "defer_resistor_fixed_offset",
            "omit_dead_metal",
            "omit_nets",
            "abstract_cells",
            "abstract_cell_lef",
            "subcircuit",
            "subcircuit_output",
            "hierarchical_cells",
            "matched_groups",
            "engine",
            "deck_file",
            "runset_timeout",
        )
    },
}


def _apply_request(args: argparse.Namespace) -> argparse.Namespace:
    """Load the request document in ``args.file`` and return a namespace with
    its fields in place of the argv flags they mirror (issue #1867).

    Relative paths inside the document (``file``, ``output``, ``spef``,
    ``def_pins``, ``def_net_connections``, ``net_names_from_lvs``,
    ``abstract_cell_lef``, ``subcircuit_output``, ``parasitics_file``,
    ``resistance_tempco_file``, ``resistance_subcircuit``, ``pdk_root``) resolve
    against the document's own directory for the file form, or the current working
    directory for the stdin/inline forms -- ``klt lvs``'s convention, implemented
    by the same shared helper.

    Structured fields are normalized back into the exact argv encodings
    (``deck_options`` -> ``["KEY=VALUE", ...]``, ``matched_groups`` ->
    ``["NAME=A,B", ...]``, ``pins`` -> ``"A,B"``) rather than short-circuiting
    into ``run_extract``'s parameters directly, so the document form runs
    through this module's own ``_parse_*`` validation unchanged and both
    forms produce byte-identical reports by construction.
    """
    request, base_dir = load_request_arg(args.file)
    reqdoc.check_schema(
        request, expected=REQUEST_SCHEMA, verb="extract", error_cls=ExtractError
    )
    if request.get("engine") == OPENRCX_ENGINE:
        # Issue #12076: a field set of its own (`lefs`, `corners`, ...), which
        # `extract_openrcx` validates, so none of the mapping below applies.
        reqdoc.reject_argv_flags(args, verb="extract", error_cls=ExtractError)
        if args.file != "-" and os.path.isfile(args.file):
            # The directory the document was read from: `base_dir` folds `..`
            # textually, which after a symlink names a different one.
            base_dir = os.path.realpath(os.path.dirname(args.file) or os.curdir)
        openrcx = {"engine": OPENRCX_ENGINE, "openrcx_request": (request, base_dir)}
        return argparse.Namespace(**{**vars(args), **openrcx})
    reqdoc.check_known_fields(
        request, tuple(_REQUEST_FIELD_DESTS), verb="extract", error_cls=ExtractError
    )
    reqdoc.reject_argv_flags(args, verb="extract", error_cls=ExtractError)

    def _str(key: str) -> str | None:
        return reqdoc.get_str(request, key, verb="extract", error_cls=ExtractError)

    def _path(key: str) -> str | None:
        return reqdoc.get_path(
            request, key, base_dir=base_dir, verb="extract", error_cls=ExtractError
        )

    def _bool(key: str) -> bool:
        return reqdoc.get_bool(request, key, verb="extract", error_cls=ExtractError)

    def _number(key: str) -> float | None:
        return reqdoc.get_number(request, key, verb="extract", error_cls=ExtractError)

    def _str_list(key: str, *, paths: bool = False) -> list[str] | None:
        return reqdoc.get_str_list(
            request,
            key,
            verb="extract",
            error_cls=ExtractError,
            base_dir=base_dir if paths else None,
        )

    def _comma_joined(key: str) -> str | None:
        return reqdoc.get_comma_joined(
            request, key, verb="extract", error_cls=ExtractError
        )

    return argparse.Namespace(
        **{
            **vars(args),
            "file": _path("file"),
            "deck": _str("deck"),
            # `--engine`/`--deck-file`/`--deck-var`/`--runset-timeout` (issue
            # #5481). `engine` keeps the argv default when absent, so a
            # document that predates the key selects the curated engine.
            "engine": _str("engine") or args.engine,
            "deck_file": _path("deck_file"),
            "deck_var": reqdoc.get_str_map_as_pairs(
                request,
                "deck_vars",
                verb="extract",
                flag="--deck-var",
                error_cls=ExtractError,
            ),
            "runset_timeout": _number("runset_timeout"),
            "output": _path("output"),
            "no_netlist": _bool("no_netlist"),
            # Tri-state like the flag: absent keeps the stderr-is-not-a-TTY
            # auto default (issue #3181).
            "progress": _bool("progress") if "progress" in request else None,
            "top": _str("top"),
            "pdk": _str("pdk"),
            "pdk_root": _path("pdk_root"),
            "parasitics": _bool("parasitics"),
            "parasitics_file": _path("parasitics_file"),
            "resistance_temperature_c": _number("resistance_temperature_c"),
            "resistance_tempco_file": _path("resistance_tempco_file"),
            "mom_net": _str("mom_net"),
            "substrate_spreading": _str("substrate_spreading"),
            "spef": _path("spef"),
            "report_parasitics": (
                _str("report_parasitics") if "report_parasitics" in request else "full"
            ),
            "critical_nets": _str_list("critical_nets"),
            "parasitics_nets": _str_list("parasitics_nets"),
            "critical_net_patterns": _str_list("critical_net_patterns"),
            "critical_net_all": _bool("critical_net_all"),
            "critical_net_excludes": _str_list("critical_net_excludes"),
            "parasitics_net_patterns": _str_list("parasitics_net_patterns"),
            "strict_net_patterns": _bool("strict_net_patterns"),
            "fail_on_unmodelled": _bool("fail_on_unmodelled"),
            "parasitic_variants": _str_list("parasitic_variants"),
            "parasitics_top_cell_only": _bool("parasitics_top_cell_only"),
            "parasitics_exclude_mom_cap_metal": _bool(
                "parasitics_exclude_mom_cap_metal"
            ),
            "parasitics_delay": _str_list("parasitics_delay"),
            "resistance_graph": _bool("resistance_graph"),
            "resistance_graph_r_cut": _number("resistance_graph_r_cut"),
            **{
                key: _request_int(request, key)
                for key in request
                if key.startswith("resistance_graph_max_")
                and key != "resistance_graph_max_net_seconds"
            },
            # Issue #11175: seconds, so a number rather than an integer cap.
            "resistance_graph_max_net_seconds": _number(
                "resistance_graph_max_net_seconds"
            ),
            "resistance_ports": request.get("resistance_ports"),
            "resistance_subcircuit": _path("resistance_subcircuit"),
            "on_resistance_ports": request.get("on_resistance_ports"),
            "on_resistance_channels": request.get("on_resistance_channels"),
            "on_resistance_current": _number("on_resistance_current"),
            "on_resistance_max_nodes": _request_int(request, "on_resistance_max_nodes"),
            "load_solve": _path("load_solve"),
            "distributed_rc": _bool("distributed_rc"),
            "substrate_tie_ohms": _number("substrate_tie_ohms"),
            "resistance_paths": _request_resistance_paths(request),
            "resistance_path_max_nodes": _request_int(
                request, "resistance_path_max_nodes"
            ),
            "resistance_path_max_resistors": _request_int(
                request, "resistance_path_max_resistors"
            ),
            "mom_rlc_net": _str("mom_rlc_net"),
            "mom_rlc_resistance_ohm": _number("mom_rlc_resistance_ohm"),
            "mom_rlc_capacitance_ff": _number("mom_rlc_capacitance_ff"),
            "mom_rlc_inductance_nh": _number("mom_rlc_inductance_nh"),
            "def_net_names": _bool("def_net_names"),
            "def_net_connections": _path("def_net_connections"),
            "net_names_from_lvs": _path("net_names_from_lvs"),
            "top_cell_pins": _bool("top_cell_pins"),
            "pins": _comma_joined("pins"),
            "def_pins": _path("def_pins"),
            "rename_declared_pins": _bool("rename_declared_pins"),
            "tie_declared_pins": _bool("tie_declared_pins"),
            "safe_spice_names": _bool("safe_spice_names"),
            "pin_source_cells": _comma_joined("pin_source_cells"),
            "deck_options": reqdoc.get_str_map_as_pairs(
                request,
                "deck_options",
                verb="extract",
                flag="--deck-option",
                error_cls=ExtractError,
            ),
            "label_layers": reqdoc.get_label_layer_map_as_pairs(
                request,
                "label_layers",
                verb="extract",
                flag="--label-layer",
                error_cls=ExtractError,
            ),
            "label_scope": _str("label_scope"),
            "device_models": reqdoc.get_str_map_as_pairs(
                request,
                "device_models",
                verb="extract",
                flag="--device-model",
                error_cls=ExtractError,
            ),
            "device_params": _str_list("device_params"),
            "probes": _request_probes(request),
            "defer_resistor_fixed_offset": _bool("defer_resistor_fixed_offset"),
            "omit_dead_metal": _bool("omit_dead_metal"),
            "omit_nets": _bool("omit_nets"),
            "abstract_cells": _str_list("abstract_cells"),
            "abstract_cell_lef": _str_list("abstract_cell_lef", paths=True),
            "subcircuit": _str("subcircuit"),
            "subcircuit_output": _path("subcircuit_output"),
            "hierarchical_cells": _comma_joined("hierarchical_cells"),
            "matched_groups": reqdoc.get_group_map_as_pairs(
                request,
                "matched_groups",
                verb="extract",
                flag="--matched-group",
                error_cls=ExtractError,
            ),
        }
    )
