"""The opt-in elaborated (pre-mapping) design for ``klt synthesize`` (issue #11250).

A structural rule often has to be checked twice: on the elaborated design,
before technology mapping (which word-level operator cells exist), and on the
mapped netlist. The mapped netlist is ``netlist_path``; the elaborated design
had no output, so a consumer had to run ``yosys`` by hand with its own script
-- which could drift from the sources, ``defines`` and ``parameters`` the
request used.

``outputs.elaborated_design: true`` asks this run for it. After the
production run has succeeded, a **separate** Yosys invocation repeats the
production script's own front end -- ``read_liberty -lib``, the same
``read_verilog`` lines with the same ``defines``/``parameters``/``-sv`` flags,
each declared macro's blackbox declaration, ``chparam`` and ``hierarchy
-check -top -purge_lib`` -- then ``proc`` and ``write_json``. It stops there: no
``techmap``, ``synth``, ``abc``, arithmetic substitution or ``latch_map``
touches the design, so word-level cells such as ``$add`` are present and the
module hierarchy is not flattened. ``-purge_lib`` makes the file the design
and only the blackboxes it instantiates (library cells, declared macros):
without it ``hierarchy`` keeps every blackbox it was given, so a sky130
liberty adds one empty module per library cell -- almost all of the file --
and the hash follows cells the design never uses (issue #11304). The
production script, netlist, stats and every other response field are
untouched, and without the field there is no extra invocation.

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

#: File names, inside the run directory, of the side invocation's design and
#: script (``<top>_elaborated.json``, ``<top>_elaborated.ys``).
ELABORATED_SUFFIX = "_elaborated"
SCRIPT_SUFFIX = "_elaborated.ys"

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
    elaborated_path: str,
    macro_inputs: tuple[dict[str, str], ...] = (),
    parameters: dict[str, int | str] | None = None,
    defines: dict[str, str | None] | None = None,
    include_dirs: dict[str, tuple[str, ...]] | None = None,
    repo_root: Any = None,
    pdk_root: str | None = None,
    cwd: str | None = None,
) -> list[str]:
    """The side invocation's ``.ys`` lines: the production script's front
    end (``synthesize_script._write_script_lines``), then ``proc`` and
    ``write_json``.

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

    Paths are spelled by :func:`_speller` for ``cwd``, the directory the
    caller must then run the script from; the liberty follows
    :func:`klayout_tools.synthesize_script._script_liberty_text` (a
    ``$PDK_ROOT`` token inside the PDK install root, absolute otherwise) and
    a macro input outside the repository does the same, as the production
    ``_script_input_text`` does.
    """
    spell = _speller(cwd, repo_root)

    def input_text(path: str) -> str:
        text = spell(path)
        return text if text != path else _script_liberty_text(path, pdk_root=pdk_root)

    lines = [
        f"read_liberty -lib {_script_liberty_text(liberty_path, pdk_root=pdk_root)}"
    ]
    lines += [
        read_verilog_line(
            spell(path), defines, parameters, (include_dirs or {}).get(path, ())
        )
        for path in sources
    ]
    for macro_input in macro_inputs:
        reader = (
            "read_liberty -lib"
            if macro_input["source"] == "liberty"
            else "read_verilog -lib"
        )
        lines.append(f"{reader} {input_text(macro_input['path'])}")
    lines += chparam_lines(parameters or {}, hdl_toplevel)
    lines.append(f"hierarchy -check -top {hdl_toplevel} -purge_lib")
    lines.append("proc")
    lines.append(f"write_json {spell(elaborated_path)}")
    return lines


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
    """Run the side invocation and return the response's three
    ``elaborated_design_*`` fields -- ``{}``, and no Yosys run, unless
    ``request.outputs.elaborated_design`` is ``true``.

    Writes ``<top>_elaborated.ys`` (commit-safe, through the production
    script's own :func:`klayout_tools.synthesize_script._publish_script`,
    which also emits the rehydrated ``.run.ys`` sibling the liberty token
    needs and names the script to execute) into ``output_dir`` and runs it
    from ``cwd``: the run directory when the design has an input this run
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
    generated = converted_source is not None or any(
        macro_input["source"] == _GENERATED_MACRO_SOURCE for macro_input in macro_inputs
    )
    cwd = output_dir if generated else repo_root
    executed = _publish_script(
        script_path,
        elaborated_script_lines(
            sources=sources,
            hdl_toplevel=hdl_toplevel,
            liberty_path=liberty_path,
            elaborated_path=elaborated_path,
            macro_inputs=macro_inputs,
            parameters=parameters,
            defines=defines,
            repo_root=repo_root,
            pdk_root=pdk_root,
            cwd=cwd,
        ),
        pdk_root,
    )
    _run_yosys(executed, cwd=cwd)
    return {
        "elaborated_design_path": env_provenance.repo_relative_path(
            elaborated_path, repo_root=out_root
        ),
        "elaborated_design_sha256": _verified_sha256(elaborated_path),
        "elaborated_design_script_path": env_provenance.repo_relative_path(
            script_path, repo_root=out_root
        ),
    }
