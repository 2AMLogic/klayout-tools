"""The option branches of a variant's LVS rule decks, read as text (#10314).

The deck half of :mod:`klayout_tools.pdk_option_devices`: which device classes
each ``case <option>`` branch declares, which of those declarations are plain
ones that run whenever their branch does, the same for an ``if``/``unless``
block gated on a bound option constant (#10341), and whether every
``extract_devices`` call could be attributed to a class at all.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

from .pdk_option_closure import open_blocks, own_statement, runs_plainly
from .pdk_option_ruby import strings_masked

# `POLY_RES = $poly_res || '1k'` -- a deck option constant and its default.
_DECK_OPTION_RE = re.compile(
    r"""^\s*(?P<constant>[A-Z][A-Z0-9_]*)\s*=\s*\$(?P<key>\w+)"""
    r"""(?:\s*\|\|\s*(['"])(?P<default>[^'"]*)\3)?\s*(?:#.*)?$"""
)
_CASE_RE = re.compile(r"^\s*case\s+(?P<subject>\$?[A-Za-z_]\w*)\s*(?:#.*)?$")
# `unless METAL_LEVEL == '4LM' || METAL_LEVEL == '3LM'` -- a block gated on an
# option constant; its `else`/`elsif` lines bound its branches.
_GATE_RE = re.compile(r"^\s*(?P<keyword>if|unless)\s+(?P<condition>.+?)\s*$")
_ELSIF_ELSE_RE = re.compile(r"^\s*(?P<keyword>elsif|else)\b")
_THEN_RE = re.compile(r"\s+then$")
_GATE_ATOM_RE = re.compile(
    r"""(?P<join>&&|\|\|)?\s*(?P<name>[A-Z][A-Z0-9_]*)\s*(?P<compare>==|!=)\s*"""
    r"""(?P<quote>['"])(?P<value>(?:(?!\#\{)[^'"])*)(?P=quote)\s*"""
)
_CONSTANT_WORD_RE = re.compile(r"\b[A-Z][A-Z0-9_]*\b")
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
# What makes a double-quoted literal other than its own text: interpolation
# (`#{x}`, `#$x`, `#@x`) or an escape.
_COMPUTED_RE = re.compile(r"""\\|#[{$@]""")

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


@dataclass
class Arm:
    """One ``when``/``else`` arm of an option ``case``."""

    #: The ``when`` literals, ``None`` for ``else``.
    values: list[str] | None
    #: Lower-cased model -> whether a declaration of it here is a plain one,
    #: which runs whenever the arm does.
    models: dict[str, bool] = field(default_factory=dict)


@dataclass
class Gate:
    """One ``if``/``unless``/``else`` branch of a block gated on an option
    constant: the literals its condition compares the constant to, and whether
    the branch then runs. ``listed`` is ``None`` for a condition not read."""

    listed: frozenset[str] | None
    when_listed: bool = False
    #: Model as the deck spells it -> {rule deck: its declarations there}.
    models: dict[str, Counter[str]] = field(default_factory=dict)
    #: Lower-cased models declared plainly in the branch, which run whenever
    #: it does.
    plain: set[str] = field(default_factory=set)

    def holds(self, value: str) -> bool:
        """Whether the branch runs when the option is ``value``."""
        return self.listed is not None and (value in self.listed) == self.when_listed


@dataclass
class Family:
    """One deck option: the device classes its ``case`` branches and its
    option gates build."""

    constant: str | None = None
    #: The exact Ruby expressions each device-declaring case reads.
    subjects: set[str] = field(default_factory=set)
    #: Literal defaults for those subjects, with the files declaring them.
    defaults: dict[str, list[str]] = field(default_factory=dict)
    #: ``when`` value -> {model -> {rule deck: its declarations there}}.
    values: dict[str, dict[str, Counter[str]]] = field(default_factory=dict)
    #: The ``else`` branches' models.
    else_models: dict[str, Counter[str]] = field(default_factory=dict)
    #: The models of a branch whose ``when`` values could not be read.
    unlisted: Counter[str] = field(default_factory=Counter)
    #: The device-declaring branches of the ``if``/``unless`` blocks on the
    #: option, in order.
    gates: list[Gate] = field(default_factory=list)
    #: Lower-cased models the deck also declares outside this option's
    #: branches, so no value of it is shown to be exclusive.
    elsewhere: set[str] = field(default_factory=set)
    #: The arms of each ``case`` on the option, in order: one of each runs.
    cases: list[list[Arm]] = field(default_factory=list)
    #: Lower-cased models with a plain declaration in no block at all.
    anywhere: set[str] = field(default_factory=set)
    files: set[str] = field(default_factory=set)
    ambiguous: bool = False
    #: The deck writes the option's value itself.
    rewritten: bool = False

    @property
    def default(self) -> str | None:
        """The deck's default, ``None`` when it declares none or several:
        which assignment runs last is not read."""
        return next(iter(self.defaults)) if len(self.defaults) == 1 else None

    def taken(self, value: str) -> tuple[set[str], set[str]]:
        """The lower-cased models declared, and those declared plainly, by the
        arm each ``case`` takes for ``value`` -- the first ``when`` listing it,
        else the ``else`` -- and by each gate that holds for it."""
        declared: set[str] = set()
        plain: set[str] = set()
        for arms in self.cases:
            listing = [a for a in arms if a.values is not None and value in a.values]
            for arm in (listing or [a for a in arms if a.values is None])[:1]:
                declared.update(arm.models)
                plain.update(model for model, runs in arm.models.items() if runs)
        for gate in self.gates:
            if gate.holds(value):
                declared.update(model.lower() for model in gate.models)
                plain.update(gate.plain)
        return declared, plain

    def models(self) -> set[str]:
        """Every model the branches declare, as the deck spells it."""
        branches = [
            *self.values.values(),
            self.else_models,
            *(gate.models for gate in self.gates),
        ]
        return set(self.unlisted).union(*branches)

    def universe(self) -> set[str]:
        """Every value the deck lists for the option: a ``when`` literal of any
        of its ``case`` blocks, a literal a gate compares it to, or its
        default."""
        listed = {v for arms in self.cases for a in arms if a.values for v in a.values}
        return (
            listed
            | set(self.defaults)
            | set().union(*(g.listed for g in self.gates if g.listed))
        )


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


def _option_gates(
    text: str,
    masked: str,
    lines: list[str],
    starts: list[int],
    families: dict[str, Family],
    constants: dict[str, str],
) -> dict[int, _Chain]:
    """The top-level ``if``/``unless`` blocks of a deck that gate a bound
    option constant, by the offset of their opener."""
    gates: dict[int, _Chain] = {}
    for number, opening in _gate_headers(lines, starts).items():
        if open_blocks(masked[: starts[number]]):
            # Inside a `case` arm or another block the gate is that branch's
            # own code: what it declares may or may not run there.
            continue
        read = _gate(
            text[opening.start : opening.end],
            masked[opening.start : opening.end],
            constants,
        )
        if read is None:
            continue
        names, listed, when_listed = read
        constant = names[0]
        gate = Gate(listed, when_listed != (opening.keyword == "unless"))
        # A condition that is not read leaves every option it names unknown,
        # since what the block declares may depend on each.
        for name in names[1:]:
            families.setdefault(constants[name], Family()).ambiguous = True
        family = families.setdefault(constants[constant], Family())
        family.ambiguous = family.ambiguous or listed is None
        family.gates.append(gate)
        family.subjects.add(constant)
        gates[starts[number]] = _Chain(constant, family, gate)
    return gates


def _scan_cases(
    text: str, deck_file: str, families: dict[str, Family], constants: dict[str, str]
) -> None:
    """Record the option branches of ``text``: the arms of its ``case`` blocks
    and the branches of the ``if``/``unless`` blocks it gates on an option."""
    masked = strings_masked(text)
    lines = text.split("\n")
    starts = _line_starts(lines)
    declared = _declarations(text, masked)
    gates = _option_gates(text, masked, lines, starts, families, constants)
    case: _Case | None = None
    for number, line in enumerate(lines):
        at = starts[number]
        if at in gates:
            continue
        _attribute(declared.get(number, ()), deck_file, case, gates)
        if _rebranches(masked[:at], line, gates):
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


def _rebranches(before: str, line: str, gates: dict[int, _Chain]) -> bool:
    """Whether ``line`` is the ``else``/``elsif`` of an option gate -- found by
    the block still open before it, ``before`` being the deck up to the line --
    in which case the gate starts its next branch."""
    keyword = _ELSIF_ELSE_RE.match(line)
    if keyword is None:
        return False
    stack = open_blocks(before)
    chain = gates.get(stack[-1][0]) if stack else None
    if chain is None:
        return False
    chain.branch(keyword["keyword"])
    return True


def _attribute(
    declarations: Sequence[_Declaration],
    deck_file: str,
    case: _Case | None,
    gates: dict[int, _Chain],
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


@dataclass
class _Header:
    """An ``if``/``unless`` line of a deck, with the span of its condition."""

    keyword: str
    start: int
    end: int


def _gate_headers(lines: list[str], starts: list[int]) -> dict[int, _Header]:
    """``{line: header}`` over the ``if``/``unless`` lines of a deck: a
    condition ending in ``||`` or ``&&`` carries on into the next line."""
    headers: dict[int, _Header] = {}
    number = 0
    while number < len(lines):
        header = _GATE_RE.match(lines[number])
        if header is None:
            number += 1
            continue
        first = number
        start = starts[number] + header.start("condition")
        while lines[number].rstrip().endswith(("||", "&&")) and number + 1 < len(lines):
            number += 1
        headers[first] = _Header(header["keyword"], start, starts[number + 1] - 1)
        number += 1
    return headers


def _gate(
    condition: str, masked: str, constants: dict[str, str]
) -> tuple[list[str], frozenset[str] | None, bool] | None:
    """``(constants, literals, whether the block runs when the constant is one
    of them)`` for an ``if``/``unless`` condition on a bound option constant:
    the one a read condition compares, or every one an unread condition names
    (``literals`` is then ``None``). ``None`` for a condition on anything
    else, which gates no option. ``masked`` is ``condition`` with its literals
    blanked."""
    if (then := _THEN_RE.search(condition)) is not None:
        condition, masked = condition[: then.start()], masked[: then.start()]
    test = _gate_test(condition, masked)
    if test is not None:
        constant, listed, when_listed = test
        return ([constant], listed, when_listed) if constant in constants else None
    named = [name for name in _CONSTANT_WORD_RE.findall(masked) if name in constants]
    return (named, None, False) if named else None


def _gate_test(condition: str, masked: str) -> tuple[str, frozenset[str], bool] | None:
    """``(constant, literals, whether the block runs when the constant is one
    of them)`` for a condition of the shape ``C == 'a' || C == 'b'`` or
    ``C != 'a' && C != 'b'``; ``None`` for any other, so nothing is presumed
    about when it runs."""
    atoms: list[re.Match[str]] = []
    at = 0
    while (atom := _GATE_ATOM_RE.match(masked, at)) is not None:
        if bool(atoms) != (atom["join"] is not None):
            return None
        atoms.append(atom)
        at = atom.end()
    if not atoms or at != len(masked) or len({a["name"] for a in atoms}) > 1:
        return None
    joins = {a["join"] for a in atoms[1:]}
    if len({a["compare"] for a in atoms}) > 1 or len(joins) > 1:
        return None
    # `==` names the values that run and `!=` the ones that do not; the other
    # pairings are always true or always false.
    join, compare = atoms[-1]["join"], atoms[0]["compare"]
    if join is not None and (join == "&&") != (compare == "!="):
        return None
    values = [condition[a.start("value") : a.end("value")] for a in atoms]
    computed = any(
        a["quote"] == '"' and _COMPUTED_RE.search(value)
        for a, value in zip(atoms, values, strict=True)
    )
    if computed:
        return None
    return atoms[0]["name"], frozenset(values), compare == "=="


def _literal_values(listed: str) -> list[str] | None:
    """The values of a ``when`` list, ``None`` when Ruby computes one of
    them, so the text is not what it compares."""
    quoted = _QUOTED_RE.findall(listed)
    if any(one[0] == '"' and _COMPUTED_RE.search(one) for one in quoted):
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


@dataclass
class _Chain:
    """One top-level ``if``/``unless`` block on a bound option constant being
    read, with the branch of it being read."""

    subject: str
    family: Family
    gate: Gate

    def record(self, model: str, deck_file: str, plain: bool) -> None:
        self.family.subjects.add(self.subject)
        self.family.files.add(deck_file)
        self.gate.models.setdefault(model, Counter())[deck_file] += 1
        if plain:
            self.gate.plain.add(model.lower())

    def branch(self, keyword: str) -> None:
        """Start the block's ``else``/``elsif`` branch: the ``else`` of a
        condition that was read runs under exactly the values it excludes."""
        if keyword == "else" and self.gate.listed is not None:
            self.gate = Gate(self.gate.listed, not self.gate.when_listed)
        else:
            # An `elsif` condition is not read, nor is the `else` of a branch
            # whose own was not.
            self.family.ambiguous = True
            self.gate = Gate(None)
        self.family.gates.append(self.gate)
