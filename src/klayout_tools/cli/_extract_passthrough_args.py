"""The ``klt extract`` options that ``klt pex`` forwards verbatim (issue #8406).

Each option's argparse attributes (``dest`` / ``type`` / ``default`` /
``choices`` / ``action`` / ``metavar``) live here once. Both verbs register it
through :func:`add_shared_arg` with their own help prose, in their own order,
so an attribute change on ``klt extract`` reaches ``klt pex`` too. The same
idiom as :func:`klayout_tools.cli._batch_parser_args.add_wait_for_capacity_arg`.

Deliberately NOT here: ``--top``, ``--timeout-s`` and ``--backend``, which
both verbs spell the same but declare differently on purpose, and pex's own
``--tie-net`` / ``--resistance-network``. ``tests/test_extract_passthrough_args.py``
pins the membership.

``--top-cell-pins`` / ``--def-pins`` / ``--pin-source-cells`` (issue #9556)
are the three controls that decide *which net a promoted pin is*, beside the
``--pins`` / ``--rename-declared-pins`` pair that decide its name. Their
*values* are parsed by :mod:`klayout_tools.cli._declared_pin_parsing`, which
both verbs bind to their own error class.
"""

from __future__ import annotations

import argparse
from typing import Any

from ._arg_types import _parasitic_variant_arg

SHARED_EXTRACT_ARGS: dict[str, dict[str, Any]] = {
    "--deck-option": {
        "dest": "deck_options",
        "action": "append",
        "default": None,
        "metavar": "KEY=VALUE",
    },
    "--pins": {"default": None},
    "--rename-declared-pins": {
        "dest": "rename_declared_pins",
        "action": "store_true",
        "default": False,
    },
    "--top-cell-pins": {
        "dest": "top_cell_pins",
        "action": "store_true",
        "default": False,
    },
    "--def-pins": {"dest": "def_pins", "default": None, "metavar": "PATH"},
    "--pin-source-cells": {
        "dest": "pin_source_cells",
        "default": None,
        "metavar": "CELL[,CELL...]",
    },
    "--label-layer": {
        "dest": "label_layers",
        "action": "append",
        "default": None,
        "metavar": "ROLE=LAYER/DATATYPE",
    },
    "--device-model": {
        "dest": "device_models",
        "action": "append",
        "default": None,
        "metavar": "CLASS=SUBCKT",
    },
    "--critical-net": {
        "dest": "critical_nets",
        "action": "append",
        "default": None,
        "metavar": "NET",
    },
    "--critical-net-pattern": {
        "dest": "critical_net_patterns",
        "action": "append",
        "default": None,
        "metavar": "GLOB",
    },
    "--critical-net-all": {"dest": "critical_net_all", "action": "store_true"},
    "--critical-net-exclude": {
        "dest": "critical_net_excludes",
        "action": "append",
        "default": None,
        "metavar": "GLOB",
    },
    "--distributed-rc": {"dest": "distributed_rc", "action": "store_true"},
    "--resistance-graph": {"dest": "resistance_graph", "action": "store_true"},
    "--resistance-graph-r-cut": {
        "dest": "resistance_graph_r_cut",
        "type": float,
        "default": None,
        "metavar": "OHM",
    },
    "--resistance-graph-max-terminals": {
        "dest": "resistance_graph_max_terminals",
        "type": int,
        "default": None,
        "metavar": "N",
    },
    "--resistance-graph-max-cells": {
        "dest": "resistance_graph_max_cells",
        "type": int,
        "default": None,
        "metavar": "N",
    },
    "--resistance-graph-max-nodes": {
        "dest": "resistance_graph_max_nodes",
        "type": int,
        "default": None,
        "metavar": "N",
    },
    "--resistance-graph-max-edges": {
        "dest": "resistance_graph_max_edges",
        "type": int,
        "default": None,
        "metavar": "N",
    },
    "--resistance-graph-max-net-seconds": {
        "dest": "resistance_graph_max_net_seconds",
        "type": float,
        "default": None,
        "metavar": "SECONDS",
    },
    "--parasitic-variant": {
        "dest": "parasitic_variants",
        "type": _parasitic_variant_arg,
        "action": "append",
        "default": None,
        "metavar": "VARIANT",
    },
    "--substrate-tie-ohms": {
        "dest": "substrate_tie_ohms",
        "type": float,
        "default": None,
        "metavar": "OHM",
    },
    "--mom-rlc-net": {"dest": "mom_rlc_net", "default": None, "metavar": "NET"},
    "--mom-rlc-resistance-ohm": {
        "dest": "mom_rlc_resistance_ohm",
        "type": float,
        "default": None,
        "metavar": "OHM",
    },
    "--mom-rlc-capacitance-ff": {
        "dest": "mom_rlc_capacitance_ff",
        "type": float,
        "default": None,
        "metavar": "FF",
    },
    "--mom-rlc-inductance-nh": {
        "dest": "mom_rlc_inductance_nh",
        "type": float,
        "default": None,
        "metavar": "NH",
    },
    "--parasitics-file": {
        "dest": "parasitics_file",
        "default": None,
        "metavar": "PATH",
    },
    "--resistance-temperature-c": {
        "dest": "resistance_temperature_c",
        "type": float,
        "default": None,
        "metavar": "C",
    },
    "--resistance-tempco-file": {
        "dest": "resistance_tempco_file",
        "default": None,
        "metavar": "PATH",
    },
    "--engine": {"default": "klayout", "choices": ("klayout", "klayout-runset")},
    "--deck-file": {"dest": "deck_file", "default": None, "metavar": "PATH"},
    "--deck-var": {
        "dest": "deck_var",
        "action": "append",
        "metavar": "NAME=VALUE",
        "default": None,
    },
    "--device-param": {
        "dest": "device_params",
        "action": "append",
        "default": None,
        "metavar": "CLASS:PARAM=NAME[:SUFFIX]",
    },
    "--runset-timeout": {
        "dest": "runset_timeout",
        "type": float,
        "default": None,
        "metavar": "SECONDS",
    },
}


def add_shared_arg(parser: argparse.ArgumentParser, flag: str, *, help: str) -> None:
    """Register the shared option ``flag`` with verb-specific ``help``."""
    parser.add_argument(flag, **SHARED_EXTRACT_ARGS[flag], help=help)


def add_resistance_temperature_args(parser: argparse.ArgumentParser) -> None:
    """Register the resistance-temperature pair (issue #12122); both verbs
    take the same help."""
    add_shared_arg(
        parser,
        "--resistance-temperature-c",
        help=(
            "evaluate every parasitic sheet and via/contact resistance at this "
            "temperature (degrees C, -55 to 200) before anything is solved or "
            "reduced; requires --resistance-tempco-file (and, on `klt extract`, "
            "--parasitics). The written resistors hold at this one temperature. "
            "Capacitance and device parameters do not change. See "
            "docs/cli/extract.md, 'Parasitic resistance at a temperature'"
        ),
    )
    add_shared_arg(
        parser,
        "--resistance-tempco-file",
        help=(
            "JSON file of per-layer temperature coefficients: "
            "reference_temperature_c, and roles.<role> with tc1_per_c and an "
            "optional tc2_per_c2. Roles are poly, diffusion, metals[i], "
            "sub_metals[i], cuts[i], poly_contact and "
            "diffusion_contacts.nfet_sd/pfet_sd. A modelled role the file does "
            "not name is held at its reference resistance and reported. No "
            "coefficient is built in. Requires --resistance-temperature-c"
        ),
    )
