"""What the evidence checks of ``klt release check`` read (issue #12407): the
packaged reports, by role and by the path the signoff report cites them
under, and the packaged netlist. :mod:`.release_check_evidence` compares them.
"""

from __future__ import annotations

import contextlib
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .release_package import (
    PROVENANCE,
    ROLE_EXTRACT_REPORT,
    ReleaseError,
    is_plain_name,
    load_json_bytes,
    read_bytes,
    sha256_hex,
)

#: A SPICE ``.include``/``.inc`` or a Verilog `` `include`` line.
_INCLUDE = re.compile(r"^\ufeff?\s*[.`]inc(?:lude)?\b", re.IGNORECASE | re.MULTILINE)


class Findings:
    """The failures a check has found, in the order it found them."""

    def __init__(self) -> None:
        self.failures: list[dict[str, Any]] = []

    def add(self, code: str, message: str, file: str | None = None) -> None:
        """Record a failure once: two items can share a report."""
        failure = {"code": code, "message": message, "file": file}
        if failure not in self.failures:
            self.failures.append(failure)


@dataclass
class Context:
    """What one evidence check reads: the recomputed stream digest, the
    packaged manifest, the packaged reports by role and the path the signoff
    report cites them under (``cited``, and ``used`` for those a row turned
    out to cite), the packaged extract reports and the packaged netlist."""

    directory: str
    manifest: Mapping[str, Any]
    stream: str | None
    findings: Findings
    cited: dict[tuple[str, str], tuple[str, Any]] = field(default_factory=dict)
    used: set[tuple[str, str]] = field(default_factory=set)
    extracts: list[tuple[str, Any]] = field(default_factory=list)
    netlist_hex: str | None = None
    netlist_includes: bool = False


def _packaged(directory: str, entry: Any, findings: Findings) -> tuple[str, Any] | None:
    """``(file name, JSON document)`` of one provenance evidence entry, or
    ``None`` when it names no JSON file of the package. A file that is there
    and cannot be read is a finding. The inventory check reports the rest."""
    name = entry.get("file") if isinstance(entry, Mapping) else None
    if not is_plain_name(name):
        return None
    path = os.path.join(directory, name)
    if not os.path.isfile(path):
        return None
    try:
        return name, load_json_bytes(read_bytes(path, name), name)
    except ReleaseError as exc:
        findings.add("document_invalid", str(exc), name)
        return None


def read_context(
    directory: str,
    provenance: Mapping[str, Any],
    manifest: Mapping[str, Any],
    stream: str | None,
    findings: Findings,
) -> Context:
    context = Context(directory, manifest, stream, findings)
    for entry in provenance["evidence"]:
        loaded = _packaged(directory, entry, findings)
        if loaded is None:
            continue
        role, cited_as = entry.get("role"), entry.get("cited_as")
        if role == ROLE_EXTRACT_REPORT:
            context.extracts.append(loaded)
        elif isinstance(role, str) and isinstance(cited_as, str):
            first = context.cited.setdefault((role, cited_as), loaded)
            if first is not loaded:
                findings.add(
                    "inventory_mismatch",
                    f"{PROVENANCE} packages both {first[0]} and {loaded[0]} as the "
                    f"{role} cited as '{cited_as}'",
                    loaded[0],
                )
    netlist = provenance.get("netlist")
    name = netlist.get("file") if isinstance(netlist, Mapping) else None
    if is_plain_name(name) and os.path.isfile(os.path.join(directory, name)):
        with contextlib.suppress(ReleaseError):
            path = os.path.join(directory, name)
            data = read_bytes(path, name)
            context.netlist_hex = sha256_hex(data)
            text = data.decode("utf-8", errors="replace")
            context.netlist_includes = _INCLUDE.search(text) is not None
    return context
