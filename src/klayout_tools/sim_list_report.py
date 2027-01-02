"""The committable ``outdir`` of a ``klt sim`` report.

Split out of :mod:`klayout_tools.sim` to keep that module within its
per-file size ceiling (the same move issue #4746 made with ``sim_slug.py``).
"""

from __future__ import annotations

from typing import Any

from . import env_provenance, env_provenance_repo


def scoped_outdir(
    outdir: str, checkout: env_provenance_repo.CheckoutRoot | None
) -> dict[str, Any]:
    """The artifacts directory ``outdir`` as the committable ``{path, scope}``
    object, normalised against the ``checkout`` containing the request
    (issues #9226, #10968).

    It is the *client's* directory, resolved the way the run itself resolved
    it -- never the string a collected worker report carries, which names a
    directory on the worker. ``scope`` is ``"repo"`` inside that checkout and
    ``"external"`` outside it (the absolute path is never emitted); an output
    follows the request's directory rather than its own ignore status, so the
    default, git-ignored ``.klt/sim`` keeps its handle. A request in no
    checkout is ``"external"`` wherever the output lies: the normaliser's
    ``None`` root would adopt whatever repository holds the *output*, and a
    reader, which resolves from the request, would open some other file.
    """
    return env_provenance.repo_relative_path(
        outdir,
        repo_root=env_provenance_repo.NO_REPO_ROOT
        if checkout is None
        else env_provenance_repo.output_root(checkout),
    )


def scope_list_outdir(
    report: dict[str, Any], outdir: str, request_dir: str
) -> dict[str, Any]:
    """Retype a deck-list / command-list report's top-level ``outdir`` to the
    committable ``{path, scope}`` shape (issue #9226), in place, and stamp
    the report with this client's ``sim.SCHEMA_VERSION``.

    ``outdir`` is the *client's* artifacts directory, resolved the way the
    run itself resolved it (:func:`scoped_outdir`), so a report collected
    from an older worker is emitted in the version this client speaks. A
    response that has no ``outdir`` (a deck dry run, a submit-only receipt)
    passes through untouched."""
    from .sim import SCHEMA_VERSION

    if "outdir" not in report:
        return report
    report["outdir"] = scoped_outdir(
        outdir, env_provenance.find_checkout_root(request_dir)
    )
    report["schema_version"] = SCHEMA_VERSION
    return report


def finish_commands(
    report: dict[str, Any], outdir: str, request_dir: str, request: dict[str, Any]
) -> dict[str, Any]:
    """:func:`scope_list_outdir` for a command-list report, once the batch
    job it names has its instance time from the fleet's ledger (issue
    #12524). The report says which backend ran it; only ``batch`` is read."""
    from .sim_batch_instance_time import attached

    attached(report, request, report.get("backend"))
    return scope_list_outdir(report, outdir, request_dir)
