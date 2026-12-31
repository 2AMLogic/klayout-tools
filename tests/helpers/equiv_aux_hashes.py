"""The ``provenance.input.aux_hashes`` block (issue #12330) a run of two
resolved sides records, written out rather than taken from the code under
test. A plain helper, not a pytest fixture.
"""

from __future__ import annotations

from klayout_tools._digest import sha256_file

#: The side fields that name an auxiliary file, in the order entries follow.
_ROLES = ("liberty", "liberty_fallback", "blackbox_verilog", "blackbox_liberty")


def _entries(side: dict) -> list[dict]:
    entries = []
    for role in _ROLES:
        value = side.get(role)
        paths = value if isinstance(value, list) else [value]
        entries.extend(
            {"role": role, "path": path, "sha256": sha256_file(path)}
            for path in paths
            if path
        )
    return entries


def expected_aux_hashes(gold: dict, gate: dict) -> dict:
    """The block for a request with no FSM map."""
    return {"gold": _entries(gold), "gate": _entries(gate), "request": []}
