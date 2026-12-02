"""Netgen direct-source inputs and library SHA-256 verification (issue #8306).

When ``request.layout.form`` is ``"subckt-call"`` on ``engine == "netgen"``
against a ``reference.form == "gate-level-verilog"`` reference with no
KLayout-side netlist flattening or combining requested, native Netgen can read
the original Magic-style SPICE layout, the resolved SPICE/CDL cell libraries in
declared order, and the reference Verilog directly instead of KLayout's
pin-only stub conversion.

For saved reports, ``provenance.pin_order_sources`` records each read library's
raw SHA-256 digest and the ``.include``/``.inc`` files Netgen follows from it,
and ``klt lvs --check`` verifies those digests alongside the layout,
reference, and deck hashes.

Netgen reads those original files, so the in-memory preparation of the
gate-level path (power-only pruning, ``assign`` port-alias joins) never
reaches it: :func:`discard_unseen_preparation` drops those disclosures on this
path rather than claim a transform the compare did not see.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any, NamedTuple

from ._digest import sha256_file
from ._report_verify import get_path, hash_check, resolve_committed_path
from ._report_verify_hints import input_not_found_entry
from .extract_netlist_write import write_spice_netlist
from .lvs_base import LvsError
from .lvs_include_closure import closure_failure_reason
from .pdk_root_token import (
    expand_pdk_root_token,
    is_pdk_root_token,
    tokenise_pdk_path,
)
from .sim_staging import IncludeStagingError, host_resolved_roots, stage_netlist

_FIND_CELL_PROC = """\
proc klt_find_cell {fnum target side} {
    set clist [cells list $fnum]
    set idx [lsearch -exact $clist $target]
    if {$idx < 0} {
        set idx [lsearch -nocase -exact $clist $target]
    }
    if {$idx < 0} {
        puts stderr "Cannot find cell $target in $side netlist"
        quit
    }
    return [lindex $clist $idx]
}"""


class NetgenSourceInputs(NamedTuple):
    """Original source files handed directly to ``netgen -batch source``."""

    layout_path: str
    layout_top: str
    library_paths: tuple[str, ...]
    reference_path: str
    reference_top: str


def netgen_source_inputs(
    *,
    request: Mapping[str, Any],
    opts: Any,
    layout_hash_source: Any,
    layout_circuit: Any,
    ref_stage: Any,
    reference_circuit: Any,
) -> NetgenSourceInputs | None:
    """Return direct source inputs for Netgen when opted into ``subckt-call``
    layout + ``gate-level-verilog`` reference without a requested KLayout-side
    transform (flattening, combining, stack normalisation); otherwise ``None``
    (the existing serialized-SPICE path, which carries the transformed
    netlists)."""
    layout_spec = request.get("layout")
    reference_spec = request.get("reference")
    if not isinstance(layout_spec, Mapping) or not isinstance(reference_spec, Mapping):
        return None
    if layout_spec.get("form") != "subckt-call" or ref_stage is None:
        return None
    if ref_stage.reference_form != "gate-level-verilog":
        return None
    if (
        opts.flatten_layout
        or opts.flatten_reference
        or opts.combine_devices_enabled
        or opts.combine_devices_per_circuit is not None
        or opts.normalize_stacks
    ):
        return None
    return NetgenSourceInputs(
        layout_path=os.path.abspath(layout_hash_source),
        layout_top=layout_spec.get("top") or layout_circuit.name,
        library_paths=tuple(
            os.path.abspath(entry["path"])
            for entry in ref_stage.reference_pin_order_sources
        ),
        reference_path=os.path.abspath(ref_stage.reference_netlist_path),
        reference_top=reference_spec.get("top") or reference_circuit.name,
    )


def prepare_netgen_command(
    *,
    work_dir: str,
    binary: str,
    layout_netlist: Any,
    layout_circuit: Any,
    reference_netlist: Any,
    reference_circuit: Any,
    setup_file: str | None,
    log_path: str,
    source_inputs: NetgenSourceInputs | None,
    tcl_word: Callable[[str], str],
) -> list[str]:
    """Build the ``netgen`` argv under ``work_dir``: direct ``source <run.tcl>``
    when ``source_inputs`` is given, else the serialized-SPICE ``lvs`` call."""
    if source_inputs is not None:
        empty_verilog = os.path.join(work_dir, "empty.v")
        open(empty_verilog, "w", encoding="utf-8").close()
        setup_arg = tcl_word(os.path.abspath(setup_file)) if setup_file else '""'
        layout_top = tcl_word(source_inputs.layout_top)
        ref_top = tcl_word(source_inputs.reference_top)
        log_arg = tcl_word(log_path)
        lines = [
            _FIND_CELL_PROC,
            f"cd {tcl_word(os.path.dirname(source_inputs.layout_path))}",
            f"set circuit1 [readnet spice {tcl_word(source_inputs.layout_path)}]",
            f"set circuit2 [readnet verilog {tcl_word(empty_verilog)}]",
            *(
                f"readnet spice {tcl_word(lib_path)} $circuit2"
                for lib_path in source_inputs.library_paths
            ),
            f"readnet verilog {tcl_word(source_inputs.reference_path)} $circuit2",
            f"set cell1 [klt_find_cell $circuit1 {layout_top} layout]",
            f"set cell2 [klt_find_cell $circuit2 {ref_top} reference]",
            f"lvs [list $circuit1 $cell1] [list $circuit2 $cell2]"
            f" {setup_arg} {log_arg}",
        ]
        script_path = os.path.join(work_dir, "run.tcl")
        with open(script_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        return [binary, "-batch", "source", script_path]

    import klayout.db as kdb

    layout_path = os.path.join(work_dir, "layout.spice")
    reference_path = os.path.join(work_dir, "reference.spice")
    writer = kdb.NetlistSpiceWriter()
    writer.use_net_names = True
    try:
        for netlist, path, side in (
            (layout_netlist, layout_path, "layout"),
            (reference_netlist, reference_path, "reference"),
        ):
            write_spice_netlist(
                netlist, path, writer, f"klt lvs -- netgen engine {side} netlist"
            )
    except Exception as exc:
        raise LvsError(
            f"could not write a netlist for the netgen engine: {exc}"
        ) from exc
    return [
        binary,
        "-batch",
        "lvs",
        f"{layout_path} {layout_circuit.name}",
        f"{reference_path} {reference_circuit.name}",
        setup_file or "",
        log_path,
    ]


def tokenise_pdk_pin_order_sources(sources: Any, pdk_root: str | None) -> Any:
    """Issue #5812: ``pin_order_sources[].path`` (and each ``includes[].path``,
    #8306) for a file under the resolved PDK root is recorded as
    ``"$PDK_ROOT/<relative>"`` (the token ``portable_paths`` already produces)
    rather than an absolute host path, so a committed report does not leak the
    PDK's install location. Paths outside the PDK root (caller-supplied
    ``reference.pin_order_files``) are left absolute -- ``portable_paths: true``
    still handles those. Same types, no new fields beyond ``includes``; the
    compare itself already ran on the real paths."""
    if not pdk_root or not isinstance(sources, list):
        return sources

    def tokenise(item: Any) -> Any:
        if not isinstance(item, dict):
            return item
        path, includes = item.get("path"), item.get("includes")
        if isinstance(path, str) and os.path.isabs(path):
            item = {**item, "path": tokenise_pdk_path(path, pdk_root)}
        if isinstance(includes, list):
            item = {**item, "includes": [tokenise(inc) for inc in includes]}
        return item

    return [tokenise(entry) for entry in sources]


def discard_unseen_preparation(
    source_inputs: NetgenSourceInputs | None, *disclosures: list[Any]
) -> None:
    """Empty each ``disclosures`` list in place when Netgen reads the original
    files (``source_inputs`` given).

    They describe in-memory transforms of KLayout's netlists
    (``topology.power_only_pruned``, ``topology.reference_port_alias_joined``).
    Netgen compared the files before any of them ran, so reporting one would
    claim a prune or join the compare never saw -- the very instance it names
    was compared. A serialized-SPICE run hands Netgen the transformed
    netlists, and keeps its disclosures."""
    if source_inputs is not None:
        for entries in disclosures:
            entries.clear()


def library_hash_record(path: str) -> dict[str, Any]:
    """The digest keys of one ``provenance.pin_order_sources`` entry.

    Netgen follows a library's ``.include``/``.inc`` directives, so the
    library's own ``sha256`` does not pin what it compared. ``includes`` lists
    every file the closure reaches, found by the shared ``klt sim`` resolver
    (:func:`~klayout_tools.sim_staging.stage_netlist`, the rule
    ``environment.layout_netlist_closure`` already uses), as ``{"path",
    "sha256"}`` -- or ``{"target", "sha256": null, "unhashed_reason"}`` for a
    ``$VAR`` target left to the host. It is omitted for a library that includes
    nothing, so that entry keeps its shape. A closure that cannot be resolved
    never fails the compare: ``includes_error`` says why those includes are
    unpinned, and ``--check`` lists it under ``skipped``."""
    record: dict[str, Any] = {"sha256": sha256_file(path)}
    includes: list[dict[str, Any]] = []
    try:
        staged = stage_netlist(
            path, netlist_staged_name="library.spice", roots=host_resolved_roots({})
        )
        for item in staged.includes:
            source = item.source_path or item.local_path
            if source is None:  # pragma: no cover - the stager records the source
                raise ValueError("a staged include has no source path")
            includes.append(
                {"path": os.path.abspath(source), "sha256": sha256_file(source)}
            )
    except (IncludeStagingError, OSError, ValueError) as exc:
        record["includes_error"] = (
            f"include closure not recorded: {closure_failure_reason(exc)}. "
            "The library digest covers only the library file itself, so "
            "`klt lvs --check` cannot detect a change inside a file it includes"
        )
        return record
    includes.extend(
        {"target": target, "sha256": None, "unhashed_reason": reason}
        for target, reason in staged.host_resolved_detail
    )
    if includes:
        record["includes"] = includes
    return record


def _file_label(echoed: Any) -> str | None:
    if isinstance(echoed, str):
        return echoed
    if isinstance(echoed, Mapping) and isinstance(echoed.get("path"), str):
        return echoed["path"]
    return None


def _resolve_pin_order_source_path(
    echoed: Any, report_path: str, resolved_root: str | None
) -> str | None:
    # An existing recorded root stays authoritative (a library deleted from it
    # reports unverifiable rather than silently matching a host copy); a root
    # recorded on another host that is absent here falls through to
    # ``$PDK_ROOT`` and the host's PDK stores, as docs/cli/lvs.md documents.
    if (
        resolved_root
        and isinstance(echoed, str)
        and is_pdk_root_token(echoed)
        and os.path.isdir(resolved_root)
    ):
        return expand_pdk_root_token(echoed, resolved_root)
    pdk_roots = (resolved_root,) if resolved_root else ()
    return resolve_committed_path(echoed, report_path=report_path, pdk_roots=pdk_roots)


def _attach_missing_source_hint(
    check: dict[str, Any], path: str, report_path: str, echoed: Any
) -> None:
    found_rel: str | None = None
    if not os.path.isabs(path):
        cand = os.path.join(os.path.dirname(os.path.abspath(report_path)), path)
        if os.path.isfile(cand):
            found_rel = os.path.abspath(cand)
    check["input_not_found"] = input_not_found_entry(
        path,
        report_path,
        found_rel,
        override_hint=None,
        include_repo_root=True,
        echoed=echoed,
    )


def _source_check(
    field: str,
    expected: Any,
    echoed: Any,
    report_path: str,
    resolved_root: str | None,
) -> dict[str, Any]:
    """One digest check for a recorded library or included file, naming it in
    ``file``: ``drifted`` when edited, ``unverifiable`` when missing or when
    its recorded path resolves nowhere here."""
    label = _file_label(echoed)
    path = _resolve_pin_order_source_path(echoed, report_path, resolved_root)
    if path is None:
        check = hash_check(field, expected, None)
        check["reason"] = (
            "pin-order source names no path resolvable from this checkout; "
            "cannot verify it"
        )
    else:
        check = hash_check(field, expected, sha256_file(path))
        if not os.path.isfile(path):
            _attach_missing_source_hint(check, path, report_path, echoed)
    if label:
        check["file"] = label
    return check


def pin_order_source_checks(
    committed: dict[str, Any], report_path: str
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Cheap-mode ``--check`` entries for ``provenance.pin_order_sources[].sha256``
    (issue #8306) and for each file those libraries include, plus ``skipped``
    entries for includes the report never pinned (an unhashed ``$VAR`` target,
    or a closure that could not be resolved), the layout closure's convention.
    Legacy reports whose entries carry no ``sha256`` key add nothing and
    therefore replay identically to before."""
    sources = get_path(committed, ("provenance", "pin_order_sources"))
    if not isinstance(sources, list):
        return [], []
    raw_root = get_path(committed, ("reference_conversion", "pdk_root"))
    resolved_root = (
        resolve_committed_path(raw_root, report_path=report_path)
        if raw_root is not None
        else None
    )
    checks: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for index, entry in enumerate(sources):
        if not isinstance(entry, dict) or "sha256" not in entry:
            continue
        base = f"provenance.pin_order_sources[{index}]"
        checks.append(
            _source_check(
                f"{base}.sha256",
                entry.get("sha256"),
                entry.get("path"),
                report_path,
                resolved_root,
            )
        )
        if isinstance(entry.get("includes_error"), str):
            skipped.append(
                {"field": f"{base}.includes", "reason": entry["includes_error"]}
            )
        includes = entry.get("includes")
        for position, include in enumerate(
            includes if isinstance(includes, list) else []
        ):
            include = include if isinstance(include, dict) else {}
            field = f"{base}.includes[{position}].sha256"
            if include.get("sha256") is None:
                skipped.append(
                    {
                        "field": field,
                        "reason": f"include {include.get('target')!r} was recorded "
                        f"unhashed ({include.get('unhashed_reason')}); its content "
                        "was never pinned, so it cannot be verified",
                    }
                )
                continue
            checks.append(
                _source_check(
                    field,
                    include["sha256"],
                    include.get("path"),
                    report_path,
                    resolved_root,
                )
            )
    return checks, skipped


def pin_order_rerun_excludes(committed: dict[str, Any]) -> set[tuple[str, ...]]:
    """``--rerun`` drift paths to ignore for reports written before issue #8306
    added ``sha256`` (and its ``includes`` closure) to
    ``provenance.pin_order_sources``."""
    sources = get_path(committed, ("provenance", "pin_order_sources"))
    if not isinstance(sources, list):
        return set()
    return {
        ("provenance", "pin_order_sources", str(index), key)
        for index, entry in enumerate(sources)
        if isinstance(entry, dict) and "sha256" not in entry
        for key in ("sha256", "includes", "includes_error")
    }
