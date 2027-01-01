"""``klt extract``'s ``--omit-nets`` flag (issue #12481).

Registered from
:func:`klayout_tools.cli.parsers.extract_args_part3.add_extract_args_part3`,
right after ``--omit-dead-metal``, the report compaction it is shaped like.
"""

from __future__ import annotations

import argparse


def add_omit_nets_arg(extract_parser: argparse.ArgumentParser) -> None:
    """Add the flag that drops the report's top-level ``nets[]`` rows."""
    extract_parser.add_argument(
        "--omit-nets",
        dest="omit_nets",
        action="store_true",
        help=(
            "emit the JSON response's top-level `nets` as an empty list and "
            "set `nets_omitted: true` (issue #12481). Use this when the "
            "report is committed as a provenance record: under "
            "--abstract-cells on a routed block nearly every row is an "
            "anonymous `$N` net with no device, renumbered whenever the "
            "layout changes, and the written netlist -- pinned by "
            "`netlist_sha256` -- carries the same connectivity. Every row is "
            "dropped, named nets and pins included. `net_count` and "
            "`pin_count` keep the real counts, so `net_count` is no longer "
            "`len(nets)`; the netlist, every other field (`devices[]`, "
            "`warnings[]`, `metrics`, `parasitics.nets[]`, both netlist "
            "digests) and the exit code are unchanged. Off by default: "
            "`nets[]` is complete and `nets_omitted` is `false`. `--check "
            "<report> --rerun` replays the flag from the committed "
            "`nets_omitted`, so a report committed with it shows no drift. "
            "See docs/cli/extract.md's 'Committing the report: `--omit-nets`' "
            "section."
        ),
    )
