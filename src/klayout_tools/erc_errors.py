"""The exception ``klt erc`` raises, for every module that validates a spec
or runs a check.

:class:`ErcError` was defined in :mod:`klayout_tools.erc_spec` until that
file reached its size ceiling and could not give it ``carried`` (issue
#10784). ``erc_spec`` imports it back, so ``from klayout_tools.erc_spec
import ErcError`` and ``from klayout_tools.erc import ErcError`` keep
working.
"""

from __future__ import annotations


class ErcError(Exception):
    """Raised when ``klt erc`` cannot run: a bad layout/spec file, a
    malformed stackup/via declaration, an unresolvable top cell, an unknown
    ``--pdk`` name, or a spec whose gate role matches no geometry at all.

    The CLI turns this into a clean stderr message + exit code 1, never a
    traceback -- see ``docs/json-contract.md``.

    ``carried`` names the strings ``message`` interpolates that ``klt`` did
    not write itself -- the ``stackup`` names an unknown
    ``antenna_limits[].layer`` is listed against (issue #10784), and the top
    cell name and KLayout message of a failed connectivity extraction (issue
    #10801) -- for the ``--format text`` error line to show each of their
    control characters as an escape. Printed raw, a line break in one of them
    split the error line and an escape code reached the terminal. Empty for
    every other error.
    ``str(exc)``, which a library caller and the JSON envelope's
    ``error.message`` read, is the message as composed.
    """

    def __init__(self, message: str, *carried: str) -> None:
        super().__init__(message)
        self.carried = carried
