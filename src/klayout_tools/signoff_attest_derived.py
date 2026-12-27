"""Item-1 ``derived[]`` validation and freshness (issue #2844).

Split out of :mod:`klayout_tools.signoff_attest` for the per-file size
ratchet, like :mod:`klayout_tools.signoff_attest_recorded`. A ``derived``
entry names an artifact generated from the inventory's sources and declares
how its freshness is proved -- exactly one of:

- ``check``: a command that fails while the artifact is stale (e.g. ``klt
  netlist ... --check``), run on every attestation;
- ``recorded``: the artifact's digest and each source's, declared ahead of
  time in the inventory and compared without running anything.

Under ``--records`` (issue #5945) only ``check`` is accepted. A ``recorded``
map keeps per-file digests inside the inventory -- a second, conflict-prone
copy of what the records file holds -- and without those declared digests a
re-attest could only renew a stale artifact's line. ``check`` keeps the gate
and needs neither: migrating an inventory means giving each derived artifact
a check command (it may be ``local_only``).

``normalize_path`` and ``command_spec`` are injected by
:mod:`klayout_tools.signoff_attest`, which imports this module, the way
item 9's ``split_testbenches`` takes them.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from .signoff_attest_recorded import recorded_hash_check, validated_recorded
from .signoff_base import AttestationError
from .signoff_git_source import GitPath


def _refuse_recorded(field: str, raw: Mapping[str, Any], records: bool) -> None:
    if records and "recorded" in raw:
        raise AttestationError(
            f"'{field}' declares 'recorded', which --records does not accept "
            "(issue #5945): its digests are a per-file pin that would then "
            "live in the inventory as well as the records file, and without "
            "them a re-attest would renew a stale artifact's line. Declare "
            "'check' instead -- a command that fails while the artifact is "
            "stale, e.g. klt netlist ... --check (it may be local_only)"
        )


def validated_derived(
    inventory: Mapping[str, Any],
    root: str,
    seen: dict[str, str],
    sources: set[str | GitPath],
    normalize_path: Callable[[Any, str, str], str],
    command_spec: Callable[..., dict[str, Any]],
    records: bool = False,
) -> list[dict[str, Any]]:
    derived = inventory.get("derived")
    if not isinstance(derived, list) or not derived:
        raise AttestationError(
            "item 1 inventory must declare a non-empty 'derived' list -- the "
            "netlist(s) generated from the sources, each with a freshness check"
        )
    entries = []
    for index, raw in enumerate(derived):
        field = f"derived[{index}]"
        if not isinstance(raw, Mapping):
            raise AttestationError(f"'{field}' must be an object")
        unknown = sorted(set(raw) - {"path", "generator", "check", "recorded"})
        if unknown:
            raise AttestationError(
                f"'{field}' has unknown field(s): {', '.join(unknown)}"
            )
        _refuse_recorded(field, raw, records)
        path = normalize_path(raw.get("path"), f"{field}.path", root)
        if path in seen:
            raise AttestationError(
                f"path '{path}' is listed more than once (in '{seen[path]}' and "
                f"'{field}') -- each inventoried file must appear exactly once"
            )
        seen[path] = field
        generator = raw.get("generator")
        if not isinstance(generator, str) or not generator:
            raise AttestationError(
                f"'{field}.generator' must name what produced the artifact "
                '(e.g. "klt netlist")'
            )
        if ("check" in raw) == ("recorded" in raw):
            raise AttestationError(
                f"'{field}' must declare exactly one of 'check' (a command that "
                "fails when the artifact is stale, e.g. klt netlist ... --check) "
                "or 'recorded' (the derived file's and its sources' sha256 "
                "digests) -- presence alone does not prove a derived artifact "
                "is current"
            )
        entry: dict[str, Any] = {"path": path, "generator": generator}
        if "check" in raw:
            entry["check"] = command_spec(raw["check"], f"{field}.check", root)
        else:
            entry["recorded"] = validated_recorded(
                raw["recorded"],
                f"{field}.recorded",
                root,
                sources,
                inventory["schema_version"],
            )
        entries.append(entry)
    return sorted(entries, key=lambda entry: entry["path"])


def derived_freshness_check(
    root: str,
    entry: Mapping[str, Any],
    command: Callable[..., dict[str, Any]],
    git_hashes: Mapping[GitPath, str | None],
) -> dict[str, Any]:
    """The freshness check for one item-1 ``derived`` entry: the recorded
    hash comparison, or the entry's ``check`` command."""
    if "recorded" in entry:
        return recorded_hash_check(root, entry, git_hashes)
    return command(
        entry["check"],
        "freshness",
        target=entry["path"],
        generator=entry["generator"],
    )
