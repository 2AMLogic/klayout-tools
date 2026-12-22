"""The PDK-variant environment variable a family's vendor PCells read
(issue #10492).

A vendor PyCell library is written to be loaded by the PDK's own KLayout
autoload macro, and that macro can leave process state behind that the PCells
then rely on. gf180mcu's ``gf180mcu.lym`` does: after registering its
libraries it sets ``GF_PDK_OPTION`` to ``D`` when the variable is unset, and
``klayout_api_cells``' ``cap_mim`` and ``metal_resistor`` read
``os.environ["GF_PDK_OPTION"]`` inside ``produce_impl`` to refuse a stack
option the variant does not offer. klt imports those packages without running
the macro (:mod:`klayout_tools.pdk_pcell`), so the variable stayed unset and
both cells failed with ``KeyError`` unless the caller exported it by hand --
although ``--pdk`` had already named the variant.

:func:`variant_env` supplies it from the variant klt resolved, which is more
than the macro can do: the macro cannot tell which variant it was loaded for
and assumes ``D`` everywhere. Three rules, all from the issue:

* **A caller's value is left alone.** Only an *unset* variable is supplied.
  One that disagrees with the resolved variant is still honoured, and said
  so: in ``warnings`` when the draw succeeds, in the error when it fails.
* **The supplied value lasts for the draw only.** It is removed afterwards,
  so a later draw for another variant in the same process does not find it
  and take it for a caller's.
* **Nothing is guessed.** A variant name that is not the family name plus one
  option letter gets no value.

This is not vendor PCell semantics re-implemented (``docs/ARCHITECTURE.md``):
klt sets the one input the PDK's own loader would have set, and the vendor
code decides what to draw from it.

Setting the variable is only half of it: the vendor code has to *run* to read
it. KLayout keeps a library's variants by PCell and parameters alone, for as
long as any layout in the process uses one, and hands a matching request the
live variant without calling ``produce_impl`` again. :func:`add_variant` is
the draw that notices, so geometry drawn under one option never answers a
request made under another.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from threading import RLock
from typing import Any

from .pdk_families import pdk_variant_family

#: PDK family -> the environment variable its vendor PCells read for the
#: variant. The value is the variant's option letter -- the part of the
#: variant name after the family (``gf180mcuD`` -> ``D``).
_VARIANT_ENV_NAMES: dict[str, str] = {"gf180mcu": "GF_PDK_OPTION"}

# ``os.environ`` is process-wide: a second draw must not read the first's
# inferred value as though its own caller had set it.
_ENV_LOCK = RLock()

#: The library variant cells klt drew while holding a variant variable, each
#: with the value the vendor PCell read: ``id(cell) -> (cell, value)``. KLayout
#: destroys a library's variant when the last layout using it goes, and
#: :func:`add_variant` drops the record then, so a record never outlives the
#: geometry it describes. Only touched inside :func:`variant_env`'s lock.
_DRAWN_UNDER: dict[int, tuple[Any, str]] = {}


@dataclass(frozen=True)
class VariantEnv:
    """The variant variable as one vendor draw saw it."""

    #: The variable's name (``"GF_PDK_OPTION"``).
    name: str
    #: What the vendor PCell reads during this draw.
    value: str
    #: What the resolved variant corresponds to; ``value`` when klt set it.
    resolved: str
    #: The resolved PDK variant (``"gf180mcuD"``).
    variant: str
    #: ``True`` when klt set the variable, ``False`` when the caller had.
    supplied: bool

    def describe(self) -> str:
        """One sentence on where the value came from, for an error message."""
        if self.supplied:
            return (
                f"klt set {self.name}={self.value} for this draw, from PDK "
                f"variant '{self.variant}'"
            )
        text = (
            f"{self.name}={self.value} was already set in the environment, and "
            "klt leaves a caller's value alone"
        )
        if self.value != self.resolved:
            text += (
                f"; PDK variant '{self.variant}' corresponds to "
                f"{self.name}={self.resolved} (unset the variable to let klt "
                "supply that)"
            )
        return text

    @property
    def warning(self) -> str | None:
        """Set when the caller's value disagrees with the resolved variant:
        the vendor PCell drew for an option ``--pdk`` did not name."""
        if self.supplied or self.value == self.resolved:
            return None
        return f"the vendor PCell drew for another PDK option: {self.describe()}"


def variant_env_value(variant: str) -> tuple[str, str] | None:
    """``(name, value)`` of the variable ``variant``'s vendor PCells read, or
    ``None`` when its family has none or the name carries no option letter."""
    family = pdk_variant_family(variant)
    name = _VARIANT_ENV_NAMES.get(family)
    option = variant[len(family) :]
    if name is None or len(option) != 1 or not "A" <= option <= "Z":
        return None
    return name, option


@contextmanager
def variant_env(variant: str) -> Iterator[VariantEnv | None]:
    """Hold ``variant``'s variable in ``os.environ`` for one vendor draw.

    Yields what the draw sees, or ``None`` for a variant with no such
    variable. A value klt supplied is removed on exit, also when the draw
    raises; a caller's value is never touched.
    """
    known = variant_env_value(variant)
    if known is None:
        yield None
        return
    name, resolved = known
    with _ENV_LOCK:
        supplied = name not in os.environ
        if supplied:
            os.environ[name] = resolved
        try:
            yield VariantEnv(name, os.environ[name], resolved, variant, supplied)
        finally:
            if supplied:
                os.environ.pop(name, None)


def add_variant(
    layout: Any,
    handle: Any,
    pcell_id: int,
    values: dict[str, Any],
    env: VariantEnv | None,
) -> tuple[int, str | None]:
    """``layout.add_pcell_variant`` that also says whether the vendor drew the
    variant under ``env``. Call it inside :func:`variant_env`.

    Returns ``(variant, conflict)``. ``conflict`` is ``None`` when the vendor
    drew the variant in this call, or when the live variant KLayout reused is
    one klt drew under the same value -- two identical devices for one option
    share a variant, as they always have. Otherwise it is the reason the
    reused variant cannot answer this request, and the caller must not use
    it: klt drew it under another value, or did not draw it at all (another
    caller of the library did) and so cannot tell.

    The reused variant is refused, never redrawn: redrawing would change the
    library cell the layouts already using it were produced from.
    """
    if env is None:
        return layout.add_pcell_variant(handle, pcell_id, values), None
    library = handle.layout()
    live = {cell.cell_index() for cell in library.each_cell()}
    variant = layout.add_pcell_variant(handle, pcell_id, values)
    source = library.cell(layout.cell(variant).library_cell_index())
    for key in [key for key, (cell, _) in _DRAWN_UNDER.items() if cell._destroyed()]:
        del _DRAWN_UNDER[key]
    if source.cell_index() not in live:
        _DRAWN_UNDER[id(source)] = (source, env.value)
        return variant, None
    drawn = _DRAWN_UNDER.get(id(source), (None, None))[1]
    if drawn == env.value:
        return variant, None
    origin = (
        f"that klt did not draw, so the {env.name} it was drawn under is unknown"
        if drawn is None
        else f"drawn under {env.name}={drawn}"
    )
    return variant, (
        "another layout in this process still holds a variant with the same "
        f"parameters {origin}, and KLayout reuses a live variant instead of "
        "running the vendor PCell again, so the result may not be what "
        f"{env.name}={env.value} draws. Release that layout, or run this "
        f"request in its own process. {env.describe()}"
    )
