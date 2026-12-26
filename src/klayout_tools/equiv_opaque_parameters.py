"""Parameter evidence for a named macro cut, including RTLIL's lossy cases."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from .equiv_errors import EquivError

CUT_FIELD = "request.opaque_cut"

_PARAMETER = re.compile(r"parameter (?:(signed|real) )?(\S+)(?: (.+))?")
# Isolate preprocessed HDL tokens. Quoted strings, comments and escaped
# identifiers can all contain text that looks like a keyword or declaration.
_TOKEN = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\\\S+|[\w$]+|[^\s]', re.S)
_PP_DUMP = re.compile(
    r"^-- Verilog code after preprocessor --\n(.*?)^-- END OF DUMP --$", re.M | re.S
)


def rtlil_parameters(lines: list[str] | tuple[str, ...], indent: int) -> dict[str, str]:
    """Read every parameter at this depth or refuse it. RTLIL can omit a
    real default entirely and prints real overrides with limited precision."""
    values = {}
    for line in lines:
        if not line.startswith(" " * indent + "parameter "):
            continue
        match = _PARAMETER.fullmatch(line.strip())
        if not match:
            raise EquivError(
                f"{CUT_FIELD}: cannot interpret parameter declaration {line.strip()!r}"
            )
        flags, raw_name, value = match.groups()
        name = raw_name.removeprefix("\\")
        if value is None or flags == "real":
            raise EquivError(
                f"{CUT_FIELD}: parameter '{name}' has a real or unrepresented value; "
                "its equality cannot be established"
            )
        values[name] = f"{flags} {value}" if flags else value
    return values


def _module_tokens(dump: str, module: str) -> Iterator[list[str]]:
    """Yield token lists only for definitions of the selected macro."""
    for source in _PP_DUMP.finditer(dump):
        # Includes can insert source-location directives between any two tokens.
        code = re.sub(r"(?m)^[ \t]*`(?:file_push|file_pop|line)\b[^\n]*", "", source[1])
        tokens = (
            m[0] for m in _TOKEN.finditer(code) if not m[0].startswith(("//", "/*"))
        )
        for token in tokens:
            if token != "module":
                continue
            name = next(tokens, "")
            if name in ("automatic", "static"):
                name = next(tokens, "")
            if name.removeprefix("\\") == module:
                body: list[str] = []
                for word in tokens:
                    if word == "endmodule":
                        yield body
                        break
                    body.append(word)


def _declarators(body: list[str], start: int) -> Iterator[list[str]]:
    """Yield the tokens before each assignment, skipping nested expressions."""
    depth = 0
    begin: int | None = start
    for i in range(start, len(body)):
        word = body[i]
        if depth == 0:
            if word in (";", ")"):
                break
            if word == "=" and begin is not None:
                yield body[begin:i]
                begin = None
            if word == ",":
                begin = i + 1
        depth += int(word in ("(", "[", "{")) - int(word in (")", "]", "}"))


def _check_types(body: list[str], module: str, names: dict[str, str]) -> None:
    # Recognize the domains represented by RTLIL values and -pwires. A typedef,
    # a two-state type, or a sign without a range can lose information there.
    # A comma continues the preceding type. Reject the whole group if its
    # explicit type cannot be verified.
    starts = [2] if body[:2] == ["#", "("] else []
    starts.extend(
        i + 1
        for i, word in enumerate(body)
        if word == "parameter" and (i == 0 or body[i - 1] not in ("(", ","))
    )
    known = set()
    for start in starts:
        for decl in _declarators(body, start):
            if not decl:
                continue
            name = decl[-1].removeprefix("\\")
            if name not in names:
                continue
            kind = decl[:-1]
            if kind[:1] == ["parameter"]:
                kind = kind[1:]
            # A packed integral range has elaborated width and sign in -pwires.
            if kind and kind != ["integer"] and not _packed_type(kind):
                raise EquivError(
                    f"{CUT_FIELD}: parameter '{name}' of '{module}' has a type "
                    "the cut cannot validate. Use an untyped value, integer, "
                    "or an integral parameter with a literal [N:0] range"
                )
            known.add(name)
    unknown = sorted(names.keys() - known)
    if unknown:
        raise EquivError(
            f"{CUT_FIELD}: cannot establish the declaration of parameter '{unknown[0]}'"
        )


def _packed_type(kind: list[str]) -> bool:
    if kind[:1] in (["wire"], ["reg"], ["logic"]):
        kind = kind[1:]
    if kind[:1] in (["signed"], ["unsigned"]):
        kind = kind[1:]
    # -pwires normalizes a vector's bounds. Width uniquely recovers them
    # only for a descending, zero-based vector.
    return (
        len(kind) == 5
        and kind[0] == "["
        and kind[1].replace("_", "").isdecimal()
        and kind[2:] == [":", "0", "]"]
    )


def check_parameter_declarations(
    paths: list[str], module: str, names: dict[str, str]
) -> None:
    """Establish that Yosys can represent each preprocessed parameter type."""
    found = False
    for path in paths:
        try:
            dump = Path(path).read_text(encoding="utf-8")
        except (ValueError, OSError) as exc:
            raise EquivError(
                f"{CUT_FIELD}: cannot read parameter declarations: {exc}"
            ) from exc
        for body in _module_tokens(dump, module):
            found = True
            _check_types(body, module, names)
    if not found:
        raise EquivError(
            f"{CUT_FIELD}: cannot establish the parameter declaration types "
            f"of '{module}'"
        )
