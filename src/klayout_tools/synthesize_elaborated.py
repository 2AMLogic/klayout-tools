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

Discovery keeps the instantiated Liberty interfaces in one RTLIL file per
input library. A fresh Yosys process reads them in production declaration
order, so unused cells cannot affect generated register names. Hierarchy
binds positional instances using production port numbers. Once connections
are named, the writer can number each blackbox's ports deterministically.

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
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import env_provenance, env_provenance_repo
from ._digest import sha256_file_required
from ._verilog_params import chparam_lines, synthesize_source_lines
from .synthesize_abc_stages import SynthesizeError
from .synthesize_abc_timing import _probe_yosys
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


# In Yosys-written RTLIL a port is a wire with a direction and a port number.
# Width, offset, signedness and the wire identifier are preserved verbatim.
_PORT_NUMBER = re.compile(r"^(  wire .*?\b(?:input|output|inout) )\d+(?= )")


def _canonical_cell_ports(cells_path: str, interfaces: list[str]) -> None:
    """Combine sorted blackbox declarations, renumbering ports within each module.

    The original files are still needed to resolve positional instances.
    Each contains declarations only. A discovery-process autoidx would also
    reserve unrelated generated cell names in the process that runs proc.
    """
    try:
        with open(cells_path, "w", encoding="utf-8") as canonical:
            for path in interfaces:
                lines = Path(path).read_text(encoding="utf-8").splitlines(keepends=True)
                declarations = [
                    line for line in lines if not line.startswith("autoidx ")
                ]
                Path(path).write_text("".join(declarations), encoding="utf-8")
                port = 0
                for line in declarations:
                    if line.startswith("module "):
                        port = 0
                    elif match := _PORT_NUMBER.match(line):
                        port += 1
                        line = f"{match[1]}{port}{line[match.end() :]}"
                    canonical.write(line)
    except (OSError, UnicodeError) as exc:
        raise SynthesizeError(
            f"could not prepare elaborated cell interfaces: {exc}"
        ) from exc


def elaborated_script_lines(
    *,
    sources: list[str],
    hdl_toplevel: str,
    liberty_path: str,
    cells_path: str,
    elaborated_path: str,
    explicit_sort: bool = True,
    macro_inputs: tuple[dict[str, str], ...] = (),
    parameters: dict[str, int | str] | None = None,
    defines: dict[str, str | None] | None = None,
    include_dirs: dict[str, tuple[str, ...]] | None = None,
    repo_root: Any = None,
    pdk_root: str | None = None,
    cwd: str | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Discovery script, design script, and their per-Liberty interface files.

    Both scripts read what production reads, in production's order: the
    liberty ``-lib`` (so RTL that instantiates a library cell elaborates,
    issue #4205), the sources through the same
    :func:`klayout_tools._verilog_params.synthesize_source_lines` with the
    same ``include_dirs`` (so ``-nowb``, ``-sv``, ``-defer``, ``-D`` and
    ``-I`` agree, and a ``(* whitebox *)`` module is written as logic, issue
    #10949), then every declared macro's blackbox declaration between the
    RTL and ``hierarchy``, because ``hierarchy -check -top`` rejects a module
    instantiated but never read (issue #2635) -- and ``chparam`` before
    ``hierarchy`` so the override is what elaboration sees (issue #3466).
    ``proc`` turns always blocks into cells, which is where a structural rule
    finds ``$add``.

    The design script reads each liberty as the RTLIL the discovery script
    extracted from it, at the same point. Each Liberty import gets a private
    RTLIL identifier as its file tag. The Verilog front end puts user
    attributes in the public namespace.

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

    rtl = synthesize_source_lines(
        sources, defines, parameters, include_dirs, spell=spell
    )
    discover: list[str] = []
    design: list[str] = []
    exports: list[str] = []
    interfaces: list[str] = []
    sort = " -sort" if explicit_sort else ""

    def read_library(text: str) -> None:
        index = len(interfaces)
        tag = f"$klt_liberty_{index}"
        path = f"{os.path.splitext(cells_path)[0]}_{index}.il"
        interfaces.append(path)
        discover.append(f"read_liberty -lib -setattr {tag} {text}")
        design.append(f"read_rtlil -overwrite {spell(path)}")
        # Yosys selection patterns match the printed name of a public ID as
        # well as its escaped RTLIL spelling. Subtract the public spelling
        # explicitly to select only our private $-prefixed import tag.
        exports.extend(
            [
                rf"select =A:{tag} =A:\{tag} %d",
                f"setattr -mod -unset {tag}",
                f"write_rtlil{sort} -selected {spell(path)}",
                "select -clear",
            ]
        )

    if liberty_path:  # none under the generic target (issue #12001)
        read_library(_script_liberty_text(liberty_path, pdk_root=pdk_root))
    discover.extend(rtl)
    design.extend(rtl)
    for macro in macro_inputs:
        text = input_text(macro["path"])
        if macro["source"] == "liberty":
            read_library(text)
        else:
            discover.append(f"read_verilog -lib {text}")
            design.append(f"read_verilog -lib {text}")

    elaborate = [
        *chparam_lines(parameters or {}, hdl_toplevel),
        f"hierarchy -check -top {hdl_toplevel} -purge_lib",
    ]
    discover.extend([*elaborate, *exports])
    design.extend(
        [
            *elaborate,
            f"read_rtlil -overwrite {spell(cells_path)}",
            "proc",
            f"write_json {spell(elaborated_path)}",
        ]
    )
    return discover, design, interfaces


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
    cells_path = os.path.join(output_dir, f"{hdl_toplevel}{CELLS_SUFFIX}")
    # Older RTLIL writers (including Yosys 0.33) always sort and reject
    # -sort. New writers expose it as an explicit option.
    writer_help = _probe_yosys(["-p", "help write_rtlil"])
    cells_script, design_script, interfaces = elaborated_script_lines(
        sources=sources,
        hdl_toplevel=hdl_toplevel,
        liberty_path=liberty_path,
        cells_path=cells_path,
        explicit_sort=not writer_help or "-sort" in writer_help.split(),
        elaborated_path=elaborated_path,
        macro_inputs=macro_inputs,
        parameters=parameters,
        defines=defines,
        repo_root=repo_root,
        pdk_root=pdk_root,
        cwd=cwd,
    )
    _run_yosys(_publish_script(cells_script_path, cells_script, pdk_root), cwd=cwd)
    _canonical_cell_ports(cells_path, interfaces)
    _run_yosys(_publish_script(script_path, design_script, pdk_root), cwd=cwd)
    return {
        "elaborated_design_path": env_provenance.repo_relative_path(
            elaborated_path, repo_root=out_root
        ),
        "elaborated_design_sha256": _verified_sha256(elaborated_path),
        "elaborated_design_script_path": env_provenance.repo_relative_path(
            script_path, repo_root=out_root
        ),
    }
