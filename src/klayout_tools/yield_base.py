"""``klt yield``'s shared vocabulary, as a leaf module (issue #8724).

Holds what every ``yield_*`` sibling needs before any of them can be
imported: the command's error contract (:class:`YieldError`), the payload
version ``klt yield-samples`` and ``klt yield-csv`` share
(:data:`SAMPLE_SET_SCHEMA_VERSION`), and the one status `klt sim` grades a
distrusted draw with (:data:`_SIM_INCONCLUSIVE_STATUS`).

These used to live in :mod:`klayout_tools.yield_analysis`, which imports its
siblings at module scope -- so a sibling that needed :class:`YieldError`
could only reach it through a lazy import (``yield_provenance._yield_error``,
deleted in the same split). This follows the ``<verb>_base`` leaf pattern
(``lvs_base.py``, ``signoff_base.py``): importing nothing ``yield*``, so
every sibling imports these names at module scope with no cycle.
:mod:`.yield_analysis` re-exports all three, so
``klayout_tools.yield_analysis.<name>`` resolves exactly as it did before.
"""

from __future__ import annotations

#: Mirrors ``sim._INCONCLUSIVE_STATUS`` -- the single status `klt sim` grades
#: a draw it does not trust with, whichever of the two reasons produced it
#: (``options.fail_on_diagnostic``, issue #2492, or a plausibility-bound
#: violation, issue #2493; see that constant's own note on why they are one
#: token rather than two). Repeated here rather than imported so reading a
#: sim report never drags `klt sim`'s whole module in; a rename on either side
#: is caught by ``tests/test_yield.py``'s cross-module assertion (issue #2507).
_SIM_INCONCLUSIVE_STATUS = "inconclusive"

#: ``klt yield-samples``' own payload version -- versioned per command, as
#: ``docs/json-contract.md`` requires, independently of
#: :data:`klayout_tools.yield_analysis.SCHEMA_VERSION` (which mirrors the
#: native crate's ``klt yield`` report shape). ``klt yield-csv`` emits the
#: same document shape under the same version.
SAMPLE_SET_SCHEMA_VERSION = 1


class YieldError(Exception):
    """Raised when ``klt yield`` cannot run: a bad/missing input document, a
    request the native extension rejects, a sample set too small to carry a
    confidence interval, or the native extension not being built.

    The CLI turns this into a clean stderr message + exit code 1, never a
    traceback -- see ``docs/json-contract.md``.
    """
