"""The supported ``klayout`` module floor: the one version comparison every
connectivity verb shares (issues #10822 and #10842).

``pyproject.toml`` declares ``klayout>=0.30`` as a floor, not a pin
(``docs/design/klayout-engine-version-pin.md``). A resolver therefore never
pairs this package with an older module, but ``pip install --no-deps`` beside
an already-installed ``klayout==0.28.x`` does, and nothing in ``klt`` said so.
On the ``klayout==0.28.17.post1`` distribution -- whose module reports
``0.28.17-1`` -- ``klt extract`` and ``klt lvs`` died mid-run with
``AttributeError: 'Netlist' object has no attribute 'top_circuits'``. A 0.29.x
module has that method but still lacks ``LayoutToNetlist.polygons_of_net``
and ``texts_of_net``, which extraction calls -- and ``klt components``, ``klt
erc``, ``klt power``, ``klt tap-distance`` and layout-input ``klt em`` call
``polygons_of_net`` too. :func:`require_supported_klayout` turns such a
crash into a clean refusal naming the installed version, the floor and the
remedy.

Every function here is pure over the version string it is handed and imports
nothing from the package, the ``_engine_remedy`` shape: ``build_identity``,
which reads the imported module's version, exposes the check without an
import cycle.
"""

from __future__ import annotations

import re

KLAYOUT_MIN_VERSION: tuple[int, ...] = (0, 30)
"""The lowest supported ``klayout`` module, as ``(major, minor)``: the floor
``pyproject.toml`` declares as ``klayout>=0.30``. The two move together."""

KLAYOUT_MIN_VERSION_TEXT = ".".join(str(part) for part in KLAYOUT_MIN_VERSION)
"""The same floor as a dotted string, for messages."""

_LEADING_COMPONENTS_RE = re.compile(r"\s*(\d+(?:\.\d+)*)")


def klayout_version_components(version: str | None) -> tuple[int, ...] | None:
    """The leading dotted-decimal components of ``version`` (``"0.28.17-1"``
    -> ``(0, 28, 17)``, as ``"0.28.17.post1"`` does), or ``None`` when it
    carries none (``None``, ``""``, ``"unknown"``).

    Only the leading components are read: a release suffix (``.post1``,
    ``-1``) is dropped.
    """
    if not isinstance(version, str):
        return None
    match = _LEADING_COMPONENTS_RE.match(version)
    return tuple(int(part) for part in match.group(1).split(".")) if match else None


def _padded(parts: tuple[int, ...], width: int) -> tuple[int, ...]:
    """``parts`` extended with trailing zeros to ``width`` components."""
    return parts + (0,) * (width - len(parts))


def require_supported_klayout(version: str | None, error_cls: type[Exception]) -> None:
    """Raise ``error_cls`` when ``version`` is below :data:`KLAYOUT_MIN_VERSION`.

    Compared component by component with a missing trailing component read as
    zero, so ``0.30`` and ``0.30.14`` are at the floor or above it and
    ``0.29.99`` is below. An unresolvable or unparseable ``version`` never
    raises: the check refuses an engine known to be too old and says nothing
    about one it cannot read.

    ``error_cls`` is the caller's own error type -- ``ExtractError`` in
    ``run_extract``, ``LvsError`` in ``run_lvs``, ``ErcError`` in ``run_erc``
    -- so each verb reports the refusal through the error handling it
    already has. Call it before any engine runs: the floor is the package's,
    not one engine's. A verb calls it on exactly the paths that reach the
    newer API, so its paths that work on an older module keep working -- a
    mesh-input ``klt em``, a geometry-only ``klt tap-distance``.
    """
    found = klayout_version_components(version)
    if found is None:
        return
    width = max(len(found), len(KLAYOUT_MIN_VERSION))
    if _padded(found, width) >= _padded(KLAYOUT_MIN_VERSION, width):
        return
    raise error_cls(
        f"the imported klayout module is version {version}, but klayout-tools "
        f"requires klayout>={KLAYOUT_MIN_VERSION_TEXT}: this module predates "
        "API that this command is built on. "
        "Install a supported module, e.g. "
        f"pip install 'klayout>={KLAYOUT_MIN_VERSION_TEXT}' (an install that "
        "holds klayout back with --no-deps is unsupported) -- see "
        "docs/design/klayout-engine-version-pin.md, 'Engine version "
        "compatibility'"
    )
