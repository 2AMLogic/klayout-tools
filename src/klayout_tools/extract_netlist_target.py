"""Where ``klt extract`` writes its netlist (issue #5196's slice pattern,
pulled out for issue #5481).

Moved verbatim out of ``extract.py``: the default output path, the
``--no-netlist`` scratch-dir resolution and its flag rejections, and the
hash/cleanup step that closes a write. These four are the one piece of
``run_extract`` that is **engine-independent** -- ``klt extract --engine
klayout-runset`` (``extract_runset.py``) resolves and finishes its own write
through exactly the same helpers, so a layout extracted by either engine lands
in the same place, honours ``--no-netlist`` the same way and is hashed the
same way. They lived in ``extract.py``, which is at its file-size ceiling;
moving them is what let the second engine reuse them instead of copying.

``extract.py`` re-exports ``default_output_path``, ``_resolve_netlist_target``
and ``_validate_no_netlist_flags`` so existing ``extract.<name>`` imports keep
working, and imports ``default_subcircuit_output_path`` (moved back here from
``extract.py`` under its file-size ratchet, issue #10677).
"""

from __future__ import annotations

import os
import shutil
import tempfile

from ._provenance import sha256_file
from .extract_base import ExtractError


class OutputPathError(ExtractError):
    """An :class:`ExtractError` whose message names the caller-supplied path
    an output was to be written to: the netlist (issue #10481), the ``--spef``
    file or the ``--subcircuit-output`` deck (issue #10533).

    ``carried`` is that path, for the CLI's ``--format text`` error line to
    show each of its control characters as an escape -- the path comes from
    the caller, in an agent pipeline often from an untrusted request file, and
    printed raw an ESC in it drove the terminal and a newline split the line.
    A writer's failure carries the writer's own message beside the path:
    KLayout respells the path there (absolute, the last separator doubled),
    and that copy is not one the path itself matches. ``str(exc)``, which a
    library caller and the JSON envelope's ``error.message`` read, is the
    message as composed."""

    def __init__(self, message: str, *carried: str) -> None:
        super().__init__(message)
        self.carried = carried


def create_output_directory(output_path: str) -> None:
    """Create the directory ``output_path`` is to be written in, parents
    included; :class:`OutputPathError` when that fails."""
    out_dir = os.path.dirname(os.path.abspath(output_path))
    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError as exc:
        raise OutputPathError(
            f"cannot create output directory {out_dir}: {exc}", out_dir
        ) from exc


def default_output_path(path: str) -> str:
    """``<file>`` with its extension replaced by ``.spice`` (spike section 2a)."""
    stem, _ext = os.path.splitext(path)
    return f"{stem}.spice"


def default_subcircuit_output_path(netlist_path: str, cell_name: str) -> str:
    """Where ``--subcircuit <cell>`` writes its sliced deck when
    ``--subcircuit-output`` was not given (issue #2245): the flat netlist's own
    path with ``.<cell>`` inserted before its extension, e.g.
    ``build/gcd.spice`` -> ``build/gcd.delaywin_hv.spice``.

    Derived from the *flat netlist* path rather than from the input layout, so
    an ``--output`` redirect takes the slice with it and both artifacts of one
    run always land side by side.
    """
    stem, ext = os.path.splitext(netlist_path)
    return f"{stem}.{cell_name}{ext or '.spice'}"


def resolve_netlist_target(
    path: str, output: str | None, no_netlist: bool
) -> tuple[str, str | None]:
    """Where the netlist is written, plus the scratch dir to delete after (or
    ``None``). ``--no-netlist`` (issue #2850) writes into a private temp dir
    so nothing persists; otherwise ``output`` or the next-to-input default,
    with its parent directory created."""
    if no_netlist:
        scratch_dir = tempfile.mkdtemp(prefix="klt-extract-")
        return os.path.join(scratch_dir, "extracted.spice"), scratch_dir
    netlist_path = output if output is not None else default_output_path(path)
    create_output_directory(netlist_path)
    return netlist_path, None


# Preserve the original extract helper import as well as the shared entry point.
_resolve_netlist_target = resolve_netlist_target


def _finish_netlist_write(
    netlist_path: str, scratch_dir: str | None
) -> tuple[str | None, str | None]:
    """``(reported netlist_path, netlist_sha256)``; both ``None`` after
    discarding the scratch dir of a ``--no-netlist`` run (issue #2850)."""
    if scratch_dir is not None:
        shutil.rmtree(scratch_dir, ignore_errors=True)
        return None, None
    return netlist_path, sha256_file(netlist_path)


def _validate_no_netlist_flags(
    no_netlist: bool,
    output: str | None,
    subcircuit_cell: str | None,
    subcircuit_output: str | None,
) -> None:
    """``--no-netlist`` (issue #2850) rejections: it contradicts ``-o`` and
    the ``--subcircuit`` family, which slices/hashes the written netlist."""
    if not no_netlist:
        return
    if output is not None:
        raise ExtractError(
            "--no-netlist cannot be combined with -o/--output -- the "
            "temporary netlist is discarded"
        )
    if subcircuit_cell is not None or subcircuit_output is not None:
        raise ExtractError(
            "--no-netlist cannot be combined with --subcircuit/"
            "--subcircuit-output -- the sub-circuit deck is sliced from the "
            "written netlist"
        )


def _validate_safe_spice_names_flags(
    safe_spice_names: bool,
    no_netlist: bool,
    subcircuit_cell: str | None,
    subcircuit_output: str | None,
) -> None:
    """``--safe-spice-names`` (issue #9207) rejections: the pass renames the
    written flat deck and nothing else, so it requires a persistent netlist.
    A separate pass writes the ``--subcircuit`` deck without renaming it."""
    if not safe_spice_names:
        return
    if no_netlist:
        raise ExtractError(
            "--safe-spice-names cannot be combined with --no-netlist -- it "
            "renames the output netlist, and --no-netlist discards it"
        )
    if subcircuit_cell is not None or subcircuit_output is not None:
        raise ExtractError(
            "--safe-spice-names cannot be combined with --subcircuit/"
            "--subcircuit-output -- the sub-circuit deck is written by its own "
            "pass, which does not rename; drop either flag"
        )
