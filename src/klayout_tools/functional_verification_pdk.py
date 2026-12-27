"""``request.pdk`` for ``klt functional-verification`` (issue #5782): pin the
PDK install a gate-level re-simulation's behavioural std-cell models resolve
from, so a committed request carries no host-specific PDK path.

Three responsibilities, kept here rather than in
``functional_verification.py`` (size-ratchet baseline; the #5684 precedent of
moving ``_resolve_sources`` out whole):

1. **Validate + merge the pdk input.** The ``request.pdk`` block
   ``{variant?, root?, cell_library}`` plus the CLI's ``--pdk``/``--pdk-root``
   (CLI wins per key, matching sibling-verb precedence). ``root`` resolves on
   the same single request-relative anchor every other path field uses
   (:func:`functional_verification_from_synthesize._request_relative`,
   issue #5673 constraint). No pdk input at all returns ``None``, and every
   consumer keyed off ``None`` is byte-identical to before this issue. A
   lookup that fails labels a root the block gave ``request.pdk.root``, where
   :func:`klayout_tools.pdk.find_pdk` labels every explicit root after the
   flag, and carries the request values its message names (issue #11086).
2. **Derive the compile-time defines** the resolved models need:
   ``FUNCTIONAL`` (the zero-delay branch) when ``options.sdf`` is omitted
   or null, ``USE_POWER_PINS`` never (a ``klt synthesize`` netlist has no
   power pins). Caller ``options.defines`` win at the merge point, and the
   derived ``FUNCTIONAL`` can never trip
   :func:`functional_verification_sdf._reject_sdf_with_functional_models`.
3. **Cross-check the requested ``cell_library``** against the synthesize
   report's ``provenance.deck.name`` prefix (``<cell_library>__<corner>``)
   when ``options.from_synthesize`` is also present -- resolving models for a
   different library than the netlist instantiates would fail elaboration at
   best and mis-simulate at worst. Refused only when the report carries the
   name (not every committed synthesize report does); the check runs inside
   :func:`functional_verification_from_synthesize.resolve_from_synthesize`,
   which already holds the loaded report.

Also home of :func:`_resolve_defines` (moved out of ``functional_verification``
unchanged, re-exported there), since this module owns the verb's whole define
surface: caller-supplied validation plus the derived contribution.
"""

from __future__ import annotations

import os
from typing import Any, NamedTuple

from .functional_verification_base import (
    FunctionalVerificationError,
)
from .functional_verification_from_synthesize import _request_relative

PDK_REQUEST_KEYS = ("variant", "root", "cell_library")

#: How a pinned ``root`` reached the lookup -- the CLI's ``--pdk-root``, or
#: the request block's ``root`` member -- as a failed lookup's message labels
#: the one candidate it searched (issue #11086). The first is
#: :func:`klayout_tools.pdk.find_pdk`'s own label for any explicit root.
_FLAG_ROOT_VIA = "--pdk-root flag"
_REQUEST_ROOT_VIA = "request.pdk.root"


class PdkInput(NamedTuple):
    """The merged pdk input one run resolves cell models from.

    ``root_via`` is ``_FLAG_ROOT_VIA`` or ``_REQUEST_ROOT_VIA`` after
    whichever of them named ``root``, and ``None`` when there is no ``root``.
    """

    variant: str | None
    root: str | None
    cell_library: str
    root_via: str | None = None


def validate_pdk_request_block(raw: Any, request_dir: str) -> PdkInput:
    """Validate ``request.pdk`` (``cell_library`` required; ``variant``/
    ``root`` optional) and resolve a relative ``root`` against
    ``request_dir`` -- the same base every other request path field uses."""
    if not isinstance(raw, dict):
        raise FunctionalVerificationError(
            "request.pdk must be a JSON object "
            "{variant?, root?, cell_library} (cell_library required)"
        )
    unknown = sorted(set(raw) - set(PDK_REQUEST_KEYS))
    if unknown:
        raise FunctionalVerificationError(
            f"request.pdk has unknown key(s): {', '.join(unknown)}"
        )
    cell_library = raw.get("cell_library")
    if not isinstance(cell_library, str) or not cell_library:
        raise FunctionalVerificationError(
            "request.pdk.cell_library must be a non-empty string"
        )
    variant = raw.get("variant")
    if variant is not None and (not isinstance(variant, str) or not variant):
        raise FunctionalVerificationError(
            "request.pdk.variant must be a non-empty string or null"
        )
    root = raw.get("root")
    if root is not None and (not isinstance(root, str) or not root):
        raise FunctionalVerificationError(
            "request.pdk.root must be a non-empty string or null"
        )
    resolved_root = (
        _request_relative(root, request_dir) if isinstance(root, str) else None
    )
    return PdkInput(
        variant,
        resolved_root,
        cell_library,
        _REQUEST_ROOT_VIA if resolved_root is not None else None,
    )


def merge_pdk_input(
    request_doc: dict[str, Any],
    request_dir: str,
    cli_variant: str | None,
    cli_root: str | None,
) -> PdkInput | None:
    """Merge the CLI flags over the request block; ``None`` when no pdk input
    exists at all (the byte-identical-to-today path, issue #5782 AC1).

    Either source alone is fine for ``variant``/``root``; ``cell_library``
    comes only from the request block, so CLI flags without a block are a
    request error (never a silently-ignored flag). A CLI ``--pdk-root`` is
    passed through for :func:`klayout_tools.pdk.find_pdk` to resolve against
    the cwd, the sibling-verb convention; a *request-block* ``root`` resolves
    against the request's own directory like every other path field.
    """
    raw = request_doc.get("pdk")
    if cli_variant is None and cli_root is None:
        if raw is None:
            return None
        return validate_pdk_request_block(raw, request_dir)
    if raw is None:
        raise FunctionalVerificationError(
            "--pdk/--pdk-root given but the request has no pdk block -- "
            "request.pdk.cell_library is required to resolve cell models"
        )
    merged = validate_pdk_request_block(raw, request_dir)
    if cli_variant is not None:
        merged = merged._replace(variant=cli_variant)
    if cli_root is not None:
        merged = merged._replace(
            root=os.path.abspath(os.path.expanduser(cli_root)),
            root_via=_FLAG_ROOT_VIA,
        )
    return merged


def derive_pdk_defines(
    pdk_input: PdkInput | None, options: Any
) -> dict[str, str | None]:
    """The defines a ``pdk`` input contributes (issue #5782 AC5).

    ``FUNCTIONAL`` selects a PDK's zero-delay behavioural branch -- the right
    choice for a pre-CTS ``klt synthesize`` netlist with no SDF -- so it is
    derived only when ``options.sdf`` is omitted or null. An SDF request
    elaborates the *timing* branch. Deriving ``FUNCTIONAL`` there would
    create the ``options.sdf`` + ``FUNCTIONAL`` contradiction
    :func:`functional_verification_sdf._reject_sdf_with_functional_models`
    exists to reject. ``USE_POWER_PINS`` is never derived (a ``klt
    synthesize`` netlist has no power pins; defining it is an elaboration
    error). Caller ``options.defines`` are merged **over** these at the run's
    single merge point, and the per-source ``options.source_defines`` hatch
    (#3290) is untouched.
    """
    if pdk_input is None:
        return {}
    if isinstance(options, dict) and options.get("sdf") is not None:
        return {}
    return {"FUNCTIONAL": None}


def check_deck_cell_library(cell_library: str, report: dict[str, Any]) -> None:
    """Refuse a ``cell_library`` that cannot be the deck the synthesize
    report's netlist was mapped against (issue #5782 AC4).

    ``klt synthesize`` records the deck as ``provenance.deck.name`` =
    ``<cell_library>__<corner>``; resolving models for any other library
    would hand the netlist cells it never instantiates. Refused only when the
    name is present (not every committed report carries a ``provenance``
    block); an absent name skips the check rather than guessing a refusal.
    """
    provenance = report.get("provenance")
    deck = provenance.get("deck") if isinstance(provenance, dict) else None
    name = deck.get("name") if isinstance(deck, dict) else None
    if not isinstance(name, str) or not name:
        return
    if name == cell_library or name.startswith(cell_library + "__"):
        return
    raise FunctionalVerificationError(
        f"request.pdk.cell_library '{cell_library}' does not match the "
        f"synthesize report's deck '{name}' (a deck name is "
        f"'<cell_library>__<corner>') -- the report's netlist instantiates "
        f"'{name.split('__', 1)[0]}' cells, so '{cell_library}' models would "
        "not elaborate against it",
        code="pdk_cell_library_mismatch",
    )


def resolve_pdk_cell_models(pdk_input: PdkInput) -> tuple[list[str], dict[str, Any]]:
    """Resolve ``pdk_input``'s behavioural cell models through the shared
    resolver (see :mod:`klayout_tools.pdk_cell_models`).

    A failed lookup raises the error :func:`_lookup_error` composes, so that
    the ``--format text`` line shows each control character of the request
    values its message names as an escape, and a root the request gave is
    not labelled as a flag the caller did not pass (issue #11086)."""
    from .pdk_cell_models import resolve_cell_models_for_cell_library

    try:
        return resolve_cell_models_for_cell_library(
            pdk_input.cell_library,
            FunctionalVerificationError,
            variant=pdk_input.variant,
            root=pdk_input.root,
        )
    except FunctionalVerificationError as exc:
        raise _lookup_error(exc, pdk_input) from exc


def _lookup_error(
    error: FunctionalVerificationError, pdk_input: PdkInput
) -> FunctionalVerificationError:
    """``error`` as the caller receives it: its message labels a
    ``request.pdk.root`` candidate as that, and it carries the request values
    -- ``variant``, ``root`` and ``cell_library`` -- its message names, for
    the ``--format text`` line to fit. Its ``code`` is kept."""
    message = str(error)
    if pdk_input.root is not None and pdk_input.root_via == _REQUEST_ROOT_VIA:
        message = _named_request_root(message, pdk_input.root)
    return FunctionalVerificationError(
        message,
        code=error.code,
        carried=tuple(
            value
            for value in (pdk_input.variant, pdk_input.root, pdk_input.cell_library)
            if value and value in message
        ),
    )


def _named_request_root(message: str, root: str) -> str:
    """``message`` with the one root :func:`klayout_tools.pdk.find_pdk`
    searched labelled ``_REQUEST_ROOT_VIA`` instead of ``_FLAG_ROOT_VIA``.

    The lookup searched one root, the pinned one, and its ``Searched, in
    order:`` clause spells it ``<label> (<root>)`` whichever of the flag and
    the request named it. The clause is found by that whole spelling, last
    in the message: a variant it names comes before, the root's own text
    cannot hold a spelling longer than itself, and klt's hint follows. A
    message without the spelling is returned as it is."""
    from .pdk import normalize_root

    searched = normalize_root(root)
    tried = f"{_FLAG_ROOT_VIA} ({searched})"
    start = message.rfind(tried)
    if start == -1:
        return message
    end = start + len(tried)
    return f"{message[:start]}{_REQUEST_ROOT_VIA} ({searched}){message[end:]}"


def _resolve_defines(defines: Any) -> dict[str, str | None]:
    """Validate the optional ``request.options.defines`` object and return it
    unchanged (or ``{}`` when omitted).

    A string value is raw macro text (a string macro needs its own quotes); a
    ``None`` value defines the macro with no value (e.g.
    ``` `define USE_POWER_PINS ```). ``_run_build`` emits both as ``-D`` build
    args rather than through cocotb's version-dependent ``defines`` handling.
    """
    if defines is None:
        return {}
    if not isinstance(defines, dict):
        raise FunctionalVerificationError(
            "request.options.defines must be a JSON object of string -> string|null"
        )
    for key, value in defines.items():
        if not isinstance(key, str) or not key:
            raise FunctionalVerificationError(
                "request.options.defines keys must be non-empty strings"
            )
        if value is not None and not isinstance(value, str):
            raise FunctionalVerificationError(
                f"request.options.defines[{key!r}] must be a string or null "
                f"-- got a {type(value).__name__}"
            )
    return defines
