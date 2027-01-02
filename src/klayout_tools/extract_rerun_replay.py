"""``klt extract --check <report> --rerun``: replaying a committed report's
own echoes back into :func:`klayout_tools.extract.run_extract` arguments.

Split out of ``extract.py`` (which is under a file-size ratchet) as a pure
move when issue #9207 added the ``--safe-spice-names`` replay to the family;
each helper reads one option's echo out of the committed report and degrades
to "not replayed" when the echo is absent or malformed.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import def_pin_declarations
from ._jsonnum import is_int
from ._report_verify import resolve_committed_path
from .deck_module_replay import recorded_deck_pin, replay_deck_file
from .extract_spef import ExtractError
from .parasitics_temperature import replay_temperature


def _replay_safe_spice_names(committed: Mapping[str, Any]) -> bool:
    """Whether :func:`rerun_extract_report` reruns with ``--safe-spice-names``
    (issue #9207). The ``safe_spice_names`` block exists only under the
    flag, so its presence is the whole echo; a report without it reruns
    unflagged, exactly as before the flag existed."""
    return isinstance(committed.get("safe_spice_names"), dict)


def _replay_omissions(committed: Mapping[str, Any]) -> dict[str, bool]:
    """The ``run_extract`` arguments replaying ``--omit-dead-metal`` (issue
    #5545) and ``--omit-nets`` (issue #12481) from their own
    ``dead_metal_omitted``/``nets_omitted`` echoes: a flagged report must
    rerun flagged, else it drifts on its own omission. A report without an
    echo reruns unflagged, exactly as before that flag existed. Only a JSON
    ``true`` replays ``--omit-nets``: the rows are what a full report is
    compared on, so a damaged echo must never drop them from the fresh run."""
    return {
        "omit_dead_metal": bool(committed.get("dead_metal_omitted")),
        "omit_nets": committed.get("nets_omitted") is True,
    }


def _rerun_pdk_selection(
    committed: Mapping[str, Any],
    pdk_variant: str | None,
    pdk_root: str | None,
) -> tuple[str | None, str | None]:
    """The PDK selection :func:`rerun_extract_report` re-runs with (issue
    #10892): the explicit ``--pdk``/``--pdk-root`` flags first, then the
    variant name the committed report itself records -- or ``(None, None)``
    when the report records no PDK and no flag was given, so a null-PDK
    report re-runs with ``pdk``/``provenance.pdk`` ``null`` exactly as it was
    produced (even on a host with ``$PDK`` set). The precedence ``klt drc
    --check --rerun`` already applies (issue #6986).

    ``$PDK`` is deliberately *not* a tier: a fresh run resolves a PDK only
    when ``--pdk``/``--pdk-root`` is given, so honouring it here would
    reproduce neither the committed run nor a fresh one. The root is left to
    the resolver's own ``--pdk-root``/``$PDK_ROOT``/search-order handling in
    every case, so a recorded variant that resolves nowhere on this host is
    the normal ``ExtractError`` rather than a silent PDK-less rerun.

    ``provenance`` comes from a user-supplied report file, so it is read
    defensively -- a non-dict ``provenance``/``provenance.pdk``, or a
    ``name`` that is not a non-empty string, reads as "records no PDK"
    rather than raising.
    """
    provenance = committed.get("provenance")
    recorded = provenance.get("pdk") if isinstance(provenance, Mapping) else None
    recorded_name = recorded.get("name") if isinstance(recorded, Mapping) else None
    if not (isinstance(recorded_name, str) and recorded_name):
        recorded_name = None
    if pdk_variant is None and pdk_root is None and recorded_name is None:
        return None, None
    if pdk_variant is not None:
        return pdk_variant, pdk_root
    return recorded_name, pdk_root


def _replay_device_models(committed: Mapping[str, Any]) -> dict[str, str] | None:
    """The ``device_models`` echo :func:`rerun_extract_report` replays as
    ``--device-model`` (issue #10892): the ``{class: subckt}`` mapping as
    the committed report records it, or ``None`` when the echo is absent,
    ``null`` or malformed. A malformed echo degrades to "not replayed" like
    every other one here -- the fresh run then carries no binding and drifts
    on ``device_models`` and the written netlist, so a damaged report never
    reads as a clean ``match``."""
    echo = committed.get("device_models")
    if (
        isinstance(echo, Mapping)
        and echo
        and all(
            isinstance(device_class, str) and isinstance(model, str)
            for device_class, model in echo.items()
        )
    ):
        return dict(echo)
    return None


def _replay_pin_renames_echo(
    committed: Mapping[str, Any],
) -> tuple[bool, frozenset[str] | None, frozenset[str] | None]:
    """The ``(rename_declared_pins, declared_pins, def_pins)`` replay
    arguments :func:`rerun_extract_report` reconstructs from the committed
    report's ``pin_renames`` block (issue #2854). A report without the block
    -- or one whose echoes lost their shape -- replays without the flag and
    legitimately drifts on the pin fields, the same documented limitation
    every other unechoed flag has."""
    pin_renames_echo = committed.get("pin_renames")
    if committed.get("rename_declared_pins") is not True or not isinstance(
        pin_renames_echo, dict
    ):
        return False, None, None
    if "declared_pins" not in pin_renames_echo and "def_pins" not in pin_renames_echo:
        return _replay_union_pin_echo(pin_renames_echo)
    valid_pins, declared_pins = _parse_declared_set_echo(
        pin_renames_echo.get("declared_pins")
    )
    valid_def, def_pins = _parse_declared_set_echo(pin_renames_echo.get("def_pins"))
    if not (valid_pins and valid_def):
        return False, None, None
    return True, declared_pins, def_pins


def _replay_union_pin_echo(
    pin_renames_echo: Mapping[str, Any],
) -> tuple[bool, frozenset[str] | None, frozenset[str] | None]:
    """:func:`_replay_pin_renames_echo`'s fallback for a block without the
    separate ``declared_pins``/``def_pins`` echoes (an earlier build of this
    unreleased feature, or a hand-edited report): the union ``declared`` is
    the only echo -- replay it as ``--pins`` alone (the previous behavior;
    imperfect when the original run's ``--def-pins`` further restricted the
    surviving set, but strictly better than discarding the rename the block
    does carry)."""
    union_echo = pin_renames_echo.get("declared")
    if isinstance(union_echo, list) and all(
        isinstance(name, str) for name in union_echo
    ):
        return True, (frozenset(union_echo) if union_echo else None), None
    return False, None, None


def _replay_top_level_pin_echo(
    committed: Mapping[str, Any],
) -> tuple[frozenset[str] | None, frozenset[str] | None] | None:
    """The ``(declared_pins, def_pins)`` replay sets from the committed
    report's top-level echoes (issue #3061), or ``None`` when neither echo is
    present or either lost its shape (a malformed echo degrades to "not
    replayed")."""
    if "declared_pins" not in committed and "def_pins" not in committed:
        return None
    valid_pins, declared_pins = _parse_declared_set_echo(committed.get("declared_pins"))
    valid_def, def_pins = _parse_declared_set_echo(committed.get("def_pins"))
    if not (valid_pins and valid_def):
        return None
    # Issue #12590: the DEF record names that differ from their NET names are
    # echoed in the promotion block, not in the `def_pins` list.
    return declared_pins, def_pin_declarations.from_report(
        def_pins, committed.get("def_pin_promotion")
    )


def _parse_declared_set_echo(value: Any) -> tuple[bool, frozenset[str] | None]:
    """Parse one ``pin_renames`` declared-set echo (PR #3224 review) into
    the replay argument :func:`rerun_extract_report` feeds back to
    :func:`run_extract`: ``(True, None)`` for ``null`` ("flag not given"),
    ``(True, frozenset(...))`` for a list of names ("flag given", an empty
    list preserved as an empty set -- absent versus empty are deliberately
    distinct, the demotion passes treat them differently), and
    ``(False, None)`` for any other shape (malformed -- the caller disables
    the rename replay and lets the drift surface, mirroring how the
    union-only echo that predates this helper was validated)."""
    if value is None:
        return True, None
    if isinstance(value, list) and all(isinstance(name, str) for name in value):
        return True, frozenset(value)
    return False, None


def _label_layers_from_report(
    committed: dict[str, Any],
) -> dict[str, tuple[int, int] | None] | None:
    """A committed report's ``label_layers`` echo (issue #2656) back as the
    ``run_extract`` parameter that produced it, or ``None`` when the report
    carries no override (including every report written before the field
    existed, which reruns exactly as it used to).

    Deliberately tolerant of a malformed/hand-edited entry: a value that is
    not a 2-element array of ints is dropped rather than raising, since this
    runs on the ``--rerun`` path where the point is to reproduce the
    committed run as faithfully as the record allows -- a role that cannot be
    reproduced falls back to the deck's own default and shows up as honest
    drift in the diff, which is exactly what that mode reports.
    """
    raw = committed.get("label_layers")
    if not isinstance(raw, dict) or not raw:
        return None
    overrides: dict[str, tuple[int, int] | None] = {}
    for role, value in raw.items():
        if not isinstance(role, str):
            continue
        if value is None:
            overrides[role] = None
        elif (
            isinstance(value, list)
            and len(value) == 2
            and all(is_int(v) for v in value)
        ):
            overrides[role] = (value[0], value[1])
    return overrides or None


def _replay_coefficient_file(
    committed: Mapping[str, Any], report_path: str
) -> dict[str, Any]:
    """The ``run_extract`` arguments replaying the recorded
    ``--parasitics-file`` (issue #11236), or ``{}`` for a report without one.
    A changed file then shows as drift through its recorded digest. A report
    without a ``parasitics`` block names a ``sub_metals`` file under
    ``provenance.deck`` (issue #11529): replayed without ``--parasitics``.
    ``--parasitics-exclude-mom-cap-metal`` (issue #11794) is replayed with the
    file when the report records that treatment."""
    block = committed.get("parasitics")
    parasitics = isinstance(block, Mapping)
    keys = ("parasitics",) if parasitics else ("provenance", "deck")
    record: Any = committed
    for key in (*keys, "coefficient_file"):
        record = record.get(key) if isinstance(record, Mapping) else None
    if not isinstance(record, Mapping):
        return {}
    path = resolve_committed_path(record.get("path"), report_path=report_path)
    if not path:
        raise ExtractError(
            f"committed report's '{'.'.join(keys)}.coefficient_file' names no "
            f"file to rerun: {report_path}"
        )
    mom = block.get("mom_capacitor_metal") if isinstance(block, Mapping) else None
    excluded = isinstance(mom, Mapping) and mom.get("treatment") == "excluded"
    return {
        "parasitics": parasitics,
        "parasitics_file": path,
        "parasitics_exclude_mom_cap_metal": excluded,
    }


def _replay_deck_args(committed: dict[str, Any], report_path: str) -> dict[str, Any]:
    """Restore the deck source and any file-backed coefficients for run_extract."""
    coefficients = _replay_coefficient_file(committed, report_path)
    coefficients |= replay_temperature(committed, report_path)  # issue #12122
    deck_name = committed.get("deck")
    if not deck_name and not coefficients:
        raise ExtractError(
            f"committed report has no 'deck' field to rerun: {report_path}"
        )
    deck_file = replay_deck_file(committed, report_path, ExtractError)
    if deck_file is None:
        return {"deck_name": deck_name, **coefficients}
    return {
        "deck_name": None,
        "deck_file": deck_file,
        "_deck_pin": recorded_deck_pin(committed),
        **coefficients,
    }
