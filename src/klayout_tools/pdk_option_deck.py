"""The option branches of a variant's LVS rule decks, read as text (#10314).

The deck half of :mod:`klayout_tools.pdk_option_devices`: which device classes
each ``case <option>`` branch declares, which of those declarations are plain
ones that run whenever their branch does, and whether every ``extract_devices``
call could be attributed to a class at all. The ``if``/``unless`` blocks gated
on an option constant are read by :mod:`klayout_tools.pdk_option_gate`.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

from .pdk_option_closure import open_blocks, own_statement, runs_plainly
from .pdk_option_family import Arm, Family
from .pdk_option_gate import Chain, option_gates, rebranches
from .pdk_option_ruby import COMPUTED_RE, strings_masked

# `POLY_RES = $poly_res || '1k'` -- a deck option constant and its default.
_DECK_OPTION_RE = re.compile(
    r"""^\s*(?P<constant>[A-Z][A-Z0-9_]*)\s*=\s*\$(?P<key>\w+)"""
    r"""(?:\s*\|\|\s*(['"])(?P<default>[^'"]*)\3)?\s*(?:#.*)?$"""
)
_CASE_RE = re.compile(r"^\s*case\s+(?P<subject>\$?[A-Za-z_]\w*)\s*(?:#.*)?$")
# `when 'a', 'b'` -- a branch that is exactly a list of quoted literals.
_WHEN_LIST_RE = re.compile(
    r"""^\s*when\s+(?P<values>(?:'[^']*'|"[^"]*")(?:\s*,\s*(?:'[^']*'|"[^"]*"))*)"""
    r"""\s*(?:#.*)?$"""
)
_WHEN_ANY_RE = re.compile(r"^\s*when\b")
_ELSE_OR_END_RE = re.compile(r"^\s*(?P<keyword>else|end)\b")
# `extract_devices(resistor_with_bulk('ppolyf_u_1k', 1000, BResistor), ...)`:
# the device class name is the first string literal of the inner constructor.
_EXTRACT_MODEL_RE = re.compile(
    r"""\bextract_devices\s*\(\s*[\w.]+\s*\(\s*(['"])(?P<model>(?:(?!\#\{)[^'"])+)\1"""
    r"""(?=\s*[,)])"""
)
_EXTRACT_WORD_RE = re.compile(r"\bextract_devices\b")
_QUOTED_RE = re.compile(r"""'[^']*'|"[^"]*\"""")
# `=`, `||=`, `+=`, `[0] =` ... but no comparison, match or `=>`.
_ASSIGNED = r"\s*(?:\[[^\]\n]*\]\s*)?(?:\|\||&&|\*\*|<<|>>|[-+*/%&|^])?=(?![=~>])"
# `<< 'x'` and the methods that change a string in place.
_MUTATED = r"\s*(?:<<|\.\s*(?:\w+!|(?:replace|concat|insert|prepend|clear|setbyte)\b))"
# Ways to write a global or constant that name it as a symbol or a string.
_INDIRECT_WRITE_RE = re.compile(r"\b(?:global_variable_set|const_set|remove_const)\b")


def _written(masked: str, name: str) -> int:
    """How often ``masked`` code gives ``name`` (a regex for a global or a
    constant) a value or changes the one it holds."""
    direct = rf"{name}(?!\w)(?:{_ASSIGNED}|{_MUTATED})"
    # `$a, b = ...`; a last target is already matched above.
    parallel = rf"(?m)^\s*(?:\*?\$?\w+\s*,\s*)*\*?{name}(?!\w)\s*,[^=\n]*=(?![=~>])"
    alias = rf"\balias\s+{name}(?!\w)"
    return sum(len(re.findall(p, masked)) for p in (direct, parallel, alias))


def _rewritten(texts: list[str], masked: list[str], key: str) -> bool:
    """Whether the closure writes the option's global, or a constant bound to
    it beyond that binding, so the value reaching a ``case`` is not the one
    selected. Which write runs last is not read. ``masked`` is ``texts`` with
    the string literals blanked."""

    def writes(name: str) -> int:
        return sum(_written(code, name) for code in masked)

    bound = Counter(
        option["constant"]
        for text in texts
        for line in text.splitlines()
        if (option := _DECK_OPTION_RE.match(line)) and option["key"] == key
    )
    return (
        any(_INDIRECT_WRITE_RE.search(code) for code in masked)
        or writes(rf"\${re.escape(key)}") > 0
        or any(writes(rf"(?<![\w$@.]){name}") > count for name, count in bound.items())
    )


def unread_declarations(codes: list[str]) -> bool:
    """Whether some ``extract_devices`` names a class that is not read."""
    return any(
        len(_EXTRACT_WORD_RE.findall(strings_masked(code)))
        != len(_EXTRACT_MODEL_RE.findall(code))
        for code in codes
    )


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def deck_families(decks: list[tuple[str, str]]) -> dict[str, Family]:
    """``{option key: family}`` over the deck closure (``(code,
    variant-relative path)`` per file), keeping the options whose branches build
    at least one device class."""
    families: dict[str, Family] = {}
    # A constant is bound where the driver declares it and switched on in a
    # `%include`d rule deck, so the bindings are closure-wide.
    constants: dict[str, str] = {}
    defaults: dict[str, list[tuple[str | None, str]]] = {}
    for text, deck_file in decks:
        for line in text.splitlines():
            if (binding := _DECK_OPTION_RE.match(line)) is not None:
                constant = binding["constant"]
                constants[constant] = binding["key"]
                defaults.setdefault(constant, []).append(
                    (binding["default"], deck_file)
                )
    plain: set[str] = set()
    for text, deck_file in decks:
        plain |= _plain_declarations(text)
        _scan_cases(text, deck_file, families, constants)
    texts = [text for text, _ in decks]
    masked = [strings_masked(text) for text in texts]
    for key, family in families.items():
        family.anywhere = plain
        family.rewritten = _rewritten(texts, masked, key)
        family.constant = next(
            (s for s in sorted(family.subjects) if s in constants), None
        )
        family.defaults = _case_defaults(family.subjects, defaults)
        # A gate that declares no device (gf180mcu's layer derivations are
        # gated the same way its extractions are) says nothing about models.
        family.gates = [gate for gate in family.gates if gate.models]
    families = {
        key: family
        for key, family in families.items()
        if family.values or family.else_models or family.unlisted or family.gates
    }
    _mark_shared_models(families, texts)
    return families


def _mark_shared_models(families: dict[str, Family], texts: list[str]) -> None:
    """Fill each family's ``elsewhere``: the models declared more often across
    the closure than in its branches -- unconditionally, under another option,
    or in a shape the branch reader does not attribute."""
    declared = Counter(
        match["model"].lower()
        for text in texts
        for match in _EXTRACT_MODEL_RE.finditer(text)
    )
    for family in families.values():
        attributed = Counter(model.lower() for model in family.unlisted.elements())
        branches = [*family.values.values(), family.else_models]
        for branch in [*branches, *(gate.models for gate in family.gates)]:
            for model, decks in branch.items():
                attributed[model.lower()] += sum(decks.values())
        family.elsewhere = set(declared - attributed)


def _case_defaults(
    subjects: set[str], defaults: dict[str, list[tuple[str | None, str]]]
) -> dict[str, list[str]]:
    """A fallback applies only to the constant its assignment gives a value.

    A bare global or a constant without a fallback leaves the selection
    unknown when the runner does not supply the switch.
    """
    candidates: dict[str, list[str]] = {}
    for subject in sorted(subjects):
        if subject not in defaults:
            return {}
        for value, deck_file in defaults[subject]:
            if value is None:
                return {}
            candidates.setdefault(value, []).append(deck_file)
    return candidates


def _plain_declarations(text: str) -> set[str]:
    """The lower-cased models declared by a statement of their own, unmodified
    and in no block."""
    masked = strings_masked(text)
    return {
        match["model"].lower()
        for match in _EXTRACT_MODEL_RE.finditer(text)
        if runs_plainly(masked, match.start())
    }


#: One ``extract_devices`` call: the model it names, whether it is a statement
#: of its own, and the blocks open around it -- a declaration runs with a
#: branch only as a statement of its own, and which blocks enclose it says
#: whose it is.
_Declaration = tuple[str, bool, list[tuple[int, str]]]


def _line_starts(lines: list[str]) -> list[int]:
    """The offset of each line of a text split on ``\n``, and of its end."""
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line) + 1)
    return starts


def _declarations(text: str, masked: str) -> dict[int, list[_Declaration]]:
    """``{line: declarations}`` for the ``extract_devices`` calls of ``text``,
    each with whether it is a statement of its own and the blocks open around
    it. Matched over the whole text, as `_mark_shared_models` counts them, so
    a call wrapped across lines belongs to the branch it starts in."""
    declared: dict[int, list[_Declaration]] = {}
    for match in _EXTRACT_MODEL_RE.finditer(text):
        start = text.count("\n", 0, match.start())
        declared.setdefault(start, []).append(
            (
                match["model"],
                own_statement(masked, match.start()),
                open_blocks(masked[: match.start()]),
            )
        )
    return declared


def _scan_cases(
    text: str, deck_file: str, families: dict[str, Family], constants: dict[str, str]
) -> None:
    """Record the option branches of ``text``: the arms of its ``case`` blocks
    and the branches of the ``if``/``unless`` blocks it gates on an option."""
    masked = strings_masked(text)
    lines = text.split("\n")
    starts = _line_starts(lines)
    declared = _declarations(text, masked)
    gates = option_gates(text, masked, lines, starts, families, constants)
    case: _Case | None = None
    for number, line in enumerate(lines):
        at = starts[number]
        if at in gates:
            continue
        _attribute(declared.get(number, ()), deck_file, case, gates)
        if rebranches(masked[:at], line, gates):
            continue
        header = _CASE_RE.match(line)
        if header is not None:
            key = _case_option(header["subject"], constants)
            if key is not None:
                case = _Case(header["subject"], families.setdefault(key, Family()))
                case.family.cases.append(case.arms)
            # A `case` on something else inside a branch is that branch's code.
            elif case is not None and not case.encloses(line):
                case = None
        elif case is None:
            continue
        elif case.header(line):
            if case.closed:
                case = None


def _attribute(
    declarations: Sequence[_Declaration],
    deck_file: str,
    case: _Case | None,
    gates: dict[int, Chain],
) -> None:
    """Give each declaration to the innermost option gate around it, else to
    the ``case`` arm it is in; one in neither is the deck's own."""
    for model, own, stack in declarations:
        chain = next((gates[at] for at, _ in reversed(stack) if at in gates), None)
        if chain is not None:
            chain.record(model, deck_file, own and stack[-1][0] in gates)
        elif case is not None:
            case.record(
                model, deck_file, own and [kind for _, kind in stack] == ["case"]
            )


def _literal_values(listed: str) -> list[str] | None:
    """The values of a ``when`` list, ``None`` when Ruby computes one of
    them, so the text is not what it compares."""
    quoted = _QUOTED_RE.findall(listed)
    if any(one[0] == '"' and COMPUTED_RE.search(one) for one in quoted):
        return None
    return [one[1:-1] for one in quoted]


def _case_option(subject: str, constants: dict[str, str]) -> str | None:
    """The option a ``case`` subject selects: a ``$key`` global directly, or
    a constant the deck bound to one; ``None`` for any other subject."""
    if subject.startswith("$"):
        return subject[1:]
    return constants.get(subject)


@dataclass
class _Case:
    """One ``case <option>`` block being read."""

    subject: str
    family: Family
    when_indent: int | None = None
    #: The arm being read, ``None`` while no ``when`` was met or when a
    #: clause's values could not be read.
    arm: Arm | None = None
    #: This block's arms, listed in ``family.cases``.
    arms: list[Arm] = field(default_factory=list)
    closed: bool = False

    def encloses(self, line: str) -> bool:
        """Whether ``line`` is indented inside a branch of this block."""
        return self.when_indent is not None and _indent(line) > self.when_indent

    def header(self, line: str) -> bool:
        """Consume a ``when``/``else``/``end`` that bounds a branch at the
        block's own indentation; ``False`` for branch content (or a deeper
        ``when``/``else``/``end`` of a nested construct)."""
        indent = _indent(line)
        if self.when_indent is None:
            if not _WHEN_ANY_RE.match(line):
                return False
            self.when_indent = indent
        elif indent > self.when_indent:
            return False
        listed = _WHEN_LIST_RE.match(line)
        values = None if listed is None else _literal_values(listed["values"])
        if values is not None:
            self._open(values)
            return True
        if _WHEN_ANY_RE.match(line):
            self.arm = None
            self.family.ambiguous = True
            return True
        keyword = _ELSE_OR_END_RE.match(line)
        if keyword is None:
            return False
        self.closed = keyword["keyword"] == "end"
        if not self.closed:
            self._open(None)
        return True

    def _open(self, values: list[str] | None) -> None:
        self.arm = Arm(values)
        self.arms.append(self.arm)

    def record(self, model: str, deck_file: str, plain: bool) -> None:
        self.family.subjects.add(self.subject)
        self.family.files.add(deck_file)
        if self.arm is None:
            self.family.unlisted[model] += 1
            return
        lower = model.lower()
        self.arm.models[lower] = plain or self.arm.models.get(lower, False)
        if self.arm.values is None:
            self.family.else_models.setdefault(model, Counter())[deck_file] += 1
            return
        # One declaration under `when 'a', 'b'` is counted once, in `a`.
        for index, value in enumerate(self.arm.values):
            branch = self.family.values.setdefault(value, {})
            branch.setdefault(model, Counter())[deck_file] += index == 0
