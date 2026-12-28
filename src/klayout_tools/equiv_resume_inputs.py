"""Check the Verilog inputs before adopting a sequential proof (#10903)."""

from __future__ import annotations

import re
from typing import Any

from ._jsongz import READ_ERRORS, open_text

_EXTERNAL_READ = re.compile(r"`[ \t]*include|\$readmem\w*", re.ASCII)
# Object-like macros with one literal token cannot introduce a directive or
# system task when substituted as a whole token. Check every definition, even
# in an inactive branch, so a conditional redefinition cannot hide a read.
_LITERAL = re.compile(r"(?:[a-zA-Z0-9_]+|[0-9]*'[sS]?[bBoOdDhH][0-9a-fA-FxXzZ_]+)")
_SIMPLE_DEFINE = re.compile(
    rf"`define[ \t]+([a-zA-Z_]\w*)(?:[ \t]+{_LITERAL.pattern})?"
    r"(?:[ \t]*//[^`\n]*)?",
    re.ASCII,
)
# A backtick adjacent to an identifier, dollar or backtick could join tokens.
# The fallback matches the backtick without a name, which refuses the resume.
_MACRO_USE = re.compile(r"(?<![\w$`])`([a-zA-Z_][\w$]*)|`", re.ASCII)
_DIRECTIVES = {
    "celldefine",
    "default_nettype",
    "else",
    "elsif",
    "endcelldefine",
    "endif",
    "ifdef",
    "ifndef",
    "resetall",
    "timescale",
    "undef",
}


def _line_refusal(line: str, literals: dict[str, bool]) -> str | None:
    if match := _EXTERNAL_READ.search(line):
        return f"contains {match[0]}, which can read a file outside the fingerprint"
    if line.rstrip().endswith("\\"):
        return "uses a line continuation that can hide an external file read"
    if "`" not in line:
        return None
    if "``" in line:
        return "uses macro token pasting (``), which can form an external file read"
    if definition := _SIMPLE_DEFINE.fullmatch(line.strip()):
        # A conditional definition need not override a complex command-line
        # value. Keep that name ineligible even after a simple definition.
        literals.setdefault(definition[1], True)
        return None
    for macro in _MACRO_USE.finditer(line):
        name = macro[1]
        if name == "define" or (name not in _DIRECTIVES and not literals.get(name)):
            return f"uses macro syntax ({macro[0]}) that can hide an external file read"
    return None


def _source_refusal(path: str, literals: dict[str, bool]) -> str | None:
    try:
        # Yosys drops carriage returns, even inside tokens. Split only on LF
        # so an embedded CR cannot hide part of a directive or a system task.
        with open_text(path, newline="\n") as source:
            for line in source:
                if reason := _line_refusal(line.replace("\r", ""), literals):
                    return reason
    except READ_ERRORS:
        return "could not be read to check for external file dependencies"
    return None


def stage_resume_refusal(sides: dict[str, dict[str, Any]]) -> str | None:
    """A reason to rerun stage 1 when its declared inputs may read other files.

    Scan the text that Yosys reads, including gzip streams. Admit simple
    object-like macros across sources in read order. Reject preprocessing
    whose expansion could introduce a file dependency.

    A side with an ``opaque_cut`` needs no scan (issue #10869): its proof
    reads only the prepared design, whose digest is in the fingerprint.
    """
    for label, side in sides.items():
        if side.get("opaque_cut"):
            continue
        literals = {
            name: not value or _LITERAL.fullmatch(value) is not None
            for name, value in (side.get("defines") or {}).items()
        }
        for field, kind in (
            ("sources", "source"),
            ("blackbox_verilog", "blackbox file"),
        ):
            for path in side.get(field, ()):
                if reason := _source_refusal(path, literals):
                    return f"{label} {kind} '{path}' {reason}"
    return None
