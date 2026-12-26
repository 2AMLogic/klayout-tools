"""Parse the bounded multicycle SDC syntax and compare its setup/hold pairs."""

from __future__ import annotations

import re
from collections import defaultdict
from itertools import zip_longest
from typing import Any

from ._sta_path_selectors import SELECTOR_CHARS

_COMMAND = "set_multicycle_path"
# Keep the final getter bracket separate from literal brackets in a bus name.
_WORD = re.compile(
    r"\[\s*(get_cells|get_pins|get_ports)\s+([^\s]+?)\s*\](?=\s|$)|(\S+)"
)
# A selector carries its request-spelled field as well as its name.
_Selector = tuple[str, str]
# The edges are None on the SDC side, whose edge flags remain unchecked.
_Key = tuple[str, _Selector, str | None, str | None, _Selector, str | None]


def _selector(token: re.Match[str] | None, field: str) -> _Selector | None:
    if token is None:
        return None
    getter, getter_value, bare = token.groups()
    value = getter_value or bare
    if not SELECTOR_CHARS.issuperset(value):
        return None
    # Preserve numeric bus bits such as bank/a[0]/Q. Other bracket forms
    # may be Tcl command substitutions, even inside a getter argument.
    if not re.fullmatch(r"[^\[\]]+(?:\[[0-9]+\][^\[\]]*)*", value):
        return None
    if getter == "get_ports":
        if field == "through":
            return None
        field += "_port"
    return field, value


def parse_multicycle(line: str) -> dict[str, Any] | None:
    """Recognize one explicit side and one bounded selector per named point."""
    tokens = iter(_WORD.finditer(line))
    next(tokens)  # command name
    side = None
    multiplier = None
    selection: dict[str, _Selector] = {}
    for token in tokens:
        word = token.group(3)
        if word in ("-setup", "-hold") and side is None:
            side = word[1:]
        elif word in ("-from", "-through", "-to") and word[1:] not in selection:
            selector = _selector(next(tokens, None), word[1:])
            if selector is None:
                return None
            selection[word[1:]] = selector
        elif word and multiplier is None and re.fullmatch(r"[0-9]+", word):
            try:
                multiplier = int(word)
            except ValueError:  # Exceeds the interpreter's integer-string limit.
                return None
        else:
            return None
    if not multiplier or side is None or not {"from", "to"} <= selection.keys():
        return None
    return {
        "cmd": _COMMAND,
        "bound": side,
        "value": multiplier,
        **dict(selection.values()),
    }


def _entry_selector(entry: dict[str, Any], side: str) -> _Selector:
    """The kind and name of one endpoint, in request spelling."""
    key = f"{side}_port" if f"{side}_port" in entry else side
    return key, entry[key]


def _qualified(selector: _Selector, edge: str | None) -> str:
    field, name = selector
    subject = f"port {name}" if field.endswith("_port") else name
    return subject if edge is None else f"{subject} ({edge})"


def compare_multicycle(
    commands: list[dict[str, Any]], entries: list[dict[str, Any]] | None
) -> list[dict[str, Any]]:
    """Cancel equal entries first so repeating or reordering a selection is stable.

    Issue #10036: explicit port selectors and cell/pin selectors have
    distinct keys. Edge qualifiers join the key as well. Edge flags in
    SDC remain unchecked, and their inferred absence is suppressed by the
    caller."""
    requested: dict[_Key, list[int]] = defaultdict(list)
    for entry in entries or []:
        for side in ("setup", "hold"):
            key = (
                side,
                _entry_selector(entry, "from"),
                entry.get("from_edge"),
                entry.get("through"),
                _entry_selector(entry, "to"),
                entry.get("to_edge"),
            )
            requested[key].append(entry[side])
    unmatched: dict[_Key, list[dict[str, Any]]] = defaultdict(list)
    for cmd in commands:
        if cmd["cmd"] != _COMMAND:
            continue
        key = (
            cmd["bound"],
            _entry_selector(cmd, "from"),
            None,
            cmd.get("through"),
            _entry_selector(cmd, "to"),
            None,
        )
        if cmd["value"] in requested[key]:
            requested[key].remove(cmd["value"])
        else:
            unmatched[key].append(cmd)

    rows = []
    for key, values in requested.items():
        side, source, from_edge, through, target, to_edge = key
        subject = f"{_qualified(source, from_edge)} -> {_qualified(target, to_edge)}"
        if through is not None:
            subject += f" through {through}"
        for cmd, value in zip_longest(unmatched[key], values):
            rows.append(
                {
                    "command": _COMMAND,
                    "bound": side,
                    "subject": subject,
                    source[0]: source[1],
                    "through": through,
                    target[0]: target[1],
                    "request_value": value,
                    "sdc_value": cmd["value"] if cmd else None,
                    **({"line": cmd["line"]} if cmd else {}),
                }
            )
    return rows
