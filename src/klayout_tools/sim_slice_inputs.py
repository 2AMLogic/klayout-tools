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

import os
from collections.abc import Callable, Sequence
from typing import Any

from ._provenance import sha256_file
from .sim_slice import ambient_init
from .sim_slice_report import Slice

#: What the slices have to agree on besides their inputs, to be one run:
#: ``(where, key, label)``.
_AGREED = (
    ("report", "schema_version", "schema_version"),
    ("environment", "engine", "engine"),
)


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
    ("netlist identity", lambda env: env.get("netlist_identity")),
    ("netlist digest", lambda env: env.get("netlist_sha256")),
    (
        "netlist identity (local includes)",
        lambda env: env["slice"]["netlist_closure_sha256"],
    ),
    ("netlist_overrides replacement digest", _replacements),
    (
        "netlist_overrides replacement identity",
        lambda env: env["slice"].get("replacement_identities"),
    ),
    ("model library digest", lambda env: env.get("models_lib_sha256")),
    (
        "model parameter file digest",
        lambda env: env.get("models_param_file_sha256"),
    ),
    ("per-section model library digests", _section_libraries),
)


def _differing_inputs(
    part: Slice, environment: dict[str, Any], source: str
) -> list[str]:
    """``part``'s inputs that are not those of ``environment``, which
    ``source`` names."""
    found = (
        (label, read(part.environment), read(environment)) for label, read in _INPUTS
    )
    return [
        f"{part.path}: {label} {ours!r} differs from {theirs!r} in {source}"
        for label, ours, theirs in found
        if ours != theirs
    ]


def _library_files(resolved: Any) -> dict[str, str]:
    """The file behind each root library name a closure uses.

    A name is a place in the request, and one file can fill several:
    ``models.lib`` is often a per-section library as well.
    """
    named = {"models.lib": resolved.models_lib} | {
        f"corner_section_libs[{index}]": path
        for index, path in enumerate(resolved.corner_section_libs)
    }
    return {name: os.path.realpath(path) for name, path in named.items() if path}


def _edited_dependencies(parts: Sequence[Slice], resolved: Any) -> list[str]:
    """Model library dependencies that two slices read differently.

    Whole closures are not comparable: a slice lists only the sections it ran,
    and what one ``.lib`` card resolves to depends on the cards before it. Two
    facts are. A path relative to a root library's directory is one file,
    whichever library or section reached it, so its digest may not change; and
    one sequence of cards resolves to one set of files. Root libraries are told
    apart by the file the request resolves them to, not by their name in the
    report. A slice without an observation (``null``) says nothing here.
    """
    from . import sim_model_closure  # reaches the runners, as _resolve's sim does

    roots = _library_files(resolved)
    digests: dict[str, tuple[str, Slice]] = {}
    resolutions: dict[tuple[tuple[str, str], ...], tuple[list[Any], Slice]] = {}
    problems: dict[str, None] = {}  # ordered, each once: sections share files
    for part in parts:
        for group in sim_model_closure.runner_closure(part.report) or []:
            unknown = sorted({entry["library"] for entry in group} - roots.keys())
            if unknown:
                problems[
                    f"{part.path}: environment.model_library_closure names "
                    f"{unknown}, which this request does not declare"
                ] = None
                continue
            for entry in group:
                base = os.path.dirname(roots[entry["library"]])
                for name, digest in entry["files"].items():
                    file = os.path.normpath(os.path.join(base, name))
                    known, first = digests.setdefault(file, (digest, part))
                    if known != digest:
                        problems[
                            f"{part.path}: {entry['library']} dependency {name!r} "
                            f"has digest {digest}, {known} in {first.path}"
                        ] = None
            cards = tuple(
                (roots[entry["library"]], entry["section"]) for entry in group
            )
            files = [sorted(entry["files"]) for entry in group]
            before, first = resolutions.setdefault(cards, (files, part))
            if before != files:
                shown = [(entry["library"], entry["section"]) for entry in group]
                problems[
                    f"{part.path}: the model cards {shown} read files {files}, "
                    f"{before} in {first.path}"
                ] = None
    return list(problems)


def disagreements(parts: Sequence[Slice], resolved: Any) -> list[str]:
    """What the slices of the request ``resolved`` record differently, as one
    message per difference."""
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
        # Compared between the slices only: nothing is simulated where they merge.
        mine, theirs = (
            ambient_init(p.environment.get("ngspice_init")) for p in (part, first)
        )
        if mine != theirs:
            problems.append(
                f"{part.path}: read {mine or 'no ~/.spiceinit'}, where "
                f"{first.path} read {theirs or 'no ~/.spiceinit'}; declare the "
                "needed lines in options.ngspice_init so that every job uses them"
            )
        problems += _differing_inputs(part, first.environment, first.path)
    return problems + _edited_dependencies(parts, resolved)


def changed_since(
    part: Slice, request_path: str, resolved: Any, ours: dict[str, Any]
) -> list[str]:
    """Inputs of ``part`` that are not what the request resolves to now.

    ``ours`` is the request's own :func:`klayout_tools.sim_slice.describe`. The
    files are digested as a local run digests them for its report.
    """
    from . import sim_model_digests

    models = sim_model_digests.ModelInputDigests.capture(
        resolved.models_lib, (), resolved.corner_section_libs
    )
    environment = {
        "slice": ours,
        "netlist_identity": resolved.netlist_identity,
        "netlist_sha256": sha256_file(resolved.netlist_path),
        "netlist_overrides": resolved.netlist_overrides_report,
        "models_lib_sha256": models.models_lib_sha256,
        **models.environment(repo_root=resolved.repo_root),
        "models_param_file_sha256": sha256_file(resolved.param_file),
    }
    return _differing_inputs(
        part,
        environment,
        f"the files {request_path} resolves to here",
    )
