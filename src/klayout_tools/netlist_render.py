"""``klt netlist --render``: an xschem schematic drawn as an image, headlessly.

``klt netlist`` exports a schematic without a display and ``klt render`` makes
images of layouts, but nothing made an image of a *schematic* (issue #11345):
an agent could not check a drawing -- overlapping labels, stacked symbols --
without opening the editor. ``--render PATH`` is that entry point. It is a
mode of this verb because the picture must show what the export sees: the
same xschem, the same ``--rcfile`` passed through verbatim, the same
``--symbol-path`` and PDK environment, and the same stock ``devices/``
library on the search path
(:data:`klayout_tools.netlist_xschem.STOCK_LIBRARY_TCL`).

**SVG is the format.** xschem draws it with ``--svg --plotfile`` and no X
server. Measured on 3.4.7 with ``DISPLAY``/``WAYLAND_DISPLAY`` unset: the SVG
carries the wires, the symbol graphics and the pin and label texts, while a
``--png`` request exits 0, writes nothing and says it needs X11. A
destination that does not end in ``.svg`` is therefore refused before xschem
runs: ``--svg --plotfile out.png`` writes SVG bytes under a ``.png`` name.

**Success is a fresh, well-formed image, never the exit status or a file
already at the destination.** As with the netlist, xschem's exit status is
not the verdict: for a schematic that does not exist it exits 0 and still
writes an empty sheet. xschem draws into a private temp directory; the image
is read, parsed as XML, and only then moved over ``PATH`` in one step, so a
run that hangs, writes nothing or writes something broken leaves whatever was
at ``PATH`` untouched and exits 1.

The run is bounded like a netlist:
:func:`klayout_tools.netlist_xschem._launch_xschem` gives xschem its own
process group and escalates SIGTERM to SIGKILL on the whole group, so a
wedged renderer -- and anything it spawned -- is gone within ``--timeout-s``
plus a bounded cleanup.

An instance whose symbol xschem cannot load is drawn as a
``---MISSING SYMBOL---`` box, exactly as the editor shows it. That is not a
failed render -- the picture is the point -- but it is reported: a
``missing_symbols`` entry in ``warnings`` and on stderr, naming the symbols
xschem said it could not find. ``klt netlist`` without ``--render`` still
fails on the same schematic. See ``docs/cli/netlist.md``.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from ._provenance import content_hash_bytes
from .netlist import _pdk_consistency, _resolve_symbol_path
from .netlist_diagnostics import _SYMBOL_LOOKUP_FAILURE_RE, diagnostics_block
from .netlist_export import NetlistError, _fresh_files, _validate_schematic
from .netlist_pdk import _pdk_xschem_env, _with_writable_home
from .netlist_xschem import (
    DEFAULT_TIMEOUT_S as DEFAULT_TIMEOUT_S,
)
from .netlist_xschem import (
    DEFAULT_XSCHEM_BINARY as DEFAULT_XSCHEM_BINARY,
)
from .netlist_xschem import (
    STOCK_LIBRARY_TCL,
    VERSION_PROBE_TIMEOUT_S,
    _launch_xschem,
    _probe_xschem_version,
)

#: The flags ``--render`` always passes, whatever the caller asks for:
#: ``-x`` no X (the load-bearing one, as for a netlist), ``-q`` quit once the
#: command line is processed, ``-r`` no readline, and ``--svg`` draw the
#: sheet instead of netlisting it. Order is fixed so ``xschem.argv`` in the
#: payload is stable and diffable.
RENDER_XSCHEM_FLAGS = ("-x", "-q", "-r", "--svg")

#: The one image format: what ``--svg`` writes, and the only suffix
#: ``--render`` accepts.
IMAGE_FORMAT = "svg"
IMAGE_SUFFIX = ".svg"

#: Where xschem draws, inside the run's private temp directory. Never the
#: caller's path: the image is judged before anything reaches ``--render``'s
#: destination, so a hung or empty run cannot leave a plausible-looking file
#: behind -- or mistake one already there for its own output.
IMAGE_NAME = "schematic" + IMAGE_SUFFIX

#: ``warnings[].code`` of the missing-symbol report.
MISSING_SYMBOLS_CODE = "missing_symbols"

#: What xschem draws in place of an instance whose symbol it could not load.
_MISSING_SYMBOL_MARKER = b"---MISSING SYMBOL---"

#: A document type or entity declaration. xschem's SVG carries neither, and
#: text from the schematic's labels reaches the file, so one here is refused
#: before any XML parser sees it rather than expanded by one.
_DTD_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)

#: Payload schema version (``docs/json-contract.md``; versioned per command,
#: the same value as ``klt netlist``'s).
SCHEMA_VERSION = 1

STATUS_RENDERED = "rendered"


def _build_render_argv(
    *,
    xschem_binary: str,
    schematic: str,
    plotfile: str,
    rcfile: str | None,
) -> list[str]:
    """The complete xschem command line for one image.

    ``--rcfile`` goes through verbatim, as in a netlist, so a relative path
    means the same thing in both modes: xschem's working directory is klt's
    own. ``--tcl STOCK_LIBRARY_TCL`` is forced for the reason a netlist
    forces it (issue #10029): a ``devices/ipin.sym`` reference resolves only
    through the parent of the stock library.
    """
    argv = [xschem_binary, *RENDER_XSCHEM_FLAGS]
    if rcfile is not None:
        argv.extend(["--rcfile", rcfile])
    argv.extend(["--tcl", STOCK_LIBRARY_TCL])
    argv.extend(["--plotfile", plotfile, schematic])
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
    if timeout_s <= 0:
        raise NetlistError(f"--timeout-s must be positive (got {timeout_s})")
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
    """The fresh image xschem drew, or an error saying there is none.

    The exit status is deliberately not the verdict (see the module
    docstring); it is quoted only to describe the run that produced nothing.
    """
    if IMAGE_NAME in _fresh_files(work_dir, started_at):
        return os.path.join(work_dir, IMAGE_NAME)
    detail = (stdout or stderr or "").strip()
    raise NetlistError(
        "xschem produced no image: expected a fresh "
        f"{IMAGE_NAME!r} in its output directory and found none. xschem's "
        "exit status is deliberately not used as the verdict here -- it is "
        f"not proof that the drawing happened -- so this means it did not. "
        f"xschem exited {exit_status}. Nothing was written to {output}: a "
        "file already there is untouched."
        + (f" xschem's own output:\n{detail}" if detail else "")
    )


def _parse_image(data: bytes) -> ET.Element:
    """The parsed ``<svg>`` root; an image that is not well-formed XML with
    an ``svg`` root is not an image klt will publish."""
    if _DTD_RE.search(data):
        raise NetlistError(
            "xschem wrote an image carrying a document type or entity "
            "declaration, which its SVG never does, so it was not published"
        )
    try:
        root = ET.fromstring(data)  # noqa: S314 - xschem-written SVG in the run's private temp dir; a DTD is refused above
    except ET.ParseError as exc:
        raise NetlistError(
            f"xschem wrote an image that is not well-formed XML ({exc}), so it "
            "was not published"
        ) from exc
    if root.tag.rsplit("}", 1)[-1] != IMAGE_FORMAT:
        raise NetlistError(
            f"xschem wrote a file whose root element is {root.tag!r}, not "
            f"<{IMAGE_FORMAT}>, so it was not published"
        )
    return root


def _pixels(value: str | None) -> int | None:
    """A ``width``/``height`` attribute as a plain pixel count, else ``None``."""
    return int(value) if value is not None and value.isdigit() else None


def missing_symbols_warning(
    data: bytes, stdout: str, stderr: str
) -> dict[str, Any] | None:
    """The ``missing_symbols`` entry when the image holds placeholder boxes.

    The count is what the picture shows, one marker per instance. The names
    come from xschem's own ``l_s_d(): Symbol not found:`` report, which is
    read off both streams because it names the references to fix.
    """
    count = data.count(_MISSING_SYMBOL_MARKER)
    if not count:
        return None
    names: list[str] = []
    for stream in (stderr, stdout):
        names += [
            name.strip()
            for name in _SYMBOL_LOOKUP_FAILURE_RE.findall(stream)
            if name.strip()
        ]
    unique = list(dict.fromkeys(names))
    listed = f": {', '.join(unique)}" if unique else ""
    return {
        "code": MISSING_SYMBOLS_CODE,
        "count": count,
        "symbols": unique,
        "message": (
            f"the image draws {count} instance(s) as '---MISSING SYMBOL---' "
            f"boxes, one per symbol xschem could not load{listed}. The image "
            "is otherwise complete; check --rcfile and --symbol-path. "
            "`klt netlist` without --render fails on the same schematic."
        ),
    }


def _publish(output: str, data: bytes) -> None:
    """Replace ``output`` with ``data`` in one step, or leave it as it was.

    A symlink is written through to its target, as ``-o`` writes a netlist.
    The image is staged in that target's directory and renamed onto the
    target, so the ``os.replace`` is atomic, never crosses a filesystem and
    never exposes a partial file. A new file gets the caller's umask, like
    any artifact klt writes.
    """
    target = Path(os.path.realpath(output))
    staged = target.parent / f".klt-{uuid4().hex}.tmp"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        # Still a link after realpath means a symlink loop.
        if target.is_symlink() or target.exists() and not target.is_file():
            raise NetlistError(f"cannot replace non-regular output: {output}")
        handle = os.open(staged, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
            os.replace(staged, target)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(staged)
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
    that is not well-formed, or an unwritable ``output`` -- and in each case
    writes nothing to ``output``.
    """
    _validate_render_inputs(schematic, output, timeout_s, rcfile)
    resolved_symbol_path = _resolve_symbol_path(symbol_path)
    pdk_block = _pdk_consistency(rcfile, pdk, pdk_root)

    work_dir = tempfile.mkdtemp(prefix="klt-netlist-render-")
    try:
        plotfile = os.path.join(work_dir, IMAGE_NAME)
        argv = _build_render_argv(
            xschem_binary=xschem_binary,
            schematic=schematic,
            plotfile=plotfile,
            rcfile=rcfile,
        )
        started_at = time.time()
        xschem_env, _ = _pdk_xschem_env(pdk_block, resolved_symbol_path)
        child_env = _with_writable_home(xschem_env, work_dir)
        exit_status, stdout, stderr, duration_s = _launch_xschem(
            argv,
            timeout_s,
            child_env,
            timeout_message=lambda killed, out, err: _render_timeout_message(
                argv, output, timeout_s, killed, out, err
            ),
        )
        produced = _resolve_produced_image(
            work_dir,
            started_at,
            output,
            exit_status=exit_status,
            stdout=stdout,
            stderr=stderr,
        )
        with open(produced, "rb") as handle:
            data = handle.read()
        root = _parse_image(data)
        _publish(output, data)

        warnings: list[dict[str, Any]] = []
        missing = missing_symbols_warning(data, stdout, stderr)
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
        return payload
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
