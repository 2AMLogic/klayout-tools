"""Interconnect resistance at a requested temperature (issue #12122).

``--resistance-temperature-c`` with ``--resistance-tempco-file`` re-prices every
sheet and per-cut resistance of the run's
:class:`~klayout_tools.decks.ParasiticsDeck` -- curated, cornered or read from
``--parasitics-file`` -- by that role's own temperature coefficients, before
any geometry is evaluated::

    R(T) = R_ref * (1 + tc1_per_c * dT + tc2_per_c2 * dT^2),  dT = T - T_ref

The series sums, the resistance graph and the reduced terminal network are all
solved from the re-priced values, so a parallel path's current split follows the
temperature too. No capacitance and no device parameter changes, and at
``T = T_ref`` the factor is exactly 1.

**No coefficient is built in**: every value comes from the caller's file. A
modelled role the file does not name is held at its reference value, and the
report says so role by role. The file format is documented in
``docs/cli/extract.md``, "Parasitic resistance at a temperature".
"""

from __future__ import annotations

import math
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, NamedTuple

from . import env_provenance_repo
from ._digest import sha256_file
from ._jsonnum import is_finite_number
from ._report_verify import get_path, hash_check, resolve_committed_path
from .decks import CutRC, LayerRC, ParasiticsDeck
from .extract_spef import ExtractError
from .parasitics_file import _read_document
from .parasitics_file_path import selected_path_field
from .parasitics_file_schema import ParasiticsFileError

#: Both the requested and the reference temperature must lie in this range.
TEMPERATURE_RANGE_C = (-55.0, 200.0)

#: The additive ``parasitics.*`` / ``extraction.*`` report key.
REPORT_KEY = "resistance_temperature"

_EQUATION = (
    "R = reference_resistance * (1 + tc1_per_c*dT + tc2_per_c2*dT^2), "
    "dT = applied_temperature_c - reference_temperature_c"
)
_ROOT_KEYS = ("reference_temperature_c", "roles")
_ENTRY_KEYS = ("tc1_per_c", "tc2_per_c2")
_FLAGS = "--resistance-temperature-c and --resistance-tempco-file"


class ResistanceTemperature(NamedTuple):
    """The caller's request, the ``resistance_temperature`` argument of
    ``run_extract`` and ``run_pex``. Both halves are required."""

    coefficients_file: str | None
    temperature_c: float | None


def resistance_temperature_from_flags(
    temperature_c: float | None, coefficients_file: str | None
) -> ResistanceTemperature | None:
    """``None`` when neither flag was given; otherwise the request, whose
    missing half :func:`apply_resistance_temperature` refuses."""
    if temperature_c is None and coefficients_file is None:
        return None
    return ResistanceTemperature(coefficients_file, temperature_c)


@dataclass(frozen=True)
class AppliedTemperature:
    """What one run's re-pricing did: the report block minus the file path,
    whose scope depends on the layout's repository."""

    path: str
    block: dict[str, Any]

    def report_block(self, repo_root: str | None) -> dict[str, Any]:
        """The ``resistance_temperature`` report field."""
        record = {
            **self.block["coefficient_file"],
            "path": selected_path_field(self.path, repo_root),
        }
        return {**self.block, "coefficient_file": record}

    def attach(
        self,
        parasitics_report: dict[str, Any] | None,
        layout_path: str,
        warnings: list[str],
    ) -> None:
        """Add ``parasitics.resistance_temperature`` and warn about every
        role held at its reference value."""
        assert parasitics_report is not None  # the request requires parasitics
        repo_root = env_provenance_repo.checkout_root_for(layout_path)
        parasitics_report[REPORT_KEY] = self.report_block(repo_root)
        warnings.extend(temperature_warnings(self.block))


def temperature_warnings(block: Mapping[str, Any] | None) -> list[str]:
    """The run-level warning shared by extract and PEX, including merged runs."""
    if not block or not (held := block["held_at_reference"]):
        return []
    return [
        "resistance temperature: no coefficient for "
        f"{', '.join(held)}; held at the reference-temperature resistance"
    ]


def _temperature(where: str, value: Any) -> float:
    low, high = TEMPERATURE_RANGE_C
    if not is_finite_number(value) or not low <= float(value) <= high:
        raise ExtractError(
            f"{where} must be a temperature from {low:g} to {high:g} degrees C "
            f"(got {value!r})"
        )
    return float(value)


def _coefficient(where: str, value: Any) -> float:
    if not is_finite_number(value):
        raise ParasiticsFileError(f"{where} must be a finite number (got {value!r})")
    return float(value)


def _keys(where: str, value: Any, allowed: tuple[str, ...]) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise ParasiticsFileError(f"{where} must be a JSON object (got {value!r})")
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        raise ParasiticsFileError(
            f"{where} has unknown key(s) {', '.join(map(repr, unknown))} "
            f"(allowed: {', '.join(allowed)})"
        )
    return value


def _read_coefficients(
    path: str,
) -> tuple[float, dict[str, tuple[float, float]], str]:
    """``(reference temperature, {role: (tc1, tc2)}, SHA-256)``."""
    document, digest = _read_document(path)
    _keys("the file", document, _ROOT_KEYS)
    missing = [key for key in _ROOT_KEYS if key not in document]
    if missing:
        raise ParasiticsFileError(
            f"the file is missing key(s) {', '.join(map(repr, missing))}"
        )
    reference = _temperature(
        "reference_temperature_c", document["reference_temperature_c"]
    )
    roles = document["roles"]
    if not isinstance(roles, dict) or not roles:
        raise ParasiticsFileError(f"roles must be a non-empty object (got {roles!r})")
    coefficients = {}
    for role, value in roles.items():
        where = f"roles.{role}"
        entry = _keys(where, value, _ENTRY_KEYS)
        if "tc1_per_c" not in entry:
            raise ParasiticsFileError(f"{where} is missing key 'tc1_per_c'")
        coefficients[role] = (
            _coefficient(f"{where}.tc1_per_c", entry["tc1_per_c"]),
            _coefficient(f"{where}.tc2_per_c2", entry.get("tc2_per_c2", 0.0)),
        )
    return reference, coefficients, digest


#: ``(role, PDK cut name or None, unit, reference resistance) -> resistance``
_Price = Callable[[str, str | None, str, float], float]


def _reprice(deck: ParasiticsDeck, price: _Price) -> ParasiticsDeck:
    """``deck`` with every modelled resistance replaced by ``price``'s answer,
    under the role names the coefficient file uses (the key paths of a
    ``--parasitics-file``)."""

    def conductor(role: str, rc: LayerRC | None) -> LayerRC | None:
        if rc is None:
            return None
        ohms = price(role, None, "ohm/sq", rc.sheet_res_ohm_sq)
        return replace(rc, sheet_res_ohm_sq=ohms)

    def cut(role: str, row: CutRC) -> CutRC:
        return replace(row, nominal_ohm=price(role, row.name, "ohm", row.nominal_ohm))

    return replace(
        deck,
        diffusion=conductor("diffusion", deck.diffusion),
        poly=conductor("poly", deck.poly),
        metals=tuple(conductor(f"metals[{i}]", rc) for i, rc in enumerate(deck.metals)),
        sub_metals=tuple(
            conductor(f"sub_metals[{i}]", rc) for i, rc in enumerate(deck.sub_metals)
        ),
        cuts=tuple(cut(f"cuts[{row.lower_metal_index}]", row) for row in deck.cuts),
        poly_contact=(
            None
            if deck.poly_contact is None
            else cut("poly_contact", deck.poly_contact)
        ),
        diffusion_contacts=tuple(
            (name, cut(f"diffusion_contacts.{name}", row))
            for name, row in deck.diffusion_contacts
        ),
    )


def _evaluate(
    deck: ParasiticsDeck,
    coefficients: Mapping[str, tuple[float, float]],
    delta_c: float,
) -> tuple[ParasiticsDeck, list[dict[str, Any]]]:
    """The re-priced deck and one report row per modelled role."""
    rows: list[dict[str, Any]] = []

    def price(role: str, cut_name: str | None, unit: str, reference: float) -> float:
        pair = coefficients.get(role)
        tc1, tc2 = pair or (0.0, 0.0)
        factor = 1.0 + tc1 * delta_c + tc2 * delta_c * delta_c
        resistance = reference * factor
        if factor <= 0.0 or not math.isfinite(resistance):
            raise ParasiticsFileError(
                f"roles.{role} gives a nonphysical resistance: its scale factor "
                f"is {factor:g} at dT = {delta_c:g} degrees C, and it must be "
                "positive and finite. Check the coefficients' units (per degree "
                "C) or the range they were fitted over"
            )
        rows.append(
            {
                "role": role,
                "cut_name": cut_name,
                "unit": unit,
                "reference_resistance": reference,
                "resistance": resistance,
                "tc1_per_c": None if pair is None else tc1,
                "tc2_per_c2": None if pair is None else tc2,
                "treatment": "held_at_reference" if pair is None else "coefficient",
            }
        )
        return resistance

    priced = _reprice(deck, price)
    modelled = [row["role"] for row in rows]
    unknown = sorted(set(coefficients) - set(modelled))
    if unknown:
        raise ParasiticsFileError(
            f"roles names {', '.join(map(repr, unknown))}, which this parasitics "
            f"table does not model (available: {', '.join(modelled)})"
        )
    return priced, rows


def apply_resistance_temperature(
    deck: ParasiticsDeck | None,
    request: ResistanceTemperature | None,
    *,
    r_cut_ohm: float | None = None,
) -> tuple[ParasiticsDeck | None, AppliedTemperature | None]:
    """``deck`` at the requested temperature, and what was done to it.

    Without a ``request`` this is ``(deck, None)``, the deck untouched.
    ``deck`` is ``None`` for a run without parasitics, which a request cannot
    accompany. ``r_cut_ohm`` is ``--resistance-graph-r-cut``, refused because it
    replaces the very per-cut values the coefficients apply to.
    """
    if request is None:
        return deck, None
    source, temperature = request
    if source is None or temperature is None:
        raise ExtractError(f"{_FLAGS} must be given together")
    if deck is None:
        raise ExtractError(f"{_FLAGS} require --parasitics")
    if r_cut_ohm is not None:
        raise ExtractError(
            "--resistance-graph-r-cut cannot be combined with "
            "--resistance-temperature-c: it replaces every cut with one value "
            "that no role's coefficient applies to"
        )
    applied = _temperature("--resistance-temperature-c", temperature)
    path = os.path.join(os.getcwd(), source)
    try:
        reference, coefficients, digest = _read_coefficients(path)
        priced, rows = _evaluate(deck, coefficients, applied - reference)
    except (ParasiticsFileError, ExtractError) as exc:
        raise ExtractError(
            f"--resistance-tempco-file '{path}': {exc}", carried=(path,)
        ) from exc
    block = {
        "reference_temperature_c": reference,
        "applied_temperature_c": applied,
        "equation": _EQUATION,
        "coefficient_file": {"name": os.path.basename(path), "sha256": digest},
        "roles": rows,
        "held_at_reference": [
            row["role"] for row in rows if row["treatment"] == "held_at_reference"
        ],
    }
    return priced, AppliedTemperature(path, block)


def preflight_temperature(
    deck: ParasiticsDeck, options: Any, file_out: dict[str, Any] | None
) -> None:
    """``klt pex --dry-run``'s half of :func:`apply_resistance_temperature`:
    the same refusals from the run's ``PexExtractOptions``, with what a real
    run would apply handed back in ``file_out``."""
    applied = apply_resistance_temperature(
        deck,
        options.resistance_temperature,
        r_cut_ohm=options.resistance_graph_r_cut_ohm,
    )[1]
    if file_out is not None and applied is not None:
        file_out[REPORT_KEY] = applied


def netlist_temperature_note(parasitics_report: Any, lead: str) -> str:
    """``lead`` plus the netlist header's statement of the temperature, or
    ``""`` for a run without the feature. The resistor cards carry no
    ``tc1``/``tc2``, so they hold at this one temperature only."""
    block = (parasitics_report or {}).get(REPORT_KEY)
    if not block:
        return ""
    record = block["coefficient_file"]
    name = "".join(c if c.isprintable() else "?" for c in record["name"])
    return (
        f"{lead}resistance evaluated at "
        f"{block['applied_temperature_c']:g} C (reference "
        f"{block['reference_temperature_c']:g} C) with {name} "
        f"(sha256 {record['sha256']})"
    )


def temperature_hash_rows(
    report: Mapping[str, Any], report_path: str
) -> list[dict[str, Any]]:
    """The ``klt extract --check`` row for the coefficient file ``report``
    names, or none for a report of a run without the feature."""
    block = get_path(report, ("parasitics", REPORT_KEY))
    if block is None:
        return []
    record = block.get("coefficient_file") if isinstance(block, Mapping) else None
    record = record if isinstance(record, Mapping) else {}
    path = resolve_committed_path(record.get("path"), report_path=report_path)
    try:
        digest = sha256_file(path) if path else None
    except OSError:  # missing or unreadable: `unverifiable`, not a traceback
        digest = None
    field = f"parasitics.{REPORT_KEY}.coefficient_file.sha256"
    return [hash_check(field, record.get("sha256"), digest)]


def replay_temperature(
    committed: Mapping[str, Any], report_path: str
) -> dict[str, Any]:
    """The ``run_extract`` arguments a ``--check --rerun`` replays, or ``{}``
    for a report without the feature. The feature needs ``--parasitics``, so
    that flag is replayed with it."""
    block = get_path(committed, ("parasitics", REPORT_KEY))
    if not isinstance(block, Mapping):
        return {}
    path = resolve_committed_path(
        get_path(block, ("coefficient_file", "path")), report_path=report_path
    )
    if not path:
        raise ExtractError(
            f"committed report's 'parasitics.{REPORT_KEY}' names no coefficient "
            f"file to rerun: {report_path}"
        )
    request = ResistanceTemperature(path, block.get("applied_temperature_c"))
    return {"parasitics": True, "resistance_temperature": request}
