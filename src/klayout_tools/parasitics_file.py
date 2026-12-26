"""A user-supplied parasitic coefficient file: ``--parasitics-file`` (issue
#11236).

``klt extract --parasitics`` and ``klt pex`` take their R and C coefficients
from the curated :class:`~klayout_tools.decks.ParasiticsDeck` tables, so a
process with no curated deck here could not be extracted with its own
numbers. This module loads a JSON file in their place, in one of two uses:

- **With ``--deck``**: the curated deck supplies devices and layers, and the
  file replaces its coefficients. The file must not carry ``layers``.
- **Without ``--deck``**: the file's ``layers`` block binds every role to a
  layer/datatype, and the loader builds the
  :class:`~klayout_tools.decks.ExtractionDeck` from it, so a process no
  curated deck describes extracts at all.

Nothing here computes parasitics: the file becomes an ordinary
``ParasiticsDeck`` (and, from ``layers``, an ``ExtractionDeck``), so the RC
passes are unchanged. The per-key JSON rules live in
:mod:`klayout_tools.parasitics_file_schema`; this module owns reading the
document, the ``parasitic_corner`` selection, the loaded object, the report
fields that identify the file by path and SHA-256, and the ``--check`` rows
that compare that hash. The file format is documented in
``docs/cli/extract.md``, "Parasitic coefficients from a file".
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from ._digest import sha256_file
from ._jsongz import READ_ERRORS, open_text
from ._report_verify import get_path, hash_check, resolve_committed_path
from .decks import (
    NOMINAL_CORNER,
    RESISTANCE_CORNERS,
    CutRC,
    ExtractionDeck,
    InvalidLabelLayerError,
    LayerRC,
    ParasiticsDeck,
    UnknownExtractionDeckError,
    get_extraction_deck,
)
from .env_provenance import repo_relative_path
from .extract_spef import ExtractError
from .parasitics_file_schema import (
    FILE_DECK_OPTIONS as FILE_DECK_OPTIONS,
)
from .parasitics_file_schema import (
    UNBOUND_LAYER as UNBOUND_LAYER,
)
from .parasitics_file_schema import ParasiticsFileError as ParasiticsFileError
from .parasitics_file_schema import (
    coefficient_deck,
    layer_deck,
    require_devices,
    resolve_layers,
)


@dataclass(frozen=True)
class ParasiticsFile:
    """One loaded coefficient file: its identity and the decks it builds."""

    path: str
    """The file's absolute path."""

    sha256: str
    """The file's bare SHA-256 hex digest."""

    parasitics: ParasiticsDeck
    """The coefficients, at the selected ``parasitic_corner``."""

    extraction_deck: ExtractionDeck | None
    """The deck ``layers`` built, or ``None`` when the file carries none."""

    @property
    def name(self) -> str:
        """The file's basename: how prose that names a deck refers to it."""
        return os.path.basename(self.path)

    def report_block(self, *, repo_root: str | None = None) -> dict[str, Any]:
        """The additive ``parasitics.coefficient_file`` report field."""
        return {
            "name": self.name,
            "path": repo_relative_path(self.path, repo_root=repo_root),
            "sha256": self.sha256,
        }

    def provenance_deck_block(
        self, deck_options: Mapping[str, str] | None = None
    ) -> dict[str, Any]:
        """The ``provenance.deck`` block of a deck-less run, where the file
        *is* the deck -- the runset engine's own shape for its runset: the
        basename, the hash, and ``released: None`` (a user file is neither
        released nor unreleased in the deck-history sense)."""
        block: dict[str, Any] = {
            "name": self.name,
            "content_hash": f"sha256:{self.sha256}",
            "released": None,
        }
        if deck_options:
            block["options"] = dict(deck_options)
        return block


# --------------------------------------------------------------------------- #
# Deck options and the corner
# --------------------------------------------------------------------------- #


def _check_deck_options(
    deck_options: Mapping[str, str] | None, deck: ExtractionDeck | None
) -> None:
    """Without ``--deck`` the only deck option the file defines is
    ``parasitic_corner``; with ``--deck`` the device flavours are the
    curated deck's own and every key is fine."""
    if deck is not None:
        return
    unknown = sorted(set(deck_options or {}) - set(FILE_DECK_OPTIONS))
    if unknown:
        raise ParasiticsFileError(
            "without --deck the file has no selectable option(s) named "
            f"{', '.join(map(repr, unknown))} "
            f"(available: {', '.join(FILE_DECK_OPTIONS)})"
        )


def _selected_corner(deck_options: Mapping[str, str] | None) -> str:
    corner = (deck_options or {}).get("parasitic_corner", NOMINAL_CORNER)
    if corner not in RESISTANCE_CORNERS:
        raise ParasiticsFileError(
            f"deck option 'parasitic_corner={corner}' is not one a parasitics "
            "coefficient file defines "
            f"(available: {', '.join(RESISTANCE_CORNERS)})"
        )
    return corner


def _at_corner(deck: ParasiticsDeck, corner: str) -> ParasiticsDeck:
    """The deck with every modelled role's nominal resistance rewritten as
    its ``corner`` value; a role publishing none for that corner is an
    error naming it. Capacitance has no corner axis in the file."""

    def unpublished(where: str, key: str) -> ParasiticsFileError:
        return ParasiticsFileError(
            f"parasitic_corner={corner} is selected but '{where}' publishes no {key}"
        )

    def conductor(where: str, rc: LayerRC) -> LayerRC:
        sheet = rc.sheet_res(corner)
        if sheet is None:
            raise unpublished(where, f"sheet_res_{corner}_ohm_sq")
        return replace(rc, sheet_res_ohm_sq=sheet)

    def cut(where: str, row: CutRC) -> CutRC:
        ohms = row.resistance(corner)
        if ohms is None:
            raise unpublished(where, f"{corner}_ohm")
        return replace(row, nominal_ohm=ohms)

    return replace(
        deck,
        diffusion=None
        if deck.diffusion is None
        else conductor("diffusion", deck.diffusion),
        poly=None if deck.poly is None else conductor("poly", deck.poly),
        metals=tuple(
            None if rc is None else conductor(f"metals[{index}]", rc)
            for index, rc in enumerate(deck.metals)
        ),
        cuts=tuple(cut(f"cuts[{index}]", row) for index, row in enumerate(deck.cuts)),
        poly_contact=(
            None
            if deck.poly_contact is None
            else cut("poly_contact", deck.poly_contact)
        ),
        diffusion_contacts=tuple(
            (role, cut(f"diffusion_contacts.{role}", row))
            for role, row in deck.diffusion_contacts
        ),
    )


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    document: dict[str, Any] = {}
    for key, value in pairs:
        if key in document:
            raise ParasiticsFileError(f"key {key!r} appears more than once")
        document[key] = value
    return document


def _read_document(path: str) -> Mapping[str, Any]:
    """The JSON object at ``path`` (gzip-transparent), duplicate keys
    refused -- a repeated key would otherwise silently keep its last value."""
    if not os.path.isfile(path):
        raise ParasiticsFileError(f"file not found: {path}")
    try:
        with open_text(path) as handle:
            document = json.load(handle, object_pairs_hook=_no_duplicate_keys)
    except READ_ERRORS as exc:
        raise ParasiticsFileError(f"could not read '{path}': {exc}") from exc
    except ValueError as exc:  # malformed JSON, or a duplicate key
        raise ParasiticsFileError(f"'{path}' is not valid JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise ParasiticsFileError(f"'{path}' must be a JSON object")
    return document


def load_parasitics_file(
    path: str,
    *,
    deck: ExtractionDeck | None,
    deck_options: Mapping[str, str] | None = None,
) -> ParasiticsFile:
    """Load and validate the coefficient file at ``path``.

    ``deck`` is the curated :class:`~klayout_tools.decks.ExtractionDeck` the
    run also names (``--deck``), whose metal stack the file's lists must
    match, or ``None`` for a deck-less run, where the file's ``layers`` block
    is required and becomes the extraction deck. ``deck_options`` is the
    caller's ``--deck-option`` mapping; only ``parasitic_corner`` reaches the
    coefficients. Raises :class:`ParasiticsFileError` for anything the file
    gets wrong.
    """
    document = _read_document(path)
    n_metals, layers = resolve_layers(document, deck)
    _check_deck_options(deck_options, deck)
    parasitics = _at_corner(
        coefficient_deck(document, n_metals), _selected_corner(deck_options)
    )
    extraction_deck = None
    if layers is not None:
        extraction_deck = layer_deck(layers)
        require_devices(parasitics, extraction_deck)
    digest = sha256_file(path)
    if digest is None:  # removed since it was read
        raise ParasiticsFileError(f"file not found: {path}")
    return ParasiticsFile(
        path=os.path.abspath(path),
        sha256=digest,
        parasitics=parasitics,
        extraction_deck=extraction_deck,
    )


def validate_parasitics_file_flags(
    parasitics_file: str | None,
    parasitics: bool,
    deck_name: str | None,
    substrate_spreading_net: str | None,
) -> None:
    """``--parasitics-file``'s own flag rules (issue #11236): it needs
    ``--parasitics`` unless it is also the run's deck (no ``--deck``), where
    the file's ``layers`` block is the only source of layers and the
    parasitic-free leg ``klt pex --device-only-leg`` runs uses it alone; and
    ``--substrate-spreading`` needs a curated deck, whose family name is what
    the stackup's substrate model is keyed on. Raises
    :class:`~klayout_tools.extract.ExtractError`; ``None`` flags are unset."""
    if parasitics_file is None:
        return
    if not parasitics and deck_name is not None:
        raise ExtractError("--parasitics-file requires --parasitics")
    if deck_name is None and substrate_spreading_net is not None:
        raise ExtractError(
            "--substrate-spreading requires --deck: the spreading estimate "
            "reads the curated stackup of a PDK family, which a parasitics "
            "coefficient file does not name"
        )


def resolve_parasitics_file(
    path: str | None,
    *,
    deck_name: str | None,
    deck_options: Mapping[str, str] | None,
    label_layers: Mapping[str, tuple[int, int] | None] | None,
) -> tuple[ParasiticsFile | None, ExtractionDeck | None]:
    """``(coefficient file, the deck its ``layers`` block built)`` for a
    ``--parasitics-file``, or ``(None, None)`` when none was given.

    With ``deck_name`` the curated deck's metal stack sizes the file's lists;
    without it the file's ``layers`` block becomes the extraction deck, with
    the ``--label-layer`` overrides applied exactly as a curated deck gets
    them. Every problem is an :class:`~klayout_tools.extract.ExtractError`
    carrying the path (an unknown deck keeps its own registry message).
    """
    if path is None:
        return None, None
    deck = None
    if deck_name is not None:
        try:
            deck = get_extraction_deck(deck_name)
        except UnknownExtractionDeckError as exc:
            raise ExtractError(str(exc), carried=(deck_name,)) from exc
    try:
        loaded = load_parasitics_file(path, deck=deck, deck_options=deck_options)
        built = loaded.extraction_deck
        if built is not None and label_layers:
            built = built.with_label_layers(label_layers, deck_name=loaded.name)
    except (ParasiticsFileError, InvalidLabelLayerError) as exc:
        raise ExtractError(
            f"--parasitics-file '{path}': {exc}", carried=(path,)
        ) from exc
    return loaded, built


def hash_checks(
    committed: Mapping[str, Any], *, report_path: str | None = None
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The ``--check`` rows for the coefficient file a committed
    ``klt extract`` report names: ``(deck row, file row)``, either ``None``
    when the report carries no ``parasitics.coefficient_file`` (so every
    older report's check is unchanged).

    The file row compares ``parasitics.coefficient_file.sha256`` with the
    file's current digest. The deck row is present only when the report has
    no ``deck`` (the file was the deck): it compares
    ``provenance.deck.content_hash`` with the same file, standing in for the
    curated-deck row the caller would otherwise build from a registry name
    no curated deck has.
    """
    block = committed.get("parasitics")
    record = block.get("coefficient_file") if isinstance(block, Mapping) else None
    if not isinstance(record, Mapping):
        return None, None
    path = resolve_committed_path(record.get("path"), report_path=report_path)
    digest = sha256_file(path) if path else None
    deck_row = (
        hash_check(
            "provenance.deck.content_hash",
            get_path(committed, ("provenance", "deck", "content_hash")),
            None if digest is None else f"sha256:{digest}",
        )
        if committed.get("deck") is None
        else None
    )
    return deck_row, hash_check(
        "parasitics.coefficient_file.sha256", record.get("sha256"), digest
    )
