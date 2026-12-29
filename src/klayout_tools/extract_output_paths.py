"""Scope a ``klt extract`` report's output paths for emission (issues #9595,
#9639).

``run_extract`` returns the report with the *real* path of the netlist it wrote
(``netlist_path``), of each LEF an abstracted cell's pins came from
(``abstracted_cells[].lef_path``), of the deck ``--subcircuit`` sliced out
(``subcircuit.path``) and of the ``--resistance-subcircuit`` deck (issue
#10677): ``klt pex`` and the other in-process callers open that
file, and ``--check --rerun`` compares against it. An emitted ``--format json``
report is committed as evidence, where an absolute host path is the leak
``{path, scope}`` exists to avoid (``docs/json-contract.md``, "Path fields:
envelope vs. plain string").

:func:`scope_output_paths` is the one place that difference is closed, applied
at every point a report leaves the process (``klt extract``'s JSON and text
output, ``--backend batch``, the ``fresh`` report ``--check --rerun`` embeds).
It returns a copy, so the in-process report -- and the ``abstracted_cells``
list ``klt lvs`` shares -- is never mutated, and it is idempotent, so a report
that already carries envelopes (a batch runner's) passes through unchanged.

The envelope is anchored on the checkout containing the *input layout*, the
same root ``file`` and ``spef_path`` resolve against, so one report carries one
root throughout.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import env_provenance, env_provenance_repo


def scope_output_paths(report: Mapping[str, Any], layout: str) -> dict[str, Any]:
    """``report`` with ``netlist_path``, ``abstracted_cells[].lef_path``,
    ``subcircuit.path`` and ``resistance_subcircuit.path`` as ``{path, scope}``
    envelopes against the checkout containing ``layout``.

    A path becomes :func:`env_provenance.repo_relative_path`'s answer:
    ``{"path": <repo-relative>, "scope": "repo"}`` inside the checkout,
    ``{"path": None, "scope": "external"}`` outside it (or in a git-ignored
    directory, #9460). ``None`` stays a bare ``None`` -- ``netlist_path`` under
    ``--no-netlist``, ``lef_path`` of a cell no LEF supplied pins to -- never
    ``{"path": None, "scope": "absent"}``. A value that is already an envelope
    is left alone. Every other key is shared with ``report``, not copied.

    ``subcircuit`` is ``None`` without ``--subcircuit`` and stays so; its block
    is copied rather than rewritten in place (issue #9639).

    ``netlist_sha256``, ``netlist_normalized_sha256`` and ``subcircuit.sha256``
    are untouched: they bind the report to the written bytes whatever the scope.
    """
    repo_root = env_provenance_repo.checkout_root_for(layout)
    scoped = dict(report)
    if "netlist_path" in scoped:
        scoped["netlist_path"] = _scope(scoped["netlist_path"], repo_root)
    cells = scoped.get("abstracted_cells")
    if isinstance(cells, list):
        scoped["abstracted_cells"] = [
            _scope_lef_path(entry, repo_root) for entry in cells
        ]
    subcircuit = scoped.get("subcircuit")
    if isinstance(subcircuit, Mapping) and "path" in subcircuit:
        scoped["subcircuit"] = {
            **subcircuit,
            "path": _scope(subcircuit["path"], repo_root),
        }
    network = scoped.get("resistance_subcircuit")
    if isinstance(network, Mapping) and "path" in network:
        scoped["resistance_subcircuit"] = {
            **network,
            "path": _scope(network["path"], repo_root),
        }
    return scoped


def scope_batch_report(report: Mapping[str, Any], layout: str) -> dict[str, Any]:
    """Scope the collected runner report and version the shape the client emits."""
    scoped = scope_output_paths(report, layout)
    # Before schema 4 the runner also returned input paths as strings.
    if report["schema_version"] < 4:
        root = env_provenance_repo.checkout_root_for(layout)
        if "file" in scoped:
            scoped["file"] = _scope(scoped["file"], root)
        pdk = scoped.get("pdk")
        if isinstance(pdk, dict) and isinstance(pdk.get("root"), str):
            scoped["pdk"] = {**pdk, "root": _scope(pdk["root"], root)}
    # These conversions implement schema 7. A later schema bump needs its own
    # migration, and a newer runner keeps its own version.
    scoped["schema_version"] = max(report["schema_version"], 7)
    return scoped


def scope_rerun_fresh(
    fresh: Mapping[str, Any], layout: str, committed_netlist_path: Any
) -> dict[str, Any]:
    """The ``fresh`` report ``klt extract --check --rerun`` embeds (issue #9595):
    the emitted shape of the re-run's report, with ``netlist_path`` replaced by
    the committed report's own value.

    The re-run writes its netlist to a scratch directory that is deleted
    afterward, so the fresh ``netlist_path`` is an incidental path. The
    committed value stands in for it in whichever shape that report recorded --
    a ``{path, scope}`` envelope (``schema_version`` 6), a schema-<=5 plain
    string, or ``null`` -- so the field is never itself reported as drift. A
    ``--no-netlist`` run has no scratch netlist (its fresh ``netlist_path`` is
    ``None``) and is left as it is.
    """
    scoped = scope_output_paths(fresh, layout)
    if scoped.get("netlist_path") is not None:
        scoped["netlist_path"] = committed_netlist_path
    return scoped


def _scope(value: Any, repo_root: Any) -> Any:
    if isinstance(value, str):
        return env_provenance.repo_relative_path(value, repo_root=repo_root)
    return value


def _scope_lef_path(entry: Any, repo_root: Any) -> Any:
    if not isinstance(entry, Mapping) or "lef_path" not in entry:
        return entry
    return {**entry, "lef_path": _scope(entry["lef_path"], repo_root)}
