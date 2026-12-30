"""Rebuild LVS reference conversion settings and resolve portable inputs for a rerun."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from ._report_verify import get_path, resolve_committed_path
from .lvs_base import LvsError
from .lvs_composite_report import conversion_replay
from .lvs_portable import explicit_pdk_root, portable_lvs_replay
from .pdk import PdkNotFoundError, find_pdk
from .pdk_root_token import expand_pdk_root_token, is_pdk_root_token


def _replay_gate_level_conversion(echoed: dict[str, Any]) -> dict[str, Any]:
    """The ``request.reference`` keys that rebuild a ``gate-level-verilog``
    report's ``reference_conversion`` echo (issue #4353)."""
    spec: dict[str, Any] = {"form": "gate-level-verilog"}
    for key in ("library", "pdk", "pdk_root"):
        if echoed.get(key) is not None:
            spec[key] = echoed[key]
    if isinstance(echoed.get("pin_order_files"), list):
        spec["pin_order_files"] = list(echoed["pin_order_files"])
    return spec


def _reference_conversion_replay(committed: dict[str, Any]) -> dict[str, Any]:
    """The ``request.reference`` keys that rebuild a committed report's
    ``reference_conversion`` echo (issues #2673, #4353); ``{}`` for a report
    without one (any other form, and any committed before the echo existed
    -- those stay best-effort, as documented).

    Issue #9183: the echoed ``source_cards`` policy is replayed too. Issue
    #9362: so is ``device_bulk``. SG13G2 bindings replay on both SPICE forms."""
    echoed = committed.get("reference_conversion")
    if not isinstance(echoed, dict):
        return {}
    if "gate_level_verilog" in echoed:  # Issue #11156: composite reference.
        return conversion_replay(echoed)
    device_bulk = echoed.get("device_bulk")
    spec: dict[str, Any]
    if echoed.get("form") == "gate-level-verilog":
        spec = _replay_gate_level_conversion(echoed)
    else:
        spice_options = {
            key: dict(echoed[key])
            for key in ("source_cards", "ideal_passives")
            if isinstance(echoed.get(key), dict)
        }
        deck = echoed.get("deck")
        if echoed.get("form") == "subckt-call":
            spec = {"form": "subckt-call"}
            if isinstance(echoed.get("device_map"), dict):
                spec["device_map"] = dict(echoed["device_map"])
        elif echoed.get("form") == "plain-element" and (
            deck is not None or spice_options or isinstance(device_bulk, dict)
        ):
            spec = {"form": "plain-element"}
        else:
            return {}
        if deck is not None:
            spec["deck"] = deck
        spec.update(spice_options)
    if isinstance(device_bulk, dict):
        spec["device_bulk"] = dict(device_bulk)
    return spec


def _resolve_conversion_path(
    path: Any, field: str, report_path: str, pdk_root: str | None
) -> Any:
    if is_pdk_root_token(path) and pdk_root is not None:
        return expand_pdk_root_token(path, pdk_root)
    if isinstance(path, dict):
        resolved = resolve_committed_path(path, report_path=report_path)
        if resolved is None:
            raise LvsError(
                f"cannot resolve committed reference_conversion.{field}: {path}"
            )
        return resolved
    return path


def rerun_with_conversion_paths(
    request: dict[str, Any],
    committed: dict[str, Any],
    report_path: str,
    run: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """Resolve portable gate-level conversion inputs and compare in the
    report's path convention, anchored to the repository that holds the
    report: the same walk, given the same artifacts directory, as the original
    run's (issue #9514). The reconstructed request is private to this rerun."""
    ref = request["reference"]
    root = ref.get("pdk_root")
    inputs = {k: ref.get(k, []) for k in ("pin_order_files", "gate_level_verilog")}
    paths = [root, *(path for files in inputs.values() for path in files)]
    verilog = ref.get("form") == "gate-level-verilog" or inputs["gate_level_verilog"]
    if not verilog or not any(
        isinstance(path, dict) or is_pdk_root_token(path) for path in paths
    ):
        return run(request)
    pdk_root = None
    variant = ref.get("pdk")
    if any(is_pdk_root_token(path) for path in paths):
        resolved_variant = variant or get_path(committed, ("provenance", "pdk", "name"))
        try:
            install = find_pdk(variant=resolved_variant, root=explicit_pdk_root(root))
            pdk_root = install["root"]
            ref["pdk"] = install["variant"]
        except PdkNotFoundError as exc:
            raise LvsError(str(exc)) from exc
    if root is not None:
        ref["pdk_root"] = _resolve_conversion_path(
            root, "pdk_root", report_path, pdk_root
        )
    for key, files in inputs.items():
        if files:
            ref[key] = [
                _resolve_conversion_path(path, f"{key}[{i}]", report_path, pdk_root)
                for i, path in enumerate(files)
            ]
    fresh = run(request)
    if pdk_root is not None and variant is None:
        # Keep the original request echo. The selected library variant is
        # independently recorded and compared in provenance.pdk.name.
        fresh["reference_conversion"]["pdk"] = variant
    return portable_lvs_replay(
        fresh,
        committed,
        request_dir=os.path.dirname(os.path.abspath(report_path)),
        pdk_root=pdk_root,
    )
