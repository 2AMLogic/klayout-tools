"""The attribute that marks a module read from a declared library (#10887).

The library reads set a per-elaboration name, Yosys scripts rename it to
:data:`DECLARED_BLACKBOX_ATTR` after ``hierarchy``, and the RTLIL dumps are
normalized so that unchanged inputs keep one digest (#11935).
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from uuid import uuid4

from .equiv_errors import EquivError

#: Set on each module of a declared library after hierarchy elaboration.
DECLARED_BLACKBOX_ATTR = "klt_declared_blackbox"


def new_declaration_marker() -> str:
    """A frontend attribute reserved for this elaboration's library reads."""
    return f"{DECLARED_BLACKBOX_ATTR}_{uuid4().hex}"


def declaration_marker_lines(marker: str) -> list[str]:
    """Canonicalize declaration origin after parameter derivation.

    A source's own attributes can survive in the frontend AST even after
    `setattr` unsets them on the initial RTLIL module. Give library reads a
    fresh marker, then clear any source-supplied canonical marker and replace
    the fresh one only after hierarchy. The RTLIL dumps can still name the
    fresh marker: see :func:`normalize_declaration_marker`.
    """
    return [
        f"setattr -mod -unset {DECLARED_BLACKBOX_ATTR} =A:{DECLARED_BLACKBOX_ATTR}",
        f"setattr -mod -set {DECLARED_BLACKBOX_ATTR} 1 -unset {marker} =A:{marker}",
    ]


def normalize_declaration_marker(paths: Iterable[str], marker: str) -> None:
    """Give ``marker`` a fixed name in the RTLIL dumps at ``paths``.

    Newer Yosys writes a string table that still lists an unset attribute, and
    keeps it through ``read_rtlil``. A per-run name there would change the
    digest of unchanged inputs (#11935). Dumps without it are not rewritten.
    """
    fresh = marker.encode()
    fixed = f"{DECLARED_BLACKBOX_ATTR}_{'0' * 32}".encode()
    for path in paths:
        try:
            data = Path(path).read_bytes()
            if fresh in data:
                Path(path).write_bytes(data.replace(fresh, fixed))
        except FileNotFoundError:
            continue  # ``design_hash`` and the proof report a missing dump.
        except OSError as exc:
            raise EquivError(f"could not normalize design '{path}': {exc}") from exc
