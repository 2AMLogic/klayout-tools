"""Item 9 (testbenches shipped) inventory extensions (issue #4848).

Split out of :mod:`klayout_tools.signoff_attest` (file-size ratchet). Extends
the ``testbenches`` path list and top-level ``cold_start`` with per-bench
``{"path", "cold_start"}`` entries, ``unbenched_rows`` with owner issues,
and command start/finish progress on stderr.

Also handles reproducibility pins, ``documented_argv`` disclosure (#5463),
and named cold-start lists over one inventoried file (#5641), avoiding hollow
wrapper files. A bench's ``sources`` (#5701) are hashed as ``role: "source"``
``present`` checks attributed to every bench that declares them.
The ``depends_on`` declarations (#5850) live in
:mod:`klayout_tools.signoff_attest_item9_depends_on`.

The validators take the command/path helpers as arguments so this module need
not import :mod:`signoff_attest` (which imports it).

Since issue #5856 the gap-row shape validator and check builders are shared
with item 8 through :mod:`klayout_tools.signoff_attest_gaprows`; the two
functions below are thin delegations kept for their callers.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from . import signoff_attest_gaprows as gaprows
from .signoff_attest_glob import is_glob_entry
from .signoff_attest_item9_depends_on import (
    bench_depends_on_map,
    dependency_binding_checks,
    dependency_present_checks,
    validated_depends_on,
)
from .signoff_base import AttestationError

#: Item 9's accepted inventory keys (``signoff_attest._ITEM_KEYS[9]``).
ITEM9_KEYS = frozenset({"testbenches", "cold_start", "pins", "unbenched_rows"})


#: The emitted-check fields a validation-only cold start adds (issue #5463).
DOCUMENTED_KEYS = ("reproduces", "documented_argv")

#: The check fields a spec's declaration adds, every one taken from the
#: current inventory: ``takes_candidate`` (issue #8413) and the disclosure.
DECLARED_KEYS = ("takes_candidate", *DOCUMENTED_KEYS)


def documented_spec(
    raw: Mapping[str, Any], field: str, accepted: bool
) -> dict[str, Any]:
    """The validated ``documented_argv`` of a command spec (issue #5463).

    ``documented_argv`` is the full invocation that *reproduces* a bench whose
    declared ``argv`` only validates it -- the honest cold start for a bench
    measured by a corner grid or a Monte Carlo run on a batch fleet costs
    hours of fleet budget, so producers declare a cheap proxy instead. It is
    recorded, never executed, and ``argv`` still runs and still gates.

    Only an item-9 ``cold_start`` accepts it (``accepted``). Anywhere else the
    key is a typo or a misunderstanding, and ``_command_spec`` ignores unknown
    keys, so it is refused rather than silently dropped."""
    if "documented_argv" not in raw:
        return {}
    if not accepted:
        raise AttestationError(
            f"'{field}.documented_argv' is only accepted on an item 9 "
            "cold_start -- it records the invocation that reproduces a bench "
            "the declared argv only validates"
        )
    argv = raw["documented_argv"]
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(arg, str) and arg for arg in argv)
    ):
        raise AttestationError(
            f"'{field}.documented_argv' must be a non-empty list of non-empty strings"
        )
    return {"documented_argv": list(argv)}


def documented_fields(spec: Mapping[str, Any]) -> dict[str, Any]:
    """The check fields a spec carrying ``documented_argv`` emits: the command
    that ran only ``"validates"`` the bench, and the invocation that
    reproduces it. Empty otherwise, so an ordinary check is unchanged."""
    argv = spec.get("documented_argv")
    if not argv:
        return {}
    return {"reproduces": "validates", "documented_argv": list(argv)}


def declared_fields(spec: Mapping[str, Any]) -> dict[str, Any]:
    """The check fields a spec's declaration adds beyond the run itself:
    ``takes_candidate`` (issue #8413), then the ``documented_argv`` fields.
    Both are properties of what the inventory declares now, so a check the
    spec emits -- run, carried or unmatched -- carries them the same way."""
    fields = documented_fields(spec)
    if spec.get("takes_candidate"):
        return {"takes_candidate": True, **fields}
    return fields


def carried_check(
    committed: Mapping[str, Any], spec: Mapping[str, Any]
) -> dict[str, Any]:
    """A committed ``local_only`` check carried by ``--check`` /
    ``--skip-local-only``, with the declaration fields (:data:`DECLARED_KEYS`)
    taken from the *current* inventory: what a command reproduces, and whether
    it audits the candidate envelope (issue #8413), are properties of what is
    declared now, so a committed value that no longer matches is drift, not
    evidence."""
    kept = {key: value for key, value in committed.items() if key not in DECLARED_KEYS}
    return {**kept, "local_only": True, "skipped": True, **declared_fields(spec)}


def pin_checks(pins: Any) -> list[dict[str, Any]]:
    """Item 9's reproducibility pins: the PDK name + revision (or the explicit
    ``{"none": true, "reason": "..."}`` no-PDK form -- an absent ``pdk`` never
    means "no PDK"), and at least one tool version. A missing or empty pin is
    a failed check, not a malformed inventory -- the inventory is well-formed,
    it just does not yet say how to reproduce the run."""
    pins = pins if isinstance(pins, Mapping) else {}
    pdk_value = pdk_pin(pins.get("pdk"))
    pdk_extra: dict[str, Any] = {}
    if "pdk" in pins and not isinstance(pins["pdk"], Mapping):
        # Present but the wrong shape (issue #5688): say so, not "missing".
        pdk_extra["reason"] = (
            "wrong type: expected {name, revision} or {none, reason}, "
            f"got {type(pins['pdk']).__name__}"
        )
    tools = pins.get("tools")
    tools_value = None
    if (
        isinstance(tools, Mapping)
        and tools
        and all(
            isinstance(key, str) and key and isinstance(value, str) and value
            for key, value in tools.items()
        )
    ):
        tools_value = {key: tools[key] for key in sorted(tools)}
    return [
        {
            "check": "pin",
            "role": "pdk",
            "passed": pdk_value is not None,
            "value": pdk_value,
            **pdk_extra,
        },
        {
            "check": "pin",
            "role": "tools",
            "passed": tools_value is not None,
            "value": tools_value,
        },
    ]


def _cold_start_specs(
    raw: Any,
    field: str,
    root: str,
    command_spec: Callable[..., dict[str, Any]],
) -> list[dict[str, Any]]:
    """One entry's ``cold_start`` as a list of specs.

    Either today's single command object -- one unnamed spec, so the emitted
    envelope is unchanged -- or (issue #5641) a non-empty list of named
    command objects: each ``{name, argv, ...}`` with a non-empty ``name``
    unique within its entry, one graded cold start per member over the same
    file. ``name`` is validated and stripped here because ``command_spec``
    silently ignores unknown keys."""
    if not isinstance(raw, list):
        return [command_spec(raw, field, root, documented_argv=True)]
    if not raw:
        raise AttestationError(
            f"'{field}' is an empty list -- declare at least one named cold "
            "start (a list of {name, argv, ...} objects)"
        )
    specs: list[dict[str, Any]] = []
    names: set[str] = set()
    for index, member in enumerate(raw):
        member_field = f"{field}[{index}]"
        if not isinstance(member, Mapping):
            raise AttestationError(
                f"'{member_field}' must be an object with a 'name' and an 'argv' list"
            )
        name = member.get("name")
        if not isinstance(name, str) or not name:
            raise AttestationError(f"'{member_field}.name' must be a non-empty string")
        if name in names:
            raise AttestationError(
                f"cold start name '{name}' is declared more than once in '{field}'"
            )
        names.add(name)
        spec = command_spec(
            {key: value for key, value in member.items() if key != "name"},
            member_field,
            root,
            documented_argv=True,
        )
        specs.append({"name": name, **spec})
    return specs


def _validated_sources(
    sources: Any,
    field: str,
    normalize_path: Callable[[Any, str, str], str],
    root: str,
) -> list[str]:
    """The validated ``sources`` of one bench entry (issue #5701): a
    non-empty list of repo-relative paths, each normalized like any other
    inventory path, none repeated within the entry. The same source may be
    named by several benches -- dedup with attribution happens in
    :func:`validate_into`."""
    if not isinstance(sources, list) or not sources:
        raise AttestationError(
            f"'{field}.sources' must be a non-empty list of repo-relative paths"
        )
    normalized: list[str] = []
    for member in sources:
        path = normalize_path(member, f"{field}.sources", root)
        if path in normalized:
            raise AttestationError(f"'{field}.sources' lists '{path}' more than once")
        normalized.append(path)
    return normalized


def _bench_record(
    entry: Mapping[str, Any],
    field: str,
    root: str,
    normalize_path: Callable[[Any, str, str], str],
    command_spec: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """One bench entry's validated ``cold_start``/``depends_on``/``sources``."""
    record: dict[str, Any] = {}
    if "cold_start" in entry:
        record["cold_start"] = _cold_start_specs(
            entry["cold_start"], f"{field}.cold_start", root, command_spec
        )
    if "depends_on" in entry:
        record["depends_on"] = validated_depends_on(
            entry["depends_on"], field, root, normalize_path
        )
    if "sources" in entry:
        record["sources"] = _validated_sources(
            entry["sources"], field, normalize_path, root
        )
    return record


def split_testbenches(
    inventory: Mapping[str, Any],
    root: str,
    normalize_path: Callable[[Any, str, str], str],
    command_spec: Callable[..., dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Reduce object-form ``testbenches`` entries to plain paths.

    Returns ``(inventory_with_plain_paths, {normalized_path: bench_record})``,
    where a bench record carries the entry's ``cold_start`` specs, its
    normalized ``depends_on`` paths (issue #5850) and its normalized
    ``sources`` paths (issue #5701). String entries pass through untouched,
    so an old-form inventory is returned as an equal mapping and validates
    exactly as before. A ``{"glob": ...}`` member (issue #10712) passes
    through too, for the path-list validator to expand; its matches have no
    record, so they need the top-level ``cold_start``. A malformed container
    is left for the generic path-list validator to refuse. An entry may
    declare its ``cold_start`` as a list (issue #5641): N named commands over
    one shared file, each graded independently -- the file is still
    inventoried exactly once."""
    entries = inventory.get("testbenches")
    if not isinstance(entries, list):
        return dict(inventory), {}
    paths: list[Any] = []
    records: dict[str, dict[str, Any]] = {}
    bench_paths: set[str] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping) or is_glob_entry(entry):
            paths.append(entry)
            continue
        field = f"testbenches[{index}]"
        unknown = sorted(set(entry) - {"path", "cold_start", "depends_on", "sources"})
        if unknown:
            raise AttestationError(
                f"'{field}' has unknown field(s): {', '.join(unknown)} "
                "(accepted: cold_start, depends_on, path, sources)"
            )
        if "path" not in entry:
            raise AttestationError(f"'{field}' must declare 'path'")
        path = normalize_path(entry["path"], "testbenches", root)
        if path in bench_paths:
            raise AttestationError(
                f"path '{path}' is listed more than once in 'testbenches' -- "
                "each inventoried file must appear exactly once; to run several "
                "cold starts over one file, declare them as a list of named "
                f"commands on that entry's 'cold_start' (see '{field}.cold_start')"
            )
        bench_paths.add(path)
        paths.append(entry["path"])
        record = _bench_record(entry, field, root, normalize_path, command_spec)
        if record:
            # A duplicate path is refused by the generic list validator.
            records.setdefault(path, record)
    return {**inventory, "testbenches": paths}, records


def _source_benches(
    bench_records: Mapping[str, Any], benches: Sequence[str]
) -> dict[str, list[str]]:
    """The deduped ``{source_path: [bench_path, ...]}`` attribution map
    (issue #5701): one entry per unique source, keys and bench lists sorted,
    so a source named by several benches is hashed once yet still names all
    of them. A path that is already a bench is refused -- its bytes are
    pinned as the bench either way, and a merged-role check would be
    complexity for a rare tree."""
    source_benches: dict[str, list[str]] = {}
    for bench, record in sorted(bench_records.items()):
        for source in record.get("sources", ()):
            source_benches.setdefault(source, []).append(bench)
    for source in source_benches:
        if source in benches:
            raise AttestationError(
                f"'{source}' is declared both as a testbench and as a source "
                "-- its bytes are already pinned as the testbench; list it "
                "once, as a testbench, not also as another bench's source"
            )
    return {source: source_benches[source] for source in sorted(source_benches)}


def validate_into(
    normalized: dict[str, Any],
    inventory: Mapping[str, Any],
    bench_records: Mapping[str, Any],
    root: str,
    command_spec: Callable[..., dict[str, Any]],
) -> None:
    """Item 9's normalised non-path fields. Every bench needs a cold start:
    its own, or the top-level one. A bench's ``sources`` are collected into
    ``source_benches`` (issue #5701) and its ``depends_on`` edges into
    ``bench_depends_on`` (issue #5850); ``bench_cold_starts`` maps each path
    to its entry's list of cold start specs (issue #5641), records without a
    ``cold_start`` contributing none."""
    benches = normalized["testbenches"]
    normalized["bench_cold_starts"] = {
        path: record["cold_start"]
        for path, record in bench_records.items()
        if "cold_start" in record
    }
    normalized["source_benches"] = _source_benches(bench_records, benches)
    normalized["bench_depends_on"] = bench_depends_on_map(bench_records, benches)
    normalized["unbenched_rows"] = validated_unbenched_rows(inventory)
    normalized["pins"] = inventory.get("pins")
    if "cold_start" in inventory:
        normalized["cold_start"] = command_spec(
            inventory["cold_start"], "cold_start", root, documented_argv=True
        )
        return
    missing = [
        path for path in benches if "cold_start" not in bench_records.get(path, {})
    ]
    if missing:
        raise AttestationError(
            "item 9 inventory must declare 'cold_start' -- the invocation "
            "that reproduces the claimed measurements from a clean checkout "
            "(top-level, or on every testbench entry; no cold_start for: "
            f"{', '.join(missing)})"
        )


def validated_unbenched_rows(inventory: Mapping[str, Any]) -> list[dict[str, Any]]:
    """``unbenched_rows``: ``[{"row": str, "issue": int}]`` (optional)."""
    if inventory.get("unbenched_rows") is None:  # Item 9 also accepts explicit null.
        return []
    return gaprows.validated_gap_rows(inventory, "unbenched_rows", "unbenched")


def unbenched_row_checks(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One visible, passing check per declared bench-less row (sorted)."""
    return gaprows.gap_row_checks(rows, "unbenched_row")


def with_progress(
    run: Callable[..., dict[str, Any]], label_of: Callable[..., str]
) -> Callable[..., dict[str, Any]]:
    """Write start and finish lines to stderr. The CLI reports elapsed time
    in live output and omits it from committed checks and drift comparisons.

    A ``run`` may carry a ``silent_for(spec)`` predicate naming the calls that
    return a recorded outcome instead of launching -- a ``takes_candidate``
    command's placeholder or replay (issue #8413); those are not progress and
    print nothing."""
    silent_for = getattr(run, "silent_for", None)

    def wrapped(spec: Mapping[str, Any], role: str, **identity: Any) -> dict[str, Any]:
        if silent_for is not None and silent_for(spec):
            return run(spec, role, **identity)
        label = label_of(role, identity)
        print(f"attest item 9: running {label} ...", file=sys.stderr, flush=True)
        started = time.monotonic()
        check = run(spec, role, **identity)
        outcome = (
            "skipped"
            if check.get("skipped")
            else ("ok" if check["passed"] else "FAILED")
        )
        print(
            f"attest item 9: {label} {outcome} in {time.monotonic() - started:.1f}s",
            file=sys.stderr,
            flush=True,
        )
        return check

    return wrapped


def _progress_label(role: str, identity: Mapping[str, Any]) -> str:
    """The stderr progress label for one command run: the role, then whatever
    identity the check carries (``name`` for one of a bench's several cold
    starts, ``testbench`` for a per-bench one)."""
    return " ".join(
        part
        for part in (
            role,
            identity.get("name", ""),
            identity.get("testbench", ""),
        )
        if part
    )


def item9_checks(
    normalized: Mapping[str, Any],
    command: Callable[..., dict[str, Any]],
    root: str,
    file_check: Callable[..., dict[str, Any]],
) -> list[dict[str, Any]]:
    """Item 9's dependency, source, command and unbenched-row checks (the
    caller adds the pin checks), in a deterministic order: declared-dependency
    ``present`` checks bench by sorted bench (issue #5850), then source
    ``present`` checks sorted by path (issue #5701; the caller has already
    emitted the bench ``present`` checks, also sorted), then the top-level
    cold start, per-bench cold starts sorted by path -- a bench declaring
    several, in ``name`` order (issue #5641) -- then unbenched rows sorted by
    row id, then ``dependency_binding`` rows sorted by path. Each source
    check carries ``testbenches``, the sorted benches that declared it."""
    run = with_progress(command, _progress_label)
    checks = dependency_present_checks(root, normalized, file_check) + [
        {**file_check(root, path, "source"), "testbenches": benches}
        for path, benches in sorted(normalized["source_benches"].items())
    ]
    if "cold_start" in normalized:
        checks.append(run(normalized["cold_start"], "cold_start"))
    for path, specs in sorted(normalized["bench_cold_starts"].items()):
        for spec in sorted(specs, key=lambda s: s.get("name", "")):
            if "name" in spec:
                checks.append(
                    run(spec, "cold_start", testbench=path, name=spec["name"])
                )
            else:
                checks.append(run(spec, "cold_start", testbench=path))
    checks += unbenched_row_checks(normalized["unbenched_rows"])
    return checks + dependency_binding_checks(normalized)


def pdk_pin(pdk: Any) -> dict[str, Any] | None:
    """The validated PDK pin value, or ``None`` when it is absent/malformed.

    Either ``{"name", "revision"}`` or the explicit no-PDK form
    ``{"none": true, "reason": "<non-empty>"}`` (issue #4904). The no-PDK form
    carries only ``none`` and ``reason``; mixing in ``name``/``revision`` is
    contradictory and fails. An absent ``pdk`` never means "no PDK".
    """
    if not isinstance(pdk, Mapping):
        return None
    if pdk.get("none") is True:
        reason = pdk.get("reason")
        if (
            isinstance(reason, str)
            and reason.strip()
            and set(pdk) == {"none", "reason"}
        ):
            return {"none": True, "reason": reason}
        return None
    name, revision = pdk.get("name"), pdk.get("revision")
    if isinstance(name, str) and name and isinstance(revision, str) and revision:
        return {"name": name, "revision": revision}
    return None
