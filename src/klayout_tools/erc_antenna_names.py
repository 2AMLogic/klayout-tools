"""Match a PDK antenna rule table to the spec's conductor names."""

from __future__ import annotations

from . import _warn


def match_antenna_layers(
    limits: dict[str, tuple[float, str]], names: list[str], pdk: str
) -> dict[str, tuple[float, str]]:
    """Add case-insensitive aliases for the non-gate layers in this stackup.

    When the table names none of ``names`` -- the ``stackup`` entries the
    spec declares -- a warning says so on stderr, each name through
    ``escaped``: printed raw, a line break in a name started a row of its
    own and an escape code reached the terminal (issue #10771). ``escaped``
    is imported in the function because the ``cli`` package imports every
    command module, and ``erc_cmd`` imports :mod:`.erc`, which imports this
    module.
    """
    matched = dict(limits)
    folded = {layer.casefold(): rule for layer, rule in limits.items()}
    for name in names:
        if name.casefold() in folded:
            matched.setdefault(name, folded[name.casefold()])
    if names and matched.keys().isdisjoint(names):
        from .cli._stdout_encoding import escaped

        _warn.warn(
            f"klt erc: warning: no non-gate stackup layer "
            f"({', '.join(map(escaped, names))}) "
            f"matches the {pdk} antenna table ({', '.join(sorted(limits))})"
        )
    return matched
