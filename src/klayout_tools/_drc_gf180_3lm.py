"""The packaged Metal4 fallback for the foundry's 3LM metal-slot checks."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ._digest import sha256_file, sha256_file_required
from ._report_verify import get_path, hash_check
from .pdk_native_drc import gf180_main_path
from .pdk_root_token import PDK_ROOT_TOKEN, is_pdk_root_token

PRELUDE = Path(__file__).with_name("decks") / "gf180mcu_3lm_prelude.rb"


def configure_prelude(native: dict, deck_vars: dict[str, str]) -> None:
    """Select the macro only for an auto-resolved gf180mcu family script."""
    deck = native["deck_file"]
    if Path(deck).name != "gf180mcu.drc" and gf180_main_path(deck) is None:
        return
    # options.rb accepts both variant spellings. An explicit stack wins.
    level = deck_vars.get("metal_level")
    if level is None and deck_vars.get("variant") in ("A", "gf180mcuA"):
        level = "3LM"
    if level == "3LM":
        native["preludes"] = [
            {
                "name": PRELUDE.name,
                "sha256": sha256_file_required(str(PRELUDE)),
                "reason": "Supply empty metal4_drawn for native 3LM slot checks.",
            }
        ]


def prelude_files(native: dict | None) -> tuple[str, ...]:
    """Only the packaged macro can be launched, never a path from a report."""
    return (str(PRELUDE),) if native and native.get("preludes") else ()


def prelude_checks(committed: dict, prefix: str) -> list[dict]:
    """Compare recorded evidence with the installed macro, including its name."""
    recorded = get_path(committed, ("provenance", "deck", "preludes"))
    if recorded is None:
        return []
    entry = recorded[0] if isinstance(recorded, list) and len(recorded) == 1 else None
    entry = entry if isinstance(entry, dict) else {}
    actual = sha256_file(str(PRELUDE)) if entry.get("name") == PRELUDE.name else None
    return [
        hash_check(
            f"{prefix}provenance.deck.preludes[0].sha256", entry.get("sha256"), actual
        )
    ]


#: The ``native_deck`` leaves that identify the family script a run resolved
#: (``cli/_drc_native.resolve_native_deck``); ``deck_file`` and
#: ``deck_selection`` are re-derived by the replay itself.
_FAMILY_SCRIPT_KEYS = (
    "kind",
    "variant",
    "deck_vars_defaulted",
    "min_klayout_version",
    "min_klayout_version_defaulted",
)


def _family_script_replay(native: Any, deck_file: str) -> dict:
    """Restore a committed family-script run that loaded no macro (issue
    #8493): its ``native_deck`` identity replays verbatim beside the resolved
    deck, instead of the replay dropping the block -- six leaves of drift on a
    report that reproduces exactly."""
    if not isinstance(native, dict) or native.get("kind") != "pdk_main_script":
        return {}
    restored = {key: native[key] for key in _FAMILY_SCRIPT_KEYS if key in native}
    return {
        "native_deck": {**restored, "deck_file": deck_file},
        "min_klayout_version": native.get("min_klayout_version"),
    }


def replay_prelude_kwargs(committed: dict, deck_file: str) -> dict:
    """Replay a family-script run: with the recorded macro and stack, or --
    a run that loaded no macro -- with its recorded identity alone."""
    recorded = get_path(committed, ("provenance", "deck", "preludes"))
    if recorded is None:
        return _family_script_replay(committed.get("native_deck"), deck_file)

    from .drc import DrcError

    options = get_path(committed, ("provenance", "deck", "options"))
    native = committed.get("native_deck")
    if (
        not isinstance(native, dict)
        or native.get("kind") != "pdk_main_script"
        or not isinstance(options, dict)
        or not all(isinstance(v, str) for v in options.values())
        or {"input", "report"} & options.keys()
    ):
        raise DrcError("cannot replay the recorded 3LM family deck configuration")
    native = {**native, "deck_file": deck_file}
    native.pop("preludes", None)
    configure_prelude(native, options)
    if "preludes" not in native:
        raise DrcError(
            "recorded prelude requires the native gf180mcu 3LM family script"
        )

    return {
        "native_deck": native,
        "deck_vars": options,
        "min_klayout_version": native.get("min_klayout_version"),
    }


def _root_implied_by_token(recorded: Any, deck_file: str) -> str | None:
    """The install root a ``$PDK_ROOT/<relative>`` deck token was written
    against (issue #8493), read back off the resolved deck's real path, which
    ends in that relative path. ``None`` for any other recorded deck, or when
    the resolved deck is not the token's file. The root a replay recovers
    from the deck tree alone is only *an* ancestor ``find_pdk`` accepts -- for
    a manager layout that is the version directory, not ``$PDK_ROOT`` -- and
    the replay's own token would then differ from the committed one."""
    if not is_pdk_root_token(recorded):
        return None
    relative = recorded.removeprefix(PDK_ROOT_TOKEN).removeprefix("/")
    real = os.path.realpath(deck_file)
    if not relative:
        root = real
    elif real.endswith(f"/{relative}"):
        root = real[: -len(relative) - 1]
    else:
        return None
    return root if os.path.isdir(root) else None


def recorded_pdk_root(
    committed: dict, deck_file: str, variant: str | None
) -> str | None:
    """Recover an explicitly selected install, including one sharing its deck."""
    if get_path(committed, ("provenance", "pdk", "source")) != "--pdk-root flag":
        return None
    implied = _root_implied_by_token(committed.get("deck"), deck_file)
    if implied is not None:
        return implied
    from .drc import DrcError
    from .drc_report_check import resolve_recorded_deck_path
    from .pdk import tree_of

    # A standalone --deck-file override need not sit inside a PDK. Use the
    # original install when available, or the override's install after relocation.
    recorded = resolve_recorded_deck_path(committed, committed.get("deck"))
    for path in (recorded, deck_file):
        if isinstance(path, str):
            tree = tree_of(path, follow_symlinks=False)
            if tree is not None:
                # Flat descriptor installs can have a variant alias.
                directory = Path(tree)
                return str(directory.parent) if directory.name == variant else tree
    raise DrcError(f"cannot locate the explicit PDK install for {deck_file!r}")
