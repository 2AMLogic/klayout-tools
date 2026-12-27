"""The layout-side netlist ``options.keep_extracted`` retains for the
``klayout-runset`` engine (issue #11103).

The runset engine takes its verdict from the PDK runset's ``.lvsdb`` and,
like every ``klt lvs`` engine, reports a device's parameters only when it
fails to pair. ``options.keep_extracted: true`` keeps the layout-side
netlist the runset left in that database, where a geometry-extraction fix
(a meander resistor, a spiral) can be read for the devices that *did* pair.
The file lands where the ``klayout`` engine writes its own
(``<request-dir>/.klt/lvs/<top>.spice``, :func:`lvs_artifacts_dir`) and its
path is the report's ``environment.extracted_netlist``. It is the post-runset
netlist -- after whatever simplify or align the runset applied -- not the
``klayout`` engine's pre-combine snapshot.

The write is guarded three ways: the top name is encoded into one filename
component (a GDS cell may be named ``RF/BIAS``); a destination the run read
as input -- a previous run's retained netlist fed back as the reference,
directly or through ``.include`` -- is refused; and the file is written to a
temporary sibling that replaces the destination only once it is complete.

A module of its own so
:mod:`klayout_tools.lvs_runset` stays within the file-size ratchet.

Three facts the writer here is built around (measured on the pip
``klayout`` 0.30.x, on an ``.lvsdb`` written and read back, and on a real
``sky130.lvs`` run):

- ``LayoutVsSchematic.netlist()`` is a borrowed reference into the database
  object, so the owner stays referenced for as long as the write runs
  (the same hazard :func:`klayout_tools.extract_runset._read_runset_netlist`
  records).
- The ``.lvsdb`` round trip keeps every parameter of a device, the
  non-primary ones of a built-in class included (``DeviceClassResistor``:
  ``R``, ``L``, ``W``, ``A``, ``P``).
- ``NetlistSpiceWriter`` gives a built-in class's card its value and its
  *primary* parameters only, and the runset decides which those are: a
  ``DeviceClassResistor`` whose one primary parameter is ``R`` writes
  ``RR1 a b 10 RES`` -- no ``L``, ``W``, ``A`` or ``P`` -- and sky130's
  ``resistor(...)`` classes, which make ``L`` and ``W`` primary too, still
  drop ``A`` and ``P`` (``R$1 $4 $3 289.2 sky130_fd_pr__res_generic_po L=6U
  W=1U`` against ``A=6.0 P=14.0``). A custom class writes all of its
  parameters as ``PARAMS:``. So the cards are left as the writer emits
  them, and a SPICE comment naming the device's class and *every*
  parameter of its class precedes each one.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from .extract_netlist_write import write_spice_netlist
from .lvs_base import LvsError
from .lvs_portable import lvs_artifacts_dir

#: The request key this module reads; shared with the ``klayout`` engine.
KEEP_EXTRACTED_OPTION = "keep_extracted"

#: File stem when the database names no top circuit (the runset extracted
#: none); the report echoes ``top: null`` for the same run.
_UNNAMED_TOP = "top"

#: First words of the comment that precedes each device card, to grep for.
_DEVICE_COMMENT_PREFIX = "klt layout device"

#: Characters of a top name that would split or end a filename component, and
#: the ``%`` that escapes them (so two names never share one file).
_NOT_IN_FILENAME = re.compile(r"[%/\\\0]")

#: The target of a ``.include``/``.inc`` directive as KLayout's SPICE reader
#: takes it: a quoted string, else one token; ``+`` continuations followed.
_INCLUDE_TARGET = re.compile(
    r"""^[ \t]*\.(?:include|inc)(?:[ \t]|\n[ \t]*\+)+"""
    r"""(?:"([^"\n]+)"|'([^'\n]+)'|([^\s'"]+))""",
    re.IGNORECASE | re.MULTILINE,
)


def keep_extracted_requested(options: Mapping[str, Any]) -> bool:
    """``options.keep_extracted``: ``true`` or ``false``, else ``LvsError``."""
    enabled = options.get(KEEP_EXTRACTED_OPTION, False)
    if not isinstance(enabled, bool):
        raise LvsError(
            f"options.{KEEP_EXTRACTED_OPTION} must be true or false "
            f"(got {type(enabled).__name__}: {enabled!r})"
        )
    return enabled


def extracted_netlist_path(request_dir: str, top: str | None) -> str:
    """``<request-dir>/.klt/lvs/<top>.spice``, the ``klayout`` engine's
    location for its retained netlist. ``top`` is a cell name, not a path:
    ``/``, ``\\``, ``%`` and NUL are percent-encoded, so the file is always
    directly inside that directory."""
    stem = _NOT_IN_FILENAME.sub(
        lambda match: f"%{ord(match.group()):02X}", top or _UNNAMED_TOP
    )
    return os.path.join(lvs_artifacts_dir(request_dir), f"{stem}.spice")


def _reference_files(reference: str) -> Iterator[str]:
    """``reference`` and every file its ``.include``/``.inc`` directives
    reach, a relative target resolving from the including file's directory.
    A file that cannot be read is yielded and not descended into."""
    pending, seen = [reference], set()
    while pending:
        path = pending.pop()
        if os.path.realpath(path) in seen:
            continue
        seen.add(os.path.realpath(path))
        yield path
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        for match in _INCLUDE_TARGET.finditer(text):
            target = "".join(match.groups(""))  # one of the three spellings
            target = os.path.expanduser(os.path.expandvars(target))
            pending.append(os.path.join(os.path.dirname(path), target))


def _refuse_input_overwrite(
    netlist_path: str,
    *,
    layout: str,
    reference: str,
    deck_file: str,
    pin_order_sources: Sequence[Mapping[str, Any]],
) -> None:
    """Raise ``LvsError`` when ``netlist_path`` is, by any spelling or link, a
    file this run read: overwriting it would destroy the input, and the
    report's digests would then attest the replacement."""
    if not os.path.exists(netlist_path):
        return
    inputs = [("layout.file", layout), ("deck_file", deck_file)]
    inputs += [
        ("reference netlist or one of its includes", path)
        for path in _reference_files(reference)
    ]
    inputs += [
        ("gate-level pin-order source or one of its includes", record["path"])
        for source in pin_order_sources
        for record in (source, *source.get("includes", ()))
        if "path" in record
    ]
    for label, path in inputs:
        if os.path.exists(path) and os.path.samefile(netlist_path, path):
            raise LvsError(
                f"refusing to write extracted netlist '{netlist_path}': it is "
                f"the {label} this run read ('{path}'). Copy that input elsewhere "
                f"and point the request at the copy, or omit "
                f"options.{KEEP_EXTRACTED_OPTION}."
            )


def _one_line(text: str) -> str:
    """``text`` with its line breaks folded to spaces: it is written inside
    a one-line SPICE comment, and a stray line break would turn the rest of
    it into deck text."""
    return " ".join(text.splitlines())


def _device_comment(device: Any) -> str:
    """The comment for one device: its label as the card below spells it
    (``$<id>`` when unnamed), its class, and every parameter of that class
    in the class's own order and at full precision."""
    device_class = device.device_class()
    label = device.expanded_name() or f"${device.id()}"
    parameters = " ".join(
        f"{definition.name}={device.parameter(definition.id())!r}"
        for definition in device_class.parameter_definitions()
    )
    return (
        f"{_DEVICE_COMMENT_PREFIX} {_one_line(label)} "
        f"class {_one_line(device_class.name)}: {parameters or '(no parameters)'}"
    )


def _commenting_writer() -> Any:
    """A ``NetlistSpiceWriter`` with ``use_net_names`` on -- the
    ``klayout`` engine's own setting -- whose delegate precedes each device
    card with :func:`_device_comment`."""
    import klayout.db as kdb

    class _ParameterCommentDelegate(kdb.NetlistSpiceWriterDelegate):
        def write_device(self, device: Any) -> None:
            self.emit_comment(_device_comment(device))
            super().write_device(device)

    writer = kdb.NetlistSpiceWriter(_ParameterCommentDelegate())
    writer.use_net_names = True
    return writer


def _layout_netlist(lvsdb_path: str) -> tuple[Any, Any]:
    """``(owner, netlist)`` for the layout side of ``lvsdb_path``. The
    netlist is borrowed from ``owner``: keep both for as long as it is
    used. Raises ``LvsError`` when the database cannot be read."""
    import klayout.db as kdb

    owner = kdb.LayoutVsSchematic()
    try:
        owner.read(lvsdb_path)
        netlist = owner.netlist()
    except Exception as exc:
        raise LvsError(
            f"could not read the runset's .lvsdb database '{lvsdb_path}' "
            f"to retain its layout netlist: {exc}"
        ) from exc
    return owner, netlist


def write_extracted_netlist(
    lvsdb_path: str,
    request_dir: str,
    top: str | None,
    *,
    layout: str,
    reference: str,
    deck_file: str,
    pin_order_sources: Sequence[Mapping[str, Any]] = (),
) -> str:
    """Write the layout-side netlist of ``lvsdb_path`` to
    :func:`extracted_netlist_path` under ``request_dir`` as SPICE, and return
    that path. Raises ``LvsError`` for any failure, so a report never names
    a file that was not written; a failed write leaves what was at the path
    before, or nothing.

    ``layout``, ``reference`` and ``deck_file`` are the run's inputs, none of
    which may be the destination. ``pin_order_sources`` also protects the
    resolved gate-level pin-order files and their recorded include closure.
    ``deck_file`` names the runset in the description line, by basename."""
    owner, netlist = _layout_netlist(lvsdb_path)
    netlist_path = extracted_netlist_path(request_dir, top)
    description = (
        f"extracted by klt lvs (klayout-runset deck {os.path.basename(deck_file)}): "
        "the layout-side netlist as the runset left it in its .lvsdb; a "
        f"'{_DEVICE_COMMENT_PREFIX}' comment above each card lists its class "
        "and every parameter"
    )
    _refuse_input_overwrite(
        netlist_path,
        layout=layout,
        reference=reference,
        deck_file=deck_file,
        pin_order_sources=pin_order_sources,
    )
    try:
        directory = os.path.dirname(netlist_path)
        os.makedirs(directory, exist_ok=True)
        # A sibling directory, not mkstemp: the writer then creates the file
        # with the usual permissions, and a partial one is removed with it.
        with tempfile.TemporaryDirectory(dir=directory, prefix=".retain-") as staging:
            staged = os.path.join(staging, "netlist.spice")
            write_spice_netlist(netlist, staged, _commenting_writer(), description)
            os.replace(staged, netlist_path)
    except Exception as exc:
        raise LvsError(
            f"could not write extracted netlist '{netlist_path}': {exc}"
        ) from exc
    return netlist_path
