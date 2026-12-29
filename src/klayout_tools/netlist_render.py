"""``klt netlist --render``: an xschem schematic drawn as an image, headlessly.

``klt netlist`` exports a schematic without a display and ``klt render`` makes
images of layouts, but nothing made an image of a *schematic* (issue #11345):
an agent could not check a drawing -- overlapping labels, stacked symbols --
without opening the editor. ``--render PATH`` is that entry point. It is a
mode of this verb because the picture must show what the export sees: the
same xschem, the same ``--rcfile`` passed through verbatim, the same
``--symbol-path`` and PDK environment, and the same ``--symbol-path``
directories and stock ``devices/`` library on the search path
(:data:`klayout_tools.netlist_xschem.SEARCH_PATH_TCL`).

**SVG is the format.** xschem draws it with ``xschem print svg`` and no X
server. Measured on 3.4.7 with ``DISPLAY``/``WAYLAND_DISPLAY`` unset: the SVG
carries the wires, the symbol graphics and the texts, while a PNG export
writes nothing and says it needs X11. A destination that does not end in
``.svg`` is therefore refused before xschem runs: asked for ``out.png``, the
SVG export writes SVG bytes under a ``.png`` name. klt frames the plot itself
(:mod:`klayout_tools.netlist_render_sheet`).

**Success is a fresh, well-formed image, never the exit status or a file
already at the destination.** As with the netlist, xschem's exit status is
not the verdict: for a schematic that does not exist it exits 0 and still
writes an empty sheet. xschem draws into a private temp directory; the image
is read, parsed as XML, and only then moved over ``PATH`` in one step, so a
run that hangs, writes nothing or writes something broken leaves whatever was
at ``PATH`` untouched and exits 1. So does a run in which xschem says it could
not read part of a file, or could not execute an rc file: it exits 0 and
draws what it can.

The run is bounded like a netlist:
:func:`klayout_tools.netlist_xschem._launch_xschem` gives xschem its own
process group and escalates SIGTERM to SIGKILL on the whole group, so a
wedged renderer -- and anything it spawned -- is gone within ``--timeout-s``
plus a bounded cleanup.

An instance whose symbol xschem cannot load is drawn as a
``---MISSING SYMBOL---`` box, exactly as the editor shows it. That is not a
failed render -- the picture is the point -- but it is reported: a
``missing_symbols`` entry in ``warnings`` and on stderr, naming the symbols
xschem could not resolve, whether or not the box shows. ``klt netlist``
without ``--render`` still
fails on the same schematic. See ``docs/cli/netlist.md``.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ._provenance import content_hash_bytes
from .netlist import _pdk_consistency
from .netlist_diagnostics import diagnostics_block
from .netlist_export import NetlistError, _fresh_files, _validate_schematic
from .netlist_pdk import _pdk_xschem_env, _with_writable_home
from .netlist_render_sheet import (
    RENDER_TCL,
    frame_svg_text,
    read_unresolved,
    require_rcfiles_loaded,
    sheet_env,
)
from .netlist_search_path import resolve_symbol_path
from .netlist_xschem import (
    DEFAULT_TIMEOUT_S as DEFAULT_TIMEOUT_S,
)
from .netlist_xschem import (
    DEFAULT_XSCHEM_BINARY as DEFAULT_XSCHEM_BINARY,
)
from .netlist_xschem import (
    SEARCH_PATH_TCL,
    SYMBOL_PATH_ENV,
    VERSION_PROBE_TIMEOUT_S,
    _launch_xschem,
    _probe_xschem_version,
)

#: The flags ``--render`` always passes, whatever the caller asks for:
#: ``-x`` no X (the load-bearing one, as for a netlist), ``-q`` quit once the
#: command line is processed, and ``-r`` no readline. Order is fixed so
#: ``xschem.argv`` in the payload is stable and diffable.
RENDER_XSCHEM_FLAGS = ("-x", "-q", "-r")

#: The one image format: what the export writes, and the only suffix
#: ``--render`` accepts.
IMAGE_FORMAT = "svg"
IMAGE_SUFFIX = ".svg"

#: Where xschem draws, inside the run's private temp directory. Never the
#: caller's path: the image is judged before anything reaches ``--render``'s
#: destination, so a hung or empty run cannot leave a plausible-looking file
#: behind -- or mistake one already there for its own output.
IMAGE_NAME = "schematic" + IMAGE_SUFFIX

#: Written beside the image, after it, by :data:`RENDER_TCL`.
REPORT_NAME = "unresolved"

#: ``warnings[].code`` of the missing-symbol report.
MISSING_SYMBOLS_CODE = "missing_symbols"

#: The namespaced tag of an SVG document's root element.
_SVG_ROOT_TAG = "{http://www.w3.org/2000/svg}svg"

#: The lines in which xschem 3.4.7 says it could not read part of a schematic
#: or symbol (a truncated, short or unknown record). It then draws the rest.
_INCOMPLETE_LOAD_RE = re.compile(
    r"^.*(?:EOF reached, malformed|[Ww](?:ARNING|arning):\s+missing fields"
    r"|premature end of ascii block|^SKIP RECORD).*$",
    re.MULTILINE,
)

#: The longest accepted ``--timeout-s``. The OS wait behind it counts
#: milliseconds in a C ``int``, and overflows a little above this.
MAX_TIMEOUT_S = 2_000_000.0

#: Payload schema version (``docs/json-contract.md``; versioned per command,
#: the same value as ``klt netlist``'s).
SCHEMA_VERSION = 1

STATUS_RENDERED = "rendered"


def _build_render_argv(
    *,
    xschem_binary: str,
    schematic: str,
    rcfile: str | None,
) -> list[str]:
    """The complete xschem command line for one image.

    ``--rcfile`` goes through verbatim, as in a netlist, so a relative path
    means the same thing in both modes: xschem's working directory is klt's
    own. ``--tcl SEARCH_PATH_TCL`` is forced for the reasons a netlist forces
    it: ``--symbol-path`` works with or without an rc file (issue #11138), and
    a ``devices/ipin.sym`` reference resolves only through the parent of the
    stock library (issue #10029).
    """
    argv = [xschem_binary, *RENDER_XSCHEM_FLAGS]
    if rcfile is not None:
        argv.extend(["--rcfile", rcfile])
    argv.extend(["--tcl", SEARCH_PATH_TCL])
    argv.extend(["--command", RENDER_TCL, schematic])
    return argv


def _validate_render_inputs(
    schematic: str, output: str, timeout_s: float, rcfile: str | None
) -> None:
    """Fail before launching a subprocess, in the netlist's own order."""
    _validate_schematic(schematic)
    if os.path.splitext(output)[1].lower() != IMAGE_SUFFIX:
        raise NetlistError(
            f"--render writes {IMAGE_FORMAT.upper()} only, so its path must end in "
            f"{IMAGE_SUFFIX}: got {output!r}. xschem draws a PNG only with an X "
            "server, which a headless run does not have"
        )
    if not (math.isfinite(timeout_s) and 0 < timeout_s <= MAX_TIMEOUT_S):
        raise NetlistError(
            "--timeout-s must be positive and finite, at most "
            f"{MAX_TIMEOUT_S:.0f} (got {timeout_s})"
        )
    if rcfile is not None and not os.path.isfile(rcfile):
        raise NetlistError(f"xschemrc file not found: {rcfile}")


def _resolve_produced_image(
    work_dir: str,
    started_at: float,
    output: str,
    *,
    exit_status: int,
    stdout: str,
    stderr: str,
) -> str:
    """The fresh image xschem drew, or an error saying there is none. The
    report written after it must be there too: the drawing script finished.

    The exit status is deliberately not the verdict (see the module
    docstring); it is quoted only to describe the run that produced nothing.
    """
    if {IMAGE_NAME, REPORT_NAME} <= set(_fresh_files(work_dir, started_at)):
        return os.path.join(work_dir, IMAGE_NAME)
    detail = (stdout or stderr or "").strip()
    raise NetlistError(
        "xschem produced no image: expected a fresh "
        f"{IMAGE_NAME!r} and the drawing script's report in its output "
        "directory, and did not find both. xschem's "
        "exit status is deliberately not used as the verdict here -- it is "
        f"not proof that the drawing happened -- so this means it did not. "
        f"xschem exited {exit_status}. Nothing was written to {output}: a "
        "file already there is untouched."
        + (f" xschem's own output:\n{detail}" if detail else "")
    )


class _NoDtdBuilder(ET.TreeBuilder):
    """Refuses a document type declaration as the parser reports it, so in
    every encoding it reads. Entities can only be declared inside one, and
    text from the schematic's labels reaches the file."""

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise NetlistError(
            "xschem wrote an image carrying a document type or entity "
            "declaration, which its SVG never does, so it was not published"
        )


def _parse_image(data: bytes) -> ET.Element:
    """The parsed ``<svg>`` root; an image that is not well-formed XML with
    an SVG-namespace ``svg`` root is not an image klt will publish."""
    parser = ET.XMLParser(target=_NoDtdBuilder())  # noqa: S314 - DTDs refused
    try:
        parser.feed(data)
        root = parser.close()
    except (ET.ParseError, LookupError, ValueError) as exc:  # the last two: encoding
        raise NetlistError(
            f"xschem wrote an image that is not well-formed XML ({exc}), so it "
            "was not published"
        ) from exc
    if root.tag != _SVG_ROOT_TAG:
        raise NetlistError(
            f"xschem wrote a file whose root element is {root.tag!r}, not "
            f"<{IMAGE_FORMAT}> in the SVG namespace, so it was not published"
        )
    return root


def _require_complete_load(output: str, stdout: str, stderr: str) -> None:
    """Refuse the image when xschem reported a record it could not read."""
    found = _INCOMPLETE_LOAD_RE.findall(f"{stderr}\n{stdout}")
    if found:
        listed = "\n".join(dict.fromkeys(line.strip() for line in found))
        raise NetlistError(
            "xschem could not read all of the schematic or a symbol it uses, so "
            "the image it drew is incomplete and was not published. Nothing was "
            f"written to {output}: a file already there is untouched. xschem "
            f"reported:\n{listed}"
        )


def _pixels(value: str | None) -> int | None:
    """A ``width``/``height`` attribute as a plain pixel count, else ``None``."""
    return int(value) if value is not None and value.isdigit() else None


def missing_symbols_warning(unresolved: Sequence[str]) -> dict[str, Any] | None:
    """The ``missing_symbols`` entry when xschem could not resolve a symbol.

    ``unresolved`` is xschem's own answer, one symbol reference per instance
    (:func:`klayout_tools.netlist_render_sheet.read_unresolved`). The picture
    is not the evidence: a hidden instance draws no placeholder text, and a
    label may spell the placeholder's words.
    """
    count = len(unresolved)
    if not count:
        return None
    unique = list(dict.fromkeys(name for name in unresolved if name.strip()))
    listed = f": {', '.join(unique)}" if unique else ""
    return {
        "code": MISSING_SYMBOLS_CODE,
        "count": count,
        "symbols": unique,
        "message": (
            f"xschem could not load the symbol of {count} instance(s){listed}. "
            "Each is drawn as a '---MISSING SYMBOL---' box, unless it hides "
            "its text. The image is otherwise complete; check --rcfile and "
            "--symbol-path. `klt netlist` without --render fails on the same "
            "schematic."
        ),
    }


def _publish(output: str, data: bytes) -> None:
    """Replace ``output`` with ``data`` in one step, or leave it as it was.

    Written by the report writer ``-o`` reports use: a symlink is written
    through to its target; the image is staged beside that target and renamed
    onto it; an existing file must be writable and keeps its access bits; a
    new one gets the caller's umask.
    """
    from .cli.output import report_destination

    try:
        Path(os.path.realpath(output)).parent.mkdir(parents=True, exist_ok=True)
        # The writer streams straight into a FIFO or device, which is not one
        # step. It refuses them where it picks, so no later change can slip by.
        with report_destination(output, regular_only=True) as stream:
            stream.write(data)
    except OSError as exc:
        raise NetlistError(f"could not write image to {output}: {exc}") from exc


def _render_timeout_message(
    argv: list[str],
    output: str,
    timeout_s: float,
    killed: bool,
    stdout: str,
    stderr: str,
) -> str:
    """``--render``'s form of "xschem hung": the bound, the signal that
    stopped it, and that nothing reached the destination."""
    escalation = (
        "SIGTERM was ignored, so it was SIGKILLed" if killed else "it exited on SIGTERM"
    )
    detail = (stdout or stderr or "").strip()
    suffix = f" xschem's own output before the hang:\n{detail}" if detail else ""
    return (
        f"xschem did not complete within {timeout_s}s and was stopped "
        f"({escalation}); its whole process group was signalled, so nothing "
        "was left running. Drawing a schematic normally takes about a "
        "second, so this is a hang rather than slow work: xschem wedges when "
        "it initialises its GUI, and can then stop responding to SIGTERM "
        f"(issue #55). `klt netlist --render` always passes "
        f"{' '.join(RENDER_XSCHEM_FLAGS)}, so a missing -x is not the cause "
        "here -- check that the schematic's xschemrc does not launch anything "
        f"interactive, then raise --timeout-s if the design genuinely needs "
        f"longer. No image was written to {output}: a file already there is "
        f"untouched.{suffix}"
    )


def run_render(
    schematic: str,
    output: str,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    xschem_binary: str = DEFAULT_XSCHEM_BINARY,
    rcfile: str | None = None,
    pdk: str | None = None,
    pdk_root: str | None = None,
    symbol_path: Sequence[str] = (),
) -> dict[str, Any]:
    """Draw ``schematic`` to an SVG image at ``output`` via xschem.

    ``rcfile``, ``symbol_path``, ``pdk`` and ``pdk_root`` resolve exactly as
    in :func:`klayout_tools.netlist.run_netlist`, so the image shows the
    symbols the export would netlist.

    Returns the documented payload (see ``docs/cli/netlist.md``). Raises
    :class:`NetlistError` for every failure mode -- unreadable schematic, a
    destination that is not ``.svg``, missing/unlaunchable xschem, the
    timeout (after SIGTERM->SIGKILL escalation), no fresh image, an image
    that is not well-formed, a file xschem could not read in full, an rc file
    it could not execute, or an unwritable ``output`` -- and in each case
    writes nothing to ``output``.
    """
    _validate_render_inputs(schematic, output, timeout_s, rcfile)
    resolved_symbol_path = resolve_symbol_path(symbol_path)
    pdk_block = _pdk_consistency(rcfile, pdk, pdk_root)

    work_dir = tempfile.mkdtemp(prefix="klt-netlist-render-")
    try:
        argv = _build_render_argv(
            xschem_binary=xschem_binary, schematic=schematic, rcfile=rcfile
        )
        report = os.path.join(work_dir, REPORT_NAME)
        xschem_env, _ = _pdk_xschem_env(pdk_block, resolved_symbol_path)
        child_env = sheet_env(
            _with_writable_home(xschem_env, work_dir),
            schematic,
            os.path.join(work_dir, IMAGE_NAME),
            report,
        )
        child_env[SYMBOL_PATH_ENV] = os.pathsep.join(resolved_symbol_path)
        started_at = time.time()
        exit_status, stdout, stderr, duration_s = _launch_xschem(
            argv,
            timeout_s,
            child_env,
            timeout_message=lambda killed, out, err: _render_timeout_message(
                argv, output, timeout_s, killed, out, err
            ),
        )
        require_rcfiles_loaded(output, stdout, stderr)
        try:
            produced = _resolve_produced_image(
                work_dir,
                started_at,
                output,
                exit_status=exit_status,
                stdout=stdout,
                stderr=stderr,
            )
            data = Path(produced).read_bytes()
            unresolved = read_unresolved(report)
        except (OSError, UnicodeError) as exc:
            raise NetlistError(f"could not read xschem render output: {exc}") from exc
        root = _parse_image(data)
        _require_complete_load(output, stdout, stderr)
        data = frame_svg_text(root, data)

        warnings: list[dict[str, Any]] = []
        missing = missing_symbols_warning(unresolved)
        if missing is not None:
            warnings.append(missing)
        if pdk_block is not None and pdk_block["unestablished_warning"] is not None:
            warnings.append(pdk_block["unestablished_warning"])
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "schematic": schematic,
            "mode": "render",
            "status": STATUS_RENDERED,
            "image": {
                "path": output,
                "format": IMAGE_FORMAT,
                "bytes": len(data),
                "content_hash": content_hash_bytes(data),
                "width": _pixels(root.get("width")),
                "height": _pixels(root.get("height")),
            },
            "xschem": {
                "binary": xschem_binary,
                "version": _probe_xschem_version(
                    xschem_binary,
                    timeout_s=VERSION_PROBE_TIMEOUT_S,
                    launch_fn=_launch_xschem,
                ),
                "argv": argv,
                "forced_flags": list(RENDER_XSCHEM_FLAGS),
                "exit_status": exit_status,
                "exit_status_trusted": False,
                "timeout_s": timeout_s,
                "duration_s": round(duration_s, 3),
                "symbol_path": resolved_symbol_path,
            },
            "diagnostics": diagnostics_block(stdout, stderr),
        }
        if pdk_block is not None:
            payload["pdk"] = pdk_block
        if warnings:
            payload["warnings"] = warnings
        _publish(output, data)
        return payload
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
