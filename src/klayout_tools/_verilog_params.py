"""Verilog top-level parameter overrides for Yosys scripts (issue #3466).

``klt synthesize`` (and the ``klt equiv`` gold side it gates through) accept an
optional ``parameters`` object -- ``name -> value`` -- applied with Yosys's
``chparam`` between ``read_verilog`` and ``hierarchy``. The values land in a
generated ``.ys`` script, so they are validated tightly here: nothing that
could end a script line or break out of a quoted string is accepted.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from typing import Any

_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
#: A ``parameters`` key: ``PARAM`` (top module) or ``module.PARAM`` (issue
#: #4698: a parameter of another module).
_PARAM_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*(\.[A-Za-z_][A-Za-z0-9_$]*)?")
#: Characters a string-valued parameter may carry: no quotes, backslashes,
#: whitespace control characters, ``;`` or ``#`` (script separators/comments).
_STRING_VALUE_RE = re.compile(r"[A-Za-z0-9_ .,:/+\-=@%]*")


def validate_parameters(
    parameters: Any, error_cls: type[Exception], field: str
) -> dict[str, int | str]:
    """Validate the optional ``parameters`` object; ``{}`` when omitted.

    Keys must be Verilog identifiers, optionally module-qualified as
    ``module.PARAM`` (issue #4698); values must be integers or plain
    strings. Booleans and floats are rejected: ``chparam`` has no unambiguous
    rendering for either, and a silently-coerced ``true`` would be a
    wrong-config result.
    """
    if parameters is None:
        return {}
    if not isinstance(parameters, dict):
        raise error_cls(f"{field} must be a JSON object (name -> integer or string)")
    for key, value in parameters.items():
        if not isinstance(key, str) or not _PARAM_KEY_RE.fullmatch(key):
            raise error_cls(
                f"{field} keys must be Verilog identifiers, optionally "
                f"module-qualified as 'module.PARAM'; got {key!r}"
            )
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise error_cls(
                f"{field}[{key!r}] must be an integer or a string -- got "
                f"{type(value).__name__}"
            )
        if isinstance(value, str) and not _STRING_VALUE_RE.fullmatch(value):
            raise error_cls(
                f"{field}[{key!r}] string value {value!r} has characters "
                "outside the supported set (letters, digits, space and "
                "_ . , : / + - = @ %)"
            )
    return dict(parameters)


def has_submodule_parameters(parameters: dict[str, int | str] | None) -> bool:
    """True when ``parameters`` carries a module-qualified (``module.PARAM``)
    key (issue #4698)."""
    return any("." in name for name in (parameters or {}))


def chparam_lines(parameters: dict[str, int | str], top: str) -> list[str]:
    """The ``chparam`` script lines for ``parameters`` (empty when there is
    nothing to override).

    Unqualified keys target module ``top``; ``module.PARAM`` keys target
    ``module`` (issue #4698) and get their own line (preceded by a
    ``select -assert-any`` existence check), in sorted-module order after the
    top-level line, so the script is deterministic.
    """
    if not parameters:
        return []
    by_module: dict[str, list[str]] = {}
    for key, value in parameters.items():
        module, _, name = key.rpartition(".")
        rendered = f"{value}" if isinstance(value, int) else f'"{value}"'
        by_module.setdefault(module or top, []).append(f"-set {name} {rendered}")
    order = ([top] if top in by_module else []) + sorted(set(by_module) - {top})
    lines: list[str] = []
    for module in order:
        if module != top:
            # chparam only warns on an unknown module; assert so the run fails
            # with "selection is empty" instead of a later error. `-defer`
            # (see `read_verilog_line`) names each RTL module `$abstract\<m>`.
            lines.append(f"select -assert-any $abstract\\{module}")
        lines.append(f"chparam {' '.join(by_module[module])} {module}")
    return lines


#: Characters a define value may carry: no quotes, backslashes, whitespace,
#: ``;`` or ``#`` (script separators/comments) or control characters.
_DEFINE_VALUE_RE = re.compile(r"[A-Za-z0-9_.,:/+\-=@%]*")


def validate_defines(
    defines: Any, error_cls: type[Exception], field: str
) -> dict[str, str | None]:
    """Validate the optional ``defines`` object; ``{}`` when omitted (issue
    #4196).

    Keys must be Verilog identifiers; values are a plain string
    (``-D NAME=VALUE``) or ``null`` (bare ``-D NAME``). The values land in a
    generated ``.ys`` script, so nothing that could end a script line or
    break out of a token is accepted.
    """
    if defines is None:
        return {}
    if not isinstance(defines, dict):
        raise error_cls(f"{field} must be a JSON object (name -> string or null)")
    for key, value in defines.items():
        if not isinstance(key, str) or not _NAME_RE.fullmatch(key):
            raise error_cls(f"{field} keys must be Verilog identifiers; got {key!r}")
        if value is None:
            continue
        if not isinstance(value, str):
            raise error_cls(
                f"{field}[{key!r}] must be a string or null -- got "
                f"{type(value).__name__}"
            )
        if not _DEFINE_VALUE_RE.fullmatch(value):
            raise error_cls(
                f"{field}[{key!r}] value {value!r} has characters outside the "
                "supported set (letters, digits and _ . , : / + - = @ %)"
            )
    return dict(defines)


def uses_systemverilog(path: str) -> bool:
    """Whether this source gets the Yosys ``read_verilog -sv`` frontend."""
    return path.lower().endswith((".sv", ".svh"))


def yosys_filename(path: object) -> str:
    """``path`` as a Yosys script argument that opens that file and no other.

    Yosys expands filename patterns and backslash escapes, even inside
    quotes, so an unescaped ``lane[0].v`` reads ``lane0.v``; and it splits a
    line at whitespace. Pattern characters are escaped and a path holding a
    delimiter is quoted.
    """
    text = re.sub(r"([\\*?\[])", r"\\\1", str(path))
    return f'"{text}"' if re.search(r"[\s;#]", text) else text


def yosys_output_filename(path: object) -> str:
    """``path`` as the argument of a Yosys ``write_*`` command, which opens it
    literally: quoted like :func:`yosys_filename`, but never escaped."""
    text = str(path)
    return f'"{text}"' if re.search(r"[\s;#]", text) else text


def engine_liberty_target(path: str) -> str:
    """The file a ``klt equiv`` liberty input names to the engine (issue
    #10195): its ``os.path.realpath`` whenever the target can be represented
    safely in a Yosys script, else ``path``."""
    resolved = os.path.realpath(path)

    # POSIX can return undecodable filename bytes as surrogate characters.
    # Keep the link name when the UTF-8 script cannot represent its target.
    try:
        resolved.encode("utf-8")
    except UnicodeEncodeError:
        return path

    # Preserve the supplied link if its target cannot be quoted safely.
    # Native Yosys can still follow the link, and sandbox failures get a hint.
    if re.search(r'["\r\n*?\[\]\\]', resolved):
        return path
    return resolved


def read_verilog_line(
    path: object,
    defines: dict[str, str | None] | None = None,
    parameters: dict[str, int | str] | None = None,
    include_dirs: tuple[str, ...] = (),
    no_whitebox: bool = False,
    literal: bool = False,
) -> str:
    """The Yosys ``read_verilog`` line for RTL source ``path`` (issue #3797).

    ``.sv``/``.svh`` sources (case-insensitive) are read with ``-sv`` so
    ordinary SystemVerilog (``logic``, ``always_ff``) parses; every other
    extension keeps the plain Verilog-2005 front end, so existing ``.v``
    designs are parsed exactly as before.

    ``defines`` (issue #4196) adds ``-D NAME[=VALUE]`` preprocessor defines,
    in sorted-name order so the script is deterministic.

    ``parameters`` (issue #4698): when any key is module-qualified the source
    is read with ``-defer``, so modules stay unelaborated until ``hierarchy``
    and ``chparam`` can reach a sub-module's parameter before anything (e.g.
    ``$readmemh``) evaluates it. Top-level-only overrides are unchanged.

    ``include_dirs`` (issue #10226) adds one ``-I<dir>`` each: extra search
    directories for `` `include `` files. Yosys searches the directory of
    the file it is reading before any ``-I`` directory (verified live on
    0.67), so these can only resolve an include the source's own directory
    could not -- which is exactly the case of a copy staged elsewhere, as
    ``klt synthesize --order-sensitivity`` writes.

    ``no_whitebox`` (issue #10929) adds ``-nowb``: the front end deletes the
    ``(* whitebox *)`` and ``(* lib_whitebox *)`` attributes from the modules
    it loads, so the passes that follow derive, lower and flatten them like
    any other module. ``klt equiv`` reads every side that way, because a
    boundary left in place is never compared, and so does ``klt synthesize``
    (issue #10949) through :func:`synthesize_source_lines`.

    ``literal`` (issue #11252) names the file through :func:`yosys_filename`.
    """
    text = str(path)
    flags = "-nowb " if no_whitebox else ""
    flags += "-sv " if uses_systemverilog(text) else ""
    if has_submodule_parameters(parameters):
        flags += "-defer "
    for name in sorted(defines or {}):
        value = (defines or {})[name]
        flags += f"-D {name} " if value is None else f"-D {name}={value} "
    flags += "".join(f"-I{directory} " for directory in include_dirs)
    return f"read_verilog {flags}{yosys_filename(text) if literal else text}"


#: Clears ``whitebox`` from every module read so far (issues #10929, #10949).
#: ``read_verilog -nowb`` alone leaves the attribute on the ``$abstract\<m>``
#: placeholder a ``-defer`` read stores, and a module carrying it is invisible
#: to ``select`` -- the check that precedes a module-qualified ``chparam``.
UNSET_WHITEBOX_LINE = "setattr -mod -unset whitebox =A:whitebox"


def equiv_source_lines(side: dict[str, Any]) -> list[str]:
    """``klt equiv``'s reads of one side's RTL ``sources`` (issue #10929).

    A ``(* whitebox *)`` module of the sources is that side's logic: left
    marked it is never derived, lowered or flattened. The ``setattr`` line
    covers a ``-defer`` read, whose ``$abstract`` placeholders keep the
    attribute despite ``-nowb``.
    """
    defines, parameters = side.get("defines") or {}, side.get("parameters")
    lines = [
        read_verilog_line(path, defines, parameters, no_whitebox=True, literal=True)
        for path in side["sources"]
    ]
    return [*lines, UNSET_WHITEBOX_LINE]


def equiv_stub_lines(side: dict[str, Any]) -> list[str]:
    """``klt equiv``'s reads of one side's ``blackbox_verilog`` stubs, which
    stay opaque ``-lib`` modules. ``-nowb`` drops a stub's ``(* whitebox *)``,
    which ``-lib`` alone keeps, body and all (issue #10929).
    """
    return [
        f"read_verilog -lib -nowb {yosys_filename(path)}"
        for path in side.get("blackbox_verilog", ())
    ]


def synthesize_source_lines(
    sources: list[str],
    defines: dict[str, str | None] | None = None,
    parameters: dict[str, int | str] | None = None,
    include_dirs: dict[str, tuple[str, ...]] | None = None,
    spell: Callable[[str], str] = str,
) -> list[str]:
    """``klt synthesize``'s reads of the RTL ``sources`` (issue #10949): one
    ``read_verilog -nowb`` line per source, then :data:`UNSET_WHITEBOX_LINE`.

    A ``(* whitebox *)`` module of the sources is the design's own logic, so
    it is derived, lowered and mapped like any other module. Left marked,
    ``proc``, ``synth`` and the arithmetic probe skip it and ``write_verilog``
    leaves it out as a boxed module: its instances stay in the netlist naming
    a module the file does not define, and the run reports zero cells. The
    ``setattr`` is for the ``-defer`` read a module-qualified ``parameters``
    key selects (see :func:`chparam_lines`), whose ``$abstract`` placeholders
    keep the attribute despite ``-nowb``.

    ``spell`` renders each ``sources`` entry the way the script spells its
    path; ``include_dirs`` is keyed by the unspelled entry. The returned
    lines must precede every declared macro's ``-lib`` stub, which keeps
    whatever attribute its file carries and must stay opaque (issue #2635).
    """
    lines = [
        read_verilog_line(
            spell(source),
            defines,
            parameters,
            (include_dirs or {}).get(source, ()),
            no_whitebox=True,
        )
        for source in sources
    ]
    return [*lines, UNSET_WHITEBOX_LINE]
