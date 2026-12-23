"""Symbol-content gates for the local ``klt netlist`` backend (issue #10547).

The gates in :mod:`klayout_tools.netlist_diagnostics` read the exported SPICE
because xschem marks a missing symbol in it (``IS MISSING``). Two neighbours
of that failure leave no mark at all -- xschem 3.4.7 writes a plausible
"fresh" ``.spice``, exits without a usable diagnostic, and the deck is wrong
-- so they are decided here, from the top sheet's own instances, the symbol
files klt can locate, and xschem's full stderr (the payload keeps only the
last :data:`~klayout_tools.netlist_diagnostics.DIAGNOSTICS_TAIL_BYTES`):

* **A symbol that loads with no content** (:data:`EMPTY_SYMBOL_CODE`). A
  generator (``gen.sh(1)``: run through the shell, its stdout read as the
  symbol) that exits non-zero, cannot be executed, or names an interpreter
  that is not installed, and a zero-byte ``.sym``, all hand xschem an empty
  symbol. With an instance ``format`` the card then has no terminals
  (``M1 nfet_03v3 L=0.5u W=2u m=3`` for ``@name @pinlist @model L=@L W=@W
  m=@m``); without one the device is dropped, leaving the same two-line deck
  as a sheet holding only ``devices/title.sym``. An instance is refused when
  the symbol file klt resolves holds no symbol at all (no ``K {...}`` element,
  no legacy ``G {...}`` attributes and no pin: zero-byte, blank, header-only
  or truncated), when its card is shorter than its ``format`` requires (a pin
  placeholder expanded to nothing), or when a generator's instance has no
  card at all.
* **A subcircuit whose schematic is missing**
  (:data:`MISSING_SCHEMATIC_CODE`). xschem prints ``load_schematic(): unable
  to open file: ...`` and writes the instance plus an empty ``.subckt child
  A`` / ``.ends`` pair: an open circuit in a simulator. A symbol meant to be
  a black box prints nothing here (measured: ``type=primitive``,
  ``spice_sym_def``), so it is not refused; ``spice_stop=true``, a
  ``schematic=`` redirect to a missing file and an ignored instance in front
  of a missing child all do print it and are refused, since xschem appends
  the same empty ``.subckt`` for them.

Scope: the top sheet's instances only (a missing schematic deeper in the
hierarchy still reaches stderr), instances carrying ``spice_ignore=true`` are
skipped, and an instance whose symbol klt cannot locate is left to the
``unresolved_symbol`` gate. klt never runs a generator itself; what a
generator returned is read from the deck.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from .netlist_block import _attr_tokens, _braced_body, _symbol_attr_element
from .netlist_export import NetlistError

#: ``error.code`` of the gate on a symbol that loaded with no content.
EMPTY_SYMBOL_CODE = "empty_symbol"

#: ``error.code`` of the gate on a subcircuit whose schematic cannot be opened.
MISSING_SCHEMATIC_CODE = "missing_schematic"

#: xschem 3.4.7 on stderr when a subcircuit symbol's schematic is missing.
_MISSING_SCHEMATIC_RE = re.compile(
    r"^load_schematic\(\): unable to open file: (.+?), ffname=", re.MULTILINE
)

#: A symbol reference that carries a generator argument list, ``gen.sh(1)``.
#: xschem 3.4.7 runs such a reference through the shell and reads its output
#: as the symbol whether or not the file is executable; any other reference
#: is read as a plain file.
_GENERATOR_RE = re.compile(r"^(.+?)\((.*)\)$", re.DOTALL)

#: ``set XSCHEM_LIBRARY_PATH {...}`` in an rc file; a best-effort read, since
#: the rc file is arbitrary Tcl. xschem ignores this variable in the
#: environment, so the rc file is the only place klt can learn it.
_RC_LIBRARY_RE = re.compile(
    r'^\s*set\s+XSCHEM_LIBRARY_PATH\s+[{"](.*)[}"]\s*$', re.MULTILINE
)
_ENV_RE = re.compile(r"\$env\((\w+)\)")

#: The ``x y rot flip scale`` an instance carries between its two brace groups.
_PLACEMENT_RE = re.compile(r"^[-+0-9.eE\s]*$")

#: Placeholders a ``format`` token may hold: ``@@D`` and ``@pinlist`` and
#: ``@#0:net_name`` come from the symbol's pins, ``@model`` from an attribute.
_PLACEHOLDER_RE = re.compile(r"@@\w+|@pinlist\b|@#\d+[\w:]*|@\w+")
_PIN_PREFIXES = ("@@", "@pinlist", "@#")
_SAFE_TOKEN_RE = re.compile(r"^[\w@#.:=+\-/]+$")


@dataclass(frozen=True)
class _Symbol:
    """A symbol file klt could read: its path, the ``K {...}`` attributes and
    whether the file holds a symbol at all. A ``K {...}`` element counts even
    when empty (``devices/bindkeys_cheatsheet.sym`` is a decoration sheet), a
    legacy ``G {...}`` only when it carries attributes, a pin on its own;
    a zero-byte, blank, header-only or truncated file holds no symbol."""

    path: str
    attrs: dict[str, str]
    has_content: bool

    @property
    def template(self) -> dict[str, str]:
        return dict(_attr_tokens(self.attrs.get("template", "")))


def check_no_missing_schematic(stdout: str, stderr: str) -> None:
    """Raise ``NetlistError(missing_schematic)`` when xschem named a schematic
    it could not open. Must read the full streams, not the payload's tail."""
    for stream in (stderr, stdout):
        hit = _MISSING_SCHEMATIC_RE.search(stream)
        if hit is None:
            continue
        missing = hit.group(1).strip()
        raise NetlistError(
            "xschem could not open the schematic of a symbol an instance refers "
            f"to: {missing}. The netlist still names that block, with an empty "
            ".subckt body, so it is wrong and none was written. Add the missing "
            "schematic, or declare the symbol a black box (type=primitive, or "
            "spice_sym_def=...).",
            code=MISSING_SCHEMATIC_CODE,
            details={"schematic": missing},
        )


def check_symbol_content(
    schematic: str,
    data: bytes,
    *,
    rcfile: str | None = None,
    symbol_path: Sequence[str] = (),
) -> None:
    """Raise ``NetlistError(empty_symbol)`` for a top-sheet instance whose
    symbol xschem loaded with no content, judged from ``data`` (the exported
    deck, after ``--block`` post-processing) and the symbol files klt finds."""
    try:
        with open(schematic, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return
    cards = _cards(data)
    dirs = _library_dirs(rcfile, symbol_path, schematic)
    for ref, attrs in _instances(text):
        _check_instance(ref, attrs, cards, dirs)


def _cards(data: bytes) -> list[str]:
    """The deck's instance cards: non-blank lines that start with a letter, so
    ``.subckt``, ``*`` comments and ``+`` continuations are all left out."""
    lines = []
    for line in data.decode("utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if stripped and stripped[0].isalpha():
            lines.append(stripped)
    return lines


def _library_dirs(
    rcfile: str | None, symbol_path: Sequence[str], schematic: str
) -> list[str]:
    """Where xschem looks for a symbol reference, in its order of precedence:
    the rc file's ``XSCHEM_LIBRARY_PATH``, then ``--symbol-path``, the
    schematic's directory and the working directory."""
    dirs: list[str] = []
    if rcfile is not None:
        try:
            with open(rcfile, encoding="utf-8", errors="replace") as handle:
                rc_text = handle.read()
        except OSError:
            rc_text = ""
        for match in _RC_LIBRARY_RE.finditer(rc_text):
            for entry in match.group(1).split(os.pathsep):
                expanded = _ENV_RE.sub(
                    lambda found: os.environ.get(found.group(1), ""), entry
                ).strip()
                if expanded:
                    dirs.append(
                        os.path.expanduser(
                            expanded
                            if os.path.isabs(expanded)
                            else os.path.join(os.getcwd(), expanded)
                        )
                    )
    dirs.extend(symbol_path)
    dirs.append(os.path.dirname(os.path.abspath(schematic)))
    dirs.append(os.getcwd())
    return dirs


def _elements(text: str) -> Iterator[tuple[list[str], str, dict[str, str]]]:
    """``(head words, body, attributes)`` of every ``<tag> [args] {body}``
    element, walked in order so a brace inside another element's body is
    never taken for a new element. A ``C`` instance carries its attributes in
    a second brace group after ``x y rot flip scale``; that group is consumed
    here and returned as ``attributes`` (empty for every other element)."""
    pos = 0
    while (brace := text.find("{", pos)) >= 0:
        body = _braced_body(text, brace)
        if body is None:
            return
        head = text[text.rfind("\n", 0, brace) + 1 : brace].split()
        end = brace + len(body) + 2
        attrs: dict[str, str] = {}
        if head[:1] == ["C"]:
            nxt = text.find("{", end)
            if nxt >= 0 and _PLACEMENT_RE.match(text[end:nxt]):
                attr_body = _braced_body(text, nxt)
                if attr_body is not None:
                    attrs = dict(_attr_tokens(attr_body))
                    end = nxt + len(attr_body) + 2
        pos = end
        yield head, body, attrs


def _instances(text: str) -> list[tuple[str, dict[str, str]]]:
    """``(symbol reference, attributes)`` of every ``C {...}`` instance."""
    return [
        (body.strip(), attrs)
        for head, body, attrs in _elements(text)
        if head[:1] == ["C"]
    ]


def _has_pins(text: str) -> bool:
    """Whether the symbol declares a pin (``B 5 x1 y1 x2 y2 {...}``)."""
    return any(head[:2] == ["B", "5"] for head, _, _ in _elements(text))


def _resolve(ref: str, dirs: Sequence[str]) -> str | None:
    candidates = [ref] if os.path.isabs(ref) else [os.path.join(d, ref) for d in dirs]
    return next((path for path in candidates if os.path.isfile(path)), None)


def _read_symbol(path: str) -> _Symbol | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None
    body, _ = _symbol_attr_element(text)
    has_content = body is not None
    if not has_content:
        # No ``K {...}``: a legacy symbol keeps its attributes in ``G {...}``.
        body, _ = _symbol_attr_element(text, legacy_fallback=True)
        has_content = bool(body and body.strip()) or _has_pins(text)
    attrs: dict[str, str] = dict(_attr_tokens(body)) if body else {}
    return _Symbol(path=path, attrs=attrs, has_content=has_content)


def _format(attrs: dict[str, str], symbol: _Symbol | None) -> str | None:
    """The SPICE ``format`` in effect: the instance's, else the symbol's."""
    for source in (attrs, symbol.attrs if symbol else {}):
        for key in ("spice_format", "format"):
            if source.get(key):
                return source[key].strip()
    return None


def _pin_tokens(fmt: str) -> list[str]:
    """The single-line format's tokens that take a value from a pin."""
    if "\n" in fmt or "\r" in fmt:
        return []
    return [
        token
        for token in fmt.split()
        if any(ref.startswith(_PIN_PREFIXES) for ref in _PLACEHOLDER_RE.findall(token))
    ]


def _required(tokens: Sequence[str], attrs: dict[str, str]) -> int | None:
    """How many card tokens the format must yield, or ``None`` when a token
    uses something this does not model (``tcleval(...)``, a bus) and the
    comparison could only mislead. A pin placeholder yields at least one, an
    attribute placeholder one when its value is set, a literal one."""
    total = 0
    for token in tokens:
        if not _SAFE_TOKEN_RE.match(token):
            return None
        refs = _PLACEHOLDER_RE.findall(token)
        if not refs or any(ref.startswith(_PIN_PREFIXES) for ref in refs):
            total += 1
        elif all(attrs.get(ref.lstrip("@")) for ref in refs):
            total += 1
    return total


def _refuse(message: str, ref: str, attrs: dict[str, str]) -> NetlistError:
    return NetlistError(
        message + " Nothing was written.",
        code=EMPTY_SYMBOL_CODE,
        details={"instance": attrs.get("name"), "symbol": ref},
    )


def _check_instance(
    ref: str,
    attrs: dict[str, str],
    cards: Sequence[str],
    dirs: Sequence[str],
) -> None:
    if not ref or attrs.get("spice_ignore", "").lower() == "true":
        return
    generator = _GENERATOR_RE.match(ref)
    path = None if generator else _resolve(ref, dirs)
    symbol = _read_symbol(path) if path else None
    if symbol is not None and not symbol.has_content:
        raise _refuse(
            f"instance {attrs.get('name') or '?'} refers to symbol {symbol.path}, "
            "which has no content: xschem loaded no symbol for it, so its card is "
            "wrong or missing. Restore the symbol file.",
            ref,
            attrs,
        )
    effective = {**(symbol.template if symbol else {}), **attrs}
    name = effective.get("name")
    if not name:
        return
    card = next((line for line in cards if line.split()[0] == name), None)
    fmt = _format(attrs, symbol)
    if card is None:
        if generator is None or (fmt or "").startswith("*"):
            return
        raise _refuse(
            f"instance {name} (symbol {ref}) is missing from the netlist: xschem "
            "ran the symbol generator but wrote no card for it, so the generator "
            "most likely returned no symbol. Fix the generator, or give the "
            "instance spice_ignore=true to leave it out on purpose.",
            ref,
            attrs,
        )
    pin_tokens = _pin_tokens(fmt) if fmt else []
    if not pin_tokens:
        return
    assert fmt is not None
    required = _required(fmt.split(), effective)
    fields = card.split()
    if required is not None and len(fields) < required:
        raise _refuse(
            f"instance {name} (symbol {ref}) is netlisted without its terminals: "
            f"its format needs {required} fields but the card has {len(fields)} "
            f"({card!r}), so the symbol loaded with no pins. Fix the symbol or "
            "its generator.",
            ref,
            attrs,
        )
