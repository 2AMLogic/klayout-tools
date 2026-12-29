"""``request.options.from_synthesize`` for ``klt functional-verification``
(issue #5684): re-simulate the netlist a ``klt synthesize`` run produced,
with the report's own ``netlist_sha256`` as a mandatory, fail-closed gate.

Also home of :func:`_resolve_sources` (moved out of the oversized
``functional_verification`` module, which re-exports it), since the
effective source list is where the verified netlist is prepended.

The hash gate is the point: ``klt synthesize`` claims a fresh directory per
run, so a stale netlist left in the build tree by an earlier run would
otherwise re-simulate cleanly -- a pass on gates nobody produced. Every
refusal here is a request error (exit 1), never ``status: "fail"``: a netlist
that failed the gate never ran.
"""

from __future__ import annotations

import os
from typing import Any

from ._provenance import sha256_file
from ._report_verify import hash_check, load_committed_report, resolve_committed_path
from .functional_verification_base import (
    FunctionalVerificationError,
)
from .pdk_cell_models import file_identity
from .request_paths import resolve_readable_files, resolve_request_path

FROM_SYNTHESIZE_KEYS = ("report", "netlist")


def _request_relative(entry: str, request_dir: str, field: str = "request path") -> str:
    """The one place a request-relative path is anchored (#5673 constraint).

    ``$VAR`` / ``~`` are expanded first (issue #5678), the same convention
    ``klt lvs`` / ``drc`` / ``extract`` / ``sim`` document.
    """
    return os.path.abspath(
        resolve_request_path(entry, request_dir, FunctionalVerificationError, field)
    )


def _resolve_sources(
    sources: Any, request_dir: str, *, optional: bool = False
) -> list[str]:
    """Validate ``request.sources`` and resolve each entry to an absolute,
    readable path (relative to ``request_dir`` -- the same convention every
    other request-taking verb uses). ``optional`` (set only when
    ``options.from_synthesize`` is present) lets it be absent or empty."""
    if sources is None and not optional:
        raise FunctionalVerificationError("request is missing required field: sources")
    if optional and (sources is None or sources == []):
        return []
    if not isinstance(sources, list) or not sources:
        raise FunctionalVerificationError(
            "request.sources must be a non-empty array of paths"
        )
    if not all(isinstance(entry, str) and entry for entry in sources):
        raise FunctionalVerificationError(
            "request.sources entries must be non-empty strings"
        )

    try:
        return resolve_readable_files(
            sources,
            request_dir,
            FunctionalVerificationError,
            field="request.sources entry",
            noun="RTL source",
        )
    except FunctionalVerificationError as exc:
        exc.carried = tuple(sources)
        raise


def has_from_synthesize(options: Any) -> bool:
    return isinstance(options, dict) and "from_synthesize" in options


def _validate_option(raw: Any) -> tuple[str, str | None]:
    if not isinstance(raw, dict):
        raise FunctionalVerificationError(
            "request.options.from_synthesize must be a JSON object "
            '{"report": <path>, "netlist": <path>|null}'
        )
    unknown = sorted(set(raw) - set(FROM_SYNTHESIZE_KEYS))
    if unknown:
        raise FunctionalVerificationError(
            f"request.options.from_synthesize has unknown key(s): {', '.join(unknown)}"
        )
    report = raw.get("report")
    if not isinstance(report, str) or not report:
        raise FunctionalVerificationError(
            "request.options.from_synthesize.report must be a non-empty path"
        )
    netlist = raw.get("netlist")
    if netlist is not None and (not isinstance(netlist, str) or not netlist):
        raise FunctionalVerificationError(
            "request.options.from_synthesize.netlist must be a non-empty path or null"
        )
    return report, netlist


def resolve_from_synthesize(
    options: Any,
    request_dir: str,
    hdl_toplevel: str,
    envelope,
    *,
    pdk_cell_library: str | None = None,
    verify_synthesis_pin: bool = True,
) -> tuple[str, dict[str, Any]] | None:
    """Resolve and verify ``options.from_synthesize``.

    Returns ``(netlist_path, response_block)`` or ``None`` when the key is
    absent. Raises ``FunctionalVerificationError`` on any failure to verify;
    runs before any build.

    ``pdk_cell_library`` (issue #5782, the request's ``pdk.cell_library``)
    adds the deck cross-check against the loaded report's
    ``provenance.deck.name`` prefix: models resolved for a library the
    netlist does not instantiate would not elaborate, and the report is
    already loaded here, so the check needs no second read.
    """
    if not has_from_synthesize(options):
        return None
    report_rel, netlist_rel = _validate_option(options["from_synthesize"])
    report_path = _request_relative(
        report_rel, request_dir, "options.from_synthesize.report"
    )
    report = load_committed_report(report_path, FunctionalVerificationError)
    if "netlist_path" not in report:
        raise FunctionalVerificationError(
            f"options.from_synthesize.report '{report_rel}' is not a klt "
            "synthesize report (no netlist_path)"
        )
    if pdk_cell_library is not None:
        from .functional_verification_pdk import check_deck_cell_library

        check_deck_cell_library(pdk_cell_library, report)
    report_top = report.get("hdl_toplevel")
    if report_top != hdl_toplevel:
        raise FunctionalVerificationError(
            f"options.from_synthesize.report synthesized hdl_toplevel "
            f"{report_top!r}, but the request's hdl_toplevel is {hdl_toplevel!r}"
        )
    override = (
        _request_relative(netlist_rel, request_dir, "options.from_synthesize.netlist")
        if netlist_rel
        else None
    )
    netlist = resolve_committed_path(
        report["netlist_path"], report_path=report_path, override=override
    )
    if netlist is None:
        raise FunctionalVerificationError(
            "options.from_synthesize.report records no resolvable netlist_path "
            "(scope 'external'/'absent'); set options.from_synthesize.netlist "
            "to the netlist file"
        )
    netlist = os.path.abspath(netlist)
    if not os.path.isfile(netlist):
        raise FunctionalVerificationError(
            f"options.from_synthesize netlist not found: {netlist}"
        )
    expected = report.get("netlist_sha256")
    check = hash_check("netlist_sha256", expected, sha256_file(netlist))
    # A run requires the synthesis pin. An FV check compares the same file
    # to the FV report's own pin, even when synthesis has since been rerun.
    if verify_synthesis_pin and not check["match"]:
        why = (
            "the report records no netlist_sha256"
            if expected is None
            else "the netlist is not the one that run produced"
        )
        raise FunctionalVerificationError(
            f"options.from_synthesize netlist_sha256 mismatch ({why}): "
            f"expected {check['expected']}, actual {check['actual']}"
        )
    return netlist, {
        "report": envelope(report_path),
        "netlist": envelope(netlist),
        "netlist_sha256": check["actual"],
        "hash_check": check,
    }


def resolve_sources_with_synthesize(
    request_doc: dict[str, Any],
    request_dir: str,
    hdl_toplevel: str,
    envelope,
    *,
    pdk_input: Any = None,
    verify_synthesis_pin: bool = True,
) -> tuple[
    list[str],
    dict[str, Any] | None,
    dict[str, Any] | None,
    str | None,
    dict[str, str],
]:
    """The effective ``sources``, the response block, the PDK install the cell
    models came from, one of those models, and the caller entries folded into a
    model: ``(sources, block, pdk_info, pdk_model_path, moved)``. ``block`` is
    ``None`` when ``options.from_synthesize`` is unused.

    Composition order (issue #5782): ``[verified netlist, *resolved PDK cell
    models, *caller sources]`` -- netlist and models both precede the
    testbench's own sources, and the models' own order is the resolver's
    dependency order (UDP files before ``<lib>.v``). A model the
    caller lists in ``sources`` through a symlink or hard link also compiles
    once; ``moved`` maps each such entry's path to the model that replaced it.

    ``pdk_input`` is the merged :class:`~.functional_verification_pdk.PdkInput`
    or ``None`` (no pdk input: byte-identical to before the issue).

    ``pdk_info`` (issue #9591) is :func:`klayout_tools.pdk.find_pdk`'s own
    dict for the install the models were resolved from -- the one lookup the
    run makes, so ``provenance.pdk`` names the install whose models ran and
    never a second resolution that could land elsewhere. ``None`` exactly
    when ``pdk_input`` is ``None`` (nothing was resolved).

    ``pdk_model_path`` (issue #9600) is the first resolved model file -- the one
    the shared formatter realpath-resolves to learn whether the models live in
    a *different* PDK variant tree than ``pdk_info`` names (``linked_trees``).
    ``None`` exactly when ``pdk_info`` is. A resolver never returns an empty
    model list (the convention path always yields ``<lib>.v``; a descriptor's
    ``views.<lib>.verilog`` must be non-empty), so ``models[0]`` always exists."""
    synth = resolve_from_synthesize(
        request_doc.get("options"),
        request_dir,
        hdl_toplevel,
        envelope,
        verify_synthesis_pin=verify_synthesis_pin,
        pdk_cell_library=(pdk_input.cell_library if pdk_input is not None else None),
    )
    sources = _resolve_sources(
        request_doc.get("sources"), request_dir, optional=synth is not None
    )
    if pdk_input is None:
        if synth is None:
            return sources, None, None, None, {}
        return [synth[0], *sources], synth[1], None, None, {}
    from .functional_verification_pdk import resolve_pdk_cell_models

    models, pdk_info = resolve_pdk_cell_models(pdk_input)
    # A model the caller already listed in ``sources`` compiles once, in the
    # resolver's dependency order -- the caller's copy moves to the model
    # block rather than staying put (which would leave ``<lib>.v`` compiling
    # before the UDPs it instantiates).
    model_files = {file_identity(model): model for model in models}
    kept: list[str] = []
    moved: dict[str, str] = {}
    for source in sources:
        model = model_files.get(file_identity(source))
        if model is None:
            kept.append(source)
        else:
            moved[source] = model
    if synth is None:
        return [*models, *kept], None, pdk_info, models[0], moved
    return [synth[0], *models, *kept], synth[1], pdk_info, models[0], moved


def with_from_synthesize(
    report: dict[str, Any], block: dict[str, Any] | None
) -> dict[str, Any]:
    """Attach the additive ``from_synthesize`` response block (in place)."""
    if block is not None:
        report["from_synthesize"] = block
    return report
