"""How signoff reads the optional rule selection in a DRC report."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def drc_rule_subset(envelope: Mapping[str, Any]) -> bool:
    """A full-deck run omits the selection or explicitly declares no omissions.

    Treat a malformed selection as a subset, even if the report claims a
    clean status or its serialized rows account for every reported marker.
    """
    if "rule_selection" not in envelope:
        return False
    selection = envelope["rule_selection"]
    if not isinstance(selection, Mapping):
        return True
    omitted = selection.get("omitted")
    return (
        not isinstance(omitted, list)
        or bool(omitted)
        or selection.get("subset") is not False
    )
