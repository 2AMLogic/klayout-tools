"""The layout-side extraction checkpoint of ``klt lvs`` (issue #11647).

On a large block the inline extraction runs for hours and the compare that
follows can outlive a job cap, and a re-run paid the extraction again. With
``options.keep_extracted: true`` the extracted netlist is already written
(``<request-dir>/.klt/lvs/<top>.spice``); :func:`write_checkpoint` now adds a
sidecar beside it that names what produced it -- the layout file's SHA-256,
the deck and its content hash, every request input that shapes the
extraction, the klt and KLayout versions -- and the report state the
netlist alone cannot carry (the ``abstracted_cells`` report, the pin
renames, the coverage counts, the drawn labels ``pin.short`` reads).

``options.resume_extract: true`` asks the next run of the same request to
read that netlist instead of extracting again. :func:`find_checkpoint`
finds the sidecar, :func:`refusal` says why it cannot be used (any input
changed, another KLayout), and a run that falls back to extraction says so
in its report and on stderr. A resumed run compares the same netlist, read
back through the deck's reader, and the report's ``layout_checkpoint`` block
records what happened; what the round trip cannot carry -- drawn-label
positions, so ``net.merged``/``net.split`` entries carry no location, as
for a pre-extracted ``layout.netlist`` -- is the same as that shape's.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NamedTuple

from ._digest import sha256_file, sha256_file_required
from .lvs_abstract_cells import _abstract_cell_pins_echo
from .lvs_base import LvsError
from .lvs_portable import lvs_artifacts_dir

#: ``kind`` of a sidecar this release reads.
KIND = "klt.lvs.layout-checkpoint/1"

#: Appended to the retained netlist's name.
SIDECAR_SUFFIX = ".checkpoint.json"

#: Issue #11759: the ``state`` key of the drawn port labels
#: (:func:`~klayout_tools.lvs_port_short.port_label_nets`), which the netlist
#: cannot carry and ``pin.short`` needs.
PORT_LABELS_STATE = "port_label_nets"


class Checkpoint(NamedTuple):
    """A sidecar and the netlist beside it."""

    path: str
    record: dict[str, Any]


def sidecar_path(netlist_path: str) -> str:
    return netlist_path + SIDECAR_SUFFIX


@contextmanager
def checkpoint_destination(path: str) -> Iterator[str]:
    """Stage a matching netlist and sidecar before publishing either one."""
    try:
        with tempfile.TemporaryDirectory(dir=os.path.dirname(path)) as directory:
            staged = os.path.join(directory, os.path.basename(path))
            yield staged
            # Concurrent writers or an interrupted pair of renames can leave
            # a mismatched pair. The reader checks the digest before use.
            os.replace(staged, path)
            os.replace(sidecar_path(staged), sidecar_path(path))
    except OSError as exc:
        raise LvsError(
            f"could not publish extraction checkpoint '{path}': {exc}"
        ) from exc


def extraction_identity(
    *,
    deck: str,
    deck_options: Any,
    label_layers: Any,
    abstraction: Any,
    def_net_names: bool,
    def_pins: Any,
    join_same_named_nets: bool,
    top: str | None,
    pin_options: Any,
    ignore_devices_in_cells: tuple[str, ...],
    apply_resistor_fixed_offset: bool,
    engine: str,
    hierarchical: bool,
) -> dict[str, Any]:
    """Every request input that shapes the inline extraction, as JSON.

    Two requests with the same identity extract the same netlist from the
    same layout under the same deck and KLayout, so one's checkpoint stands
    for the other's extraction. Both the pin nets and the contact warnings
    depend on every declared access point and the first LEF defining a macro.
    """
    from .extract_abstract import abstract_cell_lef_files

    try:
        lefs = [
            [path, sha256_file(path)]
            for path in abstract_cell_lef_files(
                abstraction.lef_paths if abstraction else ()
            )
        ]
    except OSError as exc:
        raise LvsError(f"could not read layout.abstract_cell_lef: {exc}") from exc
    pins = _abstract_cell_pins_echo(abstraction.pins if abstraction else {})
    return {
        "deck": deck,
        "deck_options": dict(sorted((deck_options or {}).items())),
        "label_layers": {
            role: None if pair is None else list(pair)
            for role, pair in sorted((label_layers or {}).items())
        },
        "abstract_cells": sorted(abstraction.patterns) if abstraction else [],
        "abstract_cell_lef": lefs,
        "abstract_cell_pins": pins.get("abstract_cell_pins", {}),
        # Issue #12497: the check's warnings are stored with the checkpoint.
        **(
            {"abstract_cell_contact_check": True}
            if abstraction and abstraction.contact_check
            else {}
        ),
        "def_net_names": def_net_names,
        "def_pins": sorted(def_pins) if def_pins else None,
        "join_same_named_nets": join_same_named_nets,
        "top": top,
        "pins": {
            "label_scope": pin_options.label_scope,
            "top_cell_pins_only": pin_options.top_cell_pins_only,
            "declared_pins": sorted(pin_options.declared_pins or ()),
            "pin_source_cells": sorted(pin_options.pin_source_cells or ()),
            "rename_declared_pins": pin_options.rename_declared_pins,
        },
        "ignore_devices_in_cells": sorted(ignore_devices_in_cells),
        "apply_resistor_fixed_offset": apply_resistor_fixed_offset,
        "engine": engine,
        "hierarchical": hierarchical,
    }


@contextmanager
def checkpoint_layout(path: str, keep: bool) -> Iterator[str]:
    """Give all native reads and the checkpoint hash one private input.

    KLayout opens a pathname. Even identical file metadata before and after
    extraction cannot detect a symlink or directory switched just for that
    open. Keep the stream's basename and remove the copy on every exit.
    """
    if not keep:
        yield path
        return
    with tempfile.TemporaryDirectory() as directory:
        snapshot = os.path.join(directory, os.path.basename(path))
        shutil.copyfile(path, snapshot)
        yield snapshot


def publish_checkpoint(
    netlist: Any,
    path: str,
    *,
    top: str,
    layout_path: str,
    layout_input: str,
    deck: str,
    extraction: dict[str, Any],
    state: dict[str, Any],
    port_labels: list[dict[str, Any]],
) -> None:
    """Retain ``netlist`` at ``path`` with its sidecar beside it. The state is
    complete here: the sidecar is written once and never reopened, so another
    run publishing to the same path cannot mix its netlist with this state."""
    import klayout.db as kdb

    from .decks import deck_content_hash
    from .extract_netlist_write import write_spice_netlist

    os.makedirs(os.path.dirname(path), exist_ok=True)
    writer = kdb.NetlistSpiceWriter()
    writer.use_net_names = True
    description = f"extracted by klt lvs (deck {deck})"
    with checkpoint_destination(path) as staged:
        try:
            write_spice_netlist(netlist, staged, writer, description)
        except Exception as exc:
            raise LvsError(
                f"could not write extracted netlist '{path}': {exc}"
            ) from exc
        # Bind the sidecar to the stream actually read. Also refuse to
        # replace an existing pair if the requested file has since changed.
        layout_sha256 = sha256_file_required(layout_input)
        if sha256_file_required(layout_path) != layout_sha256:
            raise LvsError(
                f"layout changed during extraction: '{layout_path}'. "
                "No checkpoint was published. Retry with a stable layout."
            )
        write_checkpoint(
            staged,
            top=top,
            layout_path=layout_path,
            layout_sha256=layout_sha256,
            deck=deck,
            deck_hash=deck_content_hash(deck),
            extraction=extraction,
            state={**state, PORT_LABELS_STATE: port_labels},
        )


def write_checkpoint(
    netlist_path: str,
    *,
    top: str,
    layout_path: str,
    layout_sha256: str,
    deck: str,
    deck_hash: str | None,
    extraction: dict[str, Any],
    state: dict[str, Any],
) -> None:
    """The sidecar beside a retained netlist; a write that fails is a clean
    :class:`LvsError`, since the caller asked for the netlist to be kept."""
    from ._provenance import klayout_version, klt_version

    record = {
        "kind": KIND,
        "top": top,
        "netlist": os.path.basename(netlist_path),
        "layout": {"path": layout_path, "sha256": layout_sha256},
        "deck": {"name": deck, "content_hash": deck_hash},
        "extraction": extraction,
        "klt_version": klt_version(),
        "klayout_version": klayout_version(),
        "state": state,
    }
    try:
        record["netlist_sha256"] = sha256_file_required(netlist_path)
        with open(sidecar_path(netlist_path), "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=1, sort_keys=True)
            handle.write("\n")
    except (OSError, TypeError, ValueError) as exc:
        raise LvsError(
            f"could not write the extraction checkpoint beside '{netlist_path}': {exc}"
        ) from exc


def find_checkpoint(
    request_dir: str, *, top: str | None, layout_sha256: str
) -> Checkpoint | None:
    """The sidecar under ``<request_dir>/.klt/lvs`` extracted from the
    layout with ``layout_sha256``: ``<top>.spice``'s when ``top`` names the
    cell, else any one; unreadable sidecars are passed over."""
    directory = lvs_artifacts_dir(request_dir)
    if top:
        candidate = os.path.join(directory, f"{top}.spice")
        candidates = [candidate]
    else:
        try:
            candidates = [
                os.path.join(directory, name)
                for name in sorted(os.listdir(directory))
                if name.endswith(".spice" + SIDECAR_SUFFIX) and not name.startswith(".")
            ]
        except OSError:
            return None
        candidates = [path[: -len(SIDECAR_SUFFIX)] for path in candidates]
    for netlist_path in candidates:
        record = _read_sidecar(sidecar_path(netlist_path))
        if (
            record is not None
            and record.get("layout", {}).get("sha256") == layout_sha256
            and os.path.isfile(netlist_path)
        ):
            return Checkpoint(netlist_path, record)
    return None


def _read_sidecar(path: str) -> dict[str, Any] | None:
    try:
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) and record.get("kind") == KIND else None


def refusal(
    record: dict[str, Any],
    *,
    deck: str,
    deck_hash: str | None,
    extraction: dict[str, Any],
    klayout_version: str | None,
) -> str | None:
    """Why the checkpoint of ``record`` cannot stand for this run's
    extraction, or ``None`` when it can."""
    recorded = record.get("deck", {}).get("name")
    if recorded != deck:
        return f"it was extracted with deck {recorded!r}, not {deck!r}"
    if (
        deck_hash is not None
        and record.get("deck", {}).get("content_hash") != deck_hash
    ):
        return "the deck has changed since it was written"
    if record.get("extraction") != extraction:
        return "the request's extraction inputs differ from the ones that wrote it"
    if record.get("klayout_version") != klayout_version:
        return (
            f"KLayout is {klayout_version} now and was "
            f"{record.get('klayout_version')} when it was written"
        )
    return None


def read_checkpoint_netlist(
    path: str, deck: str, deck_options: Any, expected_digest: str | None
) -> tuple[Any, str | None]:
    """The retained netlist read back as the pre-extracted shape reads one:
    through the deck's reader, so device classes recover as extraction named
    them. Returns ``(netlist, error)`` with exactly one of them set."""
    import klayout.db as kdb

    from ._c_stdout import read_netlist
    from .lvs_spice_reader import deck_spice_reader

    if not expected_digest:
        return None, "the checkpoint has no retained netlist digest"
    try:
        # KLayout reopens a pathname. Give it exactly the verified bytes even
        # if another extraction replaces the public file during the read.
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / os.path.basename(path)
            shutil.copyfile(path, snapshot)
            if sha256_file_required(str(snapshot)) != expected_digest:
                return None, "the retained netlist digest has changed"
            text = snapshot.read_text(encoding="utf-8", errors="replace")
            netlist = kdb.Netlist()
            reader = deck_spice_reader(text, path, deck, deck_options, [])
            read_netlist(netlist, str(snapshot), reader)
    except OSError as exc:
        return None, f"could not read '{path}': {exc}"
    except Exception as exc:  # KLayout raises plain RuntimeError
        return None, f"could not parse '{path}': {exc}"
    return netlist, None


def parse_resume_extract(
    options: Mapping[str, Any], layout_spec: Any, engine: str
) -> bool:
    """``options.resume_extract`` (issue #11647): ``true`` or ``false``, and
    only for the inline ``layout.file`` shape under the ``klayout`` engine."""
    value = options.get("resume_extract", False)
    if not isinstance(value, bool):
        raise LvsError("options.resume_extract must be true or false")
    if value and engine != "klayout":
        raise LvsError("options.resume_extract is only supported for engine 'klayout'")
    if value and "netlist" in layout_spec:
        raise LvsError(
            "options.resume_extract applies to inline extraction "
            "(request.layout.file + request.layout.deck): a pre-extracted "
            "request.layout.netlist is already the saved extraction"
        )
    return value


def resume_layout_checkpoint(
    layout_file: str,
    request_dir: str,
    top: str | None,
    deck_name: str,
    deck_options: Mapping[str, str] | None,
    identity: Mapping[str, Any],
) -> tuple[tuple[Any, str, Mapping[str, Any], dict[str, Any]] | None, str | None]:
    """Issue #11647: the retained netlist of an earlier run of this request,
    read back in place of the extraction: ``(resumed, None)``, or ``(None,
    why)`` when there is none this run can use. Narrates either outcome."""
    from ._provenance import klayout_version
    from .decks import deck_content_hash
    from .extract_progress import announce

    layout_sha256 = sha256_file_required(layout_file)
    found = find_checkpoint(request_dir, top=top, layout_sha256=layout_sha256)
    if found is None:
        reason: str | None = (
            "no extraction checkpoint of this layout is retained under "
            f"{lvs_artifacts_dir(request_dir)} (write one with "
            "`options.keep_extracted: true`)"
        )
    else:
        reason = refusal(
            found.record,
            deck=deck_name,
            deck_hash=deck_content_hash(deck_name),
            extraction=dict(identity),
            klayout_version=klayout_version(),
        )
        if reason is None and PORT_LABELS_STATE not in found.record.get("state", {}):
            reason = "it was written before the drawn port labels were recorded"
        if reason is None:
            netlist, error = read_checkpoint_netlist(
                found.path, deck_name, deck_options, found.record.get("netlist_sha256")
            )
            reason = error
            if error is None:
                announce(f"extract_layout resumed from {found.path}")
                state = found.record.get("state") or {}
                return (netlist, found.path, state, found.record), None
        reason = f"{found.path} was not used: {reason}"
    announce(f"extract_layout runs again: {reason}")
    return None, reason


def checkpoint_block(checkpoint: Mapping[str, Any]) -> dict[str, Any]:
    """The ``layout_checkpoint`` block of a run that asked for
    ``options.resume_extract`` (issue #11647): whether it read a retained
    extraction instead of extracting, where that netlist is, what wrote it,
    and -- when it extracted after all -- why the checkpoint was not used."""
    record: Mapping[str, Any] = checkpoint.get("record") or {}
    return {
        "requested": True,
        "resumed": bool(checkpoint.get("resumed")),
        "path": checkpoint.get("path"),
        "written_by": (
            {
                "klt_version": record.get("klt_version"),
                "klayout_version": record.get("klayout_version"),
            }
            if checkpoint.get("resumed")
            else None
        ),
        "reason": checkpoint.get("reason"),
    }
