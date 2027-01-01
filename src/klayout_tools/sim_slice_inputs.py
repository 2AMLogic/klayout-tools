"""Did the slices of one request simulate the same files (issue #12425)?

``environment.request_identity`` covers how a request names its netlist, its
``netlist_overrides`` replacements and its model files, not what they held when
a job ran. Each slice report records digests of them. :func:`disagreements`
compares the slices with one another, and :func:`changed_since` compares them
with the files the request resolves to where they are merged, so a set that
agrees with itself but ran another circuit is not reported as this request's.
Contents are compared, not paths: a job may have run in another checkout.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from . import sim_merge
from .sim_slice_report import Slice

#: What the slices have to agree on besides their inputs, to be one run:
#: ``(where, key, label)``.
_AGREED = (
    ("report", "schema_version", "schema_version"),
    ("report", "netlist", "simulated netlist"),
    ("environment", "engine", "engine"),
    ("environment", "netlist_sha256", "netlist digest"),
)


def _netlist(environment: dict[str, Any]) -> Any:
    """The normalised identity of the netlist and its includes. A netlist with
    an include left to the executing host has none: its files' digests then."""
    identity = environment.get("netlist_identity")
    if identity is not None:
        return identity
    return [environment.get("netlist_sha256")] + [
        [entry.get("sha256"), entry.get("runner_sha256")]
        for entry in environment.get("netlist_closure") or []
    ]


def _replacements(environment: dict[str, Any]) -> list[tuple[str, str]]:
    block = environment.get("netlist_overrides") or {"subckt": []}
    return sorted(
        (entry["name"].lower(), entry["replacement_sha256"])
        for entry in block["subckt"]
    )


def _section_libraries(environment: dict[str, Any]) -> list[Any]:
    """Each per-section library's digest. Every slice lists the request's whole
    set, in one order; the paths beside them are the host's own."""
    return [
        entry.get("sha256") for entry in environment.get("corner_section_libs") or []
    ]


#: The simulated files, as an ``environment`` block records their contents.
_INPUTS: tuple[tuple[str, Callable[[dict[str, Any]], Any]], ...] = (
    ("netlist identity", _netlist),
    ("netlist_overrides replacement digest", _replacements),
    ("model library digest", lambda env: env.get("models_lib_sha256")),
    (
        "model parameter file digest",
        lambda env: env.get("models_param_file_sha256"),
    ),
    ("per-section model library digests", _section_libraries),
)


def _differing_inputs(
    part: Slice, environment: dict[str, Any], replacements: Any, source: str
) -> list[str]:
    """``part``'s inputs that are not those of ``environment``, which
    ``source`` names."""
    found = [
        (label, read(part.environment), read(environment)) for label, read in _INPUTS
    ]
    # Recorded beside the digests: what a replacement includes counts as well.
    mine = part.block.get("replacement_identities")
    found.append(("netlist_overrides replacement identity", mine, replacements))
    return [
        f"{part.path}: {label} {ours!r} differs from {theirs!r} in {source}"
        for label, ours, theirs in found
        if ours != theirs
    ]


def _edited_dependencies(parts: Sequence[Slice]) -> list[str]:
    """Model library dependencies that two slices read differently.

    Whole closures are not comparable: a slice lists only the sections it ran,
    and what one ``.lib`` card resolves to depends on the cards before it. Two
    facts are. A path relative to one root library is one file, whichever
    section reached it, so its digest may not change; and one sequence of cards
    resolves to one set of files. A slice without an observation (``null``)
    says nothing here.
    """
    from . import sim_model_closure  # reaches the runners, as _resolve's sim does

    digests: dict[tuple[str, str], tuple[str, Slice]] = {}
    resolutions: dict[tuple[tuple[str, str], ...], tuple[list[Any], Slice]] = {}
    problems: dict[str, None] = {}  # ordered, each once: sections share files
    for part in parts:
        for group in sim_model_closure.runner_closure(part.report) or []:
            for entry in group:
                for name, digest in entry["files"].items():
                    key = (entry["library"], name)
                    known, first = digests.setdefault(key, (digest, part))
                    if known != digest:
                        problems[
                            f"{part.path}: {entry['library']} dependency {name!r} "
                            f"has digest {digest}, {known} in {first.path}"
                        ] = None
            cards = tuple((entry["library"], entry["section"]) for entry in group)
            files = [sorted(entry["files"]) for entry in group]
            resolved, first = resolutions.setdefault(cards, (files, part))
            if resolved != files:
                problems[
                    f"{part.path}: the model cards {list(cards)} read files {files}, "
                    f"{resolved} in {first.path}"
                ] = None
    return list(problems)


def disagreements(parts: Sequence[Slice]) -> list[str]:
    """What the slices record differently, as one message per difference."""
    first = parts[0]
    problems = []
    for part in parts[1:]:
        for where, key, label in _AGREED:
            mine, theirs = (
                (p.report if where == "report" else p.environment).get(key)
                for p in (part, first)
            )
            if mine != theirs:
                problems.append(
                    f"{part.path}: {label} {mine!r} differs from {theirs!r} "
                    f"in {first.path}"
                )
        problems += _differing_inputs(
            part,
            first.environment,
            first.block.get("replacement_identities"),
            first.path,
        )
        if sim_merge._capture_only(part.report) != sim_merge._capture_only(
            first.report
        ):
            problems.append(
                f"{part.path}: coverage.capture_only differs from {first.path}"
            )
    return problems + _edited_dependencies(parts)


def changed_since(
    part: Slice, request_path: str, resolved: Any, ours: dict[str, Any]
) -> list[str]:
    """Inputs of ``part`` that are not what the request resolves to now.

    ``ours`` is the request's own :func:`klayout_tools.sim_slice.describe`. The
    files are digested as a local run digests them for its report.
    """
    from . import sim_model_digests, sim_param_file, sim_provenance
    from .sim_environment_report import NetlistDigests

    request, netlist_path = resolved.request, resolved.netlist_path
    netlist = NetlistDigests.capture(
        request, netlist_path, repo_root=resolved.repo_root
    )
    pin = sim_provenance.deck_pdk_root(resolved.provenance_pdk, resolved.engine)
    netlist.settle_runner_sha256(request, netlist_path, "local", pin)
    models = sim_model_digests.ModelInputDigests.capture(
        resolved.models_lib, (), resolved.corner_section_libs
    )
    environment = {
        "netlist_identity": resolved.netlist_identity,
        "netlist_sha256": netlist.sha256,
        **netlist.closure,
        "netlist_overrides": resolved.netlist_overrides_report,
        "models_lib_sha256": models.models_lib_sha256,
        **models.environment(repo_root=resolved.repo_root),
        **sim_param_file.param_file_environment(
            resolved.param_file, lambda path: {"path": path}
        ),
    }
    return _differing_inputs(
        part,
        environment,
        ours.get("replacement_identities"),
        f"the files {request_path} resolves to here",
    )
