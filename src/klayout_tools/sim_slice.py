"""Run one contiguous slice of a ``klt sim`` request's units (issue #12425).

An external scheduler with a per-job time limit runs one part of a request per
job and combines the saved reports afterwards. ``--hosts N`` cannot do that: it
schedules all N parts inside one invocation. Splitting the *request* instead
restarts every corner's Monte Carlo samples at ``/mc0`` and changes
``environment.request_identity``.

A slice is selected on the command line, never in the request, so the request
-- and with it the identity, the expansion and every sample's seeds -- is the
unsplit one. The selection is applied to the expanded unit list (corners x
Monte Carlo samples), after every seed is derived:

* ``--shard INDEX/COUNT`` -- shard ``INDEX`` (zero-based) of the balanced
  ``COUNT``-way partition ``--hosts COUNT`` uses;
* ``--units START:COUNT`` -- ``COUNT`` units from zero-based ``START``.

Both resolve to one ``(offset, count)`` run of the unit list. The report
records it as ``environment.slice`` together with ``expansion_sha256``, the
digest of the *whole* expansion: two requests can share a ``request_identity``
(which leaves the corner grid out) and still expand to different units, and
that digest is what tells their slices apart. ``slice.grading`` records the
policy its rows were graded under, which the request identity leaves out too.
:mod:`klayout_tools.sim_slice_merge` recombines the saved slices.

A light leaf: nothing here imports ``sim.py``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from . import sim_derive, sim_provenance, sim_staging, sim_subckt_override
from ._digest import canonical_json_sha256
from ._jsonnum import is_int
from .sim_corner_point import CornerPoint
from .sim_corners import _corner_points_to_wire
from .sim_echo_checks import OFFHOST_BACKENDS
from .sim_errors import SimError
from .sim_validate import _validate_fail_on_diagnostic

#: The ``environment`` key a slice run records its selection under.
ENVIRONMENT_KEY = "slice"

#: The request field whose report block reduces every unit of the request.
_SENSITIVITY_FIELD = "mismatch_sensitivity"


def expansion_sha256(points: Sequence[CornerPoint]) -> str:
    """Digest of everything the expansion settles about each unit, in order.

    A corner id is a label: it does not spell a named bundle's sections, which
    rail a lone supply value drives, or the initial state a rule selected. This
    digests the fleet wire form of each point instead, which carries every
    field a unit's deck is written from and section libraries as the request
    declares them, so it is the same on every host. It is not
    :func:`~klayout_tools.sim_batch_complete_identity.units_sha256`, whose
    ids-and-seeds recipe saved batch records are matched on.
    """
    blob = json.dumps(_corner_points_to_wire(list(points)), sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def grading_policy(resolved: Any) -> dict[str, Any]:
    """What decides a row's verdict and ``request_identity`` does not cover.

    ``measurements[].on_unreached`` is left out of the identity so that ``klt
    sim-reassess`` can change it, and ``--fail-on-diagnostic`` never enters the
    request. Only an ``on_unreached`` other than the default is listed.
    """
    return {
        "fail_on_diagnostic": sorted(resolved.fail_on_diagnostic_codes),
        "on_unreached": {
            spec["name"]: spec["on_unreached"]
            for spec in resolved.measurements_spec
            if spec.get("on_unreached", "error") != "error"
        },
    }


def _closure_digest(resolved: Any, path: str) -> str:
    """Hash the local include tree in resolution order, without host paths.

    A runner-resolved directive can itself include other files. Use the
    checkpoint walk with the deck's PDK pin. Its unresolved nonce prevents
    reuse on resume, but cannot serve as evidence for merging a slice.
    """
    from .sim_checkpoint import netlist_closure_key

    pin = sim_provenance.deck_pdk_root(resolved.provenance_pdk, resolved.engine)
    closure = netlist_closure_key(resolved.request, path, local=True, pdk_root=pin)
    for entry in closure:
        if "unresolved" in entry:
            raise SimError(
                f"cannot verify local includes of '{path}' for slicing: "
                f"{entry['unresolved']}"
            )
    return canonical_json_sha256(closure)


def replacement_identities(resolved: Any) -> dict[str, str]:
    """The normalised identity of each ``netlist_overrides`` replacement, its
    own includes too: the report's ``netlist_identity`` is the original
    netlist's. If the runner resolves an include, use the local closure
    digest alongside the already recorded replacement file digest."""
    spec = resolved.request.get("netlist_overrides")
    if spec is None:
        return {}
    identities = {}
    for item in sim_subckt_override.parse_spec(spec, resolved.request_dir):
        identity, _ = sim_staging.netlist_identity(resolved.request, item.replacement)
        identities[item.name.lower()] = identity or _closure_digest(
            resolved, item.replacement
        )
    return identities


def describe(resolved: Any, points: Sequence[CornerPoint]) -> dict[str, Any]:
    """The part of a slice record that is the same in every slice of a request
    and that the merge works out again from the request."""
    replacements = replacement_identities(resolved)
    return {
        "total": len(points),
        "expansion_sha256": expansion_sha256(points),
        "netlist_closure_sha256": _closure_digest(resolved, resolved.netlist_path),
        "grading": grading_policy(resolved),
        **({"replacement_identities": replacements} if replacements else {}),
    }


def ambient_init(block: dict[str, Any] | None) -> str | None:
    """The digest of the ``~/.spiceinit`` behind an ``environment.ngspice_init``
    block, ``None`` for a run that read none.

    A run-directory ``.spiceinit`` replaces that file, so these are the only
    init settings that are neither the request's nor klt's own thread pin.
    """
    if not block or block.get("source") != "home":
        return None
    return block.get("sha256")


def checkpoint_key(
    resolved: Any,
    entry: dict[str, Any],
    param_env: dict[str, Any],
    launch: Any,
) -> dict[str, Any]:
    """What a slice's ``--resume`` checkpoint is matched on besides the run
    fingerprint; empty for an unsliced run, whose key stays as it was.

    The report stamps every row with this invocation's request, so a row may
    only be reused from the same one. The fingerprint alone matches on corner
    ids, which spell neither a bundle's sections nor a rail, and covers no
    diagnostic policy, retry option or parameter file, nor a file that a model
    library includes or the home init file. ``launch`` is the slice's
    :class:`klayout_tools.sim_slice_launch.Launch`, which observed those two.
    """
    block = entry.get(ENVIRONMENT_KEY)
    if block is None:
        return {}
    shard = ("shard_index", "shard_count")  # another spelling of the same range
    return {
        **{key: value for key, value in block.items() if key not in shard},
        "request_identity": resolved.request_identity,
        "param_file_sha256": param_env.get("models_param_file_sha256"),
        "ambient_init": launch.ambient_init,
        "model_library_closure": launch.closure,
    }


class SliceUsageError(SimError):
    """A ``--shard``/``--units`` value that is not a selection at all."""


@dataclass(frozen=True)
class UnitSlice:
    """One selection: ``shard`` is ``(index, count)``, ``units`` is
    ``(start, count)``. Exactly one is set."""

    shard: tuple[int, int] | None = None
    units: tuple[int, int] | None = None

    def __post_init__(self) -> None:
        if (self.shard is None) == (self.units is None):
            raise SliceUsageError(
                "a unit slice is either a shard (--shard INDEX/COUNT) or a "
                "range (--units START:COUNT), not both"
            )
        pair = self.shard if self.shard is not None else self.units
        assert pair is not None
        first, count = pair
        if not (is_int(first) and is_int(count)) or first < 0 or count < 1:
            raise SliceUsageError(
                f"{self.spelling()} is not a unit slice: the index or start "
                "must be an integer >= 0 and the count an integer >= 1"
            )
        if self.shard is not None and first >= count:
            raise SliceUsageError(
                f"{self.spelling()} names no shard: INDEX is zero-based, so it "
                f"runs from 0 to {count - 1}"
            )

    def spelling(self) -> str:
        """The flag that selects this slice, as the user wrote it."""
        if self.shard is not None:
            return f"--shard {self.shard[0]}/{self.shard[1]}"
        assert self.units is not None
        return f"--units {self.units[0]}:{self.units[1]}"

    def bounds(self, total: int) -> tuple[int, int]:
        """``(offset, count)`` of this slice in a list of ``total`` units.

        A shard is the run :func:`klayout_tools.sim_remote._shard_corner_points`
        gives it: ``total // count`` units each, the first ``total % count``
        shards one more. Raises :class:`SimError` for a selection that reaches
        past the list or selects nothing.
        """
        if self.shard is not None:
            index, shards = self.shard
            base, remainder = divmod(total, shards)
            offset = index * base + min(index, remainder)
            count = base + (1 if index < remainder else 0)
            if count == 0:
                raise SimError(
                    f"{self.spelling()} selects no unit: the request expands "
                    f"to {total} unit(s), so at most {total} shard(s) are not empty"
                )
            return offset, count
        assert self.units is not None
        offset, count = self.units
        if offset + count > total:
            raise SimError(
                f"{self.spelling()} is out of bounds: the request expands to "
                f"{total} unit(s), numbered 0 to {total - 1}"
            )
        return offset, count


#: Longest decimal field read: far past any unit count, short of ``int``'s limit.
_MAX_DIGITS = 18


def _pair(text: str, separator: str, flag: str, form: str) -> tuple[int, int]:
    fields = text.split(separator)
    if len(fields) != 2 or not all(
        field.isascii() and field.isdigit() and len(field) <= _MAX_DIGITS
        for field in fields
    ):
        raise SliceUsageError(
            f"{flag} takes {form} in non-negative decimal integers (got {text!r})"
        )
    return int(fields[0]), int(fields[1])


def parse(shard: str | None, units: str | None) -> UnitSlice | None:
    """The selection the two flag values spell (``None`` when neither is given).

    Raises :class:`SliceUsageError` for text that is not ``INDEX/COUNT`` or
    ``START:COUNT`` in plain non-negative decimal integers, and for both at once.
    """
    if shard is None and units is None:
        return None
    if shard is not None and units is not None:
        raise SliceUsageError(
            "--shard and --units both select one slice of the units; give one"
        )
    if shard is not None:
        return UnitSlice(shard=_pair(shard, "/", "--shard", "INDEX/COUNT"))
    assert units is not None
    return UnitSlice(units=_pair(units, ":", "--units", "START:COUNT"))


def _refuse_unsliceable(selection: UnitSlice, resolved: Any) -> None:
    if resolved.backend in OFFHOST_BACKENDS:
        raise SimError(
            f"{selection.spelling()} runs one slice on the `local` or "
            f"`local-parallel` backend, but this run resolved to "
            f"`{resolved.backend}`, which splits its own jobs (--hosts, "
            "--max-units-per-job); pass --backend local or local-parallel"
        )
    reduced = [
        spec["name"]
        for spec in resolved.measurements_spec
        if sim_derive.is_derive(spec)
    ]
    if reduced:
        raise SimError(
            f"{selection.spelling()} cannot slice a request with a cross-corner "
            f"derive measurement {reduced}: a reduced group needs every corner "
            "of its grid in one run"
        )
    if resolved.request.get(_SENSITIVITY_FIELD) is not None:
        raise SimError(
            f"{selection.spelling()} cannot slice a `{_SENSITIVITY_FIELD}` "
            "request: its budget is reduced over every probe in one run"
        )
    declared = (resolved.request.get("options") or {}).get("fail_on_diagnostic")
    graded = set(resolved.fail_on_diagnostic_codes)
    if graded != set(_validate_fail_on_diagnostic(declared)):
        raise SimError(
            f"{selection.spelling()} grades by the request's own policy, which "
            "the merge checks, but --fail-on-diagnostic gives "
            f"{sorted(graded)}; declare those codes in the request's "
            "options.fail_on_diagnostic instead"
        )


def apply(
    selection: UnitSlice | None, resolved: Any, points: list[Any]
) -> tuple[list[Any], dict[str, Any]]:
    """``(the selected units, the report's environment entry)``.

    ``points`` is the request's whole expansion, seeds included; the selected
    run keeps every point as it is, so a unit's ``corner_id``, sample index
    and seeds are the ones an unsliced run gives it. Without a selection the
    list comes back unchanged with an empty entry. Raises :class:`SimError`,
    before anything is simulated, for a selection outside the list and for a
    request whose report reduces all of its units at once.
    """
    if selection is None:
        return points, {}
    _refuse_unsliceable(selection, resolved)
    offset, count = selection.bounds(len(points))
    block: dict[str, Any] = {"offset": offset, "count": count}
    if selection.shard is not None:
        block["shard_index"], block["shard_count"] = selection.shard
    block.update(describe(resolved, points))
    return points[offset : offset + count], {ENVIRONMENT_KEY: block}
