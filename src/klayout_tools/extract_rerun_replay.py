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


def _replay_safe_spice_names(committed: Mapping[str, Any]) -> bool:
    """Whether :func:`rerun_extract_report` reruns with ``--safe-spice-names``
    (issue #9207). The ``safe_spice_names`` block exists only under the
    flag, so its presence is the whole echo; a report without it reruns
    unflagged, exactly as before the flag existed."""
    return isinstance(committed.get("safe_spice_names"), dict)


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
    return declared_pins, def_pins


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
