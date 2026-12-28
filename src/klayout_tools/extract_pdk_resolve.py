"""``klt extract`` PDK / model-binding resolution (issue #5196).

Moved verbatim out of ``run_extract``: the FinFET option refusal, the
``--device-models`` precondition, the ``--pdk``/``--pdk-root`` lookup and the
per-deck device-model binding resolution, in their original order with their
original messages and error types.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .decks import (
    InvalidDeckOptionError,
    UnknownExtractionDeckError,
    get_extraction_deck,
)
from .extract_preflight import extraction_deck_error
from .extract_spef import ExtractError
from .pdk import PdkNotFoundError, find_pdk, normalize_root
from .pdk_models import DeviceBinding, ModelBindingError, resolve_device_bindings
from .pdk_resistor_models import primitive_resistor_bindings


def resolve_pdk_and_model_bindings(
    *,
    deck_name: Any,
    deck_options: Any,
    pdk_variant: Any,
    pdk_root: Any,
    device_models: Any,
) -> tuple[dict[str, Any] | None, dict[str, DeviceBinding] | None]:
    """Return ``(pdk_info, model_bindings)``; both ``None`` when no PDK resolves."""

    # Issue #2761: a FinFET deck has no `--pdk` subcircuit binding; name that
    # before the PDK lookup below reports a less precise error. No-op for
    # other decks.
    from .extract_finfet import refuse_run_options

    refuse_run_options(deck_name, pdk_variant=pdk_variant, pdk_root=pdk_root)
    _require_deck_for_pdk(deck_name, pdk_variant, pdk_root)
    pdk_info: dict[str, Any] | None = None
    # Populated only when a PDK resolves: `{<deck's device class name>:
    # DeviceBinding}` for every device class this deck extracts that has a
    # curated binding (MOS + resistor + capacitor on both decks, plus sky130's
    # bipolar; gf180mcu's bipolar is a documented carve-out and stays absent --
    # see `klayout_tools.pdk_models`) and, since issue #10380, sky130's
    # `res_generic_m1`..`m5` as `resistor_model` bindings onto the bare
    # `.model` the PDK names for each (`pdk_resistor_models`). Drives the
    # model-binding writer below -- see the module docstring's
    # "--pdk-triggered model binding" note.
    model_bindings: dict[str, DeviceBinding] | None = None
    _require_pdk_for_device_models(device_models, pdk_variant, pdk_root)
    if pdk_variant is not None or pdk_root is not None:
        try:
            pdk_info = find_pdk(variant=pdk_variant, root=pdk_root)
        except PdkNotFoundError as exc:
            roots = () if pdk_root is None else (normalize_root(pdk_root),)
            carried = tuple(value for value in (pdk_variant, *roots) if value)
            raise ExtractError(str(exc), carried=carried) from exc

        # No `label_layers` (issue #2656) here on purpose: a label-layer
        # override redirects which GDS purpose net/pin *names* are read from
        # and cannot change which device classes this deck recognises, which
        # is the only thing `resolve_device_bindings` reads off the deck.
        try:
            deck_for_models = get_extraction_deck(deck_name, deck_options)
        except (UnknownExtractionDeckError, InvalidDeckOptionError) as exc:
            raise extraction_deck_error(exc, deck_name) from exc
        try:
            model_bindings = resolve_device_bindings(
                deck_name,
                pdk_info["variant"],
                deck_for_models,
                device_models=device_models,
            )
        except ModelBindingError as exc:
            raise ExtractError(str(exc)) from exc
        # Issue #10380: the classes the PDK ships as a bare `.model` keep
        # their `R` card under that model's name.
        model_bindings.update(
            primitive_resistor_bindings(deck_name, pdk_info["variant"])
        )
    return pdk_info, model_bindings


def _require_deck_for_pdk(
    deck_name: Any, pdk_variant: str | None, pdk_root: str | None
) -> None:
    """Issue #11236: a run with no curated deck (a ``--parasitics-file``
    without ``--deck``) can bind no PDK device models -- the binding table is
    keyed by deck family, so ``--pdk``/``--pdk-root`` is refused by name."""
    if deck_name is None and (pdk_variant is not None or pdk_root is not None):
        raise ExtractError(
            "--pdk/--pdk-root requires --deck: PDK device models bind to a "
            "curated deck, and a parasitics coefficient file names none"
        )


def _require_pdk_for_device_models(
    device_models: Mapping[str, str] | None,
    pdk_variant: str | None,
    pdk_root: str | None,
) -> None:
    """``--device-model`` names a PDK subcircuit, so it needs a PDK (issue #4234)."""
    if device_models and pdk_variant is None and pdk_root is None:
        raise ExtractError("--device-model requires --pdk or --pdk-root")
