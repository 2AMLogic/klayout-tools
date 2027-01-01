"""``klt extract --omit-nets`` (issue #12481): drop the report's ``nets[]`` rows.

``nets[]`` is one row per extracted net. Under ``--abstract-cells`` on a routed
standard-cell block nearly all of them are anonymous ``$N`` nets with
``device_count: 0`` -- every device sits inside an abstracted cell -- and once
``--omit-dead-metal`` has dropped ``dead_metal[]`` they are most of a report
committed as a provenance record. ``$N`` numbers move whenever the layout
does, so the rows are also re-diffed in full on every regeneration. The
written netlist carries the same connectivity, and the report pins it with
``netlist_sha256`` and ``netlist_normalized_sha256``.

The omission is the last step of ``run_extract``: every count, warning,
digest and nested block is computed from the full rows first, so a flagged
report differs from an unflagged one in ``nets`` and ``nets_omitted`` only.
A reader that needs an anonymous net's identity without the rows (``klt
extract --check --rerun``, ``klt evidence canonicalize``) derives it from
``devices[]``; see :mod:`klayout_tools.extract_report_canonicalize`.

See ``docs/cli/extract.md``'s "Committing the report: ``--omit-nets``".
"""

from __future__ import annotations

from typing import Any


def omit_net_rows(report: dict[str, Any], omit: bool) -> dict[str, Any]:
    """``report`` with the ``nets_omitted`` echo placed right after ``nets``,
    and with ``nets`` emptied when ``omit`` is set.

    ``nets`` stays a list either way: ``klt signoff`` recognises an extract
    report by ``device_count`` plus a ``nets`` list, and a reader iterating
    the rows needs no new branch. ``net_count`` and ``pin_count`` are not
    touched, so under ``omit`` they are the real counts and no longer
    ``len(nets)``. ``nets_omitted`` is ``False`` on every other run, which
    is how a reader tells a report with no nets from one with no rows.

    A report without a ``nets`` key is returned with its keys unchanged.
    """
    compact: dict[str, Any] = {}
    for key, value in report.items():
        compact[key] = [] if omit and key == "nets" else value
        if key == "nets":
            compact["nets_omitted"] = omit
    return compact
