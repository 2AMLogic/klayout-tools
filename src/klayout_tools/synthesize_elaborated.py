"""The opt-in elaborated (pre-mapping) design for ``klt synthesize`` (issue #11250).

A structural rule often has to be checked twice: on the elaborated design,
before technology mapping (which word-level operator cells exist), and on the
mapped netlist. The mapped netlist is ``netlist_path``; the elaborated design
had no output, so a consumer had to run ``yosys`` by hand with its own script
-- which could drift from the sources, ``defines`` and ``parameters`` the
request used.

``outputs.elaborated_design: true`` asks this run for it. After the
production run has succeeded, **separate** Yosys invocations repeat the
production script's own front end -- ``read_liberty -lib``, the same
``read_verilog`` lines with the same ``defines``/``parameters``/``-sv`` flags,
each declared macro's blackbox declaration, ``chparam`` and ``hierarchy
-check -top -purge_lib`` -- then ``proc`` and ``write_json``. It stops there: no
``techmap``, ``synth``, ``abc``, arithmetic substitution or ``latch_map``
touches the design, so word-level cells such as ``$add`` are present and the
module hierarchy is not flattened. ``-purge_lib`` makes the file the design
and only the blackboxes it instantiates (library cells, declared macros):
without it ``hierarchy`` keeps every blackbox it was given, so a sky130
liberty adds one empty module per library cell -- almost all of the file
(issue #11304). The production script, netlist, stats and every other
response field are untouched, and without the field there is no extra
invocation.

There are **two** side invocations because purging a module afterwards does
not undo having read it. Yosys orders signals by when it first saw their
names, so an unused liberty cell whose pins share names with design signals
changes which register ``proc`` numbers first, and with it the file's bytes.
The first run (``<top>_elaborated_cells.ys``) reads every liberty, lets
``hierarchy`` purge, and writes only the surviving liberty cells to
``<top>_elaborated_cells.il``; the second (``<top>_elaborated.ys``), a fresh
process, reads that file in place of the liberties and writes the design.

Unlike ``synthesize_memory``'s evidence pass this one **raises**: the caller
asked for the file, so a run that cannot produce it fails with the usual
error envelope instead of reporting success without it.

Path discipline is what makes the hash reproducible. Yosys records the
spelling it is given in ``src`` attributes and in auto-generated cell names
(``$add$<path>:1$2``), so the side script names each input exactly as the
production script does -- repo-relative inside the repository, absolute
outside it -- and runs from the same directory, the repository root. One
class of input needs more care: a file *this run generated into the run
directory* (an ``sv2v`` conversion, a blackbox stub derived from a LEF) has a
run-directory path, which carries the ``run_id``; spelled that way it would
make the hash differ between two runs of the same request. So whenever the
design has such an input the side run executes from the run directory
instead, naming those files bare and every other in-repository path relative
to it. With sources inside the repository the file then holds no absolute
host path and two checkouts of the same tree give the same hash on the same
Yosys build; its ``creator`` field names the build, so another build hashes
differently.

Like ``synthesize_arithmetic.py`` and ``synthesize_memory.py``, this module
imports ``synthesize.py``'s helpers back at **call** time only, so
``synthesize.py`` is the only module that depends on this one at import time.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

from . import env_provenance, env_provenance_repo
from ._digest import sha256_file_required
from ._verilog_params import chparam_lines, read_verilog_line
from .synthesize_abc_stages import SynthesizeError
from .synthesize_script import (
    _publish_script,
    _script_liberty_text,
    _script_path_text,
)

#: The ``request.outputs`` key that opts in.
REQUEST_KEY = "elaborated_design"

#: File names, inside the run directory, of the side invocations' design and
#: script (``<top>_elaborated.json``, ``<top>_elaborated.ys``), and of the
#: instantiated liberty cells and the script that extracts them.
ELABORATED_SUFFIX = "_elaborated"
SCRIPT_SUFFIX = "_elaborated.ys"
CELLS_SUFFIX = "_elaborated_cells.il"
CELLS_SCRIPT_SUFFIX = "_elaborated_cells.ys"

#: Temporary module attribute marking the cells read from a liberty, so the
#: first run can write out the ones ``hierarchy`` kept.
_LIBERTY_CELL_ATTRIBUTE = "klt_liberty_cell"

#: The ``macro_inputs`` disposition (:func:`klayout_tools.synthesize.
#: _macro_blackbox_inputs`) whose blackbox stub this run generated into the
#: run directory from a LEF.
_GENERATED_MACRO_SOURCE = "lef"


#: Response keys ``synthesize.RERUN_BOOKKEEPING_KEYS`` drops from both sides
#: of a ``--rerun`` diff: each names a file under the run directory, so it
#: is minted fresh per invocation. ``elaborated_design_sha256`` deliberately
#: stays in the diff -- it is a function of the inputs, so a rerun verifies
#: that the design reproduces.
RERUN_BOOKKEEPING_KEYS: frozenset[str] = frozenset(
    {"elaborated_design_path", "elaborated_design_script_path"}
)


def validate_elaborated_design(outputs: dict[str, Any]) -> None:
    """Reject a non-boolean ``outputs.elaborated_design``. Called from the
    request validator, which runs before any engine work, so ``"yes"``,
    ``1`` or ``null`` is a structured error naming the field -- never a
    silently-ignored value producing a default-configuration result."""
    if not isinstance(outputs.get(REQUEST_KEY, False), bool):
        raise SynthesizeError("request.outputs.elaborated_design must be a boolean")


def elaborated_requested(request: dict[str, Any]) -> bool:
    """Whether ``request.outputs.elaborated_design`` asks for the design.

    The value's type is checked by :func:`validate_elaborated_design` before
    any engine work, so here it is ``True``, ``False`` or absent.
    """
    return request.get("outputs", {}).get(REQUEST_KEY) is True


def _speller(cwd: str | None, repo_root: Any) -> Callable[[str], str]:
    """:func:`klayout_tools.synthesize_script._script_path_text` -- the
    production script's own spelling, repo-relative inside ``repo_root`` and
    absolute outside it -- as seen from ``cwd``, the directory Yosys runs
    the script in.

    With ``cwd`` the repository root that is the production spelling
    unchanged. From another directory inside the repository (the run
    directory) an in-repository path is instead given relative to ``cwd``
    itself (``../../../rtl/top.v``, and the bare name for a file in ``cwd``),
    so it still names the file and still depends on neither the checkout nor
    the run. ``cwd=None`` (a request outside any repository) leaves every
    path absolute.
    """

    root = env_provenance_repo.plain_root(repo_root) if cwd else None
    here = os.path.realpath(cwd) if cwd else None
    relocate = root is not None and here != root

    def spell(path: str) -> str:
        text = _script_path_text(path, repo_root=root)
        if not relocate or text == path:
            return text
        return os.path.relpath(os.path.realpath(path), here)

    return spell


def elaborated_script_lines(
    *,
    sources: list[str],
    hdl_toplevel: str,
    liberty_path: str,
    cells_path: str,
    elaborated_path: str,
    macro_inputs: tuple[dict[str, str], ...] = (),
    parameters: dict[str, int | str] | None = None,
    defines: dict[str, str | None] | None = None,
    include_dirs: dict[str, tuple[str, ...]] | None = None,
    repo_root: Any = None,
    pdk_root: str | None = None,
    cwd: str | None = None,
) -> tuple[list[str], list[str]]:
    """The two side invocations' ``.ys`` lines: ``(cells script, design
    script)``. Both are the production script's front end
    (``synthesize_script._write_script_lines``); the first ends by writing
    the instantiated liberty cells to ``cells_path``, the second reads that
    file instead of any liberty and ends with ``proc`` and ``write_json``.

    The reads are the production ones -- the liberty ``-lib`` (so RTL that
    instantiates a library cell elaborates, issue #4205), each source through
    the same :func:`klayout_tools._verilog_params.read_verilog_line` with
    the same ``include_dirs`` (so ``-sv``, ``-defer``, ``-D`` and ``-I``
    agree), then every
    declared macro's blackbox declaration between the RTL and ``hierarchy``,
    because ``hierarchy -check -top`` rejects a module instantiated but never
    read (issue #2635) -- and ``chparam`` before ``hierarchy`` so the override
    is what elaboration sees (issue #3466). ``proc`` turns always blocks into
    cells, which is where a structural rule finds ``$add``.

    ``hierarchy`` takes ``-purge_lib``, which removes every blackbox module
    nothing under the top instantiates -- a library cell ``read_liberty -lib``
    declared, a declared macro, an RTL ``(* blackbox *)`` module -- so the
    written design is the design and only the blackboxes it instantiates;
    an instantiated library cell or hard macro stays, as a module with a
    ``blackbox`` attribute (issue #11304).

    Every liberty, the standard-cell library's and a liberty-declared
    macro's, is read by the first run only, so no unused cell in one can
    reach the design's bytes. A Verilog or LEF-derived macro declaration is
    read by both.

    Paths are spelled by :func:`_speller` for ``cwd``, the directory the
    caller must then run the scripts from; the liberty follows
    :func:`klayout_tools.synthesize_script._script_liberty_text` (a
    ``$PDK_ROOT`` token inside the PDK install root, absolute otherwise) and
    a macro input outside the repository does the same, as the production
    ``_script_input_text`` does.
    """
    spell = _speller(cwd, repo_root)

    def input_text(path: str) -> str:
        text = spell(path)
        return text if text != path else _script_liberty_text(path, pdk_root=pdk_root)

    read_cells = f"read_liberty -lib -setattr {_LIBERTY_CELL_ATTRIBUTE}"
    rtl = [
        read_verilog_line(
            spell(path), defines, parameters, (include_dirs or {}).get(path, ())
        )
        for path in sources
    ]
    liberty_macros: list[str] = []
    verilog_macros: list[str] = []
    for macro_input in macro_inputs:
        text = input_text(macro_input["path"])
        if macro_input["source"] == "liberty":
            liberty_macros.append(f"{read_cells} {text}")
        else:
            verilog_macros.append(f"read_verilog -lib {text}")
    elaborate = chparam_lines(parameters or {}, hdl_toplevel)
    elaborate.append(f"hierarchy -check -top {hdl_toplevel} -purge_lib")

    cells_script = [
        f"{read_cells} {_script_liberty_text(liberty_path, pdk_root=pdk_root)}",
        *rtl,
        *liberty_macros,
        *verilog_macros,
        *elaborate,
        f"select =A:{_LIBERTY_CELL_ATTRIBUTE}",
        f"setattr -mod -unset {_LIBERTY_CELL_ATTRIBUTE}",
        f"write_rtlil -selected {spell(cells_path)}",
    ]
    design_script = [
        f"read_rtlil {spell(cells_path)}",
        *rtl,
        *verilog_macros,
        *elaborate,
        "proc",
        f"write_json {spell(elaborated_path)}",
    ]
    return cells_script, design_script


def _verified_sha256(path: str) -> str:
    """SHA-256 of the written design, once it is established to be the file
    the caller asked for: present, readable and a JSON document with a
    ``modules`` object -- the ``write_json`` shape. A zero Yosys exit alone
    is not sufficient, exactly as for the netlist and the stats."""
    if not os.path.isfile(path):
        raise SynthesizeError(f"yosys exited successfully but did not produce '{path}'")
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise SynthesizeError(
            f"could not read elaborated design '{path}': {exc}"
        ) from exc
    if not isinstance(document, dict) or not isinstance(document.get("modules"), dict):
        raise SynthesizeError(
            f"yosys produced an elaborated design without modules at '{path}'"
        )
    return sha256_file_required(path)


def capture_elaborated_design(
    *,
    request: dict[str, Any],
    output_dir: str,
    sources: list[str],
    converted_source: str | None,
    hdl_toplevel: str,
    liberty_path: str,
    pdk_root: str | None,
    parameters: dict[str, int | str] | None,
    defines: dict[str, str | None] | None,
    macro_inputs: tuple[dict[str, str], ...],
    repo_root: Any,
    out_root: Any,
) -> dict[str, Any]:
    """Run the side invocations and return the response's three
    ``elaborated_design_*`` fields -- ``{}``, and no Yosys run, unless
    ``request.outputs.elaborated_design`` is ``true``.

    Writes ``<top>_elaborated_cells.ys`` and ``<top>_elaborated.ys``
    (commit-safe, through the production script's own
    :func:`klayout_tools.synthesize_script._publish_script`, which also
    emits the rehydrated ``.run.ys`` sibling a ``$PDK_ROOT`` token needs and
    names the script to execute) into ``output_dir`` and runs them in that
    order from ``cwd``: the run directory when the design has an input this run
    generated there (``converted_source``, the ``sv2v`` conversion, or a LEF
    stub in ``macro_inputs``), otherwise ``repo_root`` -- the production
    run's own ``cwd``. ``out_root`` normalises the two reported paths, as
    every other output path of the run.

    Raises :class:`SynthesizeError` for a script that cannot be written, a
    Yosys failure or timeout, or a design file that is missing or unreadable.
    """
    if not elaborated_requested(request):
        return {}
    from .synthesize import _run_yosys

    script_path = os.path.join(output_dir, f"{hdl_toplevel}{SCRIPT_SUFFIX}")
    elaborated_path = os.path.join(
        output_dir, f"{hdl_toplevel}{ELABORATED_SUFFIX}.json"
    )
    cells_script_path = os.path.join(output_dir, f"{hdl_toplevel}{CELLS_SCRIPT_SUFFIX}")
    generated = converted_source is not None or any(
        macro_input["source"] == _GENERATED_MACRO_SOURCE for macro_input in macro_inputs
    )
    cwd = output_dir if generated else repo_root
    cells_script, design_script = elaborated_script_lines(
        sources=sources,
        hdl_toplevel=hdl_toplevel,
        liberty_path=liberty_path,
        cells_path=os.path.join(output_dir, f"{hdl_toplevel}{CELLS_SUFFIX}"),
        elaborated_path=elaborated_path,
        macro_inputs=macro_inputs,
        parameters=parameters,
        defines=defines,
        repo_root=repo_root,
        pdk_root=pdk_root,
        cwd=cwd,
    )
    for path, lines in (
        (cells_script_path, cells_script),
        (script_path, design_script),
    ):
        _run_yosys(_publish_script(path, lines, pdk_root), cwd=cwd)
    return {
        "elaborated_design_path": env_provenance.repo_relative_path(
            elaborated_path, repo_root=out_root
        ),
        "elaborated_design_sha256": _verified_sha256(elaborated_path),
        "elaborated_design_script_path": env_provenance.repo_relative_path(
            script_path, repo_root=out_root
        ),
    }
