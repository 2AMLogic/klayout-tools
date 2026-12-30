"""The ``klt pex`` options of the merged runset route (issues #6559, #12071).

Kept out of :mod:`.pex_extract`, which is at its size ceiling -- the same
split :mod:`.pex_check` made for ``--check``. ``--engine``,
``--deck-file``, ``--deck-var``, ``--device-param`` and ``--runset-timeout``
are spelled as ``klt extract`` registers them (issues #5481, #5513); they
select the runset-engine route of :mod:`klayout_tools.pex_runset`, and
``--unmapped-net-resistance`` shapes the parasitic network the merged route
writes.
"""

from __future__ import annotations

import argparse

from .._extract_passthrough_args import add_shared_arg


def add_pex_runset_engine_args(pex_parser: argparse.ArgumentParser) -> None:
    """``--unmapped-net-resistance`` and ``--engine klayout-runset`` with its
    flags: the merged runset route's own options, in that order."""
    pex_parser.add_argument(
        "--unmapped-net-resistance",
        dest="unmapped_net_resistance",
        choices=("shielding", "unwritten"),
        default=None,
        metavar="FORM",
        help=(
            "how the merged runset route (--engine klayout-runset with --deck "
            "or --parasitics-file) writes the series R of a matched net no "
            "device terminal of which the terminal join could map (issue "
            "#12071). 'shielding' (the default) keeps one lumped R between "
            "the net's node and a separate hub holding its ground and "
            "coupling capacitors: no signal crosses it at DC, but in AC and "
            "transient analysis the capacitors' current does. For a "
            "capacitance to AC ground, above 1/(2 pi R C) the R screens the "
            "net's own capacitance and the net loads its driver as R rather "
            "than C; what a coupling capacitance presents also depends on the "
            "net at its other end. This can be optimistic for stability and "
            "delay. 'unwritten' writes no R for such a net and hangs its "
            "capacitors on its own node: no extracted R then screens them, and "
            "`extraction.net_correspondence.series_resistance[]` "
            'reports the R as not written (`topology` `"unwritten"`, '
            "`written_resistance_ohm` 0, `unwritten_resistance_ohm` the net's "
            "whole R). Nets with mapped terminals are written as a star either "
            "way. Whenever the 'shielding' form has a capacitor behind the R "
            "the report warns and names the nets (`extraction."
            "net_correspondence.shielding_resistance_nets`). A bare --attach "
            "refuses a form other than the submitted one. Refused by name on "
            "every other route. See docs/cli/pex.md, 'Runset engine'."
        ),
    )
    add_shared_arg(
        pex_parser,
        "--engine",
        help=(
            "which extractor produces the extracted leg (issue #6559). "
            "'klayout' (the default) is the curated --deck with lumped-RC "
            "parasitics, unchanged by this flag's existence. 'klayout-runset' "
            "extracts through the PDK's own KLayout LVS runset (--deck-file; "
            "`klt extract --engine klayout-runset`) -- the only way to reach "
            "a device family the curated deck declares no class for. Without "
            "--deck or --parasitics-file the leg is a device-level netlist "
            "with NO parasitics, so the report does not by itself satisfy "
            "docs/design-evidence-tiers.md T1 item 7. With either source (issue "
            "#6606) its lumped parasitic network is attached "
            "to the runset devices through a geometric net correspondence; "
            "nets that cannot be matched are listed in "
            "`extraction.net_correspondence`, never dropped. "
            "`extraction.engine`/`parasitics_carried`/`params_not_carried` "
            "say which leg this is. --critical-net* is honoured on the merged "
            "route (issue #11075: selectors resolve on the parasitic side) "
            "and refused on a plain runset leg, as is --unmapped-net-"
            "resistance (issue #12071: the form a net nothing mapped takes). "
            "Every other option only the "
            "parasitic-annotated engine can honour (--distributed-rc, "
            "--resistance-graph*, "
            "--mom-rlc-*, --parasitic-variant, --substrate-tie-ohms, "
            "--device-only-leg, --tie-net, --pdk, --pdk-root, ...) is "
            "refused by name, with or without --deck. "
            "See docs/cli/pex.md, 'Runset engine'."
        ),
    )
    add_shared_arg(
        pex_parser,
        "--deck-file",
        help=(
            "path to the PDK's KLayout LVS runset for --engine "
            "klayout-runset (issue #6559), spelled as on `klt extract` and "
            "`klt lvs`. Required under that engine, a usage error (exit 2) "
            "under any other. Recorded as an absolute path in a "
            "--submit-only manifest."
        ),
    )
    add_shared_arg(
        pex_parser,
        "--deck-var",
        help=(
            "extra '-rd NAME=VALUE' global passed to the runset (--engine "
            "klayout-runset only; issue #6559). Repeatable. A usage error "
            "(exit 2) under any other engine, or for a name the engine sets "
            "itself (input, schematic, report, top, topcell)."
        ),
    )
    add_shared_arg(
        pex_parser,
        "--device-param",
        help=(
            "with --engine klayout-runset, carry the measured KLayout "
            "parameter PARAM of device CLASS onto every `X` call of that "
            "class as `NAME=<value><SUFFIX>` (issues #5513, #6559); "
            "repeatable, e.g. `--device-param sg13_hv_nmos:W=w:u`. Passed "
            "through verbatim to `klt extract --device-param`. Without it "
            "each device simulates at the PDK subcircuit's own defaults, and "
            "`extraction.params_not_carried` names what is missing -- a "
            "delta over default-sized devices is not a parasitic delta. A "
            "usage error (exit 2) under any other engine."
        ),
    )
    add_shared_arg(
        pex_parser,
        "--runset-timeout",
        help=(
            "wall-clock budget for the runset subprocess (--engine "
            "klayout-runset only; default 600). A runset that exceeds it is "
            "an extraction failure (exit 1), never a partial netlist."
        ),
    )
