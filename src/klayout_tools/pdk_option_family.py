"""What one deck option builds, as read from a variant's LVS rule decks (#10314).

The records :mod:`klayout_tools.pdk_option_deck` fills from the ``case`` blocks
of a deck and :mod:`klayout_tools.pdk_option_gate` from its ``if``/``unless``
gates (#10341), and :mod:`klayout_tools.pdk_option_devices` judges a selection
against.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field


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
