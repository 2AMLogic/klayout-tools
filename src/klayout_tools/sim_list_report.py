"""The committable ``outdir`` of a ``klt sim`` deck-list / command-list report.

Split out of :mod:`klayout_tools.sim` to keep that module within its
per-file size ceiling (the same move issue #4746 made with ``sim_slug.py``).
"""

from __future__ import annotations

from typing import Any

from . import env_provenance, env_provenance_repo


def scope_list_outdir(
    report: dict[str, Any], outdir: str, request_dir: str
) -> dict[str, Any]:
    """Retype a deck-list / command-list report's top-level ``outdir`` to the
    committable ``{path, scope}`` shape (issue #9226), in place, and stamp
    the report with this client's ``sim.SCHEMA_VERSION``.

    ``outdir`` is the *client's* artifacts directory, resolved the way the
    run itself resolved it -- never the string a collected worker report
    carries, which names a directory on the worker. It is normalised against
    the checkout containing the request (``request_dir``), exactly as the
    corner path normalises its own path fields, so a report collected from
    an older worker is emitted in the version this client speaks. A response
    that has no ``outdir`` (a deck dry run, a submit-only receipt) passes
    through untouched."""
    from .sim import SCHEMA_VERSION

    if "outdir" not in report:
        return report
    report["outdir"] = env_provenance.repo_relative_path(
        outdir,
        repo_root=env_provenance_repo.output_root(
            env_provenance.find_checkout_root(request_dir)
        ),
    )
    report["schema_version"] = SCHEMA_VERSION
    return report
