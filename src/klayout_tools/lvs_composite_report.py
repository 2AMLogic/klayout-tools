"""What a ``klt lvs`` report records about a composite reference (issue
#11156), and how ``--check``/``--rerun`` read it back.

Two blocks, both absent for a single-form reference:

* ``reference_conversion`` -- the request fields that rebuild the reference
  (``gate_level_verilog`` and the library that resolved it, beside the SPICE
  side's own form and settings), which ``--rerun`` replays;
* ``environment.reference_verilog`` -- each Verilog file's digest and the port
  order its modules bound by, which ``--check`` re-hashes. The SPICE netlist
  keeps ``environment.reference_sha256``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import env_provenance
from ._report_verify_hints import input_hash_check
from .lvs_composite_reference import FIELD
from .lvs_netgen_sources import portable_pin_order_files, portable_pin_order_path

#: The ``environment`` key holding the Verilog file records.
ENVIRONMENT_KEY = "reference_verilog"
_LIBRARY_KEYS = ("library", "pdk", "pdk_root")
_SPICE_KEYS = ("deck", "device_map", "device_bulk", "source_cards", "ideal_passives")


def conversion_echo(
    echo: dict[str, Any],
    reference_spec: dict[str, Any],
    files: list[str],
    pin_order_files: list[str],
    *,
    pdk_root: str | None = None,
    repo_root: str | None = None,
) -> dict[str, Any]:
    """``echo`` (``_reference_conversion_echo``'s result for the SPICE side)
    with the Verilog inputs added, paths in the report's committable
    spelling."""
    conversion = dict(
        echo.get("reference_conversion")
        or {"form": reference_spec.get("form", "plain-element")}
    )
    conversion[FIELD] = portable_pin_order_files(files, pdk_root, repo_root)
    conversion.update({key: reference_spec.get(key) for key in _LIBRARY_KEYS})
    conversion["pin_order_files"] = (
        portable_pin_order_files(pin_order_files, pdk_root, repo_root)
        if pin_order_files
        else None
    )
    return {"reference_conversion": conversion}


def report_conversion_echo(
    preparation: Any,
    echo: dict[str, Any],
    reference_spec: dict[str, Any],
    pdk_root: str | None,
    repo_root: str | None,
) -> dict[str, Any]:
    """:func:`conversion_echo` for a composite run; ``echo`` unchanged for any
    other."""
    composite = preparation.composite if preparation is not None else None
    if composite is None:
        return echo
    return conversion_echo(
        echo,
        reference_spec,
        composite.verilog_files,
        preparation.pin_order_files,
        pdk_root=pdk_root,
        repo_root=repo_root,
    )


def environment_block(preparation: Any, repo_root: str | None) -> dict[str, Any]:
    """``{"reference_verilog": [...]}`` for a composite run, else ``{}``."""
    composite = preparation.composite if preparation is not None else None
    if composite is None:
        return {}
    return {
        ENVIRONMENT_KEY: [
            {
                "path": portable_pin_order_path(source["path"], None, repo_root),
                "sha256": source["sha256"],
                "modules": source["modules"],
            }
            for source in composite.sources
        ]
    }


def conversion_replay(echoed: dict[str, Any]) -> dict[str, Any]:
    """The ``request.reference`` keys a composite ``reference_conversion``
    echo rebuilds."""
    spec: dict[str, Any] = {
        "form": echoed.get("form", "plain-element"),
        FIELD: list(echoed[FIELD]),
    }
    for key in (*_LIBRARY_KEYS, *_SPICE_KEYS, "pin_order_files"):
        if echoed.get(key) is not None:
            spec[key] = echoed[key]
    return spec


def staged_composite_problems(
    report: Mapping[str, Any],
    pinned: Mapping[str, Any],
    staged: Mapping[str, str],
) -> list[str]:
    """``--backend batch``: what a collected report's composite records say
    that the uploaded bytes do not. Nothing for any other request."""
    verilog = pinned.get("verilog")
    if not verilog:
        return []
    environment = report.get("environment")
    environment = environment if isinstance(environment, dict) else {}
    records = environment.get(ENVIRONMENT_KEY)
    records = records if isinstance(records, list) else []
    recorded = [r.get("sha256") if isinstance(r, dict) else None for r in records]
    problems = []
    if recorded != [staged[rel] for rel in verilog]:
        problems.append(
            f"environment.{ENVIRONMENT_KEY} does not record the digests of the "
            f"staged {', '.join(verilog)}"
        )
    closure = environment.get("reference_netlist_closure")
    if closure is not None and not (
        isinstance(closure, list)
        and [c.get("sha256") for c in closure if isinstance(c, dict)]
        == [staged[pinned["reference"]]]
    ):
        problems.append(
            "environment.reference_netlist_closure is not the staged "
            f"{pinned['reference']} alone"
        )
    return problems


def bind_composite_to_caller(
    bound: dict[str, Any], reference: str, repo_root: str | None
) -> None:
    """``--backend batch``: rewrite, in ``bound``, the composite report's
    runner-side paths to the caller's checkout, as a local run writes them."""
    conversion = bound.get("reference_conversion")
    if not (isinstance(conversion, dict) and FIELD in conversion):
        return
    bound["reference_conversion"] = {
        **conversion,
        FIELD: portable_pin_order_files(conversion[FIELD], None, repo_root),
    }
    environment = dict(bound["environment"])
    environment[ENVIRONMENT_KEY] = [
        {**r, "path": portable_pin_order_path(r.get("path"), None, repo_root)}
        for r in environment[ENVIRONMENT_KEY]
    ]
    closure = environment.get("reference_netlist_closure")
    if closure:  # One entry, the netlist itself (`staged_composite_problems`).
        entry = env_provenance.repo_relative_path(reference, repo_root=repo_root)
        environment["reference_netlist_closure"] = [{**closure[0], **entry}]
    bound["environment"] = environment


def verilog_checks(
    environment: dict[str, Any], report_path: str
) -> list[dict[str, Any]]:
    """``klt lvs --check``: one digest check per recorded Verilog file."""
    checks = []
    for index, entry in enumerate(environment.get(ENVIRONMENT_KEY) or []):
        entry = entry if isinstance(entry, dict) else {}
        checks.append(
            input_hash_check(
                f"environment.{ENVIRONMENT_KEY}[{index}].sha256",
                entry.get("sha256"),
                entry.get("path"),
                report_path,
                override_hint=None,
                include_repo_root=True,
            )
        )
    return checks
