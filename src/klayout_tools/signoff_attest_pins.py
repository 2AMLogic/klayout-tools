"""Item-9 reference-form pins and the shared dotted-key JSON walker (#5563).

A pin leaf may name the file that owns its value instead of hand-copying the
value into the inventory: ``{"from": "config/toolchain.json", "key":
"tools.ngspice.commit"}`` resolves to the non-empty string at dotted ``key``
of that JSON file at attest and ``--check`` time, so a pin bump drifts the
envelope the same way a source edit does since #4764. Item 9 compares the
resolved ``tools.klt`` pin with the build recorded in envelope provenance.

Split out of :mod:`signoff_attest` for the per-file size ratchet (that module
sits at its baseline ceiling), the same reason :mod:`signoff_attest_item9`
and :mod:`signoff_attest_drift` are separate. Imports nothing from
:mod:`signoff_attest` (which imports this): the repo-path normalizer is
passed in as a callable, the way :mod:`signoff_attest_item9` takes its
helpers.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any

from .signoff_attest_item9 import pin_checks
from .signoff_base import SignoffError, _read_envelope


def _resolve_section(
    section: Any,
    wanted: tuple[str, ...] | None,
    field_prefix: str,
    root: str,
    normalize_path: Callable[[Any, str, str], str],
    *,
    sorted_keys: bool = False,
    non_strings: dict[str, str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """One ``pins`` section (``pdk`` or ``tools``) copied with every listed
    leaf resolved through :func:`_pin_leaf`, plus the provenance of the leaves
    that were references (empty when none was, key-sorted when
    ``sorted_keys``). ``wanted`` names the leaves to resolve, skipping absent
    ones; ``None`` resolves every entry the section has. ``None`` itself when
    ``section`` is not a mapping, so the caller leaves it untouched."""
    if not isinstance(section, Mapping):
        return None
    entries = (
        [(name, section[name]) for name in wanted if name in section]
        if wanted is not None
        else list(section.items())
    )
    resolved_section = dict(section)
    section_sources: dict[str, Any] = {}
    for name, leaf in entries:
        value, reference = _pin_leaf(
            leaf, f"{field_prefix}.{name}", root, normalize_path, non_strings
        )
        resolved_section[name] = value
        if reference is not None:
            section_sources[name] = reference
    if sorted_keys:
        section_sources = dict(
            sorted(section_sources.items(), key=lambda item: str(item[0]))
        )
    return resolved_section, section_sources


def json_nodes(root: str, path: str, field: str) -> list[Any] | None:
    """Every node the walk along dotted ``field`` (digit segments index
    lists) visits in the JSON file at repo-relative ``path``: the document
    first, the node the field names last. ``None`` when the file cannot be
    read or parsed, or a segment is absent.

    :func:`json_node` is the last entry. Item 8 also reads the ones before
    it (issue #12507): a digit segment selects a list element by position,
    and the element's own corner label sits on a node above the leaf.

    The read is the shared :func:`~.signoff._read_envelope`, like every other
    evidence read in ``klt signoff``: a ``.json.gz`` is read as it stands (gzip
    by magic bytes, so a ``klt sim --report-out report.json.gz`` is citable
    without a decompressed copy), and a nonfinite literal or a truncated or
    damaged gzip is refused as unreadable (#6259)."""
    try:
        node: Any = _read_envelope(os.path.join(root, path))
    except SignoffError:
        return None
    nodes = [node]
    for segment in field.split("."):
        if isinstance(node, Mapping) and segment in node:
            node = node[segment]
        elif isinstance(node, list) and segment.isdigit() and int(segment) < len(node):
            node = node[int(segment)]
        else:
            return None
        nodes.append(node)
    return nodes


def json_node(root: str, path: str, field: str) -> Any:
    """The raw node at dotted ``field`` (digit segments index lists) of the
    JSON file at repo-relative ``path``, or ``None`` when the file cannot be
    read or parsed, or the key is absent (see :func:`json_nodes`). A JSON
    ``null`` at the key is indistinguishable from an absent one; both callers
    require a type a ``null`` fails (item 8's metric bindings a finite number,
    item 9's pins a non-empty string), so the ambiguity never reaches a
    caller."""
    nodes = json_nodes(root, path, field)
    return None if nodes is None else nodes[-1]


def _pin_leaf(
    leaf: Any,
    field: str,
    root: str,
    normalize_path: Callable[[Any, str, str], str],
    non_strings: dict[str, str] | None = None,
) -> tuple[Any, dict[str, Any] | None]:
    """One pin leaf: a ``{"from", "key"}`` mapping resolves to the non-empty
    string it names -- or ``None`` when it cannot (missing file, unreadable
    JSON, absent key, non-string or empty value, or a malformed reference),
    which the existing pin validators grade as a failed check. Any other
    value passes through untouched. Returns ``(value, reference)``:
    ``reference`` is the declared ``{"from", "key"}`` object when the leaf was
    a reference, else ``None``. Only a ``from`` that cannot name a file inside
    the repository raises (via ``normalize_path``), the same refusal every
    other inventory path gets.

    ``non_strings``, when given, gets ``field: <type name>`` for a literal, or
    a reference target, that is not a string (issue #11121). It is recorded
    here because a reference's ``None`` no longer says which of the two it
    was: an unresolvable one records nothing."""
    if not (isinstance(leaf, Mapping) and set(leaf) == {"from", "key"}):
        if non_strings is not None and not isinstance(leaf, str):
            non_strings[field] = type(leaf).__name__
        return leaf, None
    path = normalize_path(leaf["from"], f"{field}.from", root)
    key = leaf["key"]
    value: Any = None
    if isinstance(key, str) and key.strip():
        node = json_node(root, path, key)
        if isinstance(node, str):
            value = node or None
        elif node is not None and non_strings is not None:
            non_strings[field] = type(node).__name__
    return value, {"from": leaf["from"], "key": key}


def resolve_pin_refs(
    pins: Any,
    root: str,
    normalize_path: Callable[[Any, str, str], str],
    non_string_tools: dict[str, str] | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Item 9's ``pins`` with every reference-form leaf resolved (issue
    #5563), plus the provenance to record on the checks: a map with ``pdk`` /
    ``tools`` entries, each naming the ``{"from", "key"}`` object that leaf
    declared. Empty when no reference was used. Leaf positions: ``pins.pdk.name``,
    ``pins.pdk.revision`` and every ``pins.tools.<tool>``. ``non_string_tools``
    collects the wrong-typed ``tools`` leaves (see :func:`_pin_leaf`)."""
    if not isinstance(pins, Mapping):
        return pins, {}
    resolved = dict(pins)
    sources: dict[str, Any] = {}
    pdk = _resolve_section(
        resolved.get("pdk"), ("name", "revision"), "pins.pdk", root, normalize_path
    )
    if pdk is not None:
        resolved["pdk"], pdk_sources = pdk
        if pdk_sources:
            sources["pdk"] = pdk_sources
    tools = _resolve_section(
        resolved.get("tools"),
        None,
        "pins.tools",
        root,
        normalize_path,
        sorted_keys=True,
        non_strings=non_string_tools,
    )
    if tools is not None:
        resolved["tools"], tool_sources = tools
        if tool_sources:
            sources["tools"] = tool_sources
    return resolved, sources


#: The only ``pins`` keys klt reads (issue #9694). Anything else under ``pins``
#: -- ``exceptions[]`` included -- is passthrough: never read, validated or
#: compared with the cited evidence (only the inventory file's hash binds it).
INTERPRETED_PIN_KEYS = frozenset({"pdk", "tools"})


def unrecognized_pin_checks(pins: Any) -> list[dict[str, Any]]:
    """One passing, ``ignored`` check per ``pins`` key klt does not interpret,
    sorted by key (issue #9694), so an object klt never looked at is visible
    in the output and the envelope instead of absent from both.

    It never fails the attestation: such keys were accepted before this check
    existed, and an inventory using one keeps exiting 0. The key's value is
    deliberately not echoed -- klt did not read it, so the envelope must not
    read as though klt vouched for it. A ``pins`` that is not an object has no
    keys; :func:`~.signoff_attest_item9.pin_checks` already fails it."""
    if not isinstance(pins, Mapping):
        return []
    return [
        {
            "check": "pin",
            "role": "unrecognized",
            "key": key,
            "passed": True,
            "ignored": True,
        }
        for key in sorted(name for name in pins if name not in INTERPRETED_PIN_KEYS)
    ]


def item9_pin_checks(
    pins: Any,
    root: str,
    normalize_path: Callable[[Any, str, str], str],
    klt_version: str,
) -> list[dict[str, Any]]:
    """Grade item 9's pins and compare a declared klt pin with the running
    build, then name each ``pins`` key klt does not interpret."""
    non_strings: dict[str, str] = {}
    resolved, sources = resolve_pin_refs(pins, root, normalize_path, non_strings)
    checks = pin_checks(resolved)
    for check in checks:
        if sources.get(check["role"]):
            check["resolved_from"] = sources[check["role"]]
        if check["role"] == "tools" and non_strings:
            # Name each wrong-typed tool, or it reads as missing (issue #11121).
            check["reason"] = "wrong type: " + "; ".join(
                f"{field} is not a string (got {kind})"
                for field, kind in sorted(non_strings.items())
            )
    tools = resolved.get("tools") if isinstance(resolved, Mapping) else None
    if isinstance(tools, Mapping) and "klt" in tools:
        pinned = tools["klt"]
        unverifiable = "+unknown" in klt_version
        version_check = {
            "check": "pin",
            "role": "tool_version",
            "tool": "klt",
            "passed": unverifiable or pinned == klt_version,
            "value": pinned,
        }
        if unverifiable:
            version_check["unverifiable"] = True
        elif not version_check["passed"]:
            version_check["running"] = klt_version
        checks.append(version_check)
    checks.extend(unrecognized_pin_checks(resolved))
    return checks
